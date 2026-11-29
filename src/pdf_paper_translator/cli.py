"""CLI adapter for the same operations exposed over MCP."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import pipeline
from .capabilities import check_environment
from .review import record_review


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare and check PDF translation packages.")
    commands = parser.add_subparsers(dest="command", required=True)
    doctor = commands.add_parser("doctor", help="Check rendering, OCR data and MCP availability")
    doctor.add_argument("--ocr-language", default="eng")
    inspect = commands.add_parser("inspect", help="Inspect PDF pages and text quality")
    inspect.add_argument("pdf_path")
    prepare = commands.add_parser("prepare", help="Extract text, figures and layout; no translation")
    prepare.add_argument("pdf_path")
    prepare.add_argument("output_dir")
    prepare.add_argument("--overwrite", action="store_true")
    prepare.add_argument("--ocr-mode", choices=("auto", "never", "always"), default="auto")
    prepare.add_argument("--ocr-language", default="eng")
    text = commands.add_parser("text", help="Read PDF text by page")
    text.add_argument("pdf_path")
    text.add_argument("--first-page", type=int, default=1)
    text.add_argument("--last-page", type=int)
    for command in (text,):
        command.add_argument("--ocr-mode", choices=("auto", "never", "always"), default="auto")
        command.add_argument("--ocr-language", default="eng")
    render = commands.add_parser("render", help="Render a page region as PNG")
    render.add_argument("pdf_path")
    render.add_argument("page_number", type=int)
    render.add_argument("output_dir")
    render.add_argument("--bbox", nargs=4, type=float, required=True)
    render.add_argument("--filename")
    render.add_argument("--dpi", type=int, default=180)
    render.add_argument("--overwrite", action="store_true")
    write = commands.add_parser("write", help="Save translated Markdown in a prepared paper directory")
    write.add_argument("output_dir")
    write.add_argument("markdown_file")
    write.add_argument("--filename", default="paper.zh-CN.md")
    write.add_argument("--overwrite", action="store_true")
    validate = commands.add_parser("validate", help="Check Markdown and write report.json")
    validate.add_argument("markdown_path")
    validate.add_argument("--manifest-path")
    validate.add_argument("--require-complete", action="store_true", help="Exit 1 until coverage and content reviews are complete")
    review = commands.add_parser("review", help="Record an explicit content or image-input review")
    review.add_argument("markdown_path")
    review.add_argument("category", choices=("image_input", "figure", "text", "equation"))
    review.add_argument("status", choices=("unverified", "available", "unavailable", "pending", "approved", "needs_changes"))
    review.add_argument("--reviewer", required=True)
    review.add_argument("--notes", required=True)
    review.add_argument("--manifest-path")
    review.add_argument("--figure-path")
    review.add_argument("--equation-number", type=int)
    args = vars(parser.parse_args())
    command = args.pop("command")
    functions = {
        "doctor": check_environment,
        "review": record_review,
        "inspect": pipeline.inspect_pdf,
        "text": pipeline.extract_pdf_text,
        "prepare": pipeline.prepare_pdf,
        "render": pipeline.render_page_region,
        "validate": pipeline.validate_translation,
    }
    require_complete = args.pop("require_complete", False)
    try:
        if command == "write":
            markdown = Path(args.pop("markdown_file")).read_text(encoding="utf-8")
            result = pipeline.write_translation(markdown=markdown, **args)
        else:
            result = functions[command](**args)
    except (OSError, ValueError, RuntimeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(2) from exc
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if command == "doctor" and not result["rendering"]["available"]:
        raise SystemExit(1)
    if command in {"validate", "write"} and (not result["valid"] or (require_complete and not result["ready_for_delivery"])):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
