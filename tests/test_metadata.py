import json
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from core.metadata import (
    _split_a1111_settings,
    extract_comfyui_prompt,
    get_image_metadata,
    parse_sd_parameters,
)

FIXTURES = Path(__file__).parent / "fixtures" / "metadata"


def png_with_text(text):
    """A 1x1 PNG with one text chunk per keyword, as image generators write them."""
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
    for key, value in text.items():
        try:
            png += chunk(b"tEXt", key.encode("latin-1") + b"\0" + value.encode("latin-1"))
        except UnicodeEncodeError:
            png += chunk(b"iTXt", key.encode("utf-8") + b"\0\0\0\0\0" + value.encode("utf-8"))
    return png + chunk(b"IDAT", zlib.compress(b"\0" * 4)) + chunk(b"IEND", b"")


class A1111MetadataTests(unittest.TestCase):
    def parameters(self, resources, model="krea2TurboNvfp4", key="Civitai resources"):
        model_field = f", Model: {model}" if model is not None else ""
        return ("A cinematic scene. <lora:zoom:-4.0>\n"
                "Negative prompt: low resolution, random letters\n"
                "Steps: 8, Sampler: Euler, CFG scale: 1.0, Seed: 13048732417415, "
                "Size: 1376x768" + model_field + ", Version: ComfyUI, " + key + ": "
                + json.dumps(resources) + ", Clip skip: 2")

    def test_nested_json_is_one_value_and_following_settings_survive(self):
        value = json.dumps([{"name": 'A, "quoted" name', "nested": [{"path": "a:b,c"}]}])
        settings = _split_a1111_settings("Steps: 8, Resources: " + value + ", Seed: 42")
        self.assertEqual(settings, {"Steps": "8", "Resources": value, "Seed": "42"})

    def test_json_object_and_escaped_backslashes(self):
        value = json.dumps({"path": 'C:\\models\\', "name": 'a \\"b,c', "values": [1, 2]})
        self.assertEqual(_split_a1111_settings("Data: " + value + ", Steps: 8"),
                         {"Data": value, "Steps": "8"})

    def test_quoted_hashes_and_ordinary_settings_are_unchanged(self):
        self.assertEqual(_split_a1111_settings(
            'Steps: 20, Lora hashes: "a: 123, b: 456", Model: example, Seed: 42'),
            {"Steps": "20", "Lora hashes": "a: 123, b: 456", "Model": "example", "Seed": "42"})

    def test_escaped_quote_does_not_end_a_quoted_value(self):
        value = r'a: \"quoted, name\", b: 456'
        self.assertEqual(_split_a1111_settings('Lora hashes: "' + value + '", Steps: 8'),
                         {"Lora hashes": value, "Steps": "8"})

    def test_checkpoint_and_all_seven_loras_preserve_weights(self):
        weights = [-4.0, 1.0, 1.0, 0.5, 0.6, 0.2, 0.6]
        resources = [{"type": "checkpoint", "modelName": "Krea 2 Turbo",
                      "modelVersionName": "krea2_turbo_nvfp4"}]
        resources += [{"type": "lora", "modelName": f"LoRA {i}", "modelVersionName": "Krea 2",
                       "weight": w, "air": f"urn:air:krea2:lora:civitai:100@{i}"}
                      for i, w in enumerate(weights)]
        raw = self.parameters(resources)
        result = parse_sd_parameters(raw)
        settings = result["settings"]
        self.assertEqual(result["raw"], raw)
        self.assertEqual(result["prompt"], "A cinematic scene. <lora:zoom:-4.0>")
        self.assertEqual(result["negative_prompt"], "low resolution, random letters")
        self.assertEqual(settings["Model"], "krea2TurboNvfp4")
        self.assertEqual(settings["LoRAs"], ", ".join(f"LoRA {i}:{w}" for i, w in enumerate(weights)))
        self.assertEqual(set(settings), {"Steps", "Sampler", "CFG scale", "Seed", "Size",
                                         "Model", "Version", "LoRAs", "Clip skip"})
        self.assertEqual(settings["Clip skip"], "2")

    def test_checkpoint_fallback_never_uses_a_lora(self):
        resources = [{"type": "lora", "modelName": "Style", "weight": 0},
                     {"type": "checkpoint", "modelName": "Base", "modelVersionName": "Base v2"},
                     {"type": "checkpoint", "modelVersionName": "Second base"}]
        settings = parse_sd_parameters(self.parameters(resources, model=None))["settings"]
        self.assertEqual(settings["Model"], "Base v2")
        self.assertEqual(settings["LoRAs"], "Style:0")

    def test_camelcase_resources_in_a1111_settings(self):
        resources = [{"type": "lora", "modelVersionName": "Style v2", "weight": -0.5}]
        settings = parse_sd_parameters(self.parameters(resources, key="civitaiResources"))["settings"]
        self.assertEqual(settings["LoRAs"], "Style v2:-0.5")
        self.assertNotIn("civitaiResources", settings)

    def test_invalid_resource_data_remains_visible_without_crashing(self):
        for resources in ({"unexpected": [1, 2]}, "broken JSON", [None, 7, {"type": 2}],
                          [{"type": "lora", "modelName": {"unexpected": "object"}}]):
            with self.subTest(resources=resources):
                settings = parse_sd_parameters(self.parameters(resources))["settings"]
                self.assertEqual(settings["Model"], "krea2TurboNvfp4")
                expected = resources if isinstance(resources, str) else json.dumps(resources)
                self.assertEqual(settings["Civitai resources"], expected)
                self.assertNotIn("LoRAs", settings)

    def test_missing_names_and_weights_are_safe(self):
        resources = [{"type": "lora"}, {"type": "lora", "modelName": "Style"},
                     {"type": "lora", "modelName": "Other", "weight": "0.75"}]
        settings = parse_sd_parameters(self.parameters(resources))["settings"]
        self.assertEqual(settings["LoRAs"], "Style, Other:0.75")

    def test_unclosed_json_does_not_create_fake_settings(self):
        value = '[{"modelName":"Style", "weight":0.5'
        self.assertEqual(_split_a1111_settings("Steps: 8, Civitai resources: " + value),
                         {"Steps": "8", "Civitai resources": value})


