from pathlib import Path
import argparse
import json
import sys
import tempfile
from .domain import Scope, Incoming, Catalog, BridgeError
from .service import Service, work_once
from .store import Store

ROOT = Path(__file__).resolve().parent.parent

def demo():
    bots = Catalog(json.loads((ROOT/'config/bots.example.json').read_text(encoding='utf-8')))
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp)/'demo.sqlite3')
        allowed = [{'app_id':'demo-app','tenant_key':'demo-tenant','user_id':x} for x in ('alice','bob')]
        service = Service(store,bots,allowed)
        alice = Scope('demo-app','demo-tenant','alice','chat-alice')
        bob = Scope('demo-app','demo-tenant','bob','chat-bob')
        a = service.handle(Incoming(alice,'a-1','你好，测试甲的独立对话。'))
        service.handle(Incoming(bob,'b-1','/bot mock-b'))
        b = service.handle(Incoming(bob,'b-2','你好，测试乙的独立对话。'))
        duplicate = service.handle(Incoming(alice,'a-1','你好，测试甲的独立对话。'))
        assert duplicate['duplicate'] and duplicate['task_id'] == a['task_id']
        while work_once(store):
            pass
        for task in (a,b):
            row = store.task(task['task_id']); snap = json.loads(row['snapshot'])
            print(json.dumps({'user':snap['user_id'],'reply_chat':snap['reply_chat_id'],
                              'bot':snap['bot']['id'],'state':row['state'],'result':row['result']},ensure_ascii=False))
        print('PASS: two isolated mock users, immutable routing, duplicate event suppressed. NO Poe requests.')

