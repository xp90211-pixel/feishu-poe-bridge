"""Tiny synthetic PDF byte fixtures, generated without optional libraries."""
import zlib


def pdf_pages(contents, *, boxes=None, page_extras=None, compressed=False, size=None):
    """Independent page streams for structural/budget tests, without pypdf."""
    boxes = boxes or [b'0 0 300 200'] * len(contents)
    page_extras = page_extras or [b''] * len(contents)
    assert len(contents) == len(boxes) == len(page_extras) and contents

    def build(streams):
        kids = b' '.join(f'{4 + 2 * i} 0 R'.encode() for i in range(len(streams)))
        objects = [b'<< /Type /Catalog /Pages 2 0 R >>',
            b'<< /Type /Pages /Kids [' + kids + b'] /Count ' + str(len(streams)).encode() + b' >>',
            b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>']
        for i, content in enumerate(streams):
            stream = zlib.compress(content) if compressed else content
            objects.extend([b'<< /Type /Page /Parent 2 0 R /MediaBox [' + boxes[i] + b'] '
                b'/Resources << /Font << /F1 3 0 R >> >> /Contents ' + str(5 + 2 * i).encode()
                + b' 0 R ' + page_extras[i] + b' >>',
                b'<< /Length ' + str(len(stream)).encode()
                + (b' /Filter /FlateDecode' if compressed else b'')
                + b' >>\nstream\n' + stream + b'\nendstream'])
        data = b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n'; offsets = [0]
        for i, obj in enumerate(objects, 1):
            offsets.append(len(data))
            data += str(i).encode() + b' 0 obj\n' + obj + b'\nendobj\n'
        start = len(data); count = str(len(offsets)).encode()
        data += b'xref\n0 ' + count + b'\n0000000000 65535 f \n'
        data += b''.join(f'{offset:010d} 00000 n \n'.encode() for offset in offsets[1:])
        return data + b'trailer\n<< /Size ' + count + b' /Root 1 0 R >>\nstartxref\n' + str(start).encode() + b'\n%%EOF\n'

    data = build(contents)
    if size is None:
        return data
    assert not compressed
    padding = size - len(data)
    for _ in range(8):
        if padding < 3:
            raise ValueError('fixture size too small')
        data = build([contents[0] + b'\n%' + b'P' * (padding - 3) + b'\n', *contents[1:]])
        if len(data) == size:
            return data
        padding += size - len(data)
    raise ValueError('fixture byte boundary not reached')


def pdf_bytes_sized(size=65536):
    """Valid single page with inert stream comments at an exact byte boundary."""
    content = b'BT /F1 18 Tf 50 100 Td (CEDAR84) Tj ET\n'
    padding = size - len(pdf_bytes(content=content))
    for _ in range(8):
        if padding < 2:
            raise ValueError('fixture size too small')
        data = pdf_bytes(content=content + b'%' + b'P' * (padding - 2) + b'\n')
        if len(data) == size:
            return data
        padding += size - len(data)
    raise ValueError('fixture byte boundary not reached')


def pdf_bytes(*, catalog_extra=b'', page_extra=b'', content=None, compressed=False):
    content = b'BT /F1 18 Tf 50 100 Td (CEDAR84) Tj ET' if content is None else content
    stream = zlib.compress(content) if compressed else content
    objects = [b'<< /Type /Catalog /Pages 2 0 R ' + catalog_extra + b' >>',
        b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] '
        b'/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R ' + page_extra + b' >>',
        b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
        b'<< /Length ' + str(len(stream)).encode() +
        (b' /Filter /FlateDecode' if compressed else b'') + b' >>\nstream\n' + stream + b'\nendstream']
    data = b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n'; offsets = [0]
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data += str(i).encode() + b' 0 obj\n' + obj + b'\nendobj\n'
    start = len(data)
    data += b'xref\n0 6\n0000000000 65535 f \n'
    data += b''.join(f'{offset:010d} 00000 n \n'.encode() for offset in offsets[1:])
    return data + b'trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n' + str(start).encode() + b'\n%%EOF\n'
