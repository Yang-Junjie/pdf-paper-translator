#!/usr/bin/env python3
"""Exercise all six MCP tools on a real PDF without changing existing inputs.

Reuse an existing AI-authored translation: this checks the workflow, not translation
quality. The MCP subprocess has an empty PATH, so it cannot discover pdftotext (or
Tesseract). Use a searchable PDF for this test. MCP is an optional dependency.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


TOOLS = {
    "inspect_pdf", "extract_pdf_text", "prepare_pdf", "render_page_region",
    "write_translation", "validate_translation",
}


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


async def run(pdf: Path, translation: Path, output: Path) -> dict:
    require(not output.exists(), f"Use a new output directory, not: {output}")
    inputs = {str(path): digest(path) for path in (pdf, translation)}
    calls: list[dict] = []
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "pdf_paper_translator.server"],
        env={**os.environ, "PATH": ""},
    )
    server_stderr = tempfile.TemporaryFile(mode="w+t")
    async with stdio_client(parameters, errlog=server_stderr) as (reader, writer):
        async with ClientSession(reader, writer) as client:
            await client.initialize()
            available = {tool.name for tool in (await client.list_tools()).tools}
            require(TOOLS <= available, f"Missing MCP tools: {sorted(TOOLS - available)}")

            async def call(name: str, args: dict, *, expect_error: bool = False) -> dict:
                response = await client.call_tool(name, args)
                failed = bool(response.is_error)
                calls.append({"tool": name, "expected_error": expect_error, "is_error": failed})
                require(failed == expect_error, f"Unexpected MCP result: {name}: {response}")
                if failed:
                    return {}
                if response.structured_content is not None:
                    return response.structured_content
                text = "\n".join(item.text for item in response.content if item.type == "text")
                return json.loads(text)

            info = await call("inspect_pdf", {"pdf_path": str(pdf)})
            require(not info["likely_scanned_pages"], "This no-PATH smoke test needs searchable pages")
            extracted = await call("extract_pdf_text", {"pdf_path": str(pdf)})
            page_count = info["page_count"]
            require(len(extracted["pages"]) == page_count, "Not every page was extracted")
            require(all(page["text"].strip() for page in extracted["pages"]), "Empty source page")
            require(not extracted["warnings"], f"Extraction warnings: {extracted['warnings']}")
            require(not any(page["used_ocr"] for page in extracted["pages"]), "Unexpected OCR")
            prepared = await call("prepare_pdf", {"pdf_path": str(pdf), "output_dir": str(output)})
            manifest_path = output / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            require(manifest["page_count"] == page_count, "Wrong manifest page count")
            require(manifest["source_sha256"] == inputs[str(pdf)], "Source hash mismatch")
            require(not prepared["warnings"], f"Preparation warnings: {prepared['warnings']}")
            require(all(figure.get("path") for figure in manifest["figures"]), "Missing figure crops")
            for figure in manifest["figures"]:
                require((output / figure["path"]).is_file(), f"Missing figure: {figure}")
            layout = json.loads((output / "source-pages.json").read_text(encoding="utf-8"))
            require(len(layout) == page_count, "Missing layout pages")
            # Keep source-page previews outside the figures directory; not translation assets.
            for page in layout:
                await call("render_page_region", {
                    "pdf_path": str(pdf), "page_number": page["page"],
                    "bbox": [0, 0, page["width"], page["height"]],
                    "output_dir": str(output / "review" / "pages"),
                    "filename": f"page-{page['page']:03d}.png", "dpi": 110,
                })
            report = await call("write_translation", {
                "output_dir": str(output), "markdown": translation.read_text(encoding="utf-8"),
            })
            require(report["valid"], f"Translation packaging failed: {report['errors']}")
            require(report["source_page_markers_found"] == page_count, "Missing translated page markers")
            require(report["image_links_found"] == len(manifest["figures"]), "Not all figures are linked")
            require(report["manifest_assets_found"] == len(manifest["figures"]), "Wrong figure asset count")
            target = output / "paper.zh-CN.md"
            protected = {
                str(path): digest(path)
                for path in [target, *(output / name for name in manifest["generated_files"])]
            }
            # Existing translations and prepared nonempty directories must be protected.
            await call("write_translation", {
                "output_dir": str(output), "markdown": "# Must not replace the translation\n",
            }, expect_error=True)
            await call("prepare_pdf", {
                "pdf_path": str(pdf), "output_dir": str(output),
            }, expect_error=True)
            # Verify that validation catches a real broken link, not just the happy path.
            broken = output / "smoke-broken-link.md"
            broken.write_text("# Negative test\n\n![missing](missing-smoke-image.png)\n", encoding="utf-8")
            try:
                negative = await call("validate_translation", {"markdown_path": str(broken)})
                require(not negative["valid"], "Validator accepted a missing image")
                require(any("does not exist" in error for error in negative["errors"]), "Wrong missing-image error")
            finally:
                broken.unlink()
            report = await call("validate_translation", {"markdown_path": str(target)})
            require(report["valid"], f"Final validation failed: {report['errors']}")
            require(all(digest(Path(path)) == sha for path, sha in protected.items()), "Protected output changed")
    server_stderr.close()
    require(all(digest(Path(path)) == sha for path, sha in inputs.items()), "An input was modified")
    summary = {
        "passed": True,
        "scope": "MCP extraction/packaging/safety test; not a translation-quality verdict",
        "source_pdf": str(pdf), "input_translation": str(translation), "output_dir": str(output),
        "mcp_subprocess_path": "", "ocr_used": False,
        "page_count": page_count, "figure_count": len(manifest["figures"]),
        "equation_numbers": report["equation_numbers"],
        "tools_tested": sorted(TOOLS), "calls": calls,
        "safety_checks": {
            "existing_translation_refused": True, "nonempty_prepare_refused": True,
            "broken_image_rejected": True, "protected_outputs_unchanged": True,
            "input_hashes_unchanged": True,
        },
        "input_sha256": inputs, "structural_report": report,
        "figure_review": "pending visual comparison against source-page previews",
    }
    (output / "smoke-test.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("translation", type=Path, help="Existing Markdown with matching relative image links")
    parser.add_argument("output", type=Path, help="New directory; existing paths are refused")
    args = parser.parse_args()
    summary = asyncio.run(run(args.pdf.resolve(), args.translation.resolve(), args.output.resolve()))
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
