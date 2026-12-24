# Metadata fixtures

Each JSON file describes the text of one generated image and what an app should read from it:

- `text`: the PNG text chunks, by keyword.
- `expected.prompt` and `expected.negative_prompt`: the exact prompts.
- `expected.settings`: settings that must be there with this value. Other settings may differ between apps.

The cases are shared with CyberHub Desktop: they are a copy of `local-gallery/fixtures/metadata/` in the CyberHub-Desktop repository, where `metadata.rs` runs them too. `tests/test_metadata.py` writes each one to a PNG and reads it back (`SharedFixtureTests`). The files hold no app-specific detail. Add a case when a format is read wrong, and keep both copies the same.
