from __future__ import annotations

import json
from pathlib import Path

import pymupdf
import pytest

from pdf_paper_translator import pipeline
from pdf_paper_translator.markdown import validate_translation, write_translation


def make_pdf(path: Path, *, text: bool = True) -> Path:
    doc = pymupdf.open()
    page = doc.new_page(width=420, height=420)
    if text:
        page.insert_text((30, 30), "A synthetic PDF page with enough searchable text for tests.")
    # Vector diagram with axes/plot and an adjacent label.
    shape = page.new_shape()
    shape.draw_line((70, 260), (70, 140))
    shape.draw_line((70, 260), (240, 260))
    shape.draw_line((82, 242), (115, 210))
    shape.draw_line((115, 210), (150, 218))
    shape.finish(color=(0, 0, 0), width=2)
    shape.commit()
    page.insert_text((115, 202), "Peak A", fontsize=9)
    page.insert_text((70, 290), "Figure 1: A vector plot with labels")
    # Embedded raster content with a separate caption.
    pix = pymupdf.Pixmap(pymupdf.csRGB, (0, 0, 32, 24), 0)
    pix.clear_with(0x22AA55)
    page.insert_image(pymupdf.Rect(280, 130, 350, 182), pixmap=pix)
    page.insert_text((280, 205), "Figure 2: A raster image")
    doc.save(path)
    doc.close()
    return path


def test_prepare_extracts_text_and_raster_vector_figures(tmp_path):
    source = make_pdf(tmp_path / "paper.pdf")
    output = tmp_path / "paper"
    result = pipeline.prepare_pdf(source, output)
    manifest = json.loads((output / "manifest.json").read_text())
    assert result["page_count"] == 1
    assert "synthetic PDF" in (output / "source-extract.md").read_text()
    assert len(manifest["figures"]) == 2
    assert {item["label"] for item in manifest["figures"]} == {"1", "2"}
    assert all(item["kind"] == "rendered_composite" for item in manifest["figures"])
    assert all((output / item["path"]).is_file() for item in manifest["figures"] if item["path"])
    assert all(item["reviewed"] is False for item in manifest["figures"])


def test_prepare_overwrite_preserves_user_files_and_refuses_unknown(tmp_path):
    source = make_pdf(tmp_path / "paper.pdf")
    output = tmp_path / "paper"
    pipeline.prepare_pdf(source, output)
    user_file = output / "paper.zh-CN.md"
    user_file.write_text("my translation")
    pipeline.prepare_pdf(source, output, overwrite=True)
    assert user_file.read_text() == "my translation"
    (output / "important.txt").write_text("do not delete")
    pipeline.prepare_pdf(source, output, overwrite=True)
    assert (output / "important.txt").read_text() == "do not delete"
    assert user_file.read_text() == "my translation"


def test_malformed_manifest_does_not_mutate_output(tmp_path):
    source = make_pdf(tmp_path / "paper.pdf")
    output = tmp_path / "paper"
    output.mkdir()
    (output / "manifest.json").write_text("{")
    with pytest.raises(json.JSONDecodeError):
        pipeline.prepare_pdf(source, output, overwrite=True)
    assert (output / "manifest.json").read_text() == "{"


def test_prepare_rejects_untracked_overwrite(tmp_path):
    source = make_pdf(tmp_path / "paper.pdf")
    output = tmp_path / "paper"
    pipeline.prepare_pdf(source, output)
    extra = output / "assets/figures/user.png"
    extra.write_bytes(b"mine")
    pipeline.prepare_pdf(source, output, overwrite=True)
    assert extra.read_bytes() == b"mine"


def test_markdown_relative_image_forms_and_code_fences(tmp_path):
    output = tmp_path / "paper"
    output.mkdir()
    (output / "assets").mkdir()
    (output / "assets" / "figure one.png").write_bytes(b"png")
    (output / "manifest.json").write_text(json.dumps({"page_count": 1, "figures": []}))
    md = output / "paper.md"
    md.write_text('''# Paper

![inline](<assets/figure one.png>)

![ref][Plot]

[Plot]: assets/figure\\ one.png "plot"

<img src="assets/figure%20one.png">

```md
![fake](missing.png)
```

<!-- source-page: 1 -->
''')
    report = validate_translation(md)
    assert report["valid"] is True
    assert report["image_links_found"] == 3
    assert report["source_page_markers_found"] == 1


