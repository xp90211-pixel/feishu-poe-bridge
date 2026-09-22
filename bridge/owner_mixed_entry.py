"""Explicit sequential mixed entry; no automatic renewal or gateway switching."""
from contextlib import closing
import json
from pathlib import Path

from .attachment_acceptance import load_case
from .attachment_repository import require
from .domain import BridgeError, Catalog
from .owner_mixed import active_tasks, MODE, mixed_case_profile
from .owner_text_gateway7 import OwnerTextGatewayStore7, existing_text_context
from .poe_test import fingerprint


def prepared_mixed(root):
    root=Path(root)
    store=OwnerTextGatewayStore7(root/'.local/state.sqlite3')
    with closing(store._open('ro')) as c:
        policy,owner,grant=existing_text_context(store,c)
        case,checksum=load_case(root)
        mixed_case_profile(case)
        require(case['scope']==policy['scope'] and case['grant_id']==policy['grant_id']
            and case['policy_sha256']==fingerprint(policy), 'MIXED_CASE_CHANGED')
        pending=active_tasks(c)
        require(grant['used']<grant['max_messages'] or pending, 'POE_TEXT_MESSAGE_LIMIT_REACHED')
        return store,policy,owner,dict(grant),case,checksum


def _card_preflight(root, policy):
    from .card_gateway_entry import status
    require(policy['v'] == 1, 'POE_MULTI_TEXT_CARDS_UNAVAILABLE')
    return status(root)


def mixed_status(root, *, enable_cards=False):
    try:
        require(type(enable_cards) is bool, 'CARD_GATEWAY_FLAG_INVALID')
        store,policy,_,grant,case,checksum=prepared_mixed(root)
        cards = _card_preflight(root, policy) if enable_cards else None
        from .attachment_followup import current_enabled
        with closing(store._open('ro')) as c:
            followup = current_enabled(c,root,policy)
        result = {'ok':True,'code':'MIXED_OWNER_PREPARED','mode':MODE,'case_id':case['case_id'],
            'case_sha256':checksum,'max_case_questions':1,'max_messages':grant['max_messages'],
            'used_messages':grant['used'],'remaining_messages':grant['max_messages']-grant['used'],
            'expires_at':min(case['expires_at'],policy['expires_at']), 'gateway_started':False,'poe_send_enabled':False,
            'sequential_executors':True,'attachment_topic_text_followup':followup,
            'attachment_file_profile':mixed_case_profile(case)}
        if enable_cards:
            result.update(settings_cards_enabled=True, card_storage=cards)
        return result
    except BridgeError as error:return {'ok':False,'code':error.code,'poe_send_enabled':False}


def run_mixed(root, *, enable_cards=False):
    from .config import load_config
    from .feishu import FeishuTransport,require_sdk
    from .feishu_files import FeishuResourceSource
    from .attachment_runtime import AttachmentPreviewRuntime
    from .attachment_sdk_session import AttachmentSdkSession
    root=Path(root)
    require(type(enable_cards) is bool, 'CARD_GATEWAY_FLAG_INVALID')
    store,policy,owner,_,case,_=prepared_mixed(root)
    if enable_cards:
        _card_preflight(root, policy)  # No Secret/client/SDK work on missing card storage.
    config=load_config(root)
    require(config.app_id==owner['app_id'] and config.tenant_key==owner['tenant_key'] and config.allowed==[owner],
        'MIXED_OWNER_CHANGED')
    catalog=Catalog(json.loads((root/'config/bots.example.json').read_text(encoding='utf-8')))
    sdk=require_sdk()
    from lark_oapi.core.log import logger
    previous=logger.disabled;logger.disabled=True
    try:
        client=sdk.Client.builder().app_id(config.app_id).app_secret(config.app_secret).timeout(10).log_level(sdk.LogLevel.ERROR).build()
        source=FeishuResourceSource(client,profile=mixed_case_profile(case))
        if enable_cards:
            from .card_gateway_runtime import CardMixedOwnerRuntime
            runtime=CardMixedOwnerRuntime(store,catalog,config,FeishuTransport(client),
                resource_source=source,card_callbacks=True)
        else:
            runtime=AttachmentPreviewRuntime(store,catalog,config,FeishuTransport(client),
                resource_source=source,owner_mixed=True)
        def factory(sdk,handler):return sdk.ws.Client(config.app_id,config.app_secret,event_handler=handler,log_level=sdk.LogLevel.ERROR)
        with AttachmentSdkSession(runtime,client_factory=factory) as session:
            print('MIXED_OWNER_CARDS_READY' if enable_cards else 'MIXED_OWNER_READY',flush=True)
            try:
                while not session.wait_closed(.25):pass
            except KeyboardInterrupt:pass
        require(runtime.wait_closed(5),'MIXED_SHUTDOWN_PENDING')
        require(runtime.status['state']==session.status['state']=='CLOSED','MIXED_RUNTIME_FAILED')
    finally:logger.disabled=previous
