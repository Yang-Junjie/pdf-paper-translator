# PDF Paper Translator

A local Python toolkit for preparing academic PDFs for AI translation. It extracts page text and layout, optionally uses an existing Tesseract installation for OCR, exports likely figure regions to per-paper `assets/figures/`, and checks translated Markdown links and coverage hints. **It does not machine-translate:** the Codex Skill guides the model through translation and review.

## Install

Recommended with `uv`:

```bash
uv sync --extra mcp
```

Or with a Python installation that includes `pip`:

```bash
python -m venv .venv
.venv/bin/python -m pip install -e '.[mcp]'
```

Use the platform-appropriate `.venv\\Scripts\\python.exe` path on Windows. The MCP SDK is an optional extra; install without `[mcp]` for the CLI/library only. PyMuPDF does not require `pdftotext`. OCR is optional and requires usable language data plus a working PyMuPDF OCR backend. Run `doctor` to test them; executable presence alone is insufficient.

## Quick start

```bash
uv run pdf-paper doctor --ocr-language eng
uv run pdf-paper inspect paper.pdf
uv run pdf-paper prepare paper.pdf output/paper-name
uv run pdf-paper text paper.pdf --first-page 1 --last-page 3
uv run pdf-paper validate output/paper-name/paper.zh-CN.md
```

MCP previews return actual PNG image blocks with source provenance. Explicit reviews in `review.json` bind approvals to content hashes; `report.json` separates structural validity (`valid`) from coverage/review completion (`ready_for_delivery`). Use `validate --require-complete` when you need full acceptance. Server rendering does not establish that a model can see the images.

The `prepare` command refuses a nonempty destination unless `--overwrite` is given. Overwrite is limited to manifest-declared generated files, with strict path checks; other files, including a translation, are preserved. Never hand-edit the generated source/manifest files if you intend to regenerate them.

See [`docs/usage.md`](docs/usage.md) for the MCP, Skill and complete translation workflow. Codex registration and global Skill installation are intentionally left to the user.