def test_markdown_traversal_external_missing_and_broken_reference(tmp_path):
    output = tmp_path / "paper"
    output.mkdir()
    (output / "manifest.json").write_text(json.dumps({"page_count": 1, "figures": []}))
    md = output / "paper.md"
    md.write_text('''# Paper
![escape](../secret.png)
![remote](https://example.com/x.png)
![missing](missing.png)
![broken][unknown]
''')
    report = validate_translation(md)
    assert not report["valid"]
    assert any("escapes" in error for error in report["errors"])
    assert any("URL" in error for error in report["errors"])
    assert any("does not exist" in error for error in report["errors"])
    assert any("Unresolved" in error for error in report["errors"])


def test_write_translation_requires_opt_in_to_overwrite(tmp_path):
    output = tmp_path / "paper"
    output.mkdir()
    (output / "manifest.json").write_text(json.dumps({"page_count": 1, "figures": []}))
    result = write_translation(output, "# 中文译文\n\n<!-- source-page: 1 -->")
    assert result["valid"]
    with pytest.raises(FileExistsError):
        write_translation(output, "# replaced")


def test_page_range_and_crop_validation(tmp_path):
    source = make_pdf(tmp_path / "paper.pdf")
    with pytest.raises(ValueError, match="Page range"):
        pipeline.extract_pdf_text(source, first_page=2)
    with pytest.raises(ValueError, match="bbox"):
        pipeline.render_page_region(source, 1, [5, 10, 5, 20], tmp_path / "out")


def test_auto_ocr_failure_is_warning(tmp_path, monkeypatch):
    source = make_pdf(tmp_path / "scan.pdf", text=False)
    original = pymupdf.Page.get_textpage_ocr
    def unavailable(self, *args, **kwargs):
        raise RuntimeError("tesseract not installed")
    monkeypatch.setattr(pymupdf.Page, "get_textpage_ocr", unavailable)
    result = pipeline.extract_pdf_text(source, ocr_mode="auto")
    assert any("OCR was unavailable" in warning for warning in result["warnings"])
    monkeypatch.setattr(pymupdf.Page, "get_textpage_ocr", original)


def test_render_respects_symlink_and_relative_path(tmp_path):
    source = make_pdf(tmp_path / "paper.pdf")
    output = tmp_path / "out"
    output.mkdir()
    elsewhere = tmp_path / "elsewhere.png"
    elsewhere.write_bytes(b"safe")
    (output / "crop.png").symlink_to(elsewhere)
    with pytest.raises(ValueError, match="symlink"):
        pipeline.render_page_region(source, 1, [10, 10, 30, 30], output, "crop.png", overwrite=True)
    assert elsewhere.read_bytes() == b"safe"


def test_overwrite_refuses_manifest_claiming_user_translation(tmp_path):
    source = make_pdf(tmp_path / "paper.pdf")
    output = tmp_path / "paper"
    pipeline.prepare_pdf(source, output)
    translation = output / "paper.zh-CN.md"
    translation.write_text("keep me")
    manifest_path = output / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["generated_files"].append("paper.zh-CN.md")
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="does not match"):
        pipeline.prepare_pdf(source, output, overwrite=True)
    assert translation.read_text() == "keep me"


def test_overwrite_refuses_symlinked_generated_directory(tmp_path):
    source = make_pdf(tmp_path / "paper.pdf")
    output = tmp_path / "paper"
    pipeline.prepare_pdf(source, output)
    figures = output / "assets/figures"
    outside = tmp_path / "outside"
    outside.mkdir()
    for asset in figures.iterdir():
        asset.unlink()
    figures.rmdir()
    figures.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        pipeline.prepare_pdf(source, output, overwrite=True)


def test_chinese_figure_caption_pattern_is_supported():
    assert pipeline.CAPTION_RE.match("图 1：合成示意图").group(1) == "1"


def test_output_directory_symlink_is_refused(tmp_path):
    source = make_pdf(tmp_path / "paper.pdf")
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        pipeline.prepare_pdf(source, link)
    assert list(real.iterdir()) == []


def test_figure_crop_ignores_adjacent_column_prose(tmp_path):
    document = pymupdf.open()
    page = document.new_page(width=600, height=800)
    page.draw_rect(pymupdf.Rect(55, 391, 289, 522))
    # Begins <20pt beyond the figure, so the old expanded-box test included it.
    page.insert_text((307.5, 377), "of radiance from point y0 going toward x", fontsize=10)
    # This is a short trailing word from the preceding paragraph, just above the art.
    page.insert_text((56.7, 382), "bution.", fontsize=10)
    caption = {"bbox": (56.7, 529.1, 287.7, 566.6)}
    bbox = pipeline._include_figure_labels(
        page, (55.7, 391.4, 289.0, 522.2), caption, [caption]
    )
    document.close()
    assert bbox[1] >= 391
    assert bbox[2] < 300
