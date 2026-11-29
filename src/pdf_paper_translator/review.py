"""Explicit review attestations, bound to the content that was actually reviewed."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
from pathlib import Path

_STATUSES = {
    'image_input': {'unverified', 'available', 'unavailable'},
    'figure': {'pending', 'approved', 'needs_changes'},
    'text': {'pending', 'approved', 'needs_changes'},
    'equation': {'pending', 'approved', 'needs_changes'},
}


def load_manifest(markdown_path: str | Path, manifest_path: str | Path | None = None) -> tuple[Path, dict]:
    root = Path(markdown_path).expanduser().parent
    if manifest_path is not None:
        path = Path(manifest_path).expanduser()
    else:
        curated = root / 'translation-manifest.json'
        path = curated if curated.exists() else root / 'manifest.json'
    manifest = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(manifest, dict):
        raise ValueError('Manifest must be an object')
    figures = manifest.get('figures', [])
    if not isinstance(figures, list) or any(not isinstance(f, dict) for f in figures):
        raise ValueError('Manifest figures must be a list of objects')
    paths = []
    for figure in figures:
        if figure.get('path') is not None:
            if not isinstance(figure['path'], str) or not figure['path']:
                raise ValueError('Manifest figure path must be a nonempty string')
            paths.append(figure['path'])
    if len(set(paths)) != len(paths):
        raise ValueError('Manifest figure paths must be unique')
    return path, manifest


def _read_records(root: Path) -> list[dict]:
    path = root / 'review.json'
    if not path.exists():
        return []
    state = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(state, dict) or state.get('schema_version') != 1 or not isinstance(state.get('records'), list):
        raise ValueError('review.json must have schema_version 1 and a records list')
    for record in state['records']:
        if not isinstance(record, dict):
            raise ValueError('Each review record must be an object')
        category = record.get('category')
        if not isinstance(category, str) or category not in _STATUSES:
            raise ValueError('Unknown review category')
        if not isinstance(record.get('status'), str) or record['status'] not in _STATUSES[category]:
            raise ValueError('Invalid review status')
        for key in ('target', 'markdown_file', 'reviewer', 'notes', 'recorded_at', 'binding'):
            if not isinstance(record.get(key), str) or not record[key].strip():
                raise ValueError(f'Review record requires {key}')
    return state['records']


def _evidence(markdown: Path, manifest: dict, category: str, target: str, figure: dict | None = None) -> dict:
    from .markdown import _local_asset

    context = {
        'category': category, 'target': target, 'markdown_file': markdown.name,
        'source_file': manifest.get('source_file'),
        'source_sha256': manifest.get('source_sha256'), 'page_count': manifest.get('page_count'),
    }
    if category == 'figure':
        asset = _local_asset(markdown.parent, target)
        context['asset_sha256'] = hashlib.sha256(asset.read_bytes()).hexdigest()
        context['figure'] = {
            key: figure.get(key) for key in ('path', 'label', 'page', 'bbox', 'caption')
        }
    elif category in {'text', 'equation'}:
        context['markdown_sha256'] = hashlib.sha256(markdown.read_bytes()).hexdigest()
    return context


def _fingerprint(evidence: dict) -> str:
    return hashlib.sha256(json.dumps(evidence, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _binding(markdown: Path, manifest: dict, category: str, target: str, figure: dict | None = None) -> str:
    return _fingerprint(_evidence(markdown, manifest, category, target, figure))


def record_review(
    markdown_path: str | Path,
    category: str,
    status: str,
    reviewer: str,
    notes: str,
    manifest_path: str | Path | None = None,
    figure_path: str | None = None,
    equation_number: int | None = None,
) -> dict:
    """Record a declared review result; saving or previewing alone never approves content.

    Omit equation_number to review all equations. Later individual/all-equation
    records take precedence in append order. Notes must describe the actual review.
    Figure/image-input reviews can precede saving the intended Markdown file.
    """
    from .markdown import _write_json, _visible_markdown

    markdown = Path(markdown_path).expanduser()
    _, manifest = load_manifest(markdown, manifest_path)
    if category not in _STATUSES or status not in _STATUSES[category]:
        raise ValueError('Invalid review category or status')
    if not reviewer.strip() or not notes.strip():
        raise ValueError('reviewer and notes must not be empty')
    if category != 'figure' and figure_path is not None:
        raise ValueError('figure_path is only valid for figure reviews')
    if category != 'equation' and equation_number is not None:
        raise ValueError('equation_number is only valid for equation reviews')
    target, figure = '*', None
    if category == 'figure':
        matches = [f for f in manifest.get('figures', []) if f.get('path') == figure_path]
        if not figure_path or len(matches) != 1:
            raise ValueError('figure_path must identify exactly one manifest figure')
        target, figure = figure_path, matches[0]
    if category == 'equation' and equation_number is not None:
        visible = _visible_markdown(markdown.read_text(encoding='utf-8'))
        numbers = {int(n) for n in re.findall(r'\\tag\{(\d+)\}', visible)}
        if equation_number not in numbers:
            raise ValueError('equation_number must identify a tagged equation in the Markdown')
        target = str(equation_number)
    evidence = _evidence(markdown, manifest, category, target, figure)
    record = {
        'category': category, 'target': target, 'status': status,
        'markdown_file': markdown.name, 'reviewer': reviewer.strip(), 'notes': notes.strip(),
        'recorded_at': datetime.now(timezone.utc).isoformat(),
        'binding': _fingerprint(evidence),
        'evidence': evidence,
    }
    records = _read_records(markdown.parent)
    records.append(record)
    path = markdown.parent / 'review.json'
    _write_json(path, {'schema_version': 1, 'records': records})
    return {'review_path': str(path.resolve()), 'record': record, 'scope': 'Declared review; not an automatic accuracy check'}


def summarize_reviews(markdown: Path, manifest: dict, equation_numbers: list[int]) -> dict:
    errors = []
    try:
        records = [r for r in _read_records(markdown.parent) if r['markdown_file'] == markdown.name]
    except (OSError, ValueError, TypeError) as exc:
        errors.append(f'Could not read review.json: {exc}')
        records = []

    def latest(category: str, target: str = '*', figure: dict | None = None) -> dict:
        candidates = [
            r for r in records if r['category'] == category
            and (r['target'] == target or (category == 'equation' and r['target'] == '*'))
        ]
        if not candidates:
            return {'status': 'unverified' if category == 'image_input' else 'pending'}
        record = candidates[-1]
        try:
            current = _binding(markdown, manifest, category, record['target'], figure)
            status = record['status'] if record['binding'] == current else 'stale'
        except (OSError, ValueError, TypeError):
            status = 'stale'
        return {key: record[key] for key in ('reviewer', 'notes', 'recorded_at')} | {'status': status}

    figures = []
    for figure in manifest.get('figures', []):
        path = figure.get('path')
        result = latest('figure', path, figure) if path else {'status': 'pending'}
        figures.append({'path': path, 'label': figure.get('label'), 'page': figure.get('page'), **result})
    equations = [{'number': number, **latest('equation', str(number))} for number in equation_numbers]
    return {
        'scope': 'Reviewer attestations bound to source metadata and content hashes; not automatic semantic verification',
        'image_input': latest('image_input'), 'text': latest('text'),
        'figures': {'total': len(figures), 'approved': sum(f['status'] == 'approved' for f in figures), 'items': figures},
        'equations': {'total': len(equations), 'approved': sum(e['status'] == 'approved' for e in equations), 'items': equations},
        'errors': errors,
    }
