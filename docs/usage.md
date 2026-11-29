# Usage

## CLI and environment

Use the project virtual environment or `uv run`. These operations use Python/PyMuPDF and do not require `pdftotext`:

```bash
uv run pdf-paper doctor --ocr-language eng
uv run pdf-paper inspect paper.pdf
uv run pdf-paper prepare paper.pdf output/paper-name
uv run pdf-paper text paper.pdf --first-page 1 --last-page 3
uv run pdf-paper render paper.pdf 1 output/paper-name/assets/figures \
  --bbox 40 100 550 350 --filename corrected-figure.png
uv run pdf-paper write output/paper-name translated-draft.md
uv run pdf-paper validate output/paper-name/paper.zh-CN.md
```

`doctor` actually renders a synthetic page. For OCR, it locates the requested trained data and exercises PyMuPDF's OCR backend. Missing language data or backend failures are reported without disabling searchable-text extraction; it installs nothing. Use `TESSDATA_PREFIX` when the language data lives outside the discovered directory. Executable presence alone is not proof of usable OCR. The MCP dependency is optional for CLI/library usage. `doctor` exits nonzero if rendering is unavailable; missing optional OCR/MCP is reported in JSON.

`prepare` refuses nonempty output directories by default. `--overwrite` only replaces manifest-owned generated outputs and preserves translations/user files. `render` and `write` also require explicit overwrite for existing target files. Use `--ocr-mode never` when OCR is known to be unavailable and explicitly track scanned/empty pages.

## MCP tools

The original tools remain available: `inspect_pdf`, `extract_pdf_text`, `prepare_pdf`, `render_page_region`, `write_translation`, `validate_translation`.

Additional tools:

| Tool | Result |
| --- | --- |
| `check_environment(ocr_language="eng")` | Rendering test, OCR language/backend test, Python/PyMuPDF/MCP versions; model vision starts unverified |
| `preview_page_region(pdf_path, page_number, bbox=None, dpi=144, max_dimension=1800)` | In-memory PNG image block plus source page, bbox, source/preview hashes and dimensions |
| `preview_figure(markdown_path, figure_path, manifest_path=None, max_dimension=1800)` | PNG image block plus manifest provenance and original asset hash |
| `record_review(markdown_path, category, status, reviewer, notes, ...)` | Append an explicit content-bound attestation to paper-local `review.json` |

Previews return one MCP `image` content block (`image/png`) and text/structured metadata; base64 is confined to the image block. They never write/resize original assets or mark them reviewed. Image dimensions are bounded (configurable from 128 to 4096 pixels); page scale is limited before rendering. Page numbers are one-based; bbox uses PDF points `[x0, y0, x1, y1]` with top-left origin.

The server can verify rendering and return image content, but cannot tell whether the client/model actually saw it. Open a preview in the client. If only local file viewing works, save a PNG with `render_page_region` and view it directly. Record which route succeeded or failed; terminal art is not visual review evidence. New tools require the client to reconnect/reload its tool list after a server update.

Example server configuration (replace the path, preserving existing settings):

```toml
[mcp_servers.pdf-paper]
command = "/absolute/path/to/pdf-paper-translator/.venv/bin/python"
args = ["-m", "pdf_paper_translator.server"]
```

The server runs with the invoking user's filesystem permissions. Install the optional MCP dependency before starting it.

## Review and completion

If `translation-manifest.json` exists it is selected automatically; otherwise `manifest.json` is used. `--manifest-path` / `manifest_path` always takes precedence. A curated manifest should retain the source file/hash and page count and describe each selected asset's path, source page, bbox and label.

A report separates these questions:

| Field | Meaning |
| --- | --- |
| `valid`, `structural_status` | Local image links and structural checks passed/failed; backward-compatible |
| `coverage.complete` | Source context/page markers and manifested/embedded asset coverage are present |
| `review.text`, `review.figures`, `review.equations` | Current explicit approvals, pending/needs_changes/stale status and reviewer notes |
| `review.image_input` | Actual client/model reception attestation, separate from server preflight |
| `ready_for_delivery` | Structure and coverage pass, with current approvals for all required content |
| `overall_status` | `blocked`, `incomplete`, `needs_changes`, `needs_review` or `complete` |

