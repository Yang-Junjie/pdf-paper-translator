from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys

import pymupdf
import pytest

from pdf_paper_translator import capabilities, cli, pipeline
from pdf_paper_translator.markdown import validate_translation
from pdf_paper_translator.preview import preview_figure, preview_page_region
from pdf_paper_translator.review import load_manifest, record_review
from test_pipeline import make_pdf


@pytest.fixture
def paper(tmp_path):
    source = make_pdf(tmp_path / 'paper.pdf')
    output = tmp_path / 'paper'
    pipeline.prepare_pdf(source, output)
    manifest_path = output / 'manifest.json'
    manifest = json.loads(manifest_path.read_text())
    md = output / 'paper.zh-CN.md'
    figures = '\n\n'.join(f"![Figure {f['label']}]({f['path']})" for f in manifest['figures'])
    md.write_text('# 译文\n\n<!-- source-page: 1 -->\n\n' + figures + '\n\n$$a=b\\tag{1}$$\n$$c=d\\tag{2}$$\n')
    return source, md, manifest_path, manifest


def approve_all(md, manifest):
    for figure in manifest['figures']:
        record_review(md, 'figure', 'approved', 'test reviewer', 'Synthetic figure compared with source.', figure_path=figure['path'])
    record_review(md, 'text', 'approved', 'test reviewer', 'Synthetic text compared page by page.')
    record_review(md, 'equation', 'approved', 'test reviewer', 'Both synthetic equations compared with source.')


def test_environment_checks_language_data_not_executable(tmp_path, monkeypatch):
    monkeypatch.setattr(capabilities.shutil, 'which', lambda name: '/fake/tesseract')
    monkeypatch.setattr(pymupdf, 'get_tessdata', lambda: str(tmp_path))
    def missing_mcp(name):
        raise capabilities.PackageNotFoundError(name)
    monkeypatch.setattr(capabilities, 'version', missing_mcp)
    result = capabilities.check_environment('eng+chi_sim')
    assert result['rendering']['available']
    assert not result['ocr']['available']
    assert result['ocr']['missing_languages'] == ['eng', 'chi_sim']
    assert result['ocr']['tesseract_executable'] == '/fake/tesseract'
    assert not result['mcp']['installed']
    assert result['image_input']['status'] == 'unverified'
    assert not result['requires_pdftotext']
    with pytest.raises(ValueError):
        capabilities.check_environment('../eng')


def test_environment_exercises_ocr_backend(tmp_path, monkeypatch):
    (tmp_path / 'eng.traineddata').touch()
    monkeypatch.setattr(pymupdf, 'get_tessdata', lambda: str(tmp_path))
    def unavailable(*args, **kwargs):
        raise RuntimeError('backend failed to initialize')
    monkeypatch.setattr(pymupdf.Page, 'get_textpage_ocr', unavailable)
    result = capabilities.check_environment()
    assert not result['ocr']['available']
    assert not result['ocr']['missing_languages']
    assert 'backend failed' in result['ocr']['reason']


def test_page_preview_is_png_bounded_and_read_only(paper):
    source, md, _, _ = paper
    before = source.read_bytes()
    metadata, data = preview_page_region(source, 1, [21.1, 13.9, 399.8, 401.5], dpi=600, max_dimension=256)
    assert data.startswith(b'\x89PNG\r\n\x1a\n')
    image = pymupdf.Pixmap(data)
    assert max(image.width, image.height) <= 256
    assert metadata['bbox'] == [21.1, 13.9, 399.8, 401.5]
    assert metadata['source_sha256'] == hashlib.sha256(before).hexdigest()
    assert metadata['preview_sha256'] == hashlib.sha256(data).hexdigest()
    assert metadata['visual_review'] == 'unverified'
    assert source.read_bytes() == before
    assert not (md.parent / 'review.json').exists()


@pytest.mark.parametrize('bbox', [[1, 1, 1, 5], [-1, 1, 5, 5], [0, 0, float('nan'), 2], [1, 2, 3]])
def test_page_preview_rejects_invalid_crop(paper, bbox):
    with pytest.raises(ValueError, match='bbox'):
        preview_page_region(paper[0], 1, bbox)


