"""Pure synthetic request bytes shared by Python and JavaScript checks."""
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from bridge.domain import Scope
from bridge.poe_video_request import build_video_request,ENTRY_URL
from bridge.poe_video_service import GENERATION
from bridge.poe_video_wire import frozen_request_json


def specimen(budget=None,question='请生成一段纯虚构测试视频。'):
    scope=Scope('cli_synthetic','tenant_synthetic','ou_synthetic','oc_synthetic')
    reference={'app_id':scope.app_id,'tenant_key':scope.tenant_key,'user_id':scope.user_id,'reply_chat_id':scope.chat_id,
        'source_message_id':'om_synthetic','scope':scope.key(),'task_id':'1'*32,'session_id':'2'*32,'snapshot_sha256':'9'*64}
    request=build_video_request(reference,question,declared_budget_points=budget)
    return {'state':'CLAIMED','request':request,'request_json':frozen_request_json(request),'generation':dict(GENERATION),
        'target_url':ENTRY_URL,'tab_id':17,'document_id':'synthetic-document','deadline_ms':200000,'video_submission_allowed':False}


if __name__=='__main__':
    print(json.dumps([specimen(budget) for budget in (None,10,10.0,.25,1e-6,-0.0,9007199254740991)],ensure_ascii=False))
