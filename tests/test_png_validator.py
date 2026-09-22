import hashlib
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch
import zlib
from bridge.domain import BridgeError
from bridge import png_validator as subject


def chunk(kind,body=b''):
    return struct.pack('>I',len(body))+kind+body+struct.pack('>I',zlib.crc32(kind+body)&0xffffffff)


def png(width=3,height=2,raw=None,header=None,compressed=None,extra=b''):
    header=header if header is not None else struct.pack('>IIBBBBB',width,height,8,2,0,0,0)
    raw=raw if raw is not None else (b'\x00'+b'\x15\x59\xac'*width)*height
    compressed=compressed if compressed is not None else zlib.compress(raw)
    return subject.SIGNATURE+chunk(b'IHDR',header)+chunk(b'IDAT',compressed)+extra+chunk(b'IEND')


class PngValidatorTests(unittest.TestCase):
    def test_original_bytes_dimensions_and_each_scanline_filter(self):
        for filt in range(5):
            data=png(raw=(bytes([filt])+b'\x15\x59\xac'*3)*2)
            result=subject.inspect_png(data)
            self.assertEqual(result,{'code':'FILE_PNG_VALID','profile':'png_rgb8_v1','width':3,'height':2,
                'sha256':hashlib.sha256(data).hexdigest()})

    def test_split_contiguous_idat_and_empty_idat(self):
        original=png();start=33;length=struct.unpack_from('>I',original,start)[0]
        compressed=original[start+8:start+8+length]
        data=original[:start]+chunk(b'IDAT',compressed[:3])+chunk(b'IDAT')+chunk(b'IDAT',compressed[3:])+chunk(b'IEND')
        self.assertEqual(subject.inspect_png(data)['width'],3)

    def test_bad_types_size_and_signature(self):
        for data in (None,bytearray(png()),b'',b'x'*65537,b'GIF89a',b'\x00'+png()[1:]):
            with self.subTest(type=type(data)),self.assertRaises(BridgeError):subject.inspect_png(data)

    def test_every_chunk_crc_is_verified(self):
        for offset in (29,41,len(png())-1):
            data=bytearray(png());data[offset]^=1
            with self.subTest(offset=offset),self.assertRaisesRegex(BridgeError,'FILE_PNG_CRC_INVALID'):
                subject.inspect_png(bytes(data))

    def test_truncation_trailing_bytes_and_invalid_length(self):
        data=png()
        variants=[data[:n] for n in range(len(data))]+[data+b'x',data[:8]+b'\xff\xff\xff\xff'+data[12:]]
        for item in variants:
            with self.subTest(length=len(item)),self.assertRaises(BridgeError):subject.inspect_png(item)

    def test_dimensions_bounded_before_decompression(self):
        for width,height in ((0,1),(1,0),(1025,1),(1,1025),(1024,257),(0xffffffff,0xffffffff)):
            data=png(width=1,height=1,header=struct.pack('>IIBBBBB',width,height,8,2,0,0,0))
            with self.subTest(size=(width,height)),patch.object(subject.zlib,'decompressobj') as decode:
                with self.assertRaisesRegex(BridgeError,'FILE_PNG_DIMENSIONS_REJECTED'):subject.inspect_png(data)
                decode.assert_not_called()

    def test_palette_alpha_interlace_and_unsupported_header_rejected(self):
        for depth,color,comp,filt,interlace in ((16,2,0,0,0),(8,3,0,0,0),(8,6,0,0,0),(8,0,0,0,0),
                (8,2,1,0,0),(8,2,0,1,0),(8,2,0,0,1)):
            with self.subTest(header=(depth,color,comp,filt,interlace)),self.assertRaisesRegex(BridgeError,'FILE_PNG_SHAPE_REJECTED'):
                subject.inspect_png(png(header=struct.pack('>IIBBBBB',3,2,depth,color,comp,filt,interlace)))

    def test_metadata_animation_and_duplicate_headers_rejected(self):
        for kind in (b'tEXt',b'eXIf',b'iCCP',b'acTL',b'fcTL',b'IHDR',b'PLTE',b'JUNK'):
            with self.subTest(kind=kind),self.assertRaisesRegex(BridgeError,'FILE_PNG_SHAPE_REJECTED'):
                subject.inspect_png(png(extra=chunk(kind,b'x')))

    def test_decompressed_length_filter_and_bad_stream_rejected(self):
        for raw in (b'',b'\x00'*19,b'\x00'*21,b'\x05'+b'\x00'*19):
            with self.subTest(length=len(raw)),self.assertRaises(BridgeError):subject.inspect_png(png(raw=raw))
        for compressed in (b'bad',zlib.compress(b'\0'*20)[:-1],zlib.compress(b'\0'*20)+b'trailing',
                zlib.compress(b'\0'*20)+zlib.compress(b'extra')):
            with self.assertRaisesRegex(BridgeError,'FILE_PNG_DATA_INVALID'):subject.inspect_png(png(compressed=compressed))

    def test_inflation_stops_at_bound_without_unbounded_flush(self):
        data=png(width=1,height=1,raw=b'\0'*(8*1024*1024))
        original=subject.zlib.decompressobj;calls=[]
        class Recorder:
            def __init__(self):self.decoder=original()
            def decompress(self,data,limit):calls.append(limit);return self.decoder.decompress(data,limit)
            def __getattr__(self,key):return getattr(self.decoder,key)
        with patch.object(subject.zlib,'decompressobj',Recorder),self.assertRaisesRegex(BridgeError,'FILE_PNG_DATA_INVALID'):
            subject.inspect_png(data)
        self.assertEqual(calls,[5])

    def test_missing_data_end_and_chunk_count(self):
        header=subject.SIGNATURE+chunk(b'IHDR',struct.pack('>IIBBBBB',3,2,8,2,0,0,0))
        for data in (header+chunk(b'IEND'),png()[:-12],png()[:-12]+chunk(b'IEND',b'x'),
                header+chunk(b'IDAT')*128+chunk(b'IEND')):
            with self.assertRaises(BridgeError):subject.inspect_png(data)

if __name__=='__main__':unittest.main()
