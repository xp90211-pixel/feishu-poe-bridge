"""Length-prefixed JSON protocol. All limits apply before allocating the body."""
from __future__ import annotations
import json
import struct
from typing import BinaryIO
from .domain import BridgeError
MAX_FRAME = 768 * 1024  # Headroom below Chrome's host-to-extension 1 MiB limit.

def read_exact(stream: BinaryIO, n: int) -> bytes:
    chunks, remaining = [], n
    while remaining:
        part = stream.read(remaining)
        if not part:
            raise BridgeError('TRUNCATED_NATIVE_FRAME')
        chunks.append(part)
        remaining -= len(part)
    return b''.join(chunks)

def read_message(stream: BinaryIO, *, strict=False):
    first = stream.read(1)
    if not first:
        return None
    header = first + read_exact(stream, 3)
    size = struct.unpack('=I', header)[0]
    if not 0<size<=MAX_FRAME:
        raise BridgeError('NATIVE_FRAME_TOO_LARGE')
    raw = read_exact(stream, size)
    try:
        def unique(pairs):
            result={}
            for key,value in pairs:
                if key in result:raise ValueError()
                result[key]=value
            return result
        obj = json.loads(raw.decode('utf-8'),object_pairs_hook=unique if strict else None)
        if strict:json.dumps(obj,ensure_ascii=False,allow_nan=False).encode('utf-8')
    except (ValueError, UnicodeError):
        raise BridgeError('INVALID_NATIVE_JSON') from None
    if not isinstance(obj, dict):
        raise BridgeError('INVALID_NATIVE_MESSAGE')
    return obj

def write_message(stream: BinaryIO, obj: dict):
    raw = json.dumps(obj, ensure_ascii=False, allow_nan=False).encode('utf-8')
    if not 0<len(raw)<=MAX_FRAME:
        raise BridgeError('NATIVE_FRAME_TOO_LARGE')
    stream.write(struct.pack('=I',len(raw)))
    stream.write(raw)
    stream.flush()

def respond(obj: dict) -> dict:
    if set(obj) - {'v','action','nonce'} or type(obj.get('v')) is not int or obj.get('v') != 1:
        raise BridgeError('INVALID_NATIVE_MESSAGE')
    nonce = obj.get('nonce')
    if not isinstance(nonce,str) or len(nonce)>128:
        raise BridgeError('INVALID_NATIVE_NONCE')
    if obj.get('action') != 'ping':
        raise BridgeError('NATIVE_ACTION_NOT_IMPLEMENTED')
    return {'v':1,'ok':True,'nonce':nonce,'mode':'diagnostics-only','poe_send_enabled':False}
