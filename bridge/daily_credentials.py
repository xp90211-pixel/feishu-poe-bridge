"""Windows current-user DPAPI storage for the project's app secret only."""
import ctypes
import getpass
import json
import os
from pathlib import Path
import stat

from .daily_config import load_daily_config
from .daily_store import require
from .domain import BridgeError


def _dpapi(data, *, decrypt=False):
    require(os.name=='nt','DAILY_CREDENTIALS_WINDOWS_REQUIRED')
    require(type(data) is bytes and 0<len(data)<=16384,'DAILY_CREDENTIALS_INVALID')
    from ctypes import wintypes
    class Blob(ctypes.Structure):
        _fields_=[('size',wintypes.DWORD),('data',ctypes.POINTER(ctypes.c_ubyte))]
    crypt=ctypes.WinDLL('crypt32',use_last_error=True)
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    call=crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    call.argtypes=[ctypes.POINTER(Blob),ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,
                   ctypes.c_void_p,wintypes.DWORD,ctypes.POINTER(Blob)]
    call.restype=wintypes.BOOL
    kernel.LocalFree.argtypes=[ctypes.c_void_p];kernel.LocalFree.restype=ctypes.c_void_p
    buffer=(ctypes.c_ubyte*len(data)).from_buffer_copy(data)
    source=Blob(len(data),buffer);target=Blob()
    try:
        # UI_FORBIDDEN only: never LOCAL_MACHINE (which would permit other users).
        require(call(ctypes.byref(source),None,None,None,None,1,ctypes.byref(target)),
                'DAILY_CREDENTIALS_DECRYPT_FAILED' if decrypt else 'DAILY_CREDENTIALS_PROTECT_FAILED')
        require(0<target.size<=16384,'DAILY_CREDENTIALS_INVALID')
        return ctypes.string_at(target.data,target.size)
    finally:
        ctypes.memset(buffer,0,len(data))
        if target.data:
            ctypes.memset(target.data,0,target.size)
            kernel.LocalFree(target.data)


def _path(root):
    base=Path(root).resolve()/'.local'
    for path in (base,base/'credentials'):
        path.mkdir(exist_ok=True)
        info=path.lstat()
        require(not path.is_symlink() and not getattr(info,'st_file_attributes',0)&getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',1024),
                'DAILY_CREDENTIALS_PATH_INVALID')
    path=base/'credentials/feishu-secret.dpapi'
    if path.exists():
        info=path.lstat()
        require(stat.S_ISREG(info.st_mode) and not path.is_symlink()
                and not getattr(info,'st_file_attributes',0)&getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',1024),
                'DAILY_CREDENTIALS_PATH_INVALID')
    return path


def save_secret(root, secret):
    config=load_daily_config(root)
    require(isinstance(secret,str) and 0<len(secret)<=4096 and secret.strip()==secret and '\x00' not in secret,
            'FEISHU_APP_SECRET_INVALID')
    encrypted=_dpapi(json.dumps({'app_id':config.app_id,'tenant_key':config.tenant_key,'secret':secret}).encode())
    path=_path(root)
    require(not path.exists(),'DAILY_CREDENTIALS_ALREADY_SAVED')
    with path.open('xb') as stream:
        stream.write(encrypted);stream.flush();os.fsync(stream.fileno())


def read_secret(root, *, interactive=False):
    config=load_daily_config(root)
    value=os.environ.get('FEISHU_APP_SECRET')
    if value:
        require(os.environ.get('FEISHU_APP_ID',config.app_id)==config.app_id,'FEISHU_APP_ID_MISMATCH')
        return value
    path=_path(root)
    if path.is_file():
        try:
            with path.open('rb') as stream:data=stream.read(16385)
            result=json.loads(_dpapi(data,decrypt=True))
            require(type(result) is dict and set(result)=={'app_id','tenant_key','secret'}
                    and result['app_id']==config.app_id and result['tenant_key']==config.tenant_key,
                    'DAILY_CREDENTIALS_SCOPE_MISMATCH')
            value=result['secret']
            require(isinstance(value,str) and 0<len(value)<=4096 and '\x00' not in value,'DAILY_CREDENTIALS_INVALID')
            return value
        except BridgeError:
            raise
        except (ValueError,UnicodeError,KeyError):
            raise BridgeError('DAILY_CREDENTIALS_INVALID') from None
    require(interactive,'FEISHU_APP_SECRET_MISSING')
    return getpass.getpass('Feishu App Secret (local hidden input): ')