class CivitaiMetadataCompatibilityTests(unittest.TestCase):
    def test_existing_civitai_json_and_python_literal_formats(self):
        resources = [{"type": "checkpoint", "modelVersionName": "Base v1"},
                     {"type": "lora", "modelName": "Style", "modelVersionName": "Style v2", "weight": 1},
                     {"type": "lora", "modelVersionName": "Zoom", "weight": -4.0}]
        for value in (json.dumps(resources), repr(resources)):
            with self.subTest(value=value):
                raw = "prompt: Scene\nnegativePrompt: Blur\nsteps: 8\ncivitaiResources: " + value
                result = parse_sd_parameters(raw)
                self.assertEqual(result["raw"], raw)
                self.assertEqual(result["prompt"], "Scene")
                self.assertEqual(result["negative_prompt"], "Blur")
                self.assertEqual(result["settings"],
                                 {"Steps": "8", "Model": "Base v1", "LoRAs": "Style v2, Zoom:-4.0"})


class SharedFixtureTests(unittest.TestCase):
    """Cases that CyberHub Desktop's parser is held to as well."""

    def test_shared_fixtures(self):
        paths = sorted(FIXTURES.glob("*.json"))
        self.assertGreater(len(paths), 10)
        with tempfile.TemporaryDirectory() as folder:
            for path in paths:
                with self.subTest(fixture=path.stem):
                    case = json.loads(path.read_text(encoding="utf-8"))
                    image = Path(folder) / f"{path.stem}.png"
                    image.write_bytes(png_with_text(case["text"]))
                    meta = get_image_metadata(str(image))
                    parsed = parse_sd_parameters(meta.get("parameters", ""))
                    expected = case["expected"]
                    settings = parsed.get("settings", {})
                    self.assertEqual(parsed.get("prompt", ""), expected["prompt"])
                    self.assertEqual(parsed.get("negative_prompt", ""), expected["negative_prompt"])
                    self.assertEqual({key: settings.get(key) for key in expected["settings"]},
                                     expected["settings"])


