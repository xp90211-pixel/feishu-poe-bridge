"""Optional, isolated one/two-page text PDF preflight; stdin bytes, fixed stdout.

Never renders, follows links, executes document actions, decrypts or rewrites a
document. The caller bounds input and wall time. This is not a security sandbox.
"""
import hashlib
from importlib.metadata import PackageNotFoundError, version
import io
import json
import logging
import re
import sys
import warnings

VERSION = '6.18.0'


def inspect_pdf(data):
    try:
        if version('pypdf') != VERSION:
            return {'code': 'FILE_PDF_PARSER_VERSION'}
    except PackageNotFoundError:
        return {'code': 'FILE_PDF_PARSER_REQUIRED'}
    from pypdf import PdfReader
    from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, StreamObject
    from pypdf import apply_configuration
    # Bound the library's supported decompression paths in this child only.
    if (not 0 < len(data) <= 65536 or not re.match(rb'%PDF-1\.[0-7][\r\n]', data)
            or not re.search(rb'%%EOF\s*\Z', data) or data.count(b'%%EOF') != 1):
        return {'code': 'FILE_PDF_INVALID'}
    notices = []
    class Notices(logging.Handler):
        def emit(self, record):
            notices.append(True)
    logger = logging.getLogger('pypdf')
    handler = Notices(); logger.addHandler(handler)
    reader = None
    try:
        with warnings.catch_warnings(), apply_configuration(
                zlib_maximum_output_length=1024 * 1024, maximum_declared_stream_length=65536,
                array_based_stream_maximum_output_length=1024 * 1024,
                page_tree_maximum_entries=8, page_tree_maximum_depth=8,
                jbig2dec_binary=None, image_maximum_buffer_size=1024 * 1024):
            warnings.simplefilter('error')
            reader = PdfReader(io.BytesIO(data), strict=True)
            if reader.is_encrypted:
                return {'code': 'FILE_PDF_ENCRYPTED'}
            forbidden = {'/Encrypt', '/Prev', '/XRefStm', '/AcroForm', '/Annots', '/OpenAction',
                '/AA', '/JS', '/JavaScript', '/EmbeddedFiles', '/EF', '/AF', '/XFA', '/RichMedia',
                '/Launch', '/SubmitForm', '/ImportData', '/GoToR', '/GoToE', '/URI', '/XObject'}
            seen = set(); count = 0; decoded = 0
            def visit(obj, depth=0):
                nonlocal count, decoded
                if depth > 32:
                    raise ValueError()
                if isinstance(obj, IndirectObject):
                    key = (obj.idnum, obj.generation)
                    if key in seen:
                        return
                    seen.add(key); obj = obj.get_object()
                count += 1
                if count > 2048:
                    raise ValueError()
                if isinstance(obj, DictionaryObject):
                    if forbidden.intersection(obj.keys()) or str(obj.get('/Type')) in {
                            '/Action', '/EmbeddedFile', '/Filespec'}:
                        raise ValueError()
                    if isinstance(obj, StreamObject):
                        names = obj.get('/Filter')
                        names = [] if names is None else names if isinstance(names, ArrayObject) else [names]
                        if any(str(name) not in {'/FlateDecode', '/ASCII85Decode'} for name in names):
                            raise ValueError()
                        decoded += len(obj.get_data())
                        if decoded > 1024 * 1024:
                            raise ValueError()
                    for value in obj.values():
                        visit(value, depth + 1)
                elif isinstance(obj, ArrayObject):
                    for value in obj:
                        visit(value, depth + 1)
            visit(reader.trailer)
            pages = len(reader.pages)
            if pages not in (1, 2):
                raise ValueError()
            extracted = 0
            for page in reader.pages:
                if not 0 < float(page.mediabox.width) <= 2000 or not 0 < float(page.mediabox.height) <= 2000:
                    raise ValueError()
                text = page.extract_text()
                if not isinstance(text, str) or not text.strip():
                    raise ValueError()
                extracted += len(text)
                # Both extraction and stream budgets remain whole-document limits.
                if extracted > 32000 or notices:
                    raise ValueError()
            return {'code': 'FILE_PDF_VALID', 'pages': pages, 'parser_version': VERSION,
                    'sha256': hashlib.sha256(data).hexdigest()}
    except ValueError:
        return {'code': 'FILE_PDF_SHAPE_REJECTED'}
    except Exception:
        return {'code': 'FILE_PDF_INVALID'}
    finally:
        logger.removeHandler(handler)
        if reader is not None:
            reader.close()


if __name__ == '__main__':
    try:
        result = inspect_pdf(sys.stdin.buffer.read(65537))
    except Exception:
        result = {'code': 'FILE_PDF_INVALID'}
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(0 if result['code'] == 'FILE_PDF_VALID' else 2)
