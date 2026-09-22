"""Lossless text extraction for a deliberately small Feishu post subset.

Only the authenticated browser_text gateway enables this parser. No rendering,
resource fetching, HTML decoding, Markdown evaluation or code execution occurs.
See docs/RICH_TEXT_INPUT.md for the official receive schema and supported subset.
"""
import json
import re

from .domain import BridgeError

RAW_LIMIT = 64000
TEXT_LIMIT = 8000  # OwnerTextService separately enforces its 2000-character cap.
PARAGRAPH_LIMIT = 100
NODE_LIMIT = 500
STYLES = {'bold', 'italic', 'underline', 'lineThrough', 'code', 'strikethrough'}
RESOURCE_TAGS = {'img', 'media', 'file', 'audio', 'video', 'sticker'}
ERROR_HINTS = {
    'FEISHU_POST_INVALID': '无法完整读取这条富文本。请改为纯文字，作为一条新消息发送。',
    'FEISHU_POST_UNSUPPORTED': '这条富文本含暂不支持的链接、提及或格式。请改为纯文字，作为一条新消息发送。',
    'FEISHU_POST_HAS_RESOURCE': '这条富文本包含图片、文件或媒体，整条问题未转发。请另发不含附件的文字问题。',
    'FEISHU_POST_TOO_LARGE': '富文本过长或分段过多。请缩短后作为一条新消息发送，问题最多 2000 字符。',
    'FEISHU_POST_EMPTY': '这条富文本没有可发送的文字。',
    'POE_TEXT_FORMATTED_COMMAND_UNAVAILABLE': '请将 /new、/settings 等命令单独作为普通文字发送，不要放在富文本或代码块中。',
}


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError('duplicate key')
        obj[key] = value
    return obj


def _invalid_constant(_):
    raise ValueError('non-JSON constant')


def _text(value):
    if (not isinstance(value, str)
            or any((ord(ch) < 32 and ch not in '\r\n\t') or 0xD800 <= ord(ch) <= 0xDFFF for ch in value)):
        raise BridgeError('FEISHU_POST_INVALID')
    return value.replace('\r\n', '\n').replace('\r', '\n')


def _paragraphs(rows):
    if not isinstance(rows, list):
        raise BridgeError('FEISHU_POST_INVALID')
    if len(rows) > PARAGRAPH_LIMIT:
        raise BridgeError('FEISHU_POST_TOO_LARGE')
    lines, nodes, size = [], 0, 0
    for row in rows:
        if not isinstance(row, list):
            raise BridgeError('FEISHU_POST_INVALID')
        nodes += len(row)
        if nodes > NODE_LIMIT:
            raise BridgeError('FEISHU_POST_TOO_LARGE')
        parts = []
        for index, node in enumerate(row):
            if not isinstance(node, dict) or not isinstance(node.get('tag'), str):
                raise BridgeError('FEISHU_POST_INVALID')
            tag = node['tag']
            if tag in RESOURCE_TAGS:
                raise BridgeError('FEISHU_POST_HAS_RESOURCE')
            if tag == 'text':
                if set(node) - {'tag', 'text', 'style', 'un_escape'}:
                    raise BridgeError('FEISHU_POST_UNSUPPORTED')
                styles = node.get('style', [])
                if (not isinstance(styles, list) or len(styles) > len(STYLES)
                        or any(not isinstance(x, str) or x not in STYLES for x in styles)):
                    raise BridgeError('FEISHU_POST_UNSUPPORTED')
                # The decoded display semantics of un_escape=true are unverified.
                # Reject it instead of guessing and altering the user's question.
                if node.get('un_escape', False) is not False:
                    raise BridgeError('FEISHU_POST_UNSUPPORTED')
                parts.append(_text(node.get('text')))
            elif tag == 'code_block':
                if set(node) - {'tag', 'text', 'language'}:
                    raise BridgeError('FEISHU_POST_UNSUPPORTED')
                language = node.get('language', '')
                if not isinstance(language, str) or not re.fullmatch(r'[A-Za-z0-9_+#.\-]{0,64}', language):
                    raise BridgeError('FEISHU_POST_INVALID')
                code = _text(node.get('text'))
                if parts and not parts[-1].endswith('\n'):
                    parts.append('\n')
                parts.append(code)
                if index + 1 < len(row) and not code.endswith('\n'):
                    parts.append('\n')
            else:
                raise BridgeError('FEISHU_POST_UNSUPPORTED')
        line = ''.join(parts)
        size += len(line) + bool(lines)
        if size > TEXT_LIMIT:
            raise BridgeError('FEISHU_POST_TOO_LARGE')
        lines.append(line)
    return '\n'.join(lines)


def parse_text_post(raw):
    """Return all question text, or reject the entire post with a fixed code."""
    if not isinstance(raw, str):
        raise BridgeError('FEISHU_POST_INVALID')
    try:
        if len(raw) > RAW_LIMIT or len(raw.encode('utf-8')) > RAW_LIMIT:
            raise BridgeError('FEISHU_POST_TOO_LARGE')
        doc = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    except (ValueError, TypeError, RecursionError) as exc:
        if isinstance(exc, BridgeError):
            raise
        raise BridgeError('FEISHU_POST_INVALID') from None
    if not isinstance(doc, dict):
        raise BridgeError('FEISHU_POST_INVALID')
    # Receive events use a flat document. Also accept the SDK's single-locale
    # representation, never pick one translation and silently discard another.
    if 'content' not in doc:
        if len(doc) != 1 or not re.fullmatch(r'[a-z]{2}_[a-z]{2}', next(iter(doc), '')):
            raise BridgeError('FEISHU_POST_UNSUPPORTED')
        doc = next(iter(doc.values()))
    if not isinstance(doc, dict) or 'content' not in doc:
        raise BridgeError('FEISHU_POST_INVALID')
    if set(doc) - {'title', 'content', 'content_v2'}:
        raise BridgeError('FEISHU_POST_UNSUPPORTED')
    title, body = _text(doc.get('title', '')), _paragraphs(doc['content'])
    # content_v2 can carry additional Markdown/resources. Validate it too; it
    # must represent exactly the same supported text, rather than being ignored.
    if 'content_v2' in doc and _paragraphs(doc['content_v2']) != body:
        raise BridgeError('FEISHU_POST_UNSUPPORTED')
    result = title + ('\n' if title and body else '') + body
    if len(result) > TEXT_LIMIT:
        raise BridgeError('FEISHU_POST_TOO_LARGE')
    if not result.strip():
        raise BridgeError('FEISHU_POST_EMPTY')
    return result
