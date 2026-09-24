"""Bounded ordinary post decoding; resource bytes are never read here."""
from dataclasses import dataclass
import json
import re

from .config import valid_identifier
from .domain import BridgeError
from .feishu_files import FileReference
from .feishu_post import _text, _unique_object, _invalid_constant, STYLES

RAW_LIMIT = 150_000
TEXT_LIMIT = 20_000
NODE_LIMIT = 500
PARAGRAPH_LIMIT = 100


def require(value, code='FEISHU_POST_INVALID'):
    if not value:
        raise BridgeError(code)


@dataclass(frozen=True)
class PostResource:
    reference: FileReference
    resource_type: str
    error_code: str | None = None


def _resource(node, *, image=False):
    allowed = ({'tag', 'image_key', 'file_name', 'file_size', 'width', 'height'} if image else
               {'tag', 'file_key', 'file_name', 'file_size', 'is_folder'})
    require(not set(node) - allowed, 'FEISHU_POST_UNSUPPORTED')
    key = node.get('image_key' if image else 'file_key')
    require(valid_identifier(key), 'FEISHU_FILE_INVALID')
    name = node.get('file_name', 'image' if image else None)
    require(isinstance(name, str) and 0 < len(name) <= 1000 and '\x00' not in name, 'FILE_NAME_INVALID')
    _text(name)
    size = node.get('file_size')
    require(size is None or type(size) is int, 'FEISHU_FILE_INVALID')
    folder = node.get('is_folder', False)
    require(type(folder) is bool, 'FEISHU_FILE_INVALID')
    for field in ('width', 'height'):
        require(field not in node or type(node[field]) is int and node[field] >= 0)
    error = ('FEISHU_FOLDER_DOWNLOAD_UNAVAILABLE' if folder else
             'FILE_SIZE_REJECTED' if size is not None and not 0 <= size <= 30_000_000 else None)
    return PostResource(FileReference(key, name, size), 'image' if image else 'file', error)


def _body(rows):
    require(type(rows) is list)
    require(len(rows) <= PARAGRAPH_LIMIT, 'FEISHU_POST_TOO_LARGE')
    lines, resources, nodes, size, links = [], [], 0, 0, 0
    for row in rows:
        require(type(row) is list)
        nodes += len(row)
        require(nodes <= NODE_LIMIT, 'FEISHU_POST_TOO_LARGE')
        parts = []
        for index, node in enumerate(row):
            require(type(node) is dict and isinstance(node.get('tag'), str))
            tag = node['tag']
            if tag == 'text':
                require(not set(node) - {'tag', 'text', 'style', 'un_escape'}, 'FEISHU_POST_UNSUPPORTED')
                styles = node.get('style', [])
                require(type(styles) is list and len(styles) <= len(STYLES)
                        and all(isinstance(x, str) and x in STYLES for x in styles), 'FEISHU_POST_UNSUPPORTED')
                require(node.get('un_escape', False) is False, 'FEISHU_POST_UNSUPPORTED')
                parts.append(_text(node.get('text')))
            elif tag == 'a':
                # Only an explicit original-image command may use this node.
                # Preserve both display and destination; never hide a different
                # href behind a label or fetch the incoming URL.
                require(not set(node) - {'tag', 'text', 'href'}, 'FEISHU_POST_UNSUPPORTED')
                label, href = _text(node.get('text')), _text(node.get('href'))
                require(label == href, 'FEISHU_POST_LINK_MISMATCH')
                parts.append(label)
                links += 1
            elif tag == 'code_block':
                require(not set(node) - {'tag', 'text', 'language'}, 'FEISHU_POST_UNSUPPORTED')
                language = node.get('language', '')
                require(isinstance(language, str) and re.fullmatch(r'[A-Za-z0-9_+#.\-]{0,64}', language))
                code = _text(node.get('text'))
                if parts and not parts[-1].endswith('\n'):
                    parts.append('\n')
                parts.append(code)
                if index + 1 < len(row) and not code.endswith('\n'):
                    parts.append('\n')
            elif tag in ('img', 'file'):
                resources.append(_resource(node, image=tag == 'img'))
            else:
                raise BridgeError('FEISHU_POST_UNSUPPORTED')
        line = ''.join(parts)
        size += len(line) + bool(lines)
        require(size <= TEXT_LIMIT, 'FEISHU_POST_TOO_LARGE')
        lines.append(line)
    return '\n'.join(lines), tuple(resources), nodes, links


def parse_daily_post(raw):
    """Return text + ordered resources once, or reject unknown/ambiguous data."""
    try:
        require(isinstance(raw, str))
        require(len(raw) <= RAW_LIMIT and len(raw.encode('utf-8')) <= RAW_LIMIT, 'FEISHU_POST_TOO_LARGE')
        doc = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
        require(type(doc) is dict)
        if 'content' not in doc:
            require(len(doc) == 1 and re.fullmatch(r'[a-z]{2}_[a-z]{2}', next(iter(doc), '')),
                    'FEISHU_POST_UNSUPPORTED')
            doc = next(iter(doc.values()))
        require(type(doc) is dict and 'content' in doc)
        require(not set(doc) - {'title', 'content', 'content_v2', 'files'}, 'FEISHU_POST_UNSUPPORTED')
        title = _text(doc.get('title', ''))
        body, inline, nodes, links = _body(doc['content'])
        if 'content_v2' in doc:
            other_body, other_resources, _, other_links = _body(doc['content_v2'])
            require((body, inline) == (other_body, other_resources), 'FEISHU_POST_ALTERNATE_MISMATCH')
            links = max(links, other_links)
        files = doc.get('files', [])
        require(type(files) is list)
        require(nodes + len(files) <= NODE_LIMIT, 'FEISHU_POST_TOO_LARGE')
        require(all(type(node) is dict and 'tag' not in node for node in files))
        attached = tuple(_resource(node) for node in files)
        # Do not guess whether overlap is a second attachment or another view.
        keys = {(x.resource_type, x.reference.file_key) for x in inline}
        require(not any((x.resource_type, x.reference.file_key) in keys for x in attached),
                'FEISHU_POST_RESOURCE_AMBIGUOUS')
        text = title + ('\n' if title and body else '') + body
        require(len(text) <= TEXT_LIMIT, 'FEISHU_POST_TOO_LARGE')
        require(text.strip() or inline or attached, 'FEISHU_POST_EMPTY')
        if links:
            from .daily_image_results import original_reply_reference
            require(links == 1 and original_reply_reference(text) is not None, 'FEISHU_POST_UNSUPPORTED')
        return text, inline + attached
    except BridgeError:
        raise
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise BridgeError('FEISHU_POST_INVALID') from None
