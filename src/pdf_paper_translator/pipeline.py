"""PDF inspection, text extraction, figure export, and Markdown checks."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Iterable

import pymupdf

CAPTION_RE = re.compile(r"^\s*(?:Figure|Fig\.?|Abbildung|图)\s*([0-9]+[a-z]?)\s*[:：.]?", re.I)
MIN_TEXT_CHARS = 80


def _open_pdf(pdf_path: str | Path) -> pymupdf.Document:
    path = Path(pdf_path).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"PDF not found: {path}")
    try:
        document = pymupdf.open(path)
        if not document.is_pdf or document.needs_pass:
            document.close()
            raise ValueError("Input must be an unencrypted PDF (decrypt password-protected PDFs first)")
        return document
    except Exception as exc:  # PyMuPDF exposes several backend exception types.
        raise ValueError(f"Could not open PDF '{path}': {exc}") from exc


def _text_char_count(text: str) -> int:
    return sum(not char.isspace() for char in text)


def _rect_tuple(rect: Any) -> tuple[float, float, float, float]:
    return tuple(float(value) for value in rect)  # type: ignore[return-value]


def _rect_area(rect: tuple[float, float, float, float]) -> float:
    return max(0.0, rect[2] - rect[0]) * max(0.0, rect[3] - rect[1])


def _union_rects(
    rects: Iterable[tuple[float, float, float, float]],
) -> tuple[float, float, float, float]:
    values = list(rects)
    if not values:
        raise ValueError("At least one rectangle is required")
    return (
        min(rect[0] for rect in values),
        min(rect[1] for rect in values),
        max(rect[2] for rect in values),
        max(rect[3] for rect in values),
    )


def _rects_near(
    left: tuple[float, float, float, float],
    right: tuple[float, float, float, float],
    gap: float,
) -> bool:
    return not (
        left[2] + gap < right[0]
        or right[2] + gap < left[0]
        or left[3] + gap < right[1]
        or right[3] + gap < left[1]
    )


def _group_rects(
    rects: list[tuple[float, float, float, float]], gap: float = 14.0
) -> list[tuple[float, float, float, float]]:
    """Merge nearby vector drawing bounds into likely visual components."""
    groups: list[tuple[float, float, float, float]] = []
    for rect in rects:
        merged = rect
        index = 0
        while index < len(groups):
            if _rects_near(merged, groups[index], gap):
                merged = _union_rects((merged, groups.pop(index)))
                index = 0
            else:
                index += 1
        groups.append(merged)
    return groups


def _page_image_candidates(page: pymupdf.Page) -> list[dict[str, Any]]:
    """Return substantial raster/vector visual candidates, excluding page-sized backgrounds."""
    page_rect = _rect_tuple(page.rect)
    page_area = _rect_area(page_rect)
    candidates: list[dict[str, Any]] = []

    for block in page.get_text("dict").get("blocks", []):
        if block.get("type") != 1 or not block.get("image"):
            continue
        bbox = _rect_tuple(block["bbox"])
        area_ratio = _rect_area(bbox) / page_area if page_area else 0
        if area_ratio > 0.88:
            continue
        if bbox[2] - bbox[0] < 35 or bbox[3] - bbox[1] < 25:
            continue
        candidates.append(
            {
                "bbox": bbox,
                "kind": "raster",
                "image": block["image"],
                "ext": str(block.get("ext", "png")).lower(),
                "sha256": hashlib.sha256(block["image"]).hexdigest(),
            }
        )

    drawing_rects: list[tuple[float, float, float, float]] = []
    for drawing in page.get_drawings():
        rect = pymupdf.Rect(drawing["rect"])
        # Straight graph edges have zero width or height; retain them.
        rect = rect + (-1, -1, 1, 1)
        if rect.width >= 3 or rect.height >= 3:
            drawing_rects.append(_rect_tuple(rect))
    for bbox in _group_rects(drawing_rects):
        area_ratio = _rect_area(bbox) / page_area if page_area else 0
        if area_ratio > 0.88 or _rect_area(bbox) < 350:
            continue
        if bbox[2] - bbox[0] < 25 or bbox[3] - bbox[1] < 18:
            continue
        candidates.append({"bbox": bbox, "kind": "vector"})

    # De-duplicate repeated image blocks with identical bounds and data.
    unique: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for candidate in candidates:
        key = (
            candidate["kind"],
            tuple(round(n, 1) for n in candidate["bbox"]),
            candidate.get("sha256"),
        )
        if key not in seen:
            seen.add(key)
            unique.append(candidate)
    return unique


def _captions(page: pymupdf.Page) -> list[dict[str, Any]]:
    captions = []
    for block in page.get_text("dict").get("blocks", []):
        if block.get("type") != 0:
            continue
        text = " ".join(
            span.get("text", "")
            for line in block.get("lines", [])
            for span in line.get("spans", [])
        ).strip()
        match = CAPTION_RE.match(text)
        if match:
            captions.append(
                {
                    "label": match.group(1),
                    "text": text,
                    "bbox": _rect_tuple(block["bbox"]),
                }
            )
    return captions


def _candidate_score(
    candidate: dict[str, Any], caption: dict[str, Any]
) -> float | None:
    x0, y0, x1, y1 = candidate["bbox"]
    cx0, cy0, cx1, cy1 = caption["bbox"]
    if y1 <= cy0:
        vertical_distance = cy0 - y1
    elif cy1 <= y0:
        vertical_distance = y0 - cy1 + 35.0
    else:
        vertical_distance = 0.0
    if vertical_distance > 300:
        return None
    candidate_center = (x0 + x1) / 2
    caption_center = (cx0 + cx1) / 2
    horizontal_penalty = max(0.0, abs(candidate_center - caption_center) - 80.0) * 0.25
    return vertical_distance + horizontal_penalty


def _file_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _include_figure_labels(page, bbox, caption, captions):
    """Include short nearby labels, but not prose or captions from adjacent figures."""
    region = pymupdf.Rect(bbox)
    caption_boxes = [pymupdf.Rect(item["bbox"]) for item in captions]
    for block in page.get_text("dict").get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            rect = pymupdf.Rect(line["bbox"])
            text = " ".join(span.get("text", "") for span in line["spans"]).strip()
            if not text or len(text) > 80 or any(rect.intersects(box) for box in caption_boxes):
                continue
            # Labels can sit slightly below axes or outside a diagram's drawing bounds.
            expanded = region + (-20, -18, 20, 22)
            overlap_x = min(rect.x1, expanded.x1) - max(rect.x0, expanded.x0)
            overlap_y = min(rect.y1, expanded.y1) - max(rect.y0, expanded.y0)
            # Text in a neighboring column can barely touch the 20pt expansion,
            # then balloon a tight figure crop to the full page width. Require
            # meaningful overlap rather than accepting a one-point intersection.
            if (
                overlap_x >= 4
                and overlap_y >= 2
                and rect.y0 >= region.y0 - 1
                and rect.y1 <= caption["bbox"][1] + 1
            ):
                region |= rect
    return _rect_tuple(region & page.rect)


def _save_candidate(
    page: pymupdf.Page,
    candidate: dict[str, Any],
    destination: Path,
    page_number: int,
    force_render: bool = False,
) -> str:
    bbox = candidate["bbox"]
    if candidate["kind"] == "raster" and not force_render:
        image_bytes = candidate["image"]
        ext = candidate.get("ext", "png")
        if ext in {"png", "jpg", "jpeg"}:
            suffix = ".jpg" if ext == "jpeg" else f".{ext}"
            destination = destination.with_suffix(suffix)
            destination.write_bytes(image_bytes)
            return destination.name
        try:
            pixmap = pymupdf.Pixmap(image_bytes)
            if pixmap.n - pixmap.alpha > 3:
                pixmap = pymupdf.Pixmap(pymupdf.csRGB, pixmap)
            destination = destination.with_suffix(".png")
            pixmap.save(destination)
            return destination.name
        except Exception:
            pass

    padding = 6.0
    clip = pymupdf.Rect(
        max(page.rect.x0, bbox[0] - padding),
        max(page.rect.y0, bbox[1] - padding),
        min(page.rect.x1, bbox[2] + padding),
        min(page.rect.y1, bbox[3] + padding),
    )
    pixmap = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), clip=clip, alpha=False)
    destination = destination.with_suffix(".png")
    pixmap.save(destination)
    return destination.name


def inspect_pdf(pdf_path: str | Path) -> dict[str, Any]:
    """Inspect pages and report extractable text, images, captions, and scan hints."""
    path = Path(pdf_path).expanduser()
    with _open_pdf(path) as document:
        pages = []
        for index, page in enumerate(document):
            text = page.get_text("text", sort=True)
            char_count = _text_char_count(text)
            image_count = len(page.get_images(full=True))
            pages.append(
                {
                    "page": index + 1,
                    "text_characters": char_count,
                    "image_count": image_count,
                    "figure_caption_count": len(_captions(page)),
                    "likely_scanned": char_count < MIN_TEXT_CHARS and image_count > 0,
                }
            )
        return {
            "file_name": path.name,
            "page_count": len(document),
            "metadata": {
                key: value
                for key, value in (document.metadata or {}).items()
                if value not in (None, "")
            },
            "pages": pages,
            "likely_scanned_pages": [
                item["page"] for item in pages if item["likely_scanned"]
            ],
        }


def extract_pdf_text(
    pdf_path: str | Path,
    first_page: int = 1,
    last_page: int | None = None,
    ocr_mode: str = "auto",
    ocr_language: str = "eng",
    ocr_dpi: int = 200,
) -> dict[str, Any]:
    """Extract text page by page, optionally OCRing pages with little/no text."""
    if ocr_mode not in {"auto", "never", "always"}:
        raise ValueError("ocr_mode must be 'auto', 'never', or 'always'")
    if first_page < 1:
        raise ValueError("first_page is one-based and must be >= 1")
    if ocr_dpi < 72 or ocr_dpi > 600:
        raise ValueError("ocr_dpi must be between 72 and 600")

    path = Path(pdf_path).expanduser()
    warnings: list[str] = []
    with _open_pdf(path) as document:
        page_count = len(document)
        end = page_count if last_page is None else last_page
        if end < first_page or end > page_count:
            raise ValueError(f"Page range must be within 1..{page_count}")
        output_pages = []
        for index in range(first_page - 1, end):
            page = document[index]
            text = page.get_text("text", sort=True).strip()
            needs_ocr = ocr_mode == "always" or (
                ocr_mode == "auto" and _text_char_count(text) < MIN_TEXT_CHARS
            )
            used_ocr = False
            page_warnings = []
            if needs_ocr:
                try:
                    text_page = page.get_textpage_ocr(
                        language=ocr_language, dpi=ocr_dpi, full=True
                    )
                    ocr_text = page.get_text("text", textpage=text_page, sort=True).strip()
                    if ocr_text and (ocr_mode == "always" or _text_char_count(ocr_text) > _text_char_count(text)):
                        text = ocr_text
                        used_ocr = True
                    elif not text:
                        text = ocr_text
                        used_ocr = True
                except Exception as exc:
                    warning = (
                        f"Page {index + 1}: OCR was unavailable or failed ({exc}). "
                        "Install/configure Tesseract and its language data to OCR this page."
                    )
                    warnings.append(warning)
                    page_warnings.append(warning)
            if not text:
                warning = f"Page {index + 1}: no extractable text was found."
                warnings.append(warning)
                page_warnings.append(warning)
            output_pages.append(
                {
                    "page": index + 1,
                    "text": text,
                    "used_ocr": used_ocr,
                    "warnings": page_warnings,
                }
            )
    return {
        "file_name": path.name,
        "page_count": page_count,
        "pages": output_pages,
        "warnings": warnings,
    }


def _contained_file(root: Path, relative: str) -> Path:
    from pathlib import PurePosixPath

    if not isinstance(relative, str) or not relative or "\\" in relative:
        raise ValueError(f"Invalid generated path: {relative!r}")
    pure = PurePosixPath(relative)
    if pure.is_absolute() or any(part in {".", ".."} for part in pure.parts):
        raise ValueError(f"Invalid generated path: {relative!r}")
    target = root
    for part in pure.parts:
        target = target / part
        if target.is_symlink():
            raise ValueError(f"Refusing to follow a symlink in generated path: {relative}")
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"Generated path escapes output: {relative}")
    return target


def _owned_paths(manifest: Any) -> set[str]:
    """Validate the narrow set of filenames this program is allowed to replace."""
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1:
        raise ValueError("Unrecognized generated manifest; refusing overwrite")
    figures = manifest.get("figures")
    files = manifest.get("generated_files")
    if not isinstance(figures, list) or not isinstance(files, list) or any(not isinstance(p, str) for p in files):
        raise ValueError("Malformed generated manifest; refusing overwrite")
    expected = {"manifest.json", "source-extract.md", "source-pages.json"}
    for figure in figures:
        if not isinstance(figure, dict):
            raise ValueError("Malformed figure record; refusing overwrite")
        relative = figure.get("path")
        if relative is None:
            continue
        if not re.fullmatch(r"assets/figures/figure-[0-9]{3,}\.(?:png|jpe?g)", relative):
            raise ValueError(f"Manifest claims a non-generated image path: {relative}")
        expected.add(relative)
    if set(files) != expected:
        raise ValueError("Manifest generated_files does not match its figure records; refusing overwrite")
    return expected


def prepare_pdf(
    pdf_path: str | Path,
    output_dir: str | Path,
    overwrite: bool = False,
    ocr_mode: str = "auto",
    ocr_language: str = "eng",
) -> dict[str, Any]:
    """Stage extraction first; overwrite only files owned by the previous manifest."""
    source = Path(pdf_path).expanduser().resolve()
    raw_destination = Path(output_dir).expanduser()
    if raw_destination.is_symlink():
        raise ValueError("Refusing to use an output directory symlink")
    destination = raw_destination.resolve()
    if destination == source or destination in source.parents:
        raise ValueError("output_dir must not be the PDF itself or a parent of the PDF")
    if destination.exists() and not destination.is_dir():
        raise ValueError("output_dir must be a directory")
    nonempty = destination.exists() and any(destination.iterdir())
    if nonempty and not overwrite:
        raise FileExistsError(f"Output directory is not empty: {destination}; use overwrite to replace generated files")
    old_files: set[str] = set()
    old_manifest = destination / "manifest.json"
    if nonempty:
        _contained_file(destination, "manifest.json")
        if not old_manifest.is_file():
            raise ValueError("Cannot overwrite a nonempty directory without a generated manifest.json")
        previous = json.loads(old_manifest.read_text(encoding="utf-8"))
        old_files = _owned_paths(previous)
        for relative in old_files:
            _contained_file(destination, relative)
    # Fail before creating output if the input cannot be opened.
    with _open_pdf(source):
        pass
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".pdf-paper-", dir=destination.parent) as temporary:
        staging = Path(temporary)
        result = _prepare_pdf_into(source, staging, ocr_mode=ocr_mode, ocr_language=ocr_language)
        manifest = json.loads((staging / "manifest.json").read_text(encoding="utf-8"))
        new_files = set(manifest["generated_files"])
        for relative in new_files:
            target = _contained_file(destination, relative)
            if target.exists() and relative not in old_files:
                raise FileExistsError(f"Refusing to replace an untracked file: {target}")
        destination.mkdir(parents=True, exist_ok=True)
        # Publish manifest last, so it never advertises assets not yet copied.
        for relative in sorted(new_files - {"manifest.json"}) + ["manifest.json"]:
            target = _contained_file(destination, relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staging / relative, target)
        for relative in old_files - new_files:
            stale = _contained_file(destination, relative)
            if stale.is_file():
                stale.unlink()
    result.update(
        output_dir=str(destination), manifest_path=str(destination / "manifest.json"),
        source_text_path=str(destination / "source-extract.md"),
        source_layout_path=str(destination / "source-pages.json"),
    )
    return result


def _prepare_pdf_into(
    pdf_path: str | Path,
    output_dir: str | Path,
    overwrite: bool = False,
    ocr_mode: str = "auto",
    ocr_language: str = "eng",
) -> dict[str, Any]:
    """Extract page text/layout and export figures into a per-paper work directory."""
    path = Path(pdf_path).expanduser()
    destination = Path(output_dir).expanduser()
    manifest_path = destination / "manifest.json"
    destination.mkdir(parents=True, exist_ok=True)
    figures_dir = destination / "assets" / "figures"
    figures_dir.mkdir(parents=True, exist_ok=True)

    extracted = extract_pdf_text(
        path, ocr_mode=ocr_mode, ocr_language=ocr_language
    )
    warnings: list[str] = list(extracted["warnings"])
    page_layout: list[dict[str, Any]] = []
    extracted_markdown: list[str] = [f"# Source extraction: {path.name}", ""]
    figure_records: list[dict[str, Any]] = []
    asset_index = 0
    with _open_pdf(path) as document:
        for page_index, page in enumerate(document):
            page_number = page_index + 1
            extracted_page = extracted["pages"][page_index]
            extracted_markdown.extend(
                [f"<!-- source-page: {page_number} -->", f"## Page {page_number}", "", extracted_page["text"], ""]
            )
            blocks = []
            for block in page.get_text("dict", sort=True).get("blocks", []):
                if block.get("type") != 0:
                    continue
                text = "\n".join(
                    "".join(span.get("text", "") for span in line.get("spans", []))
                    for line in block.get("lines", [])
                ).strip()
                if text:
                    blocks.append({"bbox": _rect_tuple(block["bbox"]), "text": text})
            page_layout.append(
                {
                    "page": page_number,
                    "width": float(page.rect.width),
                    "height": float(page.rect.height),
                    "used_ocr": extracted_page["used_ocr"],
                    "blocks": blocks,
                }
            )
            candidates = _page_image_candidates(page)
            captions = _captions(page)
            # Assign each visual component to only its nearest caption. A large plot box
            # must not absorb an adjacent raster figure merely because both are nearby.
            scores_by_caption = [
                [
                    _candidate_score(candidate, caption)
                    for candidate in candidates
                ]
                for caption in captions
            ]
            owner_by_candidate: dict[int, int] = {}
            for candidate_index in range(len(candidates)):
                possible = [
                    (scores[candidate_index], caption_index)
                    for caption_index, scores in enumerate(scores_by_caption)
                    if scores[candidate_index] is not None
                ]
                if possible:
                    owner_by_candidate[candidate_index] = min(possible)[1]

            for caption_index, caption in enumerate(captions):
                scored = [
                    (score, candidate_index)
                    for candidate_index, score in enumerate(scores_by_caption[caption_index])
                    if score is not None and owner_by_candidate.get(candidate_index) == caption_index
                ]
                if not scored:
                    warnings.append(
                        f"Page {page_number}, Figure {caption['label']}: caption found but no nearby image/vector artwork could be isolated."
                    )
                    figure_records.append(
                        {
                            "label": caption["label"],
                            "caption": caption["text"],
                            "page": page_number,
                            "path": None,
                            "status": "needs_manual_crop",
                        }
                    )
                    continue

                scored.sort()
                best_score, best_index = scored[0]
                # Nearby components form multi-panel figures, but do not absorb
                # graphics several text lines away (e.g. the next paragraph/equation).
                chosen = [
                    candidate_index for score, candidate_index in scored
                    if score <= best_score + 30
                ]
                chosen_candidates = [candidates[index] for index in chosen]

                # Include the page: identical geometry on different pages is not the same figure.
                signature = [
                    (
                        candidate["kind"],
                        tuple(round(value, 2) for value in candidate["bbox"]),
                        candidate.get("sha256"),
                    )
                    for candidate in chosen_candidates
                ]
                digest = hashlib.sha256(
                    json.dumps([page_number, signature], separators=(",", ":")).encode()
                ).hexdigest()
                asset_index += 1
                stem = f"figure-{asset_index:03d}"
                union = _union_rects(candidate["bbox"] for candidate in chosen_candidates)
                # Render the displayed region to preserve masks, transforms and vector labels.
                force_render = True
                union = _include_figure_labels(page, union, caption, captions)
                primary = chosen_candidates[0]
                saved_name = _save_candidate(
                    page,
                    {**primary, "bbox": union},
                    figures_dir / f"{stem}.png",
                    page_number,
                    force_render=force_render,
                )
                figure_records.append(
                    {
                        "label": caption["label"],
                        "caption": caption["text"],
                        "page": page_number,
                        "path": f"assets/figures/{saved_name}",
                        "bbox": list(union),
                        "caption_bbox": list(caption["bbox"]),
                        "reviewed": False,
                        "status": "exported",
                        "kind": "rendered_composite" if force_render else "extracted_image",
                        "digest": digest,
                    }
                )

            # Include substantial uncaptioned raster content instead of silently dropping it.
            claimed = set()
            for candidate_index, caption_index in owner_by_candidate.items():
                scores = scores_by_caption[caption_index]
                score = scores[candidate_index]
                best = min(value for value in scores if value is not None)
                if score is not None and score <= best + 30:
                    claimed.add(candidate_index)
            for candidate_index, candidate in enumerate(candidates):
                if candidate_index in claimed or candidate["kind"] != "raster":
                    continue
                digest = candidate.get("sha256", "")
                asset_index += 1
                stem = f"figure-{asset_index:03d}"
                saved_name = _save_candidate(
                    page, candidate, figures_dir / f"{stem}.png", page_number
                )
                warnings.append(
                    f"Page {page_number}: an uncaptioned image was exported; review its placement in the Markdown."
                )
                figure_records.append(
                    {
                        "label": None,
                        "caption": None,
                        "page": page_number,
                        "path": f"assets/figures/{saved_name}",
                        "bbox": list(candidate["bbox"]),
                        "reviewed": False,
                        "status": "unassociated_image",
                        "kind": "extracted_image",
                        "digest": digest,
                    }
                )

    extracted_text_path = destination / "source-extract.md"
    extracted_text_path.write_text("\n".join(extracted_markdown), encoding="utf-8")
    layout_path = destination / "source-pages.json"
    layout_path.write_text(
        json.dumps(page_layout, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    manifest = {
        "schema_version": 1,
        "source_file": path.name,
        "source_sha256": _file_digest(path),
        "page_count": extracted["page_count"],
        "source_text": extracted_text_path.name,
        "source_layout": layout_path.name,
        "ocr_mode": ocr_mode,
        "ocr_language": ocr_language,
        "figures": figure_records,
        "warnings": warnings,
        "generated_files": ["manifest.json", "source-extract.md", "source-pages.json"]
        + [item["path"] for item in figure_records if item.get("path")],
    }
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return {
        "output_dir": str(destination.resolve()),
        "manifest_path": str(manifest_path.resolve()),
        "source_text_path": str(extracted_text_path.resolve()),
        "source_layout_path": str(layout_path.resolve()),
        "page_count": manifest["page_count"],
        "figure_count": len(figure_records),
        "exported_figure_count": sum(bool(item.get("path")) for item in figure_records),
        "warnings": warnings,
        "figures": figure_records,
    }


def render_page_region(
    pdf_path: str | Path,
    page_number: int,
    bbox: list[float],
    output_dir: str | Path,
    filename: str | None = None,
    dpi: int = 180,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Render a one-based page rectangle in PDF point coordinates as PNG."""
    if len(bbox) != 4 or not all(math.isfinite(float(n)) for n in bbox):
        raise ValueError("bbox must contain [x0, y0, x1, y1] in PDF points")
    if bbox[0] >= bbox[2] or bbox[1] >= bbox[3]:
        raise ValueError("bbox must satisfy x0 < x1 and y0 < y1")
    if dpi < 72 or dpi > 600:
        raise ValueError("dpi must be between 72 and 600")
    path = Path(pdf_path).expanduser()
    destination = Path(output_dir).expanduser()
    with _open_pdf(path) as document:
        if page_number < 1 or page_number > len(document):
            raise ValueError(f"page_number must be within 1..{len(document)}")
        page = document[page_number - 1]
        clip = pymupdf.Rect(*[float(value) for value in bbox]) & page.rect
        if clip.is_empty or clip.width <= 0 or clip.height <= 0:
            raise ValueError("bbox does not overlap the selected page")
        out_name = filename or f"page-{page_number:03d}-crop.png"
        if Path(out_name).name != out_name:
            raise ValueError("filename must be a simple filename, not a path")
        if not out_name.lower().endswith(".png"):
            out_name += ".png"
        destination.mkdir(parents=True, exist_ok=True)
        output_path = destination / out_name
        if output_path.is_symlink():
            raise ValueError("Refusing to write through an image symlink")
        if output_path.exists() and not overwrite:
            raise FileExistsError(f"Image already exists: {output_path}")
        pixmap = page.get_pixmap(matrix=pymupdf.Matrix(dpi / 72, dpi / 72), clip=clip, alpha=False)
        pixmap.save(output_path)
    return {
        "path": str(output_path.resolve()),
        "page": page_number,
        "bbox": [float(value) for value in clip],
        "width": pixmap.width,
        "height": pixmap.height,
    }



from .markdown import validate_translation, write_translation  # noqa: E402,F401