def test_figure_preview_keeps_original_and_uses_curated_manifest(paper):
    _, md, _, manifest = paper
    first = manifest['figures'][0]
    original = (md.parent / first['path']).read_bytes()
    curated = {**manifest, 'figures': [first]}
    (md.parent / 'translation-manifest.json').write_text(json.dumps(curated))
    assert load_manifest(md)[0].name == 'translation-manifest.json'
    metadata, data = preview_figure(md, first['path'], max_dimension=128)
    assert max(metadata['width'], metadata['height']) <= 128
    assert metadata['asset_sha256'] == hashlib.sha256(original).hexdigest()
    assert metadata['preview_sha256'] == hashlib.sha256(data).hexdigest()
    assert metadata['page'] == first['page'] and metadata['bbox'] == first['bbox']
    assert (md.parent / first['path']).read_bytes() == original
    assert not (md.parent / 'review.json').exists()
    with pytest.raises(ValueError, match='exactly one'):
        preview_figure(md, manifest['figures'][1]['path'])


def test_figure_preview_refuses_escape_even_if_manifested(paper):
    _, md, path, manifest = paper
    manifest['figures'][0]['path'] = '../outside.png'
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match='escapes'):
        preview_figure(md, '../outside.png')


def test_structural_validity_does_not_approve_content(paper):
    _, md, path, manifest = paper
    for f in manifest['figures']:
        f['reviewed'] = True  # Old flags lack content bindings and cannot approve anything.
    path.write_text(json.dumps(manifest))
    report = validate_translation(md)
    assert report['valid'] and report['structural_status'] == 'passed'
    assert report['coverage']['complete']
    assert report['overall_status'] == 'needs_review'
    assert not report['ready_for_delivery']
    assert report['review']['text']['status'] == 'pending'
    assert report['review']['figures']['total'] == 2
    assert report['review']['figures']['approved'] == 0
    assert report['review']['equations']['total'] == 2
    assert not (md.parent / 'review.json').exists()


def test_current_reviews_allow_delivery_and_preserve_provenance(paper):
    _, md, _, manifest = paper
    approve_all(md, manifest)
    # Human approval remains meaningful even if model image reception is unavailable.
    record_review(md, 'image_input', 'unavailable', 'test reviewer', 'Model did not receive images; human reviewed the figures.')
    report = validate_translation(md)
    assert report['ready_for_delivery']
    assert report['overall_status'] == 'complete'
    assert report['review']['figures']['approved'] == 2
    assert report['review']['equations']['approved'] == 2
    assert report['review']['image_input']['status'] == 'unavailable'
    state = json.loads((md.parent / 'review.json').read_text())
    evidence = state['records'][0]['evidence']
    assert evidence['figure']['bbox'] == manifest['figures'][0]['bbox']
    assert len(evidence['asset_sha256']) == 64
    assert evidence['source_sha256'] == manifest['source_sha256']


@pytest.mark.parametrize('changed', ['asset', 'crop', 'markdown', 'source'])
def test_content_changes_invalidate_relevant_approvals(paper, changed):
    _, md, path, manifest = paper
    approve_all(md, manifest)
    assert validate_translation(md)['ready_for_delivery']
    if changed == 'asset':
        pix = pymupdf.Pixmap(pymupdf.csRGB, (0, 0, 30, 30), False)
        pix.clear_with(255)
        pix.save(str(md.parent / manifest['figures'][0]['path']))
    elif changed == 'crop':
        manifest['figures'][0]['bbox'][0] += 1
        path.write_text(json.dumps(manifest))
    elif changed == 'markdown':
        md.write_text(md.read_text() + '\nChanged translation.\n')
    else:
        manifest['source_sha256'] = 'a' * 64
        path.write_text(json.dumps(manifest))
    report = validate_translation(md)
    assert report['valid'] and not report['ready_for_delivery']
    if changed in ('asset', 'crop', 'source'):
        assert report['review']['figures']['items'][0]['status'] == 'stale'
    if changed in ('markdown', 'source'):
        assert report['review']['text']['status'] == 'stale'
        assert all(e['status'] == 'stale' for e in report['review']['equations']['items'])


