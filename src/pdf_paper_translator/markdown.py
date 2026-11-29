"""Local Markdown packaging, deliberately not a translation-quality evaluator."""
from __future__ import annotations

import json
import os
import re
import tempfile
from html.parser import HTMLParser
from pathlib import Path, PureWindowsPath
from urllib.parse import unquote, urlsplit

_INLINE_IMAGE = re.compile(
    r'!\[(?:\\.|[^\]\\])*\]\(\s*'
    r'(?:<([^>\n]+)>|((?:\\.|[^\s()\\]|\([^()\n]*\))+))'
    r'''(?:\s+(?:"[^"\n]*"|'[^'\n]*'|\([^()\n]*\)))?\s*\)'''
)
_REFERENCE_IMAGE = re.compile(r'!\[([^\]\n]*)\](?!\()(?:\[([^\]\n]*)\])?')
_DEFINITION = re.compile(r'(?m)^ {0,3}\[([^\]\n]+)\]:\s*(?:<([^>\n]+)>|((?:\\.|[^\s])+))')


def _visible_markdown(text: str) -> str:
    """Ignore fenced code and inline code when checking image links and equations."""
    lines = []
    fence = None
    for line in text.splitlines():
        match = re.match(r'^ {0,3}(`{3,}|~{3,})(.*)$', line)
        if fence:
            if match and match[1][0] == fence[0] and len(match[1]) >= len(fence) and not match[2].strip():
                fence = None
            continue
        if match:
            fence = match[1]
        else:
            lines.append(line)
    return re.sub(r'(`+).*?\1', '', '\n'.join(lines))


class _Images(HTMLParser):
    def __init__(self):
        super().__init__()
        self.sources: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == 'img':
            self.sources.extend(value for key, value in attrs if key == 'src' and value)


def _image_links(text: str) -> tuple[list[str], list[str]]:
    links = [(match[1] or match[2]) for match in _INLINE_IMAGE.finditer(text)]
    definitions = {
        ' '.join(match[1].casefold().split()): match[2] or match[3]
        for match in _DEFINITION.finditer(text)
    }
    errors = []
    for match in _REFERENCE_IMAGE.finditer(text):
        label = ' '.join((match[2] or match[1]).casefold().split())
        if label not in definitions:
            errors.append(f'Unresolved image reference: {label}')
        else:
            links.append(definitions[label])
    parser = _Images()
    parser.feed(text)
    links.extend(parser.sources)
    return links, errors


def _local_asset(root: Path, link: str) -> Path:
    link = re.sub(r'\\([() ])', r'\1', link)
    parts = urlsplit(link)
    if parts.scheme or parts.netloc:
        raise ValueError(f'Image must be a local relative file, not a URL: {link}')
    relative = unquote(parts.path)
    if not relative or '\x00' in relative or Path(relative).is_absolute() or PureWindowsPath(relative).is_absolute():
        raise ValueError(f'Image link must be relative: {link}')
    target = (root / relative).resolve()
    if not target.is_relative_to(root.resolve()):
        raise ValueError(f'Image link escapes the paper output directory: {link}')
    return target


