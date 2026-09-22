"""Strict file-event parsing and bounded streaming from the official Feishu API.

No network at import time. Credentials remain inside the existing SDK process.
The SDK's generated download helper buffers response.content; do not use it here.
"""
from contextlib import contextmanager
from dataclasses import dataclass, field
import json
import re
import unicodedata
from urllib import error, parse, request

from .config import SDK_VERSION, valid_identifier
from .domain import BridgeError
from .attachment_formats import TXT, PDF, PNG, profile_info

FILE_LIMIT = 64 * 1024
BATCH_LIMIT = 128 * 1024
FILE_COUNT = 3
CHUNK_SIZE = 8192


@dataclass(frozen=True)
class FileReference:
    file_key: str = field(repr=False)
    name: str
    expected_bytes: int | None = None


def check_name(name, *, profile=TXT):
    if (not isinstance(name, str) or not 1 <= len(name) <= 120
            or name.endswith((' ', '.')) or name != name.strip()
            or any(ch in '<>:"/\\|?*' or unicodedata.category(ch).startswith('C') for ch in name)
            or name.split('.')[0].upper() in {'CON', 'PRN', 'AUX', 'NUL',
                *(f'COM{i}' for i in range(1, 10)), *(f'LPT{i}' for i in range(1, 10))}):
        raise BridgeError('FILE_NAME_REJECTED')
    if not name.lower().endswith(profile_info(profile)[1]):
        raise BridgeError({TXT:'FILE_TXT_ONLY',PDF:'FILE_PDF_ONLY',PNG:'FILE_PNG_ONLY'}[profile])


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError()
        result[key] = value
    return result


def parse_file_reference(raw, *, profile=TXT):
    try:
        if not isinstance(raw, str) or len(raw.encode('utf-8')) > 4096:
            raise ValueError()
        obj = json.loads(raw, object_pairs_hook=_pairs,
                         parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if (not isinstance(obj, dict) or not {'file_key', 'file_name'} <= set(obj)
                or set(obj) - {'file_key', 'file_name', 'file_size'}
                or not valid_identifier(obj['file_key'])):
            raise ValueError()
        check_name(obj['file_name'], profile=profile)
        size = obj.get('file_size')
        if 'file_size' in obj and (type(size) is not int or not 0 < size <= FILE_LIMIT):
            raise BridgeError('FILE_SIZE_REJECTED')
        return FileReference(obj['file_key'], obj['file_name'], size)
    except BridgeError:
        raise
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        raise BridgeError('FEISHU_FILE_INVALID') from None


def validate_text_file(data):
    if not isinstance(data, bytes) or not 0 < len(data) <= FILE_LIMIT:
        raise BridgeError('FILE_SIZE_REJECTED')
    try:
        text = data.decode('utf-8-sig')
    except UnicodeError:
        raise BridgeError('FILE_UTF8_REQUIRED') from None
    if (not text.strip() or any(unicodedata.category(ch).startswith('C') and ch not in '\t\r\n'
                              for ch in text)):
        raise BridgeError('FILE_TEXT_CONTENT_REJECTED')
    # Never execute or render this text, even when it contains code or HTML.
    return text


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class FeishuResourceSource:
    """A fixed origin + authenticated event's message/key; no arbitrary URL input."""
    def __init__(self, client, *, opener=None, profile=TXT, generic=False):
        self.client = client
        if type(generic) is not bool:
            raise BridgeError('FILE_RESOURCE_CONFIGURATION_INVALID')
        self.generic = generic
        self.mime = None if generic else profile_info(profile)[0]
        self.file_limit = 30_000_000 if generic else FILE_LIMIT
        self.opener = opener or request.build_opener(NoRedirect())

    @contextmanager
    def open(self, message_id, file_key, *, resource_type='file'):
        from importlib.metadata import version
        from lark_oapi.api.im.v1 import GetMessageResourceRequest
        from lark_oapi.core.enum import AccessTokenType
        from lark_oapi.core.model import RequestOption
        from lark_oapi.core.token import verify
        if version('lark-oapi') != SDK_VERSION:
            raise BridgeError('FEISHU_SDK_VERSION_MISMATCH')
        if not valid_identifier(message_id) or not valid_identifier(file_key):
            raise BridgeError('FILE_RESOURCE_REFERENCE_INVALID')
        if resource_type not in (('file', 'image') if self.generic else ('file',)):
            raise BridgeError('FILE_RESOURCE_REFERENCE_INVALID')
        conf = self.client.im.v1.message_resource.config
        if conf.domain != 'https://open.feishu.cn':
            raise BridgeError('FILE_RESOURCE_ORIGIN_REJECTED')
        sdk_req = (GetMessageResourceRequest.builder().message_id(message_id)
                   .file_key(file_key).type(resource_type).build())
        options = RequestOption()
        try:
            verify(conf, sdk_req, options)
            token = options.tenant_access_token
            if (sdk_req.token_types != {AccessTokenType.TENANT} or not isinstance(token, str)
                    or not re.fullmatch(r'[A-Za-z0-9._~-]{1,4096}', token)):
                raise BridgeError('FILE_RESOURCE_AUTH_FAILED')
            url = ('https://open.feishu.cn/open-apis/im/v1/messages/' + parse.quote(message_id, safe='')
                   + '/resources/' + parse.quote(file_key, safe='') + '?type=' + resource_type)
            req = request.Request(url, headers={'Authorization': 'Bearer ' + token,
                'Accept-Encoding': 'identity', 'Content-Type': 'application/json; charset=utf-8'})
            response = self.opener.open(req, timeout=30 if self.generic else 8)
        except BridgeError:
            raise
        except error.HTTPError as exc:
            status = exc.code
            permission_error = status in (401, 403)
            if status == 400:
                try:
                    body = exc.read(4097)
                    obj = json.loads(body) if len(body) <= 4096 else None
                    permission_error = (isinstance(obj, dict) and type(obj.get('code')) is int
                                        and obj['code'] in (99991672, 234009))
                except Exception:
                    pass
            exc.close()
            if 300 <= status < 400:
                raise BridgeError('FILE_RESOURCE_REDIRECT_REJECTED') from None
            if permission_error:
                raise BridgeError('FILE_RESOURCE_PERMISSION_REQUIRED') from None
            raise BridgeError('FILE_RESOURCE_HTTP_ERROR') from None
        except Exception:
            raise BridgeError('FILE_RESOURCE_CONNECTION_FAILED') from None
        try:
            if response.status != 200 or response.geturl() != url:
                raise BridgeError('FILE_RESOURCE_RESPONSE_REJECTED')
            headers = response.headers
            if headers.get('Content-Encoding', 'identity').lower() != 'identity':
                raise BridgeError('FILE_RESOURCE_ENCODING_REJECTED')
            mime = headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
            if not self.generic and mime not in (self.mime, 'application/octet-stream'):
                raise BridgeError('FILE_RESOURCE_MIME_REJECTED')
            lengths = headers.get_all('Content-Length', [])
            length = None
            if lengths:
                if len(lengths) != 1 or not re.fullmatch(r'[0-9]{1,9}', lengths[0]):
                    raise BridgeError('FILE_RESOURCE_LENGTH_INVALID')
                length = int(lengths[0])
                if not (0 if self.generic else 1) <= length <= self.file_limit:
                    raise BridgeError('FILE_SIZE_REJECTED')
            yield response, length
        finally:
            response.close()