def test_latest_equation_review_wins_and_does_not_restore_old_approval(paper):
    _, md, _, manifest = paper
    approve_all(md, manifest)
    record_review(md, 'equation', 'needs_changes', 'test reviewer', 'Equation 2 contains an uncertain symbol.', equation_number=2)
    report = validate_translation(md)
    assert report['overall_status'] == 'needs_changes'
    assert [e['status'] for e in report['review']['equations']['items']] == ['approved', 'needs_changes']
    record_review(md, 'equation', 'pending', 'test reviewer', 'Reopen both equations after discussion.')
    report = validate_translation(md)
    assert all(e['status'] == 'pending' for e in report['review']['equations']['items'])
    with pytest.raises(ValueError, match='tagged equation'):
        record_review(md, 'equation', 'approved', 'test reviewer', 'Invalid target.', equation_number=99)


def test_manual_crops_and_untracked_images_count_toward_completion(paper):
    _, md, path, manifest = paper
    manifest['figures'].append({'label': '3', 'page': 1, 'status': 'needs_manual_crop'})
    path.write_text(json.dumps(manifest))
    (md.parent / 'extra.png').write_bytes((md.parent / manifest['figures'][0]['path']).read_bytes())
    md.write_text(md.read_text() + '\n![extra](extra.png)\n')
    report = validate_translation(md)
    assert report['valid'] and not report['ready_for_delivery']
    assert report['overall_status'] == 'incomplete'
    assert len(report['coverage']['missing_figures']) == 1
    assert report['coverage']['untracked_images'] == ['extra.png']
    assert report['review']['figures']['total'] == 4


@pytest.mark.parametrize('state', ['{', '[]', '{"schema_version":1,"records":[{}]}'])
def test_corrupt_review_state_is_visible_and_preserved(paper, state):
    _, md, _, _ = paper
    path = md.parent / 'review.json'
    path.write_text(state)
    report = validate_translation(md)
    assert report['valid'] and report['overall_status'] == 'blocked'
    assert report['review']['errors'] and not report['ready_for_delivery']
    assert path.read_text() == state
    with pytest.raises(ValueError):
        record_review(md, 'text', 'pending', 'test reviewer', 'Do not overwrite invalid state.')
    assert path.read_text() == state


def test_review_refuses_symlink_write(paper, tmp_path):
    _, md, _, _ = paper
    outside = tmp_path / 'reviews.json'
    outside.write_text('{"schema_version":1,"records":[]}')
    (md.parent / 'review.json').symlink_to(outside)
    with pytest.raises(ValueError, match='symlink'):
        record_review(md, 'text', 'pending', 'test reviewer', 'Synthetic review.')
    assert json.loads(outside.read_text())['records'] == []


def test_cli_validation_can_require_content_reviews(paper, monkeypatch, capsys):
    _, md, _, manifest = paper
    monkeypatch.setattr(sys, 'argv', ['pdf-paper', 'validate', str(md)])
    cli.main()
    assert json.loads(capsys.readouterr().out)['valid']
    monkeypatch.setattr(sys, 'argv', ['pdf-paper', 'validate', str(md), '--require-complete'])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1
    capsys.readouterr()
    approve_all(md, manifest)
    cli.main()
    assert json.loads(capsys.readouterr().out)['ready_for_delivery']


def test_image_input_review_can_precede_translation_save(paper):
    _, md, _, _ = paper
    content = md.read_bytes()
    md.unlink()
    record_review(md, 'image_input', 'available', 'test reviewer', 'Synthetic client reception attestation before drafting.')
    with pytest.raises(FileNotFoundError):
        record_review(md, 'text', 'approved', 'test reviewer', 'Cannot approve nonexistent text.')
    state = json.loads((md.parent / 'review.json').read_text())
    assert len(state['records']) == 1
    md.write_bytes(content)
    assert validate_translation(md)['review']['image_input']['status'] == 'available'


@pytest.mark.parametrize('missing', ['page_markers', 'source_context'])
def test_coverage_requirements_survive_all_content_approvals(paper, missing):
    _, md, path, manifest = paper
    if missing == 'page_markers':
        md.write_text(md.read_text().replace('<!-- source-page: 1 -->', ''))
    else:
        del manifest['source_sha256']
        path.write_text(json.dumps(manifest))
    approve_all(md, manifest)
    report = validate_translation(md)
    assert report['valid'] and report['review']['complete']
    assert not report['coverage']['complete'] and not report['ready_for_delivery']
    assert report['overall_status'] == 'incomplete'
