"""Explicit file profiles. TXT remains the default; PDF and PNG use separate profiles.

The optional parser runs in a bounded child with no gateway credentials. Its
result validates a restricted document shape, not malware safety or Poe support.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from .domain import BridgeError

TXT = 'txt_v1'
PDF = 'pdf_single_v1'
PNG = 'png_single_v1'
PDF_VERSION = '6.18.0'
PROFILES = {TXT: ('text/plain', '.txt', 'attachment_draft_local_v1', 'attachment_bytes_v1'),
            PDF: ('application/pdf', '.pdf', 'attachment_draft_pdf_v1', 'attachment_pdf_bytes_v1'),
            PNG: ('image/png', '.png', 'attachment_draft_png_v1', 'attachment_png_bytes_v1')}


def profile_info(profile):
    if type(profile) is not str or profile not in PROFILES:
        raise BridgeError('FILE_FORMAT_PROFILE_INVALID')
    return PROFILES[profile]


def manifest_profile(mode):
    for profile, info in PROFILES.items():
        if mode == info[2]:
            return profile
    raise BridgeError('FILE_FORMAT_PROFILE_INVALID')


def validate_file(name, data, *, profile=TXT):
    from .feishu_files import check_name, validate_text_file
    check_name(name, profile=profile)
    mime = profile_info(profile)[0]
    if profile == TXT:
        validate_text_file(data)
        return mime
    if profile == PNG:
        from .png_validator import inspect_png
        inspect_png(data)
        return mime
    if type(data) is not bytes or not 0 < len(data) <= 65536:
        raise BridgeError('FILE_SIZE_REJECTED')
    if not re.match(rb'%PDF-1\.[0-7][\r\n]', data) or not re.search(rb'%%EOF\s*\Z', data):
        raise BridgeError('FILE_PDF_HEADER_INVALID')
    env = {key: value for key, value in os.environ.items()
           if key.upper() in {'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP'}}
    try:
        result = subprocess.run([sys.executable, '-I', str(Path(__file__).with_name('pdf_validator.py'))],
            input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5,
            env=env, creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        report = json.loads(result.stdout) if len(result.stdout) <= 1024 else {}
        code = report.get('code')
        if code in {'FILE_PDF_PARSER_REQUIRED', 'FILE_PDF_PARSER_VERSION',
                    'FILE_PDF_ENCRYPTED', 'FILE_PDF_SHAPE_REJECTED', 'FILE_PDF_INVALID'}:
            raise BridgeError(code)
        pages = report.get('pages')
        if (result.returncode != 0 or type(pages) is not int or pages not in (1, 2)
                or report != {'code': 'FILE_PDF_VALID', 'pages': pages,
                'parser_version': PDF_VERSION, 'sha256': hashlib.sha256(data).hexdigest()}):
            raise BridgeError('FILE_PDF_INVALID')
    except subprocess.TimeoutExpired:
        raise BridgeError('FILE_PDF_VALIDATION_TIMEOUT') from None
    except BridgeError:
        raise
    except (OSError, ValueError, TypeError, AttributeError):
        raise BridgeError('FILE_PDF_INVALID') from None
    return mime
