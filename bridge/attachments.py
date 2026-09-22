"""Basic admission prechecks only. Not malware scanning or a live upload pipeline."""
from dataclasses import dataclass
from pathlib import PurePosixPath
from .domain import BridgeError

@dataclass(frozen=True)
class FileInput:
    name: str
    data: bytes
    declared_mime: str

MIMES = {'.pdf':'application/pdf', '.png':'image/png', '.jpg':'image/jpeg',
         '.jpeg':'image/jpeg', '.txt':'text/plain'}

def inspect_file(f: FileInput, allowed: set[str], max_bytes: int = 10*1024*1024) -> str:
    if (not f.name or len(f.name)>200 or any(x in f.name for x in ('/', '\\', ':', '\x00'))
            or any(ord(x)<32 for x in f.name) or f.name.endswith((' ', '.'))):
        raise BridgeError('UNSAFE_FILENAME')
    stem = f.name.split('.')[0].upper()
    if stem in {'CON','PRN','AUX','NUL',*(f'COM{i}' for i in range(1,10)),*(f'LPT{i}' for i in range(1,10))}:
        raise BridgeError('UNSAFE_FILENAME')
    if not isinstance(f.data, bytes) or not 0<len(f.data)<=max_bytes:
        raise BridgeError('FILE_SIZE_REJECTED')
    ext = PurePosixPath(f.name).suffix.lower()
    mime = MIMES.get(ext)
    if mime is None or mime not in allowed:
        raise BridgeError('FILE_TYPE_REJECTED')
    if f.declared_mime.lower().split(';')[0].strip() != mime:
        raise BridgeError('MIME_MISMATCH')
    b = f.data
    # Signature checks are deliberately not described as full format validation.
    valid = False
    if ext == '.pdf':
        valid = b.startswith(b'%PDF-') and b'%%EOF' in b[-2048:]
    elif ext == '.png':
        valid = b.startswith(bytes.fromhex('89504e470d0a1a0a'))
    elif ext in ('.jpg','.jpeg'):
        valid = b.startswith(bytes.fromhex('ffd8')) and b.endswith(bytes.fromhex('ffd9'))
    elif ext == '.txt':
        try:
            b.decode('utf-8')
            valid = b'\x00' not in b
        except UnicodeDecodeError:
            valid = False
    if not valid:
        raise BridgeError('CONTENT_FORMAT_MISMATCH')
    return mime

def inspect_batch(files: list[FileInput], bot_mimes: set[str], local_mimes: set[str],
                  max_count=3, max_bytes=10*1024*1024, max_total=25*1024*1024) -> list[str]:
    if not 0<len(files)<=max_count or sum(len(f.data) for f in files)>max_total:
        raise BridgeError('BATCH_SIZE_REJECTED')
    return [inspect_file(f, bot_mimes & local_mimes, max_bytes) for f in files]