def _write_json(path: Path, value: dict) -> None:
    if path.is_symlink():
        raise ValueError(f'Refusing to replace a symlink: {path}')
    _atomic_text(path, json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def _atomic_text(path: Path, text: str) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(text)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_translation(
    output_dir: str | Path,
    markdown: str,
    filename: str = 'paper.zh-CN.md',
    overwrite: bool = False,
) -> dict:
    """Save AI-authored Markdown inside a prepared paper directory, then validate it."""
    root = Path(output_dir).expanduser()
    if not (root / 'manifest.json').is_file():
        raise ValueError('Run prepare_pdf first; output_dir must contain manifest.json')
    if Path(filename).name != filename or not filename.endswith('.md') or filename == 'source-extract.md':
        raise ValueError('filename must be a simple .md filename other than source-extract.md')
    if not markdown.strip():
        raise ValueError('Translation Markdown must not be empty')
    target = root / filename
    if target.is_symlink() or (target.exists() and not overwrite):
        raise FileExistsError(f'Refusing to replace an existing translation: {target}')
    _atomic_text(target, markdown.rstrip() + '\n')
    return validate_translation(target)


def validate_translation(markdown_path: str | Path, manifest_path: str | Path | None = None) -> dict:
    """Validate local links and coverage hints; writes report.json, not a semantic verdict."""
    path = Path(markdown_path).expanduser()
    markdown = path.read_text(encoding='utf-8')
    visible = _visible_markdown(markdown)
    links, errors = _image_links(visible)
    warnings, manifest_warnings = [], []
    if not re.search(r'(?m)^#\s+\S', visible):
        warnings.append('No top-level Markdown title was found.')
    markers = {int(n) for n in re.findall(r'<!--\s*source-page:\s*(\d+)\s*-->', visible)}
    linked_files = set()
    for link in links:
        try:
            asset = _local_asset(path.parent, link)
            if not asset.is_file():
                errors.append(f'Image file does not exist: {link}')
            else:
                linked_files.add(asset)
        except ValueError as exc:
            errors.append(str(exc))

    from .review import load_manifest, summarize_reviews

    assets, manifest = [], {}
    curated = path.parent / 'translation-manifest.json'
    manifest_file = Path(manifest_path).expanduser() if manifest_path else (curated if curated.exists() else path.parent / 'manifest.json')
    if manifest_file.is_file():
        try:
            manifest_file, manifest = load_manifest(path, manifest_file)
            figures = manifest.get('figures', [])
            page_count = manifest.get('page_count')
            if isinstance(page_count, int) and page_count > 0:
                missing = sorted(set(range(1, page_count + 1)) - markers)
                if missing:
                    warnings.append('No source-page markers for: ' + ', '.join(map(str, missing)))
                unexpected = sorted(markers - set(range(1, page_count + 1)))
                if unexpected:
                    errors.append('Out-of-range source-page markers: ' + ', '.join(map(str, unexpected)))
            assets = [item for item in figures if item.get('path')]
            for item in assets:
                if not isinstance(item['path'], str):
                    raise ValueError('Manifest figure path must be a string')
                asset = _local_asset(path.parent, item['path'])
                if not asset.is_file():
                    errors.append(f"Manifest image is missing: {item['path']}")
                elif asset not in linked_files:
                    warnings.append(f"Extracted figure is not embedded in Markdown: {item['path']}")
            for item in figures:
                if item.get('status') == 'needs_manual_crop':
                    warnings.append(f"Page {item.get('page')}, Figure {item.get('label')}: needs manual crop")
            manifest_warnings = manifest.get('warnings', [])
            if not isinstance(manifest_warnings, list):
                raise ValueError('Manifest warnings must be a list')
            warnings.extend(f'Manifest note (from preparation): {item}' for item in manifest_warnings)
        except (OSError, ValueError, TypeError) as exc:
            errors.append(f"Could not read figure manifest '{manifest_file}': {exc}")
    else:
        warnings.append(f'Figure manifest not found: {manifest_file}')
    numbers = sorted({int(n) for n in re.findall(r'\\tag\{(\d+)\}', visible)})
    if numbers:
        gaps = sorted(set(range(1, numbers[-1] + 1)) - set(numbers))
        if gaps:
            warnings.append('Potential gaps in equation numbering: ' + ', '.join(map(str, gaps)))
    review = summarize_reviews(path, manifest, numbers)
    tracked_files = set()
    missing_figures, unembedded_figures = [], []
    for index, figure in enumerate(manifest.get('figures', []), 1):
        label = figure.get('path') or f"Figure {figure.get('label', index)} on page {figure.get('page')}"
        if not figure.get('path') or figure.get('status') == 'needs_manual_crop':
            missing_figures.append(label)
            continue
        try:
            asset = _local_asset(path.parent, figure['path'])
            tracked_files.add(asset)
            if not asset.is_file():
                missing_figures.append(label)
            elif asset not in linked_files:
                unembedded_figures.append(label)
        except ValueError:
            missing_figures.append(label)
    untracked_images = sorted(str(p.relative_to(path.parent.resolve())) for p in linked_files - tracked_files)
    for asset in untracked_images:
        review['figures']['items'].append({'path': asset, 'status': 'untracked'})
    review['figures']['total'] = len(review['figures']['items'])
    for figure in review['figures']['items']:
        if figure['status'] != 'approved':
            warnings.append(f"Figure crop needs visual review ({figure['status']}): {figure.get('path') or figure.get('label')}")
    page_count = manifest.get('page_count')
    expected_pages = set(range(1, page_count + 1)) if type(page_count) is int and page_count > 0 else set()
    source_context = (
        isinstance(manifest.get('source_file'), str) and bool(manifest['source_file'].strip())
        and isinstance(manifest.get('source_sha256'), str)
        and re.fullmatch(r'[0-9a-fA-F]{64}', manifest['source_sha256']) is not None
    )
    coverage = {
        'source_context_available': bool(source_context),
        'source_pages_expected': page_count,
        'missing_source_pages': sorted(expected_pages - markers),
        'missing_figures': missing_figures,
        'unembedded_figures': unembedded_figures,
        'untracked_images': untracked_images,
    }
    coverage['complete'] = bool(
        expected_pages and markers == expected_pages and source_context
        and not missing_figures and not unembedded_figures and not untracked_images
    )
    statuses = [review['text']['status']] + [
        item['status'] for group in ('figures', 'equations') for item in review[group]['items']
    ]
    reviews_complete = all(status == 'approved' for status in statuses) and not review['errors']
    ready = not errors and coverage['complete'] and reviews_complete
    if errors or review['errors']:
        overall_status = 'blocked'
    elif not coverage['complete']:
        overall_status = 'incomplete'
    elif 'needs_changes' in statuses:
        overall_status = 'needs_changes'
    else:
        overall_status = 'complete' if ready else 'needs_review'
    review['complete'] = reviews_complete
    report_path = path.parent / 'report.json'
    report = {
        'valid': not errors,
        'structural_status': 'passed' if not errors else 'failed',
        'overall_status': overall_status,
        'ready_for_delivery': ready,
        'scope': 'valid describes structure only; readiness also requires coverage and current reviewer attestations',
        'markdown_path': str(path.resolve()),
        'manifest_path': str(manifest_file.resolve()),
        'source_page_markers_found': len(markers),
        'image_links_found': len(links),
        'manifest_assets_found': len(assets),
        'equation_numbers': numbers,
        'coverage': coverage,
        'review': review,
        'errors': errors,
        'warnings': warnings,
        'manifest_warnings': manifest_warnings,
        'report_path': str(report_path.resolve()),
    }
    _write_json(report_path, report)
    return report