class ComfySeedTests(unittest.TestCase):
    PROMPT = "a red fox in the snow"

    def graph(self, **nodes):
        graph = {
            "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "base.safetensors"}},
            "6": {"class_type": "CLIPTextEncode", "inputs": {"text": self.PROMPT, "clip": ["4", 1]}},
            "7": {"class_type": "CLIPTextEncode", "inputs": {"text": "blurry", "clip": ["4", 1]}},
        }
        graph.update(nodes)
        return graph

    def sampler(self, class_type="KSampler", positive="6", **inputs):
        return {"class_type": class_type, "inputs": {
            "steps": 9, "cfg": 1.5, "sampler_name": "euler", "model": ["4", 0],
            "positive": [positive, 0], "negative": ["7", 0], **inputs}}

    def custom(self, noise, guider="22"):
        return {"class_type": "SamplerCustomAdvanced", "inputs": {
            "noise": [noise, 0], "guider": [guider, 0], "sampler": ["16", 0], "sigmas": ["17", 0]}}

    def guider(self, positive="6"):
        return {"class_type": "BasicGuider", "inputs": {"model": ["4", 0], "conditioning": [positive, 0]}}

    def noise(self, seed):
        return {"class_type": "RandomNoise", "inputs": {"noise_seed": seed}}

    def parameters(self, graph):
        return extract_comfyui_prompt({"prompt": json.dumps(graph)})["parameters"]

    def seed(self, graph):
        parsed = parse_sd_parameters(self.parameters(graph))
        self.assertEqual(parsed["prompt"], self.PROMPT)
        return parsed["settings"].get("Seed")

    def test_seed_is_added_between_the_existing_settings(self):
        self.assertEqual(
            self.parameters(self.graph(s=self.sampler(seed=987654321))),
            self.PROMPT + "\nNegative prompt: blurry\nSteps: 9, Sampler: euler, CFG scale: 1.5, "
            "Seed: 987654321, Model: base.safetensors, Source: ComfyUI")

    def test_seed_zero_and_64_bit_seeds(self):
        for seed in (0, 2**64 - 1):
            with self.subTest(seed=seed):
                self.assertEqual(self.seed(self.graph(s=self.sampler(seed=seed))), str(seed))

    def test_advanced_sampler_uses_noise_seed(self):
        for class_type in ("KSamplerAdvanced", "SamplerCustom"):
            with self.subTest(class_type=class_type):
                self.assertEqual(self.seed(self.graph(s=self.sampler(class_type, noise_seed=42))), "42")

    def test_custom_sampler_follows_its_noise(self):
        select = {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}}
        nodes = {"13": self.custom("25"), "16": select, "22": self.guider(), "25": self.noise(4242)}
        self.assertEqual(self.seed(self.graph(**nodes)), "4242")
        nodes["25"] = self.noise(["26", 0])
        nodes["26"] = {"class_type": "PrimitiveInt", "inputs": {"value": 77}}
        self.assertEqual(self.seed(self.graph(**nodes)), "77")
        nodes["25"] = {"class_type": "DisableNoise", "inputs": {}}
        self.assertIsNone(self.seed(self.graph(**nodes)))

    def test_custom_samplers_without_a_readable_prompt_must_agree_on_the_seed(self):
        nodes = {"13": self.custom("25"), "22": self.guider("8"), "25": self.noise(1),
                 "14": self.custom("35", guider="32"), "32": self.guider("8"), "35": self.noise(2),
                 "8": {"class_type": "UnknownEncoder", "inputs": {}}}
        self.assertIsNone(self.seed(self.graph(**nodes)))
        nodes["35"] = self.noise(1)
        self.assertEqual(self.seed(self.graph(**nodes)), "1")

    def test_seed_links_are_followed_to_a_number(self):
        for key in ("seed", "noise_seed"):
            for source in ({"seed": 5}, {"noise_seed": 5}, {"value": 5}, {"seed": ["b", 0]}):
                with self.subTest(key=key, source=source):
                    graph = self.graph(s=self.sampler(**{key: ["a", 0]}),
                                       a={"class_type": "Source", "inputs": source},
                                       b={"class_type": "PrimitiveInt", "inputs": {"value": 5}})
                    self.assertEqual(self.seed(graph), "5")

    def test_seed_is_left_out_when_no_number_is_found(self):
        for seed in (None, True, "random", [], ["missing", 0], ["a", 0], ["s", 0]):
            with self.subTest(seed=seed):
                graph = self.graph(s=self.sampler(seed=seed),
                                   a={"class_type": "Loop", "inputs": {"seed": ["b", 0]}},
                                   b={"class_type": "Loop", "inputs": {"seed": ["a", 0]}})
                self.assertIsNone(self.seed(graph))
                self.assertNotIn("Seed", self.parameters(graph))

    def test_seed_comes_from_the_sampler_that_supplies_the_prompt(self):
        empty = {"class_type": "CLIPTextEncode", "inputs": {"text": ""}}
        first, second = self.sampler(seed=1), self.sampler(seed=2)
        without_prompt = self.sampler(positive="8", seed=3)
        self.assertEqual(self.seed(self.graph(s=first, t=second)), "2")
        self.assertEqual(self.seed(self.graph(s=first, t=without_prompt, **{"8": empty})), "1")
        self.assertEqual(self.seed(self.graph(s=without_prompt, t=first, **{"8": empty})), "1")
        # A seed of another sampler is never shown in place of one that is missing.
        self.assertIsNone(self.seed(self.graph(s=first, t=self.sampler(seed=["missing", 0]))))
        self.assertIsNone(self.seed(self.graph(
            s=self.sampler(seed=["missing", 0]), t=self.custom("25"), **{"25": self.noise(4)})))