Original preparation warnings are retained in `manifest_warnings` and labeled as manifest notes; they may predate the current image-input/review attestations.

Approval is a reviewer declaration, not automatic semantic analysis. Legacy `reviewed: true` flags do not count as hash-bound approvals. Missing/manual crops and untracked linked images remain visible and prevent full acceptance. A malformed `review.json` is reported as blocked without overwriting the evidence. Validation alone creates no review file.

Record only what was actually checked:

```bash
uv run pdf-paper review output/paper-name/paper.zh-CN.md image_input available \
  --reviewer "reviewer name" --notes "Opened preview in the client and inspected its labels."
uv run pdf-paper review output/paper-name/paper.zh-CN.md figure approved \
  --figure-path assets/figures/figure-001.png \
  --reviewer "reviewer name" --notes "Compared crop and caption with source page 1."
uv run pdf-paper review output/paper-name/paper.zh-CN.md text approved \
  --reviewer "reviewer name" --notes "Compared all translated pages and references against the source."
uv run pdf-paper review output/paper-name/paper.zh-CN.md equation needs_changes \
  --equation-number 3 --reviewer "reviewer name" --notes "The cosine subscript remains ambiguous."
uv run pdf-paper validate output/paper-name/paper.zh-CN.md --require-complete
```

Figure and image-input reviews can be recorded after preparation, before the intended Markdown file is saved. Text/equation reviews require the saved translation.

`image_input` statuses are `unverified`, `available`, `unavailable`. Other categories accept `pending`, `approved`, `needs_changes`. Omit `--equation-number` to record a review of all tagged equations. The latest applicable record wins, so an individual equation can be reopened after an all-equation review, and vice versa.

Figure approvals bind the original asset hash, source metadata, label, caption, page and bbox. Text/equation approvals bind the Markdown hash and source metadata. Changes yield `stale`; old approvals are not reused until the reviewer records a new review. Approval records are scoped to the Markdown filename. Human approvals can complete a package when model image input is unavailable.

Default `validate` preserves existing exit behavior (0 for structural validity, 1 for structural errors). `--require-complete` also returns 1 for incomplete coverage or review. CLI argument/operation errors return 2.

## Translation workflow and Skill

The skill source is `skills/pdf-paper-translate/SKILL.md`. Translate every page into Simplified Chinese by default, keeping established English technical terms. Preserve formulas, tables, figure captions, citations and bibliography. Compare figure assets and uncertain symbols with the source; do not invent missing text. Save relative image links and `<!-- source-page: N -->` markers in `paper.zh-CN.md`, record actual reviews and validate.

To install the skill, copy `skills/pdf-paper-translate/` into the user's skills directory. Keep the repository version as the source of truth and reload skill discovery after changes.

## Tests

```bash
uv run --extra mcp pytest -q
uv run --extra mcp python scripts/smoke_test.py \
  ../Vlnas-Bidirectional-Path-Tracing-1.pdf ../bpdt/paper.zh-CN.md ../bpdt-smoke-test-new
uv run --extra mcp python scripts/regression_test.py ../bpdt ../restir-gi \
  --output test-results/paper-regression.json
```

The original smoke test prepares a new package, reuses an existing translation with matching automatic asset links, and checks overwrite protection and broken links. The regression test uses existing curated packages, renders every page/figure through MCP, decodes actual PNG image blocks, checks dimensions/provenance/hashes, and refreshes paper reports. Both start the MCP subprocess with empty `PATH`; searchable PDFs therefore demonstrate independence from external text/OCR executables. Existing PDFs, translations, manifests and figure assets are hash-checked for preservation.

These tests verify software behavior and image transport. They do not approve translations or establish client/model visual reception. Actual image viewing must be tested separately and recorded honestly.

## Limitations

PyMuPDF extraction may need source inspection for columns, ligatures, formulas and unusual encodings. OCR quality depends on trained data and backend availability. Automatic figure bounds are heuristic; uncaptioned or merged artwork may need manual crops. Structural checks and page markers cannot establish semantic completeness. Review records capture declared evidence and change detection; they do not authenticate reviewer identity or independently verify translation accuracy.
