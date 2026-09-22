"""Bounded structural validation for the first synthetic RGB8 PNG profile.

Only IHDR, contiguous IDAT and IEND are admitted. This intentionally excludes
animation, ancillary metadata, palettes, alpha, interlacing and other bit depths.
No pixels are transformed; a successful result binds the original byte hash.
This is neither a malware scanner nor evidence that a remote service stored it.
"""
import hashlib
import struct
import zlib

from bridge.domain import BridgeError

SIGNATURE = b'\x89PNG\r\n\x1a\n'
MAX_BYTES = 65536
MAX_SIDE = 1024
MAX_PIXELS = 262144
MAX_CHUNKS = 128


def need(condition, code):
    if not condition:
        raise BridgeError(code)


def inspect_png(data):
    need(type(data) is bytes and 0 < len(data) <= MAX_BYTES, 'FILE_SIZE_REJECTED')
    need(data.startswith(SIGNATURE), 'FILE_PNG_HEADER_INVALID')
    position, count, width, height = 8, 0, None, None
    compressed = bytearray()
    ended = False
    while position < len(data):
        count += 1
        need(count <= MAX_CHUNKS and len(data) - position >= 12, 'FILE_PNG_INVALID')
        length = struct.unpack_from('>I', data, position)[0]
        need(length <= len(data) - position - 12, 'FILE_PNG_INVALID')
        kind = data[position + 4:position + 8]
        body = data[position + 8:position + 8 + length]
        crc = struct.unpack_from('>I', data, position + 8 + length)[0]
        need(zlib.crc32(kind + body) & 0xffffffff == crc, 'FILE_PNG_CRC_INVALID')
        position += length + 12
        if count == 1:
            need(kind == b'IHDR' and length == 13, 'FILE_PNG_HEADER_INVALID')
            width, height, depth, color, compression, filtering, interlace = struct.unpack('>IIBBBBB', body)
            need(1 <= width <= MAX_SIDE and 1 <= height <= MAX_SIDE and width * height <= MAX_PIXELS,
                 'FILE_PNG_DIMENSIONS_REJECTED')
            need((depth, color, compression, filtering, interlace) == (8, 2, 0, 0, 0),
                 'FILE_PNG_SHAPE_REJECTED')
        elif kind == b'IDAT':
            compressed.extend(body)
        elif kind == b'IEND':
            need(length == 0 and compressed and position == len(data), 'FILE_PNG_INVALID')
            ended = True
            break
        else:
            raise BridgeError('FILE_PNG_SHAPE_REJECTED')
    need(ended, 'FILE_PNG_INVALID')
    row_bytes = width * 3 + 1
    expected = height * row_bytes
    try:
        decoder = zlib.decompressobj()
        raw = decoder.decompress(bytes(compressed), expected + 1)
        need(len(raw) == expected and decoder.eof and not decoder.unconsumed_tail and not decoder.unused_data,
             'FILE_PNG_DATA_INVALID')
    except zlib.error:
        raise BridgeError('FILE_PNG_DATA_INVALID') from None
    need(all(raw[offset] <= 4 for offset in range(0, expected, row_bytes)), 'FILE_PNG_FILTER_INVALID')
    return {'code': 'FILE_PNG_VALID', 'profile': 'png_rgb8_v1', 'width': width, 'height': height,
            'sha256': hashlib.sha256(data).hexdigest()}