class ComfyGuiderTests(unittest.TestCase):
    """Graphs that sample through a guider, such as SamplerCustomAdvanced."""

    PROMPT = "a red fox in snow"
    NEGATIVE = "low quality, blurry, watermark, text, logo"
    SETTINGS = {"Steps": "24", "Sampler": "euler", "CFG scale": "3.5", "Seed": "4242",
                "Model": "flux1-dev.safetensors", "Source": "ComfyUI"}

    def node(self, class_type, **inputs):
        return {"class_type": class_type, "inputs": inputs}

    def text(self, text):
        return self.node("CLIPTextEncode", text=text, clip=["12", 0])

    def custom(self, noise="25", guider="22", sampler="16", sigmas="17"):
        return self.node("SamplerCustomAdvanced", noise=[noise, 0], guider=[guider, 0],
                         sampler=[sampler, 0], sigmas=[sigmas, 0], latent_image=["5", 0])

    def cfg_guider(self, positive="6", negative="7", cfg=3.5):
        return self.node("CFGGuider", cfg=cfg, model=["11", 0],
                         positive=[positive, 0], negative=[negative, 0])

    def graph(self, **nodes):
        graph = {
            # Not the model in use, although it comes first.
            "1": self.node("CheckpointLoaderSimple", ckpt_name="unused.safetensors"),
            "6": self.text(self.PROMPT),
            "7": self.text(self.NEGATIVE),
            "10": self.node("UNETLoader", unet_name="flux1-dev.safetensors"),
            "11": self.node("LoraLoaderModelOnly", lora_name="film.safetensors",
                            strength_model=0.8, model=["10", 0]),
            "13": self.custom(),
            "16": self.node("KSamplerSelect", sampler_name="euler"),
            "17": self.node("BasicScheduler", scheduler="simple", steps=24, denoise=1.0,
                            model=["11", 0]),
            "22": self.cfg_guider(),
            "25": self.node("RandomNoise", noise_seed=4242),
        }
        graph.update(nodes)
        return graph

    def parameters(self, **nodes):
        meta = {"prompt": json.dumps(self.graph(**nodes))}
        return extract_comfyui_prompt(meta).get("parameters", "")

    def check(self, prompt=PROMPT, negative=NEGATIVE, nodes=None, **settings):
        """Compare all settings; one that is None has to be absent."""
        parsed = parse_sd_parameters(self.parameters(**(nodes or {})))
        self.assertEqual(parsed["prompt"], prompt)
        self.assertEqual(parsed.get("negative_prompt", ""), negative)
        expected = {**self.SETTINGS, **settings}
        self.assertEqual({key: value for key, value in parsed["settings"].items() if value},
                         {key: value for key, value in expected.items() if value is not None})

    def test_cfg_guider_gives_prompts_and_settings_in_the_usual_order(self):
        self.assertEqual(
            self.parameters(),
            self.PROMPT + "\nNegative prompt: " + self.NEGATIVE
            + "\nSteps: 24, Sampler: euler, CFG scale: 3.5, Seed: 4242, "
            "Model: flux1-dev.safetensors, Source: ComfyUI")

    def test_basic_guider_has_one_conditioning_and_no_cfg(self):
        self.check(negative="", nodes={
            "22": self.node("BasicGuider", model=["11", 0], conditioning=["26", 0]),
            "26": self.node("FluxGuidance", guidance=3.5, conditioning=["6", 0]),
        }, **{"CFG scale": None})

    def test_dual_cfg_guider_uses_its_first_conditioning(self):
        self.check(nodes={"22": self.node(
            "DualCFGGuider", model=["11", 0], cond1=["6", 0], cond2=["8", 0], negative=["7", 0],
            cfg_conds=3.5, cfg_cond2_negative=1.5), "8": self.text("a second conditioning")},
            **{"CFG scale": None})

    def test_both_sides_pass_through_a_controlnet(self):
        guider = self.cfg_guider()
        guider["inputs"].update(positive=["30", 0], negative=["30", 1])
        self.check(nodes={"22": guider, "30": self.node(
            "ControlNetApplyAdvanced", positive=["6", 0], negative=["7", 0], strength=0.5)})

    def test_zeroed_negative_is_not_the_prompt(self):
        self.check(negative="", nodes={
            "22": self.cfg_guider(negative="9"),
            "9": self.node("ConditioningZeroOut", conditioning=["6", 0])})

    def test_negative_never_becomes_the_prompt(self):
        # Nothing is certain about the prompt, so none is shown.
        self.assertEqual(self.parameters(**{"6": self.text("")}), "")
        # A prompt from an encoder that is not understood, linked to a text node.
        nodes = {"6": self.node("UnknownEncoder", t5xxl=["8", 0]),
                 "8": self.node("PrimitiveString", value="a fox at night")}
        self.check(prompt="a fox at night", nodes=nodes)

    def test_numbers_and_names_are_followed_to_their_node(self):
        self.check(nodes={
            "16": self.node("DetailDaemonSamplerNode", sampler=["36", 0], detail_amount=0.1),
            "36": self.node("KSamplerSelect", sampler_name="heun"),
            "17": self.node("SplitSigmas", sigmas=["37", 0], step=12),
            "37": self.node("Flux2Scheduler", steps=["38", 0], width=1024, height=1024),
            "38": self.node("PrimitiveInt", value=30),
            "22": self.cfg_guider(cfg=["39", 0]),
            "39": self.node("PrimitiveFloat", value=1.0),
        }, Sampler="heun", Steps="30", **{"CFG scale": "1.0"})

    def test_settings_that_are_not_found_are_left_out(self):
        for broken in (None, ["missing", 0], ["a", 0], {}, True, []):
            with self.subTest(broken=broken):
                loop = {"a": self.node("Loop", sigmas=["b", 0], sampler=["b", 0], noise=["b", 0]),
                        "b": self.node("Loop", sigmas=["a", 0], sampler=["a", 0], noise=["a", 0])}
                sampler = self.custom()
                sampler["inputs"].update(sigmas=broken, sampler=broken, noise=broken)
                self.check(nodes={"13": sampler, **loop}, Steps=None, Sampler=None, Seed=None)
        # Sigmas written by hand have no number of steps.
        self.check(nodes={"17": self.node("ManualSigmas", sigmas="1.0, 0.5, 0.0")}, Steps=None)

    def test_damaged_guiders_do_not_stop_the_reader(self):
        missing = self.custom(guider="missing")
        loop = self.node("CFGGuider", positive=["22", 0], negative=["22", 0], model=["22", 0])
        for nodes in ({"13": missing}, {"22": {}}, {"22": {"inputs": None}},
                      {"22": self.node("CFGGuider", positive="6", negative=None)}, {"22": loop}):
            with self.subTest(nodes=nodes):
                parsed = parse_sd_parameters(self.parameters(**nodes))
                self.assertEqual(parsed["settings"]["Steps"], "24")

    def test_last_sampler_with_a_prompt_counts(self):
        second = {"14": self.custom(noise="35", guider="32", sampler="36", sigmas="37"),
                  "32": self.cfg_guider(positive="8", cfg=2.0),
                  "35": self.node("RandomNoise", noise_seed=7),
                  "36": self.node("KSamplerSelect", sampler_name="heun"),
                  "37": self.node("KarrasScheduler", steps=8)}
        self.check(prompt="a second prompt", nodes={**second, "8": self.text("a second prompt")},
                   Steps="8", Sampler="heun", Seed="7", **{"CFG scale": "2.0"})
        self.check(nodes={**second, "8": self.text("")})

    def test_sampler_without_noise_continues_the_image_of_another(self):
        self.check(nodes={
            "14": self.custom(noise="35", sampler="36", sigmas="18"),
            "35": self.node("DisableNoise"),
            "36": self.node("KSamplerSelect", sampler_name="heun"),
            "18": self.node("SplitSigmas", sigmas=["17", 0], step=12)})

    def test_ksampler_with_a_prompt_goes_before_a_guider(self):
        ksampler = self.node("KSampler", seed=1, steps=9, cfg=1.5, sampler_name="dpmpp_2m",
                             model=["1", 0], positive=["8", 0], negative=["9", 0])
        self.check(prompt="a plain prompt", negative="ugly", nodes={
            "3": ksampler, "8": self.text("a plain prompt"), "9": self.text("ugly")},
            Steps="9", Sampler="dpmpp_2m", Seed="1", Model="unused.safetensors",
            **{"CFG scale": "1.5"})
        # Without one, no setting of the KSampler is mixed in.
        self.check(nodes={"3": ksampler, "8": self.text(""), "9": self.text("ugly")})


