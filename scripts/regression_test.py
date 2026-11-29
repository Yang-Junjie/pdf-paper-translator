#!/usr/bin/env python3
"""Validate existing paper packages and real MCP PNG delivery without altering source/translation.

This test does not approve semantic content or attest model vision. It writes
paper report.json files and the requested aggregate JSON report.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

import pymupdf
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from pdf_paper_translator.markdown import _local_asset, _write_json
from pdf_paper_translator.review import load_manifest


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def metadata(result) -> dict:
    if result.structured_content is not None:
        return result.structured_content
    return json.loads('\n'.join(c.text for c in result.content if c.type == 'text'))


def source_path(root: Path, manifest: dict) -> Path:
    source = Path(manifest['source_file'])
    candidates = [source] if source.is_absolute() else [root / source, root.parent / source]
    for candidate in candidates:
        if candidate.is_file() and digest(candidate) == manifest['source_sha256']:
            return candidate.resolve()
    raise RuntimeError(f"Cannot find the manifested source PDF for {root}")


async def run(roots: list[Path]) -> dict:
    parameters = StdioServerParameters(
        command=sys.executable, args=['-m', 'pdf_paper_translator.server'],
        env={**os.environ, 'PATH': ''},
    )
    papers = []
    with tempfile.TemporaryFile(mode='w+t') as log:
        async with stdio_client(parameters, errlog=log) as (reader, writer):
            async with ClientSession(reader, writer) as client:
                await client.initialize()
                tools = sorted(tool.name for tool in (await client.list_tools()).tools)

                async def call(tool, args):
                    result = await client.call_tool(tool, args)
                    require(not result.is_error, f'{tool} failed: {result}')
                    return result

                async def image(tool, args):
                    result = await call(tool, {**args, 'max_dimension': 768})
                    info = metadata(result)
                    blocks = [c for c in result.content if c.type == 'image']
                    require(len(blocks) == 1 and blocks[0].mime_type == 'image/png', 'Missing PNG image block')
                    png = base64.b64decode(blocks[0].data, validate=True)
                    require(png.startswith(b'\x89PNG\r\n\x1a\n'), 'Bad PNG signature')
                    pix = pymupdf.Pixmap(png)
                    require(max(pix.width, pix.height) <= 768, 'Preview exceeds dimension bound')
                    require(info['preview_sha256'] == hashlib.sha256(png).hexdigest(), 'Preview hash mismatch')
                    require(info['visual_review'] == 'unverified', 'Transport must not mark a review complete')
                    return info

                environment = metadata(await call('check_environment', {}))
                require(environment['rendering']['available'], 'Rendering unavailable without PATH')
                for root in roots:
                    md = root / 'paper.zh-CN.md'
                    manifest_file, manifest = load_manifest(md)
                    source = source_path(root, manifest)
                    figures = manifest.get('figures', [])
                    protected = [source, md, manifest_file, *(_local_asset(root, f['path']) for f in figures if f.get('path'))]
                    if (root / 'review.json').is_file():
                        protected.append(root / 'review.json')
                    before = {str(p): digest(p) for p in protected}
                    text = metadata(await call('extract_pdf_text', {'pdf_path': str(source), 'ocr_mode': 'never'}))
                    require(len(text['pages']) == manifest['page_count'], 'Page count mismatch')
                    require(all(page['text'].strip() for page in text['pages']), 'Empty source text page')
                    require(not any(page['used_ocr'] for page in text['pages']), 'Unexpected OCR dependency')
                    pages = [await image('preview_page_region', {'pdf_path': str(source), 'page_number': n})
                             for n in range(1, manifest['page_count'] + 1)]
                    previews = []
                    for figure in figures:
                        require(bool(figure.get('path')), 'Figure still needs a manual crop')
                        info = await image('preview_figure', {'markdown_path': str(md), 'figure_path': figure['path']})
                        require(info['asset_sha256'] == before[str(_local_asset(root, figure['path']))], 'Asset hash mismatch')
                        require(info['page'] == figure.get('page') and info['bbox'] == figure.get('bbox'), 'Figure provenance mismatch')
                        previews.append(info)
                    report = metadata(await call('validate_translation', {'markdown_path': str(md)}))
                    require(report['valid'], f"Structure failed: {report['errors']}")
                    require(report['coverage']['complete'], f"Incomplete coverage: {report['coverage']}")
                    require(all(digest(Path(p)) == sha for p, sha in before.items()), 'Protected paper input changed')
                    papers.append({
                        'paper_dir': str(root), 'source_pdf': str(source), 'manifest': str(manifest_file),
                        'page_count': len(pages), 'figure_count': len(previews), 'equation_numbers': report['equation_numbers'],
                        'page_previews': pages, 'figure_previews': previews,
                        'protected_inputs_unchanged': True, 'protected_sha256': before,
                        'structural_status': report['structural_status'], 'overall_status': report['overall_status'],
                        'ready_for_delivery': report['ready_for_delivery'],
                        'review': {
                            'image_input': report['review']['image_input'],
                            'figures_approved': report['review']['figures']['approved'],
                            'figures_total': report['review']['figures']['total'],
                            'text': report['review']['text'],
                            'equations_approved': report['review']['equations']['approved'],
                        },
                    })
    return {
        'passed': True, 'scope': 'Existing-paper extraction, structure, provenance and MCP image transport; no semantic approvals',
        'mcp_subprocess_path': '', 'environment': environment, 'tools_available': tools,
        'model_image_reception': 'Not established by this protocol test; use an actual client image viewer and record the observation separately.',
        'papers': papers,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('paper_dirs', nargs='+', type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    result = asyncio.run(run([p.resolve() for p in args.paper_dirs]))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    _write_json(args.output, result)
    print(json.dumps({'passed': result['passed'], 'report_path': str(args.output.resolve()), 'papers': [
        {k: p[k] for k in ('paper_dir', 'page_count', 'figure_count', 'structural_status', 'overall_status', 'protected_inputs_unchanged')}
        for p in result['papers']
    ]}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
