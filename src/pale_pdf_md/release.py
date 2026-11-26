"""Installation diagnostics and the public reading-library verification entry point."""
from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pymupdf
from . import __version__


def ocr_status(lang='chi_sim+eng'):
    executable = shutil.which('tesseract')
    result = {'available': bool(executable), 'ready': False, 'requested': lang,
              'languages': [], 'missing': []}
    if not executable:
        return {**result, 'message': 'Tesseract not found; install it or use --ocr off.'}
    try:
        p = subprocess.run([executable, '--list-langs'], capture_output=True,
                           text=True, encoding='utf-8', errors='replace', timeout=15)
        if p.returncode:
            return {**result, 'message': 'Tesseract --list-langs failed; check installation.'}
    except (OSError, subprocess.TimeoutExpired):
        return {**result, 'message': 'Cannot query Tesseract; check installation.'}
    langs = sorted(line.strip() for line in p.stdout.splitlines()
                   if line.strip() and not line.startswith('List of available languages'))
    missing = sorted(set(lang.split('+')) - set(langs))
    return {**result, 'languages': langs, 'missing': missing, 'ready': not missing,
            'message': 'OCR ready.' if not missing else 'Missing Tesseract languages: '+', '.join(missing)}


def verify_reading_library(root):
    if (root/'visual-report.json').exists():
        from .illustrated import verify
        return {'kind': 'illustrated', **verify(root)}
    if (root/'publication-report.json').exists():
        from .publication import verify
        return {'kind': 'publication', **verify(root)}
    if (root/'continuous-report.json').exists():
        from .continuous import verify
        return {'kind': 'continuous', **verify(root)}
    raise ValueError('No reading-library report found. For evidence libraries use verify.')


def dispatch(argv):
    if argv[0]=='doctor':
        p=argparse.ArgumentParser(prog='pale-pdf-md doctor', description='Check local dependencies without converting PDFs.')
        p.add_argument('--lang',default='chi_sim+eng');p.add_argument('--require-ocr',action='store_true')
        a=p.parse_args(argv[1:]);status=ocr_status(a.lang)
        report={'version':__version__, 'python':sys.version.split()[0], 'pymupdf':pymupdf.VersionBind,
                'fonttools_available':importlib.util.find_spec('fontTools') is not None,'ocr':status}
        print(json.dumps(report,ensure_ascii=False,indent=2));return int(a.require_ocr and not status['ready'])
    p=argparse.ArgumentParser(prog='pale-pdf-md verify-reading',description='Verify a generated reading library before editing its notes.')
    p.add_argument('path',type=Path);a=p.parse_args(argv[1:])
    try:
        print(json.dumps(verify_reading_library(a.path.expanduser().resolve()),ensure_ascii=False,indent=2));return 0
    except (OSError,ValueError,KeyError,TypeError,RuntimeError) as e:
        print(f'Error: {e}',file=sys.stderr);return 1
