"""Standard MCP stdio adapter. Keep stdout reserved for protocol messages."""

from __future__ import annotations

import base64
import json

from mcp.server import MCPServer
from mcp.types import CallToolResult, ImageContent, TextContent

from . import pipeline, capabilities, preview, review

server = MCPServer("pdf-paper-translator")


@server.tool()
def inspect_pdf(pdf_path: str) -> dict:
    """Inspect a local PDF: one-based pages, text quality, scan hints and image counts."""
    return pipeline.inspect_pdf(pdf_path)


@server.tool()
def extract_pdf_text(
    pdf_path: str,
    first_page: int = 1,
    last_page: int | None = None,
    ocr_mode: str = "auto",
    ocr_language: str = "eng",
) -> dict:
    """Read a page range as text. OCR mode: auto/never/always; language uses Tesseract codes."""
    return pipeline.extract_pdf_text(
        pdf_path, first_page, last_page, ocr_mode, ocr_language
    )


@server.tool()
def prepare_pdf(
    pdf_path: str,
    output_dir: str,
    overwrite: bool = False,
    ocr_mode: str = "auto",
    ocr_language: str = "eng",
) -> dict:
    """Prepare text, layout, figures and a manifest in a paper directory. Does not translate."""
    return pipeline.prepare_pdf(
        pdf_path, output_dir, overwrite, ocr_mode, ocr_language
    )


@server.tool()
def render_page_region(
    pdf_path: str,
    page_number: int,
    bbox: list[float],
    output_dir: str,
    filename: str | None = None,
    dpi: int = 180,
    overwrite: bool = False,
) -> dict:
    """Render PNG crop at [x0,y0,x1,y1] in PDF points (top-left origin), page numbers start at 1."""
    return pipeline.render_page_region(
        pdf_path, page_number, bbox, output_dir, filename, dpi, overwrite
    )


@server.tool()
def validate_translation(markdown_path: str, manifest_path: str | None = None) -> dict:
    """Check structure, coverage and hash-bound review status separately; writes report.json."""
    return pipeline.validate_translation(markdown_path, manifest_path)


@server.tool()
def write_translation(
    output_dir: str,
    markdown: str,
    filename: str = "paper.zh-CN.md",
    overwrite: bool = False,
) -> dict:
    """Save AI-authored Markdown in a prepared directory and validate links; does not translate."""
    return pipeline.write_translation(output_dir, markdown, filename, overwrite)


@server.tool()
def check_environment(ocr_language: str = "eng") -> dict:
    """Check Python, PDF rendering and usable OCR language data; client/model vision stays unverified."""
    return capabilities.check_environment(ocr_language)


def _image_result(result: tuple[dict, bytes]) -> CallToolResult:
    metadata, png = result
    return CallToolResult(
        content=[
            TextContent(type="text", text=json.dumps(metadata, ensure_ascii=False)),
            ImageContent(type="image", data=base64.b64encode(png).decode("ascii"), mime_type="image/png"),
        ],
        structured_content=metadata,
    )


@server.tool()
def preview_page_region(
    pdf_path: str,
    page_number: int,
    bbox: list[float] | None = None,
    dpi: int = 144,
    max_dimension: int = 1800,
) -> CallToolResult:
    """Return actual PNG image content plus page/bbox provenance, without writing files or marking review."""
    return _image_result(preview.preview_page_region(pdf_path, page_number, bbox, dpi, max_dimension))


@server.tool()
def preview_figure(
    markdown_path: str,
    figure_path: str,
    manifest_path: str | None = None,
    max_dimension: int = 1800,
) -> CallToolResult:
    """Return a manifested figure as actual PNG content plus source provenance and original asset hash."""
    return _image_result(preview.preview_figure(markdown_path, figure_path, manifest_path, max_dimension))


@server.tool()
def record_review(
    markdown_path: str,
    category: str,
    status: str,
    reviewer: str,
    notes: str,
    manifest_path: str | None = None,
    figure_path: str | None = None,
    equation_number: int | None = None,
) -> dict:
    """Record explicit image_input/figure/text/equation review with notes and content binding in review.json.

    image_input statuses: unverified/available/unavailable. Others: pending/approved/needs_changes.
    Omit equation_number to review all tagged equations. Preview delivery is not visual approval.
    """
    return review.record_review(
        markdown_path, category, status, reviewer, notes, manifest_path, figure_path, equation_number
    )


def main() -> None:
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
