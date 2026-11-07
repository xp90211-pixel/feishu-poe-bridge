"""Official message reply contract used by the daily private-thread service.

These helpers construct SDK requests and validate receipts, not authentication.
Only the authenticated SDK event dispatcher may feed the service. In particular,
root_id/parent_id without thread_id are a reference, never proof of a topic.
"""
from dataclasses import dataclass
import json
import re

from .config import valid_identifier
from .domain import BridgeError, Incoming
from .feishu import normalize
from .feishu_files import FileReference

FILE_LIMIT = 30_000_000
MENTION_KEY = re.compile(r'@_user_\d+\b')


def require(value, code):
    if not value:
        raise BridgeError(code)


def readable_mentions(text, message):
    """Render SDK-provided mention labels, never forward Feishu routing keys.

    This does not establish identity or a reply target. Authentication and
    thread/root/parent routing remain independent of these display values.
    Unlisted literal text is preserved, including literal placeholder examples.
    """
    mentions = message.get('mentions')
    if mentions is None:
        return text
    require(type(mentions) is list and len(mentions) <= 100, 'FEISHU_MENTION_INVALID')
    labels = {}
    for mention in mentions:
        require(type(mention) is dict, 'FEISHU_MENTION_INVALID')
        key, name = mention.get('key'), mention.get('name')
        require(isinstance(key, str) and MENTION_KEY.fullmatch(key)
                and isinstance(name, str) and 0 < len(name) <= 256
                and not any(ord(ch) < 32 or 0xD800 <= ord(ch) <= 0xDFFF for ch in name)
                and key not in labels, 'FEISHU_MENTION_INVALID')
        # A plain display label cannot trigger Poe's separate @bot routing.
        labels[key] = '[提及：' + name.replace('@', '＠') + ']'
    return MENTION_KEY.sub(lambda match: labels.get(match[0], match[0]), text)


def parse_generic_file(raw):
    try:
        require(isinstance(raw, str) and len(raw.encode('utf-8')) <= 16_384, 'FEISHU_FILE_INVALID')
        data = json.loads(raw)
        require(type(data) is dict and valid_identifier(data.get('file_key')), 'FEISHU_FILE_INVALID')
        name, size = data.get('file_name'), data.get('file_size')
        # Names are display data only; they will never become local paths.
        require(isinstance(name, str) and 0 < len(name) <= 1000 and '\x00' not in name, 'FILE_NAME_INVALID')
        require(size is None or type(size) is int and 0 <= size <= FILE_LIMIT, 'FILE_SIZE_REJECTED')
        return FileReference(data['file_key'], name, size)
    except BridgeError:
        raise
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise BridgeError('FEISHU_FILE_INVALID') from None


def normalize_daily(payload, app_id, tenant_key) -> Incoming | None:
    """Keep the platform's authenticated real sender and private-chat identity."""
    incoming = normalize(payload, app_id, tenant_key)
    if incoming is None:
        return None
    from dataclasses import replace
    if incoming.kind == 'post':
        from .daily_post import parse_daily_post
        try:
            text, resources = parse_daily_post(payload['event']['message'].get('content'))
            text = readable_mentions(text, payload['event']['message'])
            return replace(incoming, text=text, file_references=resources)
        except BridgeError as error:
            return replace(incoming, input_error=error.code)
    if incoming.kind == 'text' and incoming.source_kind == 'text':
        try:
            return replace(incoming, text=readable_mentions(incoming.text, payload['event']['message']))
        except BridgeError as error:
            return replace(incoming, input_error=error.code)
    if incoming.kind in ('file', 'image', 'audio', 'media'):
        try:
            raw = payload['event']['message'].get('content')
            if incoming.kind != 'file':
                require(isinstance(raw, str) and len(raw.encode('utf-8')) <= 16_384, 'FEISHU_FILE_INVALID')
                data = json.loads(raw)
                require(type(data) is dict, 'FEISHU_FILE_INVALID')
                key = data.get('image_key') if incoming.kind == 'image' else data.get('file_key')
                raw = json.dumps({'file_key':key, 'file_name':data.get('file_name') or incoming.kind,
                                  **({'file_size':data['file_size']} if 'file_size' in data else {})})
            ref = parse_generic_file(raw)
            return replace(incoming, file_reference=ref)
        except BridgeError as error:
            return replace(incoming, input_error=error.code)
        except (ValueError, TypeError):
            return replace(incoming, input_error='FEISHU_FILE_INVALID')
    if incoming.kind == 'folder':
        return replace(incoming, input_error='FEISHU_FOLDER_DOWNLOAD_UNAVAILABLE')
    return incoming


