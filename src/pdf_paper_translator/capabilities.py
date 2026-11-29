"""Local preflight checks; client/model vision is deliberately not inferred here."""
from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import platform
import re
import shutil

import pymupdf


def check_environment(ocr_language: str = 'eng') -> dict:
    """Check rendering and usable OCR data, without installing optional dependencies."""
    languages = ocr_language.split('+')
    if not languages or any(not re.fullmatch(r'[A-Za-z0-9_]+', lang) for lang in languages):
        raise ValueError('ocr_language must contain language codes joined by +, such as chi_sim+eng')
    warnings = []
    rendering = {'available': False}
    try:
        with pymupdf.open() as doc:
            page = doc.new_page(width=72, height=72)
            page.insert_text((8, 30), 'PDF')
            png = page.get_pixmap().tobytes('png')
        rendering = {'available': png.startswith(b'\x89PNG\r\n\x1a\n'), 'format': 'image/png'}
    except Exception as exc:
        rendering['reason'] = str(exc)
        warnings.append(f'PDF rendering failed: {exc}')
    ocr = {
        'available': False, 'requested_languages': languages, 'missing_languages': languages.copy(),
        'tesseract_executable': shutil.which('tesseract'),
        'tessdata_path': None,
    }
    try:
        tessdata = Path(pymupdf.get_tessdata())
        ocr['tessdata_path'] = str(tessdata)
        ocr['missing_languages'] = [lang for lang in languages if not (tessdata / f'{lang}.traineddata').is_file()]
        if ocr['missing_languages']:
            raise RuntimeError('Missing OCR language data: ' + ', '.join(ocr['missing_languages']))
        # Opening the files is not enough: exercise the same embedded OCR backend as extraction.
        with pymupdf.open() as doc:
            page = doc.new_page(width=240, height=90)
            page.insert_text((15, 55), 'PDF OCR TEST', fontsize=24)
            textpage = page.get_textpage_ocr(language=ocr_language, dpi=150, full=True, tessdata=str(tessdata))
            if not page.get_text(textpage=textpage).strip():
                raise RuntimeError('OCR produced no text from the test page')
        ocr['available'] = True
    except Exception as exc:
        ocr['reason'] = str(exc)
        warnings.append(f'OCR is unavailable for {ocr_language}: {exc}. Searchable PDF extraction is still usable.')
    try:
        mcp_version = version('mcp')
    except PackageNotFoundError:
        mcp_version = None
    return {
        'python': {'version': platform.python_version()},
        'pymupdf': {'version': pymupdf.VersionBind},
        'rendering': rendering,
        'ocr': ocr,
        'mcp': {'installed': mcp_version is not None, 'version': mcp_version},
        'image_input': {
            'status': 'unverified',
            'reason': 'Server checks cannot establish client/model vision. Open a preview and record the actual result.',
        },
        'requires_pdftotext': False,
        'warnings': warnings,
    }
