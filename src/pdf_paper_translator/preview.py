"""Read-only PNG previews for MCP. Disk figure assets are never resized or changed."""
from __future__ import annotations

import hashlib
import math
from pathlib import Path

import pymupdf

from .pipeline import _open_pdf


def _check_limit(max_dimension: int) -> None:
    if not 128 <= max_dimension <= 4096:
        raise ValueError('max_dimension must be between 128 and 4096')


def preview_page_region(
    pdf_path: str | Path,
    page_number: int,
    bbox: list[float] | None = None,
    dpi: int = 144,
    max_dimension: int = 1800,
) -> tuple[dict, bytes]:
    """Return page provenance and an in-memory PNG, bounded before rendering."""
    _check_limit(max_dimension)
    if not 72 <= dpi <= 600:
        raise ValueError('dpi must be between 72 and 600')
    source = Path(pdf_path).expanduser()
    with _open_pdf(source) as document:
        if not 1 <= page_number <= len(document):
            raise ValueError(f'page_number must be within 1..{len(document)}')
        page = document[page_number - 1]
        clip = page.rect
        if bbox is not None:
            if len(bbox) != 4 or not all(math.isfinite(float(n)) for n in bbox):
                raise ValueError('bbox must contain four finite coordinates')
            requested = pymupdf.Rect(*map(float, bbox))
            if requested.is_empty or not page.rect.contains(requested):
                raise ValueError('bbox must be a nonempty rectangle within the page')
            clip = requested
        scale = min(dpi / 72, (max_dimension - 1) / max(clip.width, clip.height))
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip, alpha=False)
        data = pix.tobytes('png')
    return {
        'source_file': str(source.resolve()), 'page': page_number,
        'source_sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
        'bbox': list(clip), 'width': pix.width, 'height': pix.height,
        'mime_type': 'image/png', 'preview_sha256': hashlib.sha256(data).hexdigest(),
        'visual_review': 'unverified',
    }, data


def preview_figure(
    markdown_path: str | Path,
    figure_path: str,
    manifest_path: str | Path | None = None,
    max_dimension: int = 1800,
) -> tuple[dict, bytes]:
    """Return an existing manifested figure as PNG, with its source-page coordinates."""
    from .markdown import _local_asset
    from .review import load_manifest

    _check_limit(max_dimension)
    markdown = Path(markdown_path).expanduser()
    _, manifest = load_manifest(markdown, manifest_path)
    matches = [f for f in manifest.get('figures', []) if f.get('path') == figure_path]
    if len(matches) != 1:
        raise ValueError('figure_path must identify exactly one manifest figure')
    figure = matches[0]
    asset = _local_asset(markdown.parent, figure_path)
    original = asset.read_bytes()
    try:
        pix = pymupdf.Pixmap(original)
        # Shrink before re-encoding; retain the original file for Markdown and review binding.
        while max(pix.width, pix.height) > max_dimension:
            pix.shrink(1)
        if pix.colorspace is None:
            raise ValueError('A figure must have a color space')
        if pix.colorspace.n not in (1, 3):
            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
        data = pix.tobytes('png')
    except Exception as exc:
        raise ValueError(f'Could not decode figure image: {figure_path}: {exc}') from exc
    return {
        'path': figure_path, 'label': figure.get('label'), 'page': figure.get('page'),
        'bbox': figure.get('bbox'), 'source_file': manifest.get('source_file'),
        'source_sha256': manifest.get('source_sha256'),
        'asset_sha256': hashlib.sha256(original).hexdigest(),
        'preview_sha256': hashlib.sha256(data).hexdigest(),
        'width': pix.width, 'height': pix.height, 'mime_type': 'image/png',
        'visual_review': 'unverified',
    }, data
