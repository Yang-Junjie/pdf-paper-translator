---
name: pdf-paper-translate
description: Translate academic PDF papers into structured Markdown with nearby figure assets, preserving formulas, citations, and established English technical terms.
metadata:
  short-description: Translate papers and package figure assets
---

# Translate an academic PDF

The Python tools extract and package source material; they do not translate it. Translate all requested content and distinguish structural checks, actual visual inspection, and content review.

## Workflow

1. Run `check_environment` (CLI: `pdf-paper doctor`) once at the start. It checks Python/PyMuPDF rendering and exercises OCR with the requested language data. An installed Tesseract executable alone does not mean OCR works. Searchable PDFs remain usable without OCR or `pdftotext`.
2. Inspect the PDF with `inspect_pdf`. Prepare a paper directory with `prepare_pdf`, preserving the supplied PDF. If OCR is unavailable, use `ocr_mode="never"` and explicitly list scanned/empty pages requiring review; avoid retrying the same unavailable backend on every call.
3. Read every source page with `extract_pdf_text` or `source-extract.md`. Consult `source-pages.json` for columns and placement. Use `preview_page_region` for ambiguous equations, tables, symbols and reading order. It returns actual PNG image content plus source page, bbox and hash, without writing files.
4. Test image reception by actually opening one preview. `check_environment.image_input.status="unverified"` is deliberate: server rendering and MCP transport cannot establish model vision. If the MCP image is not visible but a local image viewer is available, use `render_page_region` and open the PNG directly. Record the actual result with `record_review(category="image_input", status="available"|"unavailable", reviewer=..., notes=...)`, naming the route that worked or failed. Do not repeatedly retry an unsupported route, and do not use terminal art such as `chafa` as evidence of visual inspection.
5. Translate into Simplified Chinese unless requested otherwise. Keep common graphics/rendering terms in English, e.g. *path tracing*, *light transport*, *Monte Carlo*, *rendering equation*, *sampling*, *ray*, *variance*, *bidirectional path tracing* and *multiple importance sampling*. Translate the surrounding prose and use terminology consistently.
6. Preserve title, abstract, sections, technical meaning, caveats, equations/numbering, tables, figure captions, citations and bibliography. Represent formulas in readable LaTeX Markdown. Do not invent missing text or silently resolve uncertain mathematical symbols.
7. Embed figures near their translated discussion/caption with relative links, e.g. `![图 1：BDPT 示意图](assets/figures/figure-001.png)`. Match by source page and figure label, then compare each crop visually with its source page. Use `preview_figure` for an existing asset and `preview_page_region` for its source context; use `render_page_region` to save a corrected crop. Preserve crop page/bbox provenance in the selected manifest. `translation-manifest.json` takes precedence over `manifest.json` when present; an explicit `manifest_path` overrides both. Do not assume a matching label establishes crop correctness.
8. Add `<!-- source-page: N -->` where each page's translated content starts/continues. Preserve paragraphs spanning pages without duplication or omission. Save as `paper.zh-CN.md` with `write_translation` or normal file I/O. Do not overwrite an existing translation without explicit permission.
9. Review the translation page by page and equations against the source. Record only reviews actually performed, with reviewer identity and concrete notes. `record_review` categories `figure`, `text`, `equation` accept `pending`, `approved`, `needs_changes`. Figure reviews require `figure_path`; equation reviews may specify `equation_number`, or omit it to cover all tagged equations. Later records take precedence, including individual versus all-equation records. Record unresolved content as pending/needs_changes and describe it in the final response.
10. Run `validate_translation` and resolve structural errors. `valid`/`structural_status` describe structure only. `coverage`, `review`, `overall_status` and `ready_for_delivery` separately describe coverage and current reviewer attestations. A preview never approves a figure. Changing an asset/crop/source metadata invalidates its bound review; editing the translation invalidates text/equation reviews. Re-review changed content. CLI `validate --require-complete` exits nonzero while full acceptance is incomplete.

## Review evidence and limits

`review.json` stores explicit attestations with timestamps, content hashes and source/crop metadata. A legacy manifest flag `reviewed: true` does not provide this evidence. Validation does not create review records or judge semantic accuracy. Keep unknown/unreviewed figures visible for human review; missing/manual crops and linked images absent from the manifest count against completion. Human review can complete a package even when model image reception is unavailable, provided that the human's actual review is recorded accurately.

## Output shape

```text
paper-name/
├── paper.zh-CN.md
├── source-extract.md
├── source-pages.json
├── manifest.json
├── translation-manifest.json   # optional curated asset selection
├── review.json                 # created by explicit review recording
├── report.json
└── assets/
    └── figures/
        └── figure-001.png
```

Preserve source PDFs and existing user files. State outstanding uncertainty and review scope; a passing structural report alone does not establish translation quality or completeness.
