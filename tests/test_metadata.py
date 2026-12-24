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

    def test_custom_sampler_that_leads_to_the_prompt_wins(self):
        other = {"class_type": "CLIPTextEncode", "inputs": {"text": "a short text"}}
        nodes = {"13": self.custom("25"), "22": self.guider(), "25": self.noise(1),
                 "14": self.custom("35", guider="32"), "32": self.guider("8"), "35": self.noise(2),
                 "8": other}
        self.assertEqual(self.seed(self.graph(**nodes)), "1")
        # Neither guider leads to the prompt, so neither seed is certain.
        nodes["22"] = self.guider("8")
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


if __name__ == "__main__":
    unittest.main()
