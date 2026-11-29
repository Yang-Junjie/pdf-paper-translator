"""Exercise actual stdio image blocks; receiving PNG bytes is not model vision."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import sys

import pymupdf
import pytest

pytest.importorskip('mcp')
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from test_review_preview import paper


def test_mcp_image_delivery_without_external_commands(paper, tmp_path):
    source, md, _, manifest = paper
    inputs = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in (source, md)}

    def metadata(result):
        if result.structured_content is not None:
            return result.structured_content
        return json.loads('\n'.join(c.text for c in result.content if c.type == 'text'))

    async def exercise():
        parameters = StdioServerParameters(
            command=sys.executable, args=['-m', 'pdf_paper_translator.server'],
            env={**os.environ, 'PATH': ''},
        )
        with (tmp_path / 'server.stderr').open('w') as log:
            async with stdio_client(parameters, errlog=log) as (reader, writer):
                async with ClientSession(reader, writer) as client:
                    await client.initialize()
                    names = {tool.name for tool in (await client.list_tools()).tools}
                    assert {'inspect_pdf', 'extract_pdf_text', 'prepare_pdf', 'render_page_region',
                            'write_translation', 'validate_translation', 'check_environment',
                            'preview_page_region', 'preview_figure', 'record_review'} <= names
                    environment = await client.call_tool('check_environment', {})
                    assert not environment.is_error
                    assert metadata(environment)['rendering']['available']
                    assert metadata(environment)['image_input']['status'] == 'unverified'
                    for tool, args in [
                        ('preview_page_region', {'pdf_path': str(source), 'page_number': 1}),
                        ('preview_figure', {'markdown_path': str(md), 'figure_path': manifest['figures'][0]['path']}),
                    ]:
                        result = await client.call_tool(tool, {**args, 'max_dimension': 256})
                        assert not result.is_error
                        assert result.structured_content['visual_review'] == 'unverified'
                        images = [c for c in result.content if c.type == 'image']
                        assert len(images) == 1 and images[0].mime_type == 'image/png'
                        png = base64.b64decode(images[0].data, validate=True)
                        assert png.startswith(b'\x89PNG\r\n\x1a\n')
                        assert hashlib.sha256(png).hexdigest() == result.structured_content['preview_sha256']
                        assert max(pymupdf.Pixmap(png).width, pymupdf.Pixmap(png).height) <= 256
                        assert 'data' not in result.structured_content
                    assert not (md.parent / 'review.json').exists()
                    invalid = await client.call_tool('preview_page_region', {'pdf_path': str(source), 'page_number': 99})
                    assert invalid.is_error
                    review = await client.call_tool('record_review', {
                        'markdown_path': str(md), 'category': 'image_input', 'status': 'unverified',
                        'reviewer': 'protocol test', 'notes': 'PNG transport verified; model reception was not tested.',
                    })
                    assert not review.is_error
                    result = await client.call_tool('validate_translation', {'markdown_path': str(md)})
                    assert metadata(result)['valid']
                    assert not metadata(result)['ready_for_delivery']
                    assert metadata(result)['review']['image_input']['status'] == 'unverified'

    asyncio.run(asyncio.wait_for(exercise(), timeout=30))
    assert all(hashlib.sha256(p.read_bytes()).hexdigest() == sha for p, sha in inputs.items())
