"""Explicit Poe text entries with evidence scoped to the owner's synthetic tests.

The four candidates are opt-in for a new, bounded synthetic authorization.
Their minimum live text acceptance is recorded in docs/MULTI_MODEL_LIVE.md.
No network, discovery, model API or schema migration lives here.
"""
from dataclasses import dataclass
import json
import re

from .domain import BridgeError

DEFAULT_BOT = 'GPT-5.4-Nano'
CAPABILITY = 'poe_multi_text_v1'
SESSION_PREFIX = 'poe_text_channel_v1:'
CANDIDATE_TEXT_VERIFICATION = 'owner_synthetic_text_verified'
CANDIDATE_TEXT_EVIDENCE = 'original_chrome_owner_text_20260911'


@dataclass(frozen=True)
class TextChannel:
    bot_id: str
    display_name: str
    verification: str
    parameter_profile: str | None = None

    @property
    def entry_url(self):
        return 'https://poe.com/' + self.bot_id

    def snapshot(self):
        return {'id': self.bot_id, 'label': self.display_name,
                'adapter': 'poe_owner_text_v1', 'url': self.entry_url}


CHANNELS = (
    TextChannel(DEFAULT_BOT, DEFAULT_BOT, 'nano_synthetic_verified', 'poe_parameters_v1'),
    TextChannel('Claude-Fable-5.1', 'Claude-Fable-5.1', CANDIDATE_TEXT_VERIFICATION),
    TextChannel('Gemini-3.8-Flash', 'Gemini-3.8-Flash', CANDIDATE_TEXT_VERIFICATION),
    TextChannel('Grok-4.6', 'Grok-4.6', CANDIDATE_TEXT_VERIFICATION),
    TextChannel('muse-spark-1-1', 'Muse-Spark-1.1', CANDIDATE_TEXT_VERIFICATION),
)
CANDIDATES = tuple(channel.bot_id for channel in CHANNELS[1:])


def channel(bot_id):
    for item in CHANNELS:
        if type(bot_id) is str and item.bot_id == bot_id:
            return item
    raise BridgeError('POE_TEXT_BOT_UNAVAILABLE')


def candidate_ids(value):
    if (type(value) is not list or not 1 <= len(value) <= len(CANDIDATES)
            or any(type(item) is not str or item not in CANDIDATES for item in value)
            or len(set(value)) != len(value)):
        raise BridgeError('POE_TEXT_CANDIDATES_INVALID')
    return value


def enabled_ids(policy):
    return [DEFAULT_BOT, *(candidate_ids(policy['candidate_bot_ids']) if policy.get('v') == 2 else [])]


def enabled_channel(policy, bot_id):
    result = channel(bot_id)
    if bot_id not in enabled_ids(policy):
        raise BridgeError('POE_TEXT_BOT_NOT_ENABLED')
    return result


def describe(policy):
    enabled = enabled_ids(policy)
    return [{'id': item.bot_id, 'display_name': item.display_name, 'entry_url': item.entry_url,
             'text_enabled': item.bot_id in enabled, 'verification': item.verification,
             'composer_verification': CANDIDATE_TEXT_EVIDENCE if item.bot_id != DEFAULT_BOT else 'nano_synthetic_verified',
             'answer_profile': 'candidate_plain_collapsed_thinking_v1' if item.bot_id != DEFAULT_BOT else 'nano_v4',
             'answer_verification': CANDIDATE_TEXT_EVIDENCE if item.bot_id != DEFAULT_BOT else 'nano_synthetic_verified',
             'text_mode': 'bounded_synthetic_acceptance' if item.bot_id in enabled else 'disabled',
             'parameter_profile': item.parameter_profile,
             'attachments_enabled': False,
             'attachments_reason': '本轮纯文字通道不接收附件；Nano附件使用原独立入口。',
             'parameters_reason': None if item.parameter_profile else '尚无本账号控件与回读证据，参数不可用。'}
            for item in CHANNELS]


def bind_session(c, session_id, scope, bot_id):
    item = channel(bot_id)
    value = {'scope': scope, 'bot': item.snapshot()}
    c.execute('INSERT INTO meta(key,value) VALUES(?,?)',
              (SESSION_PREFIX + session_id, json.dumps(value, ensure_ascii=False, sort_keys=True)))


def initialize_scope(c, scope):
    """Bind legacy Nano sessions once; an enabled scope never repairs lost bindings."""
    key = SESSION_PREFIX + 'scope:' + scope
    marker = c.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
    if marker is not None:
        if marker['value'] != '1':
            raise BridgeError('POE_TEXT_CHANNEL_BINDING_CHANGED')
        return
    for session in c.execute('SELECT * FROM poe_text_sessions WHERE scope=?', (scope,)).fetchall():
        existing = c.execute('SELECT value FROM meta WHERE key=?', (SESSION_PREFIX + session['id'],)).fetchone()
        if existing is None:
            jobs = c.execute('SELECT t.snapshot FROM tasks t JOIN poe_text_jobs j ON t.id=j.task_id WHERE j.session_id=?',
                             (session['id'],)).fetchall()
            if any(json.loads(row['snapshot']).get('bot', {}).get('id') != DEFAULT_BOT for row in jobs):
                raise BridgeError('POE_TEXT_CHANNEL_BINDING_CHANGED')
            bind_session(c, session['id'], scope, DEFAULT_BOT)
        else:
            session_channel(c, session)
    c.execute('INSERT INTO meta(key,value) VALUES(?,?)', (key, '1'))


def session_channel(c, session):
    """Legacy sessions remain Nano; a candidate task must match its durable binding."""
    row = c.execute('SELECT value FROM meta WHERE key=?', (SESSION_PREFIX + session['id'],)).fetchone()
    if row is None:
        if c.execute('SELECT 1 FROM meta WHERE key=?', (SESSION_PREFIX + 'scope:' + session['scope'],)).fetchone():
            raise BridgeError('POE_TEXT_CHANNEL_BINDING_CHANGED')
        return channel(DEFAULT_BOT)
    try:
        value = json.loads(row['value'])
        item = channel(value['bot']['id'])
        if (set(value) != {'scope', 'bot'} or value['scope'] != session['scope']
                or value['bot'] != item.snapshot()):
            raise ValueError()
        return item
    except (ValueError, TypeError, KeyError):
        raise BridgeError('POE_TEXT_CHANNEL_BINDING_CHANGED') from None


def valid_text_url(url, bot_id=DEFAULT_BOT):
    return type(url) is str and (url == channel(bot_id).entry_url
        or re.fullmatch(r'https://poe\.com/chat/[a-zA-Z0-9]{8,64}', url) is not None)