def main():
    parser = argparse.ArgumentParser(description='Feishu-Poe bridge development starter')
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('demo', 'attachment-demo', 'doctor', 'native-host', 'attachment-acceptance-status', 'feishu-attachment-acceptance',
                 'schema7-text-status', 'feishu-schema7-text'):
        sub.add_parser(name)
    for name in ('mixed-owner-status', 'feishu-owner-mixed'):
        mixed = sub.add_parser(name)
        mixed.add_argument('--enable-cards', action='store_true', help='显式启用本人Nano设置卡片；须已初始化卡片存储')
    feishu = sub.add_parser('feishu')
    feishu.add_argument('--executor', choices=('daily', 'local_mock', 'browser_mock', 'browser_poe', 'browser_text'), default='daily')
    feishu.add_argument('--attachment-drafts', action='store_true', help='仅启用本人 TXT 附件本机草稿，不上传 Poe')
    migration = sub.add_parser('attachment-migration', help='只读预检或在明确授权后备份并迁移 schema7；不启用服务')
    migration_actions = migration.add_subparsers(dest='migration_action', required=True)
    migration_actions.add_parser('plan')
    migration_apply = migration_actions.add_parser('apply')
    migration_apply.add_argument('--plan-id', required=True)
    migration_apply.add_argument('--confirm-schema7-migration', action='store_true')
    initialization=sub.add_parser('initialize-attachment-policy',aliases=['initialize-text-policy'],help='仅把已批准的本机授权登记到schema7；不续期或启动服务')
    initialization.add_argument('--confirm-policy-initialization',action='store_true')
    authorize = sub.add_parser('authorize-text',help='仅在本人明确同意真实 Poe 发送次数后授权')
    authorize.add_argument('--max-messages',type=int,default=20)
    authorize.add_argument('--candidate-bot', action='append', dest='candidate_bot_ids',
                           help='精确候选入口ID；可重复。本次新授权显式启用合成文字验收，未声称实机通过。')
    duration = authorize.add_mutually_exclusive_group()
    duration.add_argument('--hours',type=int,help='1至24小时；不指定时为24小时')
    duration.add_argument('--minutes',type=int,help='5至60分钟的短期授权；不能与--hours同时使用')
    authorize.add_argument('--confirm-owner-text-spend',action='store_true')
    authorize.add_argument('--renew',action='store_true')
    authorize.add_argument('--check',action='store_true',help='只读检查能否创建授权；不读取凭据、不创建额度')
    text_status_parser = sub.add_parser('text-status',help='只读核对本人文字授权和已用次数')
    text_status_parser.add_argument('--require-ready',action='store_true')
    answer_review = sub.add_parser('reconcile-text-answer',help='核对已暂停任务的网页回答；只写原路由出站，不向 Poe 重发')
    answer_review.add_argument('--task-id',required=True)
    answer_review.add_argument('--proof',required=True)
    answer_review.add_argument('--confirm-observed-answer',action='store_true')
    answer_review.add_argument('--schema7',action='store_true',help='显式核对现有schema7中的文字任务；不迁移或处理附件任务')
    answer_review.add_argument('--native-interrupted',action='store_true',help='仅核对schema7 Native中断后的已提交追问；要求原问题ID不变')
    review = sub.add_parser('review', help='本机人工核对；不重发任务或消息')
    actions = review.add_subparsers(dest='review_action', required=True)
    actions.add_parser('list')
    actions.add_parser('reconcile')
    for kind, decisions in (('task', ['close-without-retry']), ('delivery', ['confirmed-sent', 'close-without-resend'])):
        action = actions.add_parser('resolve-' + kind)
        action.add_argument('id')
        action.add_argument('--decision', choices=decisions, required=True)
        if kind == 'task':
            action.add_argument('--schema7-text', action='store_true',
                                help='显式关闭现有schema7文字待核对任务；保留未知提交及次数，不处理附件')
    args = parser.parse_args()
    if args.command == 'demo':
        demo()
    elif args.command == 'mixed-owner-status':
        from .owner_mixed_entry import mixed_status
        result=mixed_status(ROOT, enable_cards=args.enable_cards)
        print(json.dumps(result,ensure_ascii=False,indent=2))
        return 0 if result['ok'] else 2
    elif args.command == 'feishu-owner-mixed':
        from .owner_mixed_entry import run_mixed
        run_mixed(ROOT, enable_cards=args.enable_cards)
    elif args.command == 'attachment-demo':
        from .attachment_demo import demo as attachment_demo
        attachment_demo()
    elif args.command == 'doctor':
        from .operations import doctor
        print(json.dumps(doctor(ROOT), ensure_ascii=False, indent=2))
    elif args.command == 'feishu':
        if args.executor=='daily':
            if args.attachment_drafts:raise BridgeError('DAILY_LEGACY_OPTION_REJECTED')
            from .daily_entry import main as daily_main
            return daily_main(['run'])
        else:
            from .feishu import run
            run(ROOT, executor=args.executor, attachment_drafts=args.attachment_drafts)
    elif args.command in ('initialize-attachment-policy', 'initialize-text-policy'):
        from .attachment_acceptance_policy import initialize_policy
        print(json.dumps(initialize_policy(ROOT,confirmed=args.confirm_policy_initialization),ensure_ascii=False,indent=2))
    elif args.command == 'attachment-acceptance-status':
        from .attachment_acceptance_entry import acceptance_status
        result=acceptance_status(ROOT)
        print(json.dumps(result,ensure_ascii=False,indent=2))
        return 0 if result['ok'] else 2
    elif args.command == 'feishu-attachment-acceptance':
        from .attachment_acceptance_entry import run_acceptance
        run_acceptance(ROOT)
    elif args.command == 'schema7-text-status':
        from .owner_text_entry7 import owner_text_status7
        result = owner_text_status7(ROOT)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result['ok'] else 2
    elif args.command == 'feishu-schema7-text':
        from .owner_text_entry7 import run_text7
        run_text7(ROOT)
    elif args.command == 'attachment-migration':
        from .attachment_migration_command import migration_plan, apply_migration
        result = migration_plan(ROOT) if args.migration_action == 'plan' else apply_migration(
            ROOT, args.plan_id, confirmed=args.confirm_schema7_migration)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.command == 'authorize-text':
        from .poe_text import authorize_text, text_authorization_preflight
        if args.check:
            result = text_authorization_preflight(ROOT,args.max_messages,args.hours,minutes=args.minutes,renew=args.renew,candidate_bot_ids=args.candidate_bot_ids)
            print(json.dumps(result,ensure_ascii=False,indent=2))
            return 0 if result['ok'] else 2
        print(json.dumps(authorize_text(ROOT,args.max_messages,args.hours,minutes=args.minutes,confirmed=args.confirm_owner_text_spend,renew=args.renew,candidate_bot_ids=args.candidate_bot_ids),ensure_ascii=False,indent=2))
    elif args.command == 'text-status':
        from .poe_text import text_status
        result = text_status(ROOT)
        print(json.dumps(result,ensure_ascii=False,indent=2))
        return 2 if args.require_ready and not result['ok'] else 0
    elif args.command == 'reconcile-text-answer':
        from .poe_text_review import reconcile_text_answer
        print(json.dumps(reconcile_text_answer(ROOT,args.task_id,args.proof,
            confirmed=args.confirm_observed_answer,schema7=args.schema7,
            native_interrupted=args.native_interrupted),ensure_ascii=False,indent=2))
    elif args.command == 'review':
        from .operations import review_list, reconcile
        if args.review_action == 'list':
            result = review_list(ROOT)
        elif args.review_action == 'reconcile':
            result = reconcile(ROOT)
        elif args.review_action == 'resolve-task' and args.schema7_text:
            from .owner_text_close7 import close_text_review7
            result = close_text_review7(ROOT, args.id, decision=args.decision)
        else:
            result = reconcile(ROOT, args.review_action.removeprefix('resolve-'), args.id, args.decision)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        from .native_host import main as host
        return host()

if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    try:
        raise SystemExit(main())
    except BridgeError as exc:
        print(exc.code,file=sys.stderr)
        raise SystemExit(2)