class ComfyTextResolverTests(unittest.TestCase):
    """The way from a sampler to its prompts, which is the same for each kind of
    sampler: KSampler, SamplerCustom and one with a guider."""

    PROMPT = "a red fox in snow"
    NEGATIVE = "low quality, blurry, watermark, text, logo"
    SETTINGS = {
        "KSampler": "Steps: 9, Sampler: dpmpp_2m, CFG scale: 1.5, Seed: 1, ",
        "SamplerCustom": "Steps: 24, Sampler: euler, CFG scale: 2.5, Seed: 77, ",
        "SamplerCustomAdvanced": "Steps: 24, Sampler: euler, CFG scale: 3.5, Seed: 4242, ",
    }

    def node(self, class_type, **inputs):
        return {"class_type": class_type, "inputs": inputs}

    def text(self, text):
        return self.node("CLIPTextEncode", text=text, clip=["4", 1])

    def controlnet(self, positive="6", negative="7"):
        return self.node("ControlNetApplyAdvanced", strength=0.5,
                         positive=[positive, 0], negative=[negative, 0])

    def graph(self, kind, positive, negative, nodes):
        sides = {"model": ["4", 0], "positive": positive, "negative": negative}
        behind = {"sampler": ["16", 0], "sigmas": ["17", 0]}
        graph = {
            "4": self.node("CheckpointLoaderSimple", ckpt_name="base.safetensors"),
            "6": self.text(self.PROMPT),
            "7": self.text(self.NEGATIVE),
        }
        if kind == "KSampler":
            graph["3"] = self.node(kind, seed=1, steps=9, cfg=1.5, sampler_name="dpmpp_2m", **sides)
        else:
            graph["16"] = self.node("KSamplerSelect", sampler_name="euler")
            graph["17"] = self.node("BasicScheduler", steps=24, model=["4", 0])
        if kind == "SamplerCustom":
            graph["3"] = self.node(kind, noise_seed=77, cfg=2.5, **sides, **behind)
        if kind == "SamplerCustomAdvanced":
            graph["3"] = self.node(kind, noise=["25", 0], guider=["22", 0], **behind)
            graph["22"] = self.node("CFGGuider", cfg=3.5, **sides)
            graph["25"] = self.node("RandomNoise", noise_seed=4242)
        graph.update(nodes)
        return graph

    def parameters(self, graph):
        return extract_comfyui_prompt({"prompt": json.dumps(graph)}).get("parameters", "")

    def check(self, prompt=PROMPT, negative=NEGATIVE, positive_link=("6", 0), negative_link=("7", 0),
              **nodes):
        """Compare the whole text for each kind of sampler. No prompt means no text."""
        for kind, settings in self.SETTINGS.items():
            with self.subTest(sampler=kind):
                expected = prompt and (
                    prompt + (f"\nNegative prompt: {negative}" if negative else "")
                    + f"\n{settings}Model: base.safetensors, Source: ComfyUI")
                graph = self.graph(kind, list(positive_link), list(negative_link), nodes)
                self.assertEqual(self.parameters(graph), expected)

    def check_controlnet(self, prompt=PROMPT, negative=NEGATIVE, sides=("6", "7"), **nodes):
        self.check(prompt, negative, ("30", 0), ("30", 1), **{"30": self.controlnet(*sides)}, **nodes)

    def test_encoders_with_a_text_per_language_model(self):
        for class_type, texts, expected in (
            ("CLIPTextEncodeFlux", {"clip_l": "fox, snow", "t5xxl": "a fox walks"}, "a fox walks"),
            ("CLIPTextEncodeFlux", {"clip_l": "fox, snow", "t5xxl": " "}, "fox, snow"),
            ("CLIPTextEncodeSDXL", {"text_g": "a fox walks", "text_l": "fox, snow"}, "a fox walks"),
            ("CLIPTextEncodeSDXL", {"text_g": "", "text_l": "fox, snow"}, "fox, snow"),
            ("CLIPTextEncodeSD3", {"clip_l": "l", "clip_g": "g", "t5xxl": "a fox walks"}, "a fox walks"),
            ("CLIPTextEncodeSD3", {"clip_l": "l", "clip_g": "a fox walks", "t5xxl": ""}, "a fox walks"),
            ("CLIPTextEncodeFlux", {"clip_l": ["8", 0], "t5xxl": ["8", 0]}, "a fox in a node"),
        ):
            with self.subTest(class_type=class_type, texts=texts):
                encoder = self.node(class_type, clip=["4", 1], guidance=3.5, width=1024, **texts)
                source = self.node("PrimitiveString", value="a fox in a node")
                self.check(expected, **{"6": encoder, "8": source})
                self.check(self.PROMPT, expected, **{"7": encoder, "8": source})
                self.check_controlnet(expected, **{"6": encoder, "8": source})

    def test_empty_encoders_do_not_give_the_negative_prompt(self):
        self.check("", **{"6": self.node("CLIPTextEncodeFlux", clip_l="", t5xxl="", clip=["4", 1])})

    def test_zeroed_conditioning_has_no_text(self):
        zero = self.node("ConditioningZeroOut", conditioning=["6", 0])
        self.check(negative="", negative_link=("9", 0), **{"9": zero})
        self.check_controlnet(negative="", sides=("6", "9"), **{"9": zero})
        # Through a node with one conditioning, and through two that pass both sides on.
        self.check_controlnet(negative="", sides=("6", "10"), **{
            "9": zero, "10": self.node("ConditioningSetTimestepRange", conditioning=["9", 0])})
        self.check_controlnet(negative="", sides=("6", "9"), **{
            "9": self.node("InpaintModelConditioning", positive=["6", 0], negative=["10", 0]),
            "10": zero})

    def test_both_sides_pass_through_a_node(self):
        self.check_controlnet()
        links = {"30": self.controlnet(), "31": self.node(
            "ControlNetApplyAdvanced", positive=["30", 0], negative=["30", 1])}
        self.check(positive_link=("31", 0), negative_link=("31", 1), **links)

    def test_an_empty_side_is_not_replaced_by_the_other(self):
        self.check_controlnet(negative="", **{"7": self.text("")})
        # Without a prompt nothing is shown, as the negative prompt is not one.
        self.check_controlnet("", **{"6": self.text("")})
        self.check("", **{"6": self.text("")})

    def test_a_missing_side_is_not_replaced_by_the_other(self):
        self.check(negative="", negative_link=("30", 1), **{
            "30": self.node("Context (rgthree)", positive=["6", 0])})
        self.check("", positive_link=("30", 0), **{
            "6": self.text(""), "30": self.node("Context (rgthree)", negative=["7", 0])})

    def test_an_unreadable_prompt_is_looked_up_without_the_negative_prompt(self):
        graph = self.graph("KSampler", ["6", 0], ["7", 0], {
            "6": self.node("UnknownEncoder", words=["8", 0]),
            "8": self.node("PrimitiveString", value="a fox at night")})
        parsed = parse_sd_parameters(self.parameters(graph))
        self.assertEqual(parsed["prompt"], "a fox at night")
        self.assertEqual(parsed["settings"]["Steps"], "9")

    def test_sampler_custom_settings_that_are_not_found_are_left_out(self):
        for broken in (["missing", 0], ["a", 0]):
            with self.subTest(broken=broken):
                graph = self.graph("SamplerCustom", ["6", 0], ["7", 0], {
                    "a": self.node("Loop", sigmas=["a", 0], sampler=["a", 0])})
                graph["3"]["inputs"].update(sampler=broken, sigmas=broken)
                # Neither the class name nor the steps of another sampler take their place.
                first = self.graph("KSampler", ["6", 0], ["7", 0], {})["3"]
                self.assertEqual(
                    self.parameters({"2": first, **graph}),
                    f"{self.PROMPT}\nNegative prompt: {self.NEGATIVE}\n"
                    "Steps: , CFG scale: 2.5, Seed: 77, Model: base.safetensors, Source: ComfyUI")

    def test_sampler_custom_links_are_followed_to_their_node(self):
        graph = self.graph("SamplerCustom", ["6", 0], ["7", 0], {
            "16": self.node("DetailDaemonSamplerNode", sampler=["36", 0], detail_amount=0.1),
            "36": self.node("KSamplerSelect", sampler_name="heun"),
            "17": self.node("SplitSigmas", sigmas=["37", 0], step=12),
            "37": self.node("KarrasScheduler", steps=["38", 0]),
            "38": self.node("PrimitiveInt", value=30)})
        settings = parse_sd_parameters(self.parameters(graph))["settings"]
        self.assertEqual((settings["Steps"], settings["Sampler"]), ("30", "heun"))


if __name__ == "__main__":
    unittest.main()