def build_reply_request(item):
    from lark_oapi.api.im.v1 import ReplyMessageRequest, ReplyMessageRequestBody
    require(valid_identifier(item.get('reply_to')), 'FEISHU_REPLY_TARGET_INVALID')
    require(item.get('msg_type') in ('text', 'interactive', 'file'), 'FEISHU_REPLY_TYPE_INVALID')
    require(type(item.get('reply_in_thread')) is bool, 'FEISHU_REPLY_THREAD_INVALID')
    content = item.get('content')
    require(isinstance(content, str), 'FEISHU_REPLY_CONTENT_INVALID')
    if item['msg_type'] == 'file':
        try:
            data = json.loads(content)
        except (ValueError, RecursionError):
            raise BridgeError('FEISHU_REPLY_CONTENT_INVALID') from None
        require(type(data) is dict and set(data)=={'file_key'} and valid_identifier(data['file_key'])
                and item['reply_in_thread'], 'FEISHU_REPLY_CONTENT_INVALID')
    body = (ReplyMessageRequestBody.builder().content(content).msg_type(item['msg_type'])
            .reply_in_thread(item['reply_in_thread']).uuid(item['id']).build())
    return ReplyMessageRequest.builder().message_id(item['reply_to']).request_body(body).build()


@dataclass(frozen=True)
class ThreadReceipt:
    message_id: str
    chat_id: str
    thread_id: str | None
    root_id: str | None
    parent_id: str | None


def read_receipt(response, *, chat_id, thread_id=None, require_thread=True):
    require(type(response.code) is int and response.code == 0 and response.success() is True,
            'FEISHU_REPLY_FAILED_' + str(response.code)[:12])
    data = response.data
    require(data is not None and data.chat_id == chat_id and valid_identifier(data.message_id),
            'FEISHU_REPLY_RECEIPT_UNVERIFIED')
    value = getattr(data, 'thread_id', None) or None
    require(value is None or valid_identifier(value), 'FEISHU_REPLY_RECEIPT_UNVERIFIED')
    require(not require_thread or value is not None, 'FEISHU_PRIVATE_THREAD_UNAVAILABLE')
    require(thread_id is None or value == thread_id, 'FEISHU_REPLY_THREAD_MISMATCH')
    fields = [getattr(data, key, None) or None for key in ('root_id', 'parent_id')]
    require(all(x is None or valid_identifier(x) for x in fields), 'FEISHU_REPLY_RECEIPT_UNVERIFIED')
    return ThreadReceipt(data.message_id, chat_id, value, *fields)


class ThreadTransport:
    def __init__(self, client):
        self.client = client

    def upload_video(self, source, name):
        require(re.fullmatch(r'Poe-[0-9a-f]{12}\.(?:mp4|mov)', name) is not None, 'FEISHU_FILE_NAME_INVALID')
        return self._upload_result_file(source, name)

    def upload_image(self, source, name):
        require(re.fullmatch(r'Poe-[0-9a-f]{12}-[1-9][0-9]*\.(?:png|jpg|webp|gif|avif)', name) is not None,
                'FEISHU_FILE_NAME_INVALID')
        return self._upload_result_file(source, name)

    def _upload_result_file(self, source, name):
        from lark_oapi.api.im.v1 import CreateFileRequest, CreateFileRequestBody
        body = CreateFileRequestBody.builder().file_type('stream').file_name(name).file(source).build()
        response = self.client.im.v1.file.create(CreateFileRequest.builder().request_body(body).build())
        code = response.code
        require(type(code) is int and 0 <= code <= 999_999_999, 'FEISHU_FILE_UPLOAD_FAILED')
        require(code == 0, 'FEISHU_FILE_UPLOAD_FAILED_' + str(code))
        require(response.success() is True,
                'FEISHU_FILE_UPLOAD_FAILED')
        require(response.data is not None and valid_identifier(response.data.file_key), 'FEISHU_FILE_RECEIPT_UNVERIFIED')
        return response.data.file_key

    def send(self, item):
        if item.get('purpose','').startswith('update_card:'):
            from lark_oapi.api.im.v1 import PatchMessageRequest, PatchMessageRequestBody
            require(valid_identifier(item.get('reply_to')) and item['msg_type']=='interactive','FEISHU_CARD_UPDATE_INVALID')
            response=self.client.im.v1.message.patch(PatchMessageRequest.builder().message_id(item['reply_to'])
                .request_body(PatchMessageRequestBody.builder().content(item['content']).build()).build())
            require(type(response.code) is int and response.code==0 and response.success() is True,'FEISHU_CARD_UPDATE_FAILED')
            # PATCH confirms the existing stored card; it creates no new reply
            # and is never evidence for establishing a native thread.
            return ThreadReceipt(item['reply_to'],item['chat_id'],item['thread_id'],None,None)
        elif not item.get('reply_to'):
            from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody
            require(not item['reply_in_thread'] and item['msg_type'] == 'interactive', 'FEISHU_REPLY_TARGET_INVALID')
            body = (CreateMessageRequestBody.builder().receive_id(item['chat_id']).msg_type(item['msg_type'])
                    .content(item['content']).uuid(item['id']).build())
            request = CreateMessageRequest.builder().receive_id_type('chat_id').request_body(body).build()
            response = self.client.im.v1.message.create(request)
        else:
            response = self.client.im.v1.message.reply(build_reply_request(item))
        return read_receipt(response, chat_id=item['chat_id'], thread_id=item.get('thread_id'),
                            require_thread=item['reply_in_thread'])
