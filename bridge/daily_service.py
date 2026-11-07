"""Formal private-topic intake and frozen configuration; no acceptance grants."""
import hmac
import json
import re
import secrets
import sqlite3
import time
import uuid
from dataclasses import replace

from .config import valid_identifier
from .domain import BridgeError, Scope
from .daily_store import DailyStore, encoded, require, has_bot_route
from .daily_model_support import is_image
from .daily_catalog import model_option_label, parameter_value_supported
from .daily_video_results import is_video


def plain(value):
    return {'tag':'plain_text', 'content':value}


def info(value):
    return {'tag':'div', 'text':plain(value)}


class DailyService:
    def __init__(self, store, catalog, *, app_id, tenant_key, admission=None):
        require(valid_identifier(app_id) and valid_identifier(tenant_key), 'DAILY_ACCESS_INVALID')
        self.store, self.catalog = store, catalog
        self.app_id, self.tenant_key = app_id, tenant_key
        self.admission = admission

    def admit(self, c, topic):
        if self.admission:
            self.admission(c,topic)

    def authorize(self, scope):
        # The official SDK only delivers events for the installed application.
        # Scope is the actual sender; there is deliberately no owner substitution.
        require(isinstance(scope, Scope) and scope.app_id == self.app_id and scope.tenant_key == self.tenant_key
                and all(valid_identifier(x) for x in scope.__dict__.values()), 'DAILY_ACCESS_DENIED')

    def initial_config(self, c, scope):
        row = c.execute('SELECT model,parameters FROM daily_defaults WHERE scope=?', (scope,)).fetchone()
        if row:
            try:
                model, values = self.catalog.get(row['model']), json.loads(row['parameters'])
                self.catalog.validate(model['id'], values)
                return model, values
            except (BridgeError,ValueError,TypeError):
                try:
                    model=self.catalog.get(row['model'])
                except BridgeError:
                    model=self.catalog.default()
                model['configuration_notice']='原个人默认配置已不可用，请重新选择并确认本次新话题配置。'
                return model,self.catalog.defaults(model['id'])
        model = self.catalog.default()
        return model, self.catalog.defaults(model['id'])

    def configuration_current(self, model):
        if model.get('configuration_notice'):
            return False
        try:
            current = self.catalog.get(model['id'])
        except BridgeError:
            return False
        return all(model.get(key) == current.get(key)
                   for key in ('id', 'url', 'profile', 'parameters', 'label'))

    def handle(self, msg):
        self.authorize(msg.scope)
        with self.store.transaction() as c:
            old = c.execute('SELECT scope,receipt FROM inbound WHERE app_id=? AND message_id=?',
                            (msg.scope.app_id, msg.message_id)).fetchone()
            if old:
                require(old['scope'] == msg.scope.key(), 'MESSAGE_SCOPE_MISMATCH')
                return {**json.loads(old['receipt']), 'duplicate':True}
            c.execute('SAVEPOINT daily_event')
            try:
                result, sid = self._act(c, msg)
                c.execute('RELEASE daily_event')
            except BridgeError as error:
                c.execute('ROLLBACK TO daily_event')
                c.execute('RELEASE daily_event')
                target = {'id':None, 'scope':msg.scope.key(), 'chat_id':msg.scope.chat_id,
                          'root_id':msg.root_id, 'anchor_id':msg.message_id, 'thread_id':msg.thread_id}
                explanation={'DAILY_POE_LOGIN_NOT_READY':'Poe 登录尚未确认，暂未接收这条问题或附件；原排队任务保留。请等待主机完成登录恢复后再发送。',
                             'QUESTION_CONTROL_UNSUPPORTED':'正文含网页不支持的控制字符，本条未加入；已有问题和附件保留。请清除控制字符后重新发送。',
                             'DAILY_IMAGE_REPLY_REQUIRED':'无法确定要回传哪次图片结果。请在原话题发送“发送原图 ”，空格后粘贴已收到的完整原图链接；不会重新生成。',
                             'DAILY_IMAGE_REFERENCE_INVALID':'请在“发送原图 ”后仅粘贴一条已收到的完整原图链接，不附加其他文字或网址。',
                             'DAILY_IMAGE_REFERENCE_UNVERIFIED':'该链接未对应本话题中你已收到的图片结果。请从原结果消息复制完整原图链接。',
                             'DAILY_IMAGE_REFERENCE_AMBIGUOUS':'该链接对应多个已回传结果，无法确定原题。本次未读取或上传，请核对原结果。',
                             'DAILY_IMAGE_REFERENCE_MISMATCH':'当前回复目标与所附原图链接不是同一条结果，本次未读取或上传。',
                             'FILE_COUNT_REJECTED':'本题最多5份，已有文件保留；这份文件未加入。',
                             'FILE_SIZE_REJECTED':'每份最多30MB（30,000,000字节），该文件未加入；已有文件保留。',
                             'FEISHU_POST_UNSUPPORTED':'这条富文本含尚不能完整读取的节点或字段，整条消息未加入。已有问题和文件保留；可改用普通文字并分别发送文件。',
                             'FEISHU_POST_ALTERNATE_MISMATCH':'这条消息的两份正文表示不一致，整条消息未加入，已有问题和文件保留。',
                             'FEISHU_POST_LINK_MISMATCH':'链接显示文字与实际地址不同，无法确认原图引用，本条未执行。请粘贴已收到的完整原图链接。',
                             'FEISHU_POST_RESOURCE_AMBIGUOUS':'这条消息在正文和附件列表中重复引用了同一资源，无法确认数量，整条消息未加入。',
                             'DAILY_POST_COMMAND_UNSUPPORTED':'富文本不会执行命令。请将命令单独作为普通文字发送；本条未加入。',
                             'POE_BOT_MENTION_UNSUPPORTED':'本话题模型已固定，正文不能使用 @机器人 切换模型。请在新话题配置中选择模型；若只是展示提及示例，请自行改用全角＠。本条未加入，已有文件和问题保留。'}
                text=(explanation[error.code]+'\n'+error.code if error.code in explanation
                      else '未执行：'+error.code+'。')
                self.store.emit_daily(c, 'error:' + msg.scope.app_id + ':' + msg.message_id, target,
                                      text, reply_to=msg.message_id)
                result, sid = {'ok':False, 'code':error.code}, None
            c.execute('INSERT INTO inbound VALUES(?,?,?,?)', (msg.scope.app_id, msg.message_id, msg.scope.key(), encoded(result)))
            c.execute('INSERT INTO daily_messages VALUES(?,?,?,?,?,?)',
                      (msg.scope.app_id, msg.message_id, msg.scope.key(), sid, 'IN', encoded(result)))
            return result

    def _act(self, c, msg):
        if msg.input_error:
            raise BridgeError(msg.input_error)
        require(msg.kind in ('text', 'post', 'file', 'image', 'audio', 'media'), 'MESSAGE_TYPE_UNSUPPORTED')
        if msg.kind in ('text','post'):
            from .daily_question import normalize_question
            msg=replace(msg,text=normalize_question(msg.text))
        topic = self.store.route(c, msg)
        command = msg.text.strip() if msg.kind in ('text', 'post') else ''
        require(msg.kind != 'post' or not command.startswith('/'), 'DAILY_POST_COMMAND_UNSUPPORTED')
        from .daily_image_results import original_reply_command, original_reply_reference, request_original
        image_reference = original_reply_reference(command)
        if msg.kind in ('text','post') and (image_reference is not None or original_reply_command(command)):
            require(not msg.file_references and msg.file_reference is None, 'DAILY_IMAGE_COMMAND_ATTACHMENTS_REJECTED')
            result = request_original(c, self.store, msg, topic, source_url=image_reference)
            self.issue_card(c, topic)
            return result, topic['id']
        if command.startswith('/cancel '):
            tid = command.split(' ', 1)[1].strip()
            task = c.execute('SELECT t.*,j.batch_id FROM tasks t JOIN daily_jobs j ON j.task_id=t.id '
                             'WHERE t.id=? AND t.scope=?', (tid, msg.scope.key())).fetchone()
            require(task is not None, 'TASK_ACCESS_DENIED')
            if task['state'] == 'RUNNING':
                from .daily_answer_wait import cancel
                cancel(c,tid,msg.scope.key())
                sid=c.execute('SELECT session_id FROM daily_jobs WHERE task_id=?',(tid,)).fetchone()[0]
                original=self.store.topic(c,sid,msg.scope.key())
                self.store.emit_daily(c,'cancelled:'+tid,original,
                    '已停止本机等待本题结果。请求可能已提交，Poe可能继续生成；不会重发，本话题保留供核对。')
                return {'ok':True,'code':'DAILY_RESULT_CANCELLED'},sid
            require(task['state'] == 'QUEUED', 'TASK_ALREADY_STARTED_REVIEW_REQUIRED')
            self.store.cancel_queued(c, tid, msg.scope.key())
            c.execute("UPDATE daily_batches SET state='CANCELLED' WHERE id=?", (task['batch_id'],))
            sid=c.execute('SELECT session_id FROM daily_jobs WHERE task_id=?',(tid,)).fetchone()[0]
            original=self.store.topic(c,sid,msg.scope.key())
            self.store.emit_daily(c,'cancelled:'+tid,original,'已取消这条排队问题，未调用Poe。')
            return {'ok':True, 'code':'TASK_CANCELLED'}, topic['id'] if topic else None
        if command == '/new':
            require(not topic or topic['state'] != 'DRAFT', 'FINISH_OR_CANCEL_DRAFT_FIRST')
            require(c.execute('SELECT 1 FROM daily_pending_drafts WHERE scope=?',(msg.scope.key(),)).fetchone() is None,
                    'FINISH_OR_CANCEL_DRAFT_FIRST')
            model, params = self.initial_config(c, msg.scope.key())
            topic = self.store.create_draft(c, msg, model, params)
            self.issue_card(c, topic)
            return {'ok':True, 'code':'TOPIC_DRAFT_READY', 'session_id':topic['id']}, topic['id']
        if topic is None:
            model, params = self.initial_config(c, msg.scope.key())
            topic = self.store.create_draft(c, msg, model, params)
        if command in ('/settings', '/status', '/help'):
            self.issue_card(c, topic)
            return {'ok':True, 'code':'TOPIC_STATUS', 'session_id':topic['id']}, topic['id']
        require(not command.startswith('/set ') and not command.startswith('/bot '), 'USE_NEW_TOPIC_CONFIGURATION_CARD')
        require(topic['state'] in ('DRAFT', 'ACTIVE'), 'TOPIC_PAUSED_REVIEW_REQUIRED')
        batch = self.store.batch(c, topic, msg.message_id)
        if command == '/files clear' or command.startswith('/files remove '):
            file_id = command.removeprefix('/files remove ').strip()
            sql = "UPDATE daily_files SET state='REMOVED' WHERE batch_id=? AND state NOT IN ('REMOVED','DOWNLOADING')"
            args = [batch['id']]
            if command != '/files clear':
                sql += ' AND id=?'
                args.append(file_id)
            require(not c.execute("SELECT 1 FROM daily_files WHERE batch_id=? AND state='DOWNLOADING'", (batch['id'],)).fetchone(),
                    'FILE_DOWNLOAD_IN_PROGRESS')
            c.execute(sql, args)
            topic = self.changed(c, topic)
            self.issue_card(c, topic)
            return {'ok':True, 'code':'FILES_UPDATED'}, topic['id']
        self.admit(c,topic)
        if msg.kind == 'post' and msg.file_references:
            return self._post_files(c, msg, topic, batch)
        if msg.kind not in ('text', 'post'):
            ref = msg.file_reference
            require(ref is not None, 'FILE_REFERENCE_REQUIRED')
            count = c.execute("SELECT COUNT(*) FROM daily_files WHERE batch_id=? AND state!='REMOVED'", (batch['id'],)).fetchone()[0]
            require(count < 5, 'FILE_COUNT_REJECTED')
            require(ref.expected_bytes is None or 0 <= ref.expected_bytes <= 30_000_000, 'FILE_SIZE_REJECTED')
            fid = uuid.uuid4().hex
            c.execute('INSERT INTO daily_files(id,batch_id,app_id,source_message_id,resource_key,resource_type,name,mime,declared_size,state,created) '
                      "VALUES(?,?,?,?,?,?,?,?,?,'PENDING',?)", (fid, batch['id'], msg.scope.app_id, msg.message_id,
                        ref.file_key, 'image' if msg.kind == 'image' else 'file', ref.name, 'application/octet-stream', ref.expected_bytes, time.time()))
            c.execute('UPDATE daily_batches SET requires_confirmation=1 WHERE id=?', (batch['id'],))
            topic = self.changed(c, topic)
            self.issue_card(c, topic)
            return {'ok':True, 'code':'FILE_RECEIVED', 'file_id':fid, 'session_id':topic['id']}, topic['id']
        require(command and not command.startswith('/'), 'QUESTION_REQUIRED')
        self._append_question(c, batch, msg.text)
        has_files = c.execute("SELECT 1 FROM daily_files WHERE batch_id=? AND state!='REMOVED'", (batch['id'],)).fetchone()
        if topic['state'] == 'ACTIVE' and not has_files and not batch['requires_confirmation']:
            tid = self.store.queue(c, topic, batch)
            self.issue_card(c,topic)
            return {'ok':True, 'code':'QUEUED', 'task_id':tid, 'session_id':topic['id']}, topic['id']
        topic = self.changed(c, topic)
        self.issue_card(c, topic)
        return {'ok':True, 'code':'DRAFT_SAVED', 'session_id':topic['id']}, topic['id']

    @staticmethod
    def _append_question(c, batch, text):
        from .daily_question import normalize_question
        text=normalize_question(text)
        require(not has_bot_route(text), 'POE_BOT_MENTION_UNSUPPORTED')
        question = (batch['question'] + '\n' + text).strip() if batch['question'] else text
        question=normalize_question(question)
        c.execute('UPDATE daily_batches SET question=? WHERE id=?', (question, batch['id']))
        batch['question'] = question

    def _post_files(self, c, msg, topic, batch):
        """One authenticated message, one ordered batch, one explicit submit."""
        from .daily_post import PostResource
        require(type(msg.file_references) is tuple and all(isinstance(x, PostResource) for x in msg.file_references),
                'FEISHU_FILE_INVALID')
        if msg.text.strip():
            self._append_question(c, batch, msg.text)
        count = c.execute("SELECT COUNT(*) FROM daily_files WHERE batch_id=? AND state!='REMOVED'", (batch['id'],)).fetchone()[0]
        accepted, errors = [], []
        for position, resource in enumerate(msg.file_references):
            ref = resource.reference
            code = resource.error_code or ('FILE_COUNT_REJECTED' if count >= 5 else None)
            if code:
                errors.append({'source_message_id':msg.message_id, 'source_index':position, 'name':ref.name, 'code':code})
                continue
            fid = uuid.uuid4().hex
            c.execute('INSERT INTO daily_files(id,batch_id,app_id,source_message_id,source_index,resource_key,resource_type,name,mime,declared_size,state,created) '
                      "VALUES(?,?,?,?,?,?,?,?,?,?,'PENDING',?)", (fid,batch['id'],msg.scope.app_id,msg.message_id,position,
                        ref.file_key,resource.resource_type,ref.name,'application/octet-stream',ref.expected_bytes,time.time()))
            accepted.append(fid)
            count += 1
        previous = json.loads(batch['intake_errors'])
        c.execute('UPDATE daily_batches SET requires_confirmation=1,intake_errors=? WHERE id=?',
                  (encoded(previous + errors), batch['id']))
        if errors:
            lines = [f"第{x['source_index']+1}份 {x['name'][:80]}：{x['code']}" for x in errors]
            for offset in range(0, len(lines), 20):
                self.store.emit_daily(c, 'post-files-rejected:'+msg.scope.app_id+':'+msg.message_id+':'+str(offset), topic,
                    '以下附件未加入；问题及其他已接收文件保留，请核对批次卡后确认提交。\n'+'\n'.join(lines[offset:offset+20]),reply_to=msg.message_id)
        self.issue_card(c, self.changed(c, topic))
        return {'ok':True,'code':'POST_PARTIALLY_RECEIVED' if errors else 'POST_RECEIVED',
                'file_ids':accepted,'rejections':errors,'session_id':topic['id'],
                'source_message_type':'post','resource_count':len(msg.file_references)}, topic['id']

    def changed(self, c, topic):
        c.execute('UPDATE daily_sessions SET revision=revision+1 WHERE id=?', (topic['id'],))
        return self.store.topic(c, topic['id'], topic['scope'])

    def issue_card(self, c, topic):
        if topic['state']=='DRAFT' and is_image({'model':json.loads(topic['model'])}):
            # An empty image draft still needs its own batch-scoped choice;
            # this never changes the topic's frozen model/default parameters.
            self.store.batch(c,topic,topic['anchor_id'])
        existing=c.execute("SELECT * FROM daily_cards WHERE session_id=? AND state='OPEN' ORDER BY rowid DESC LIMIT 1",
                           (topic['id'],)).fetchone()
        if existing:
            card={**dict(existing),'revision':topic['revision'],'nonce':secrets.token_hex(24)}
            pending=c.execute("SELECT o.id,o.state FROM outbox o JOIN daily_outbox d ON d.id=o.id WHERE d.purpose=?",
                              ('card:'+card['id'],)).fetchone()
            if card['message_id'] or pending and pending['state']=='PENDING':
                c.execute('UPDATE daily_cards SET revision=?,nonce=? WHERE id=?',(card['revision'],card['nonce'],card['id']))
                data=self.render(c,topic,card)
                if card['message_id']:
                    self.store.emit_daily(c,'refresh-card:'+card['nonce'],topic,data,msg_type='interactive',
                        purpose='update_card:'+card['id'],reply_to=card['message_id'])
                else:
                    c.execute('UPDATE outbox SET content=? WHERE id=?',(encoded(data),pending['id']))
                return card
            # Its first send is already in flight. It cannot safely be mutated;
            # retire it and replace its controls when its receipt arrives.
            c.execute("UPDATE daily_cards SET state='SUPERSEDED' WHERE id=?",(card['id'],))
        card_id = uuid.uuid4().hex
        card = {'id':card_id, 'scope':topic['scope'], 'session_id':topic['id'], 'revision':topic['revision'],
                'nonce':secrets.token_hex(24), 'message_id':None, 'state':'OPEN', 'created':time.time()}
        c.execute('INSERT INTO daily_cards VALUES(?,?,?,?,?,?,?,?)', tuple(card[k] for k in (
            'id','session_id','scope','revision','nonce','message_id','state','created')))
        self.store.emit_daily(c, 'card:' + card_id, topic, self.render(c, topic, card),
                              purpose='card:' + card_id, msg_type='interactive')
        return card

    def render(self, c, topic, card):
        value = {'daily_v':1, 'card_id':card['id'], 'nonce':card['nonce']}
        def button(label, action, *, primary=False, **extra):
            return {'tag':'button', 'text':plain(label), 'type':'primary' if primary else 'default',
                    'value':{**value, 'action':action, **extra}}
        model, params = json.loads(topic['model']), json.loads(topic['parameters'])
        # Card visibility follows the current catalog; old execution snapshots
        # retain their frozen settings, including previously enabled reasoning.
        display_specs = self.catalog.entries.get(model['id'], model)['parameters']
        def parameter_visible(name):
            return not display_specs.get(name, {}).get('hidden')
        batch = c.execute("SELECT * FROM daily_batches WHERE session_id=? AND (state='OPEN' OR (?='START_CANCELLED' AND state='RETAINED'))",
                          (topic['id'],topic['state'])).fetchone()
        files = (c.execute("SELECT * FROM daily_files WHERE batch_id=? AND state!='REMOVED' ORDER BY rowid",
                           (batch['id'],)).fetchall() if batch else [])
        from .daily_status import execution_notice
        elements = [info('模型：' + model['id']),info('生成此卡片时：'+execution_notice(c))]
        labels={'web_search':'联网搜索','verbosity':'回答详细程度','reasoning_effort':'推理强度',
                'thinking_level':'思考级别','show_reasoning':'在Poe网页显示思考',
                'task':'生成方式','resolution':'分辨率','aspect_ratio':'画面比例','quality':'图片质量','complexity':'复杂度',
                'duration':'视频时长','generate_audio':'生成音频', 'draft':'草稿模式',
                'custom':'自定义时长','format':'输出格式','seed':'种子','negative':'负面提示词'}
        values={False:'关闭',True:'开启','none':'无','minimal':'最低','low':'低','medium':'中','high':'高','xhigh':'极高','max':'最大',
                'Auto':'自动','auto':'自动','Use references':'使用参考图片','360p':'360p','720p':'720p','1080p':'1080p','4K':'4K','16:9':'16:9','9:16':'9:16',
                '480p':'480p','21:9':'21:9','4:3':'4:3','1:1':'1:1','3:4':'3:4',
                'Text-to-Video':'文字生成视频','First Frame':'图片作为首帧','First + Last Frame':'图片作为首尾帧',
                'Multimodal Reference':'多模态参考',
                'First and last frame (2 images)':'图片首帧或首尾帧','Extend scene':'延长上传的视频',
                'off':'关闭','draft':'480p草稿','final':'完成本话题草稿（1080p）','mp4':'MP4','mov':'MOV',
                **{str(seconds):str(seconds)+'秒' for seconds in range(4,31)},
                '1024x1024':'正方形（1:1）','1536x1024':'横向（3:2）','1024x1536':'纵向（2:3）'}
        def display_parameter(name, value, parameter_model=None):
            if (parameter_model or model)['parameters'].get(name, {}).get('type') == 'text':
                return value if value else ('留空，随机' if name == 'seed' else '留空')
            return values.get(value, str(value))
        seedance_lookup=(model['id']=='Seedance-2.5-EL' and params.get('draft')=='draft'
                         and topic['state'] in ('DRAFT','ACTIVE'))
        selection=None
        lookup_in_configuration=False
        current_draft_offer=None
        if seedance_lookup:
            from .daily_seedance_drafts import FORM_FIELD,lookup_selection,draft_offer
            selection=lookup_selection(c,topic,card)
            if topic['state']=='ACTIVE' and not (selection and selection['draft_id']):
                current_draft_offer=draft_offer(c,topic)
        def lookup_controls():
            lookup=button('查找我的草稿','seedance_lookup')
            lookup.update(name='lookup_seedance_draft',action_type='form_submit')
            controls=[{'tag':'input','name':FORM_FIELD,'label':plain('Draft ID（可选）'),
                'label_position':'top','required':False,
                'default_value':(selection['draft_id'] if selection and selection['draft_id']
                                 else current_draft_offer['draft_id'] if current_draft_offer else ''),
                'placeholder':plain('填写本人已生成并回传的草稿ID')},lookup]
            if selection and selection.get('source',{}).get('can_complete'):
                confirm=button('完成选中草稿（1080p，回原话题）','seedance_selected_final',
                    selection_id=selection['selection_id'],source_task_id=selection['source_task_id'])
                confirm.update(name='complete_selected_seedance_draft',action_type='form_submit')
                controls.append(confirm)
            elif current_draft_offer:
                confirm=button('完成本话题草稿（1080p）','seedance_final',
                    source_task_id=current_draft_offer['source_task_id'])
                confirm.update(name='complete_current_seedance_draft',action_type='form_submit')
                controls.append(confirm)
            return controls
        image_choice=None
        if is_image({'model':model}):
            elements.append(info('生成图片默认回传可用原图链接，请及时保存。本题可选择回传全部原图文件，确认发送后生效；下一题恢复默认。'
                                 '链接不可用时回传原文件；回执未知时暂停核对。'))
            if batch and topic['state'] in ('DRAFT','ACTIVE'):
                from .daily_image_results import batch_delivery
                delivery=batch_delivery(batch)
                elements.append(info('本题图片交付：'+('原图链接' if delivery=='link' else '全部原图文件')))
                image_choice=button('本次回传原图' if delivery=='link' else '本次改回链接',
                    'image_delivery',batch_id=batch['id'],delivery='file' if delivery=='link' else 'link')
                if topic['state']=='ACTIVE':
                    elements.append({'tag':'action','actions':[image_choice]})
        if topic['state'] == 'DRAFT':
            current = self.configuration_current(model)
            available = bool(self.catalog.entries.get(model['id'], {}).get('enabled'))
            if model.get('configuration_notice'):elements.append(info(model['configuration_notice']))
            if model.get('description_notice'):elements.append(info(model['description_notice']))
            selector = {'tag':'select_static', 'placeholder':plain('选择模型'),
                'options':[{'text':plain(model_option_label(m)), 'value':m['id']}
                    for m in self.catalog.entries.values() if m['enabled']], 'value':{**value, 'action':'model'}}
            if available:selector['initial_option'] = model['id']
            elements += [info('配置在“开始话题”后冻结。首条问题和文件会保留在本草稿。'),
                {'tag':'action', 'actions':[selector]}]
            if is_video({'model':model}):
                if files:
                    elements.append(info(f'此草稿有{len(files)}份参考附件，将随本题原样交给Poe。自动模式会根据文字与图片生成视频；'
                        '不支持的输入由Poe提示。可在下方移除这份文件或清空本题文件，问题和已保存参数会保留。'))
                elements.append(info('支持文字或参考图片生成视频。与其他成员共享Poe点数，每次生成按实际消耗扣点；'
                    '低分辨率也不代表费用封顶。开始后配置冻结；有附件时还需确认发送本题。'
                    '视频优先回传原下载链接，请及时保存，链接有效期由Poe决定；无法取得可用链接时才回传原文件。'
                    '桥接不限制输出大小，飞书平台可能拒收较大文件；拒收会保留原文件并暂停本话题，不重复生成。'))
            fields = []
            for name in model['parameters'] if current else ():
                spec=model['parameters'][name]
                if not parameter_visible(name):
                    continue
                if spec.get('type') == 'text':
                    field={'tag':'input', 'name':name, 'label':plain(labels[name]),
                        'label_position':'top', 'default_value':params[name], 'required':False,
                        'placeholder':plain('可留空，留空随机；填写整数' if name=='seed' else '可留空，填写希望避免的内容')}
                    if name=='negative':
                        field.update(input_type='multiline_text',rows=3,auto_resize=True)
                    fields.append(field)
                    continue
                fields.append({'tag':'select_static', 'name':name, 'placeholder':plain(labels[name]),
                    'initial_option':json.dumps(params[name]), 'options':[{'text':plain(labels[name]+'：'+display_parameter(name,x)), 'value':json.dumps(x)}
                        for x in spec['options'] if name!='draft' or x!='final']})
            start = button('开始话题', 'start', primary=True)
            if not current:
                if available:
                    elements.append(info('本模型设置已更新，请刷新本模型设置或重新选择模型后确认。问题和附件会保留。'))
                    elements.append({'tag':'action','actions':[button('刷新本模型设置','refresh_model')]})
                else:
                    elements.append(info('本模型已下架，请选择其他模型后确认。问题和附件会保留。'))
            elif fields:
                start.update(name='start_topic', action_type='form_submit')
                if model['profile']=='seedance-25-el-video-v2':
                    save=button('更新配置卡','save_parameters')
                    save.update(name='save_parameters',action_type='form_submit')
                    fields.append(save)
                if seedance_lookup:
                    fields.extend(lookup_controls())
                    lookup_in_configuration=True
                if image_choice:
                    image_choice.update(name='image_delivery_choice',action_type='form_submit')
                    fields.append(image_choice)
                elements.append({'tag':'form', 'name':'topic_configuration', 'elements':fields + [start]})
            else:
                elements.append({'tag':'action', 'actions':[start]})
            if current and 'show_reasoning' in model['parameters'] and parameter_visible('show_reasoning'):
                elements.append(info('“显示思考”仅控制Poe网页展示；飞书仍回传最终答案。'))
            if current and model['profile']=='seedance-25-el-video-v2':
                elements.append(info('关闭“自定义时长”时由模型决定时长，秒数选项不生效。草稿模式使用480p；'
                    '切换草稿模式后，点“更新配置卡”显示或隐藏Draft ID，不会开始话题或生成。'
                    '草稿回传后，可点“刷新状态”显示“完成本话题草稿”按钮，会再次生成1080p并扣点。'
                    '本话题快捷按钮只完成本话题草稿；选择本人其他草稿可使用Draft ID查找，不会使用其他成员的草稿。'
                    '飞书输入框最多1000字符，这是飞书组件限制，桥接不会截断内容；种子留空时随机。'
                    'MOV用于高色彩精度输出，部分播放器可能无法打开。'))
            if current and model['profile']=='omni-12-video-v2':
                elements.append(info('首帧或首尾帧模式使用1份首帧图片或按顺序2份首尾帧图片；'
                    '延长模式使用本题上传的视频，不会自动选取共享账号的上一段视频。'))
            elements.append({'tag':'action','actions':[button('取消这份新话题草稿','cancel_draft')]})
        else:
            elements.append(info('本话题配置已冻结：\n' + '\n'.join(labels[k]+'：'+display_parameter(k,v) for k,v in params.items() if parameter_visible(k))
                                 if params else '本话题模型已冻结；没有已验证的可调参数。'))
            if topic['state'] == 'STARTING':
                start=c.execute("SELECT o.state FROM outbox o JOIN daily_outbox d ON d.id=o.id "
                                "WHERE d.session_id=? AND d.purpose='start_topic'",(topic['id'],)).fetchone()
                elements.append(info('启动通知尚未发出，收到确认后才会执行问题。' if start and start['state']=='PENDING' else
                                     '正在等待启动通知的确认，问题尚未提交。通知可能已发出，不会自动重发。'))
                elements.append({'tag':'action','actions':[button('停止建立话题，保留原稿','abandon_start')]})
            elif topic['state']=='START_CANCELLED':
                elements.append(info('已停止建立此话题。迟到的启动确认不会恢复本题。' +
                    ('原问题和附件保留，不会执行，也不会转入新话题。可自行丢弃原稿，附件将按现有流程清理。' if batch else '保留的原稿已丢弃。')))
                elements.append({'tag':'action','actions':[button('开始独立新话题','new')]})
                if batch:
                    elements.append({'tag':'action','actions':[button('丢弃保留的原稿','discard_retained',batch_id=batch['id'])]})
            elif topic['state'] == 'REVIEW':
                elements.append(info('本话题已暂停，请查看下方处理状态；不会自动重发。'))
                elements.append({'tag':'action','actions':[button('开始独立新话题','new')]})
            elif topic['state'] == 'CANCELLED':
                elements.append(info('本草稿已取消，没有发送问题。'))
            else:
                elements.append(info('如需新配置，请回到机器人主聊天发送“新建对话”。'))
                elements.append({'tag':'action','actions':[button('将此配置设为个人默认','default')]})
                if current_draft_offer:
                    elements.append(info('本话题待完成的Draft ID：'+current_draft_offer['draft_id']
                        +'\n请核对下方编号后确认。完成操作会再次生成1080p视频并消耗共享Poe点数，'
                        '不重传附件，原话题配置保持冻结。修改编号后须先查找，不会改为完成其他草稿。'))
        if seedance_lookup:
            if not lookup_in_configuration:
                elements.append({'tag':'form','name':'seedance_draft_lookup','elements':lookup_controls()})
            elements.append(info('Draft ID仅查找本人已确认的草稿，查找不会生成视频。完成选中草稿仍使用它的原配置，'
                '1080p结果回到原草稿话题；当前问题和附件不会随之提交。留空可正常开始新话题。'))
            if selection:
                if selection['state']=='NOT_FOUND':
                    elements.append(info('未找到本人已确认的草稿。'))
                elif selection['state']=='INPUT' and selection['draft_id']:
                    elements.append(info('Draft ID尚未核对，请先点击“查找我的草稿”，再确认完成。'))
                elif selection.get('source'):
                    source=selection['source']
                    elements.append(info('选中Draft ID：'+selection['draft_id']+'\n原草稿配置：\n'
                        +'\n'.join(labels[k]+'：'+display_parameter(k,v,source['model'])
                                    for k,v in source['parameters'].items())+'\n'+source['reason']))
                    question=source['question']
                    elements.append(info('原草稿问题（预览）：\n'+question[:300]
                        +('…\n（这里只截短预览，原问题未改变。）' if len(question)>300 else '')))
        elements.append({'tag':'action','actions':[button('刷新状态','status')]})
        if batch:
            if batch['question']:
                question = batch['question']
                elements.append(info(('已保留的原问题：\n' if batch['state']=='RETAINED' else '待发送问题：\n')
                                     + question[:1200] + ('\n（预览已截短，完整问题仍保留。）' if len(question)>1200 else '')))
            rejections = json.loads(batch['intake_errors'])
            if rejections:
                elements.append(info(f'本批次曾有{len(rejections)}份附件未加入，请核对保留的文件后再确认。'))
                for rejected in rejections[-5:]:
                    elements.append(info(f"未加入：{rejected['name'][:80]} · {rejected['code']}"))
                if len(rejections) > 5:
                    elements.append(info('其余拒绝明细见对应原消息的附件提示。'))
            labels = {'PENDING':'等待下载', 'DOWNLOADING':'下载中', 'READY':'下载完成', 'FAILED':'下载失败'}
            for file in files:
                elements.append(info(file['name'] + ' · ' + labels.get(file['state'], file['state'])
                                     + (' · ' + str(file['size']) + ' 字节' if file['size'] is not None else '')
                                     + (' · ' + file['error_code'] if file['error_code'] else '')))
                if batch['state']=='OPEN':
                    elements.append({'tag':'action', 'actions':[button('移除这份文件', 'remove', file_id=file['id'], batch_id=batch['id'])]})
            if files and batch['state']=='OPEN':
                elements.append(info('本题最多5份，每份30MB（30,000,000字节）。下载完成不代表Poe已接受。'))
                actions = [button('清空本题文件', 'clear', batch_id=batch['id'])]
                if topic['state'] == 'ACTIVE' and batch['question'] and all(f['state']=='READY' for f in files):
                    actions.append(button('确认并提交此题', 'submit', primary=True, batch_id=batch['id']))
                elements.append({'tag':'action', 'actions':actions})
            elif topic['state']=='ACTIVE' and batch['question']:
                elements.append(info('当前没有已保留附件。若要只发送已保存的问题，请明确确认。'))
                elements.append({'tag':'action','actions':[button('仅提交已保存问题','submit',primary=True,batch_id=batch['id'])]})
        queued=c.execute("SELECT t.id,t.snapshot FROM tasks t JOIN daily_jobs j ON j.task_id=t.id "
                         "WHERE j.session_id=? AND t.state='QUEUED' ORDER BY t.rowid LIMIT 5",(topic['id'],)).fetchall()
        for task in queued:
            elements.append(info('已排队：'+json.loads(task['snapshot'])['question'][:80]))
            elements.append({'tag':'action','actions':[button('取消这条排队问题','cancel_task',task_id=task['id'])]})
        latest=c.execute("SELECT t.id,t.state,t.snapshot,j.error_code FROM tasks t JOIN daily_jobs j ON j.task_id=t.id "
                         "WHERE j.session_id=? AND t.state!='QUEUED' ORDER BY t.rowid DESC LIMIT 1",
                         (topic['id'],)).fetchone()
        if latest:
            status={'RUNNING':'正在处理问题。','SUCCEEDED':'上一题已完成。',
                    'FAILED':'上一题执行失败，未自动重试。','CANCELLED':'上一条排队问题已取消。',
                    'NEEDS_REVIEW':'上一题结果待核对。','CLOSED_UNCONFIRMED':'上一题已按未确认结果关闭，未重试。'}
            message=status.get(latest['state'],'上一题状态：'+latest['state'])
            if latest['state']=='SUCCEEDED':
                from .daily_delivery import text_receipt_state
                delivery=text_receipt_state(c,latest['id'])
                if delivery=='PENDING':message='回答已生成，正在回传；本话题的后续问题等待全部回复送达。'
                elif delivery=='UNCONFIRMED':message='回答回传尚未确认，本话题的后续问题暂停；不会自动重发。'
                elif delivery=='SENT':message='上一题的全部回复已送达。'
            if latest['state']=='RUNNING':
                from .daily_answer_wait import read
                waiting=read(c,latest['id'])
                if waiting:
                    message={'GENERATING':'仍在生成，将继续检查原回答。','VERIFYING':'正在等待核对原请求的结果。',
                             'NETWORK':'网页暂时不可读，等待连接恢复后核对原回答。',
                             'PAUSED_CONNECTION':'结果读取连接中断，等待恢复；不会重发问题。',
                             'PAUSED_SERVICE':'服务已暂停，原请求及结果读取进度已保存。',
                             'DOWNLOADING':'视频已生成，正在读取原视频文件。'}.get(waiting['state'],message)
                    if waiting['state'] in ('GENERATING','VERIFYING','NETWORK','PAUSED_CONNECTION','PAUSED_SERVICE'):
                        elements.append({'tag':'action','actions':[button('停止等待本题结果','cancel_task',task_id=latest['id'])]})
            file_reply_id=uuid.uuid5(uuid.NAMESPACE_URL,'poe-bridge-daily:answer:'+latest['id']+':0').hex
            file_reply=c.execute("SELECT o.state,o.error_code FROM outbox o JOIN daily_outbox d ON d.id=o.id "
                                 "WHERE o.id=? AND d.msg_type='file' AND d.purpose='answer'",(file_reply_id,)).fetchone()
            if file_reply and file_reply['state']!='SENT':
                message=('视频文件回传待核对，不会重新生成。' if file_reply['state']=='UNKNOWN'
                         else '视频已生成，正在准备文件回传。')
                code=file_reply['error_code'] or ''
                if file_reply['state']=='UNKNOWN' and re.fullmatch(r'FEISHU_FILE_UPLOAD_FAILED_[1-9][0-9]{0,8}',code):
                    reason=('文件超过飞书上传接口规定的30MB上限。' if code=='FEISHU_FILE_UPLOAD_FAILED_234006'
                            else '飞书上传接口已拒收文件。')
                    message=('视频已生成，但文件未回传：'+reason+'原文件已保留，本话题保持暂停；'
                             '不会重新生成或自动重传。\n'+code)
            recovery_link_id=uuid.uuid5(uuid.NAMESPACE_URL,'poe-bridge-daily:video-link-recovery:'+latest['id']+':0').hex
            link_reply=c.execute("SELECT o.state FROM outbox o JOIN daily_outbox d ON d.id=o.id "
                "WHERE o.id IN (?,?) AND d.msg_type='text' AND d.purpose='video_link' ORDER BY o.rowid DESC LIMIT 1",
                (file_reply_id,recovery_link_id)).fetchone()
            if link_reply:
                message=('视频原下载链接已回传，请及时保存。' if link_reply['state']=='SENT' else
                    '视频链接回传未确认，本话题暂停核对；不会自动改传文件或重新生成。' if link_reply['state']=='UNKNOWN' else
                    '视频已生成，正在回传原下载链接。')
                if link_reply['state']=='SENT' and file_reply and file_reply['state']=='UNKNOWN':
                    message+='此前文件上传仍待核对，原文件已保留，本话题保持暂停。'
            from .daily_image_results import status_text
            image_status=status_text(c,latest['id'])
            if image_status:message=image_status
            if latest['state']=='SUCCEEDED' and json.loads(latest['snapshot']).get('seedance_draft'):
                from .daily_seedance_drafts import _job
                from .daily_seedance_display import draft_id_notice
                notice=draft_id_notice(c,_job(c,latest['id']),topic)
                if notice:elements.append(info('上一完成任务：\n'+notice))
            elements.append(info(message))
            if latest['error_code'] and latest['state']!='SUCCEEDED':
                elements.append(info(latest['error_code']))
        return {'config':{'wide_screen_mode':True, 'update_multi':True},
                'header':{'title':plain('新话题配置' if topic['state']=='DRAFT' else '话题与附件'), 'template':'blue'}, 'elements':elements}

    def accept_card(self, payload):
        """Only called by the authenticated SDK; action values carry no identity."""
        try:
            header, event = payload['header'], payload['event']
            require(payload.get('schema') == '2.0' and header.get('event_type') == 'card.action.trigger'
                    and header.get('app_id') == self.app_id and header.get('tenant_key') == self.tenant_key,
                    'CARD_ACCESS_DENIED')
            operator, context, action = event['operator'], event['context'], event['action']
            require(event.get('host') == 'im_message' and operator.get('tenant_key') in (None, self.tenant_key)
                    and not context.get('url') and not context.get('preview_token'), 'CARD_ACCESS_DENIED')
            scope = Scope(self.app_id, self.tenant_key, operator['open_id'], context['open_chat_id'])
            self.authorize(scope)
            require(valid_identifier(context['open_message_id']), 'CARD_ACCESS_DENIED')
            value = action['value']
            require(type(value) is dict and type(value.get('daily_v')) is int and value['daily_v'] == 1
                    and isinstance(value.get('nonce'), str), 'CARD_EVENT_INVALID')
            with self.store.transaction(timeout_ms=300) as c:
                card = c.execute('SELECT * FROM daily_cards WHERE id=? AND scope=?', (value.get('card_id'), scope.key())).fetchone()
                require(card is not None and card['message_id'] == context['open_message_id']
                        and hmac.compare_digest(card['nonce'], value['nonce']), 'CARD_ACCESS_DENIED')
                topic = self.store.topic(c, card['session_id'], scope.key())
                require(card['state'] == 'OPEN' and card['revision'] == topic['revision'], 'CARD_STALE_CONFIGURATION')
                stale_start = (value.get('action') == 'start' and topic['state'] == 'DRAFT'
                               and not self.configuration_current(json.loads(topic['model'])))
                notice = None
                if not stale_start:
                    notice = self._card_action(c, topic, value, action, start_root_id=card['message_id'])
                current = self.store.topic(c, topic['id'], scope.key())
                # Re-render the same authoritative card, with its new revision.
                next_nonce = secrets.token_hex(24)
                c.execute('UPDATE daily_cards SET revision=?,nonce=? WHERE id=?', (current['revision'], next_nonce, card['id']))
                data = self.render(c, current, {**dict(card), 'nonce':next_nonce})
                toast = ({'type':'error','content':'设置已更新，请先点击“刷新本模型设置”再确认开始；问题和附件已保留。'}
                         if stale_start else {'type':'success', 'content':'已保存。'})
                if stale_start and not self.catalog.entries.get(json.loads(current['model'])['id'], {}).get('enabled'):
                    toast = {'type':'error','content':'本模型已下架，请选择其他模型后确认；问题和附件已保留。'}
                video_notices = {
                    'DAILY_VIDEO_REFERENCE_REQUIRED':'所选生成方式需要本题附件。请添加参考文件，或改为自动模式后再开始。',
                    'DAILY_VIDEO_TEXT_MODE_HAS_FILES':'文字生成视频模式不能带附件。请改为自动/参考模式，或移除本题附件。',
                    'DAILY_VIDEO_FIRST_FRAME_COUNT':'首帧模式需要恰好1份附件，请调整本题文件。',
                    'DAILY_VIDEO_FIRST_LAST_COUNT':'首尾帧模式需要按顺序恰好2份附件，请调整本题文件。',
                    'DAILY_VIDEO_DRAFT_RESOLUTION_REQUIRED':'草稿模式固定使用480p，请将分辨率选择为480p后再开始。',
                }
                if notice in video_notices:
                    toast = {'type':'error','content':'尚未开始；参数已保存。'+video_notices[notice]}
                draft_notices={
                    'DAILY_VIDEO_DRAFT_FOUND':('success','已找到本人草稿。请核对原草稿配置，再单独确认完成。'),
                    'DAILY_VIDEO_DRAFT_NOT_FOUND':('error','未找到本人已确认的草稿。'),
                    'DAILY_VIDEO_DRAFT_LOOKUP_REQUIRED':('error','已填写Draft ID，请先点击“查找我的草稿”，再单独确认完成；当前问题和附件尚未提交。'),
                    'DAILY_VIDEO_DRAFT_SELECTED_QUEUED':('success','完成请求已排队，结果回到选中草稿的原话题；当前问题和附件未提交。'),
                    'DAILY_VIDEO_DRAFT_LOOKUP_CHANGED':('error','Draft ID已改变，新输入已保留；请重新点击“查找我的草稿”再确认。本次未提交。'),
                    'DAILY_VIDEO_DRAFT_CONFIRM_REFRESH_REQUIRED':('error','此按钮已失效，本次未提交。卡片已更新，请核对草稿编号后重新确认。'),
                }
                if notice in draft_notices:
                    kind,content=draft_notices[notice];toast={'type':kind,'content':content}
                return {'toast':toast, 'card':{'type':'raw', 'data':data}}
        except BridgeError as error:
            content = ('本话题保留旧配置；请在新话题选择当前设置后再设为个人默认。'
                       if error.code == 'MODEL_CONFIGURATION_UPDATED_REVIEW_REQUIRED'
                       else '请先在本话题生成并确认收到草稿，再使用“完成本话题草稿”按钮。\n'+error.code
                       if error.code == 'DAILY_VIDEO_DRAFT_TOPIC_REQUIRED'
                       else '这份草稿尚未就绪或已提交过完成请求。请刷新原话题状态；不会重复生成。\n'+error.code
                       if error.code == 'DAILY_VIDEO_DRAFT_ALREADY_USED_OR_UNAVAILABLE'
                       else '所选Draft ID或草稿状态已变化，请重新查找并核对；本次未提交。\n'+error.code
                       if error.code in ('DAILY_VIDEO_DRAFT_SELECTION_CHANGED','DAILY_VIDEO_DRAFT_SELECTION_UNAVAILABLE')
                       else '未执行：' + error.code + '。')
            return {'toast':{'type':'error', 'content':content}}
        except sqlite3.OperationalError:
            return {'toast':{'type':'error', 'content':'服务暂忙，本次未保存，请稍后再试。'}}
        except (KeyError, TypeError, ValueError):
            return {'toast':{'type':'error', 'content':'未执行：CARD_EVENT_INVALID。'}}

    def _seedance_lookup_form(self,c,topic,action):
        from .daily_seedance_drafts import FORM_FIELD
        model=json.loads(topic['model'])
        require(model['id']=='Seedance-2.5-EL' and topic['state'] in ('DRAFT','ACTIVE'),'CARD_ACCESS_DENIED')
        raw=action.get('form_value',{})
        require(type(raw) is dict,'CARD_EVENT_INVALID')
        raw=dict(raw);draft_id=raw.pop(FORM_FIELD,'')
        require(type(draft_id) is str,'CARD_EVENT_INVALID')
        if topic['state']=='DRAFT' and self.configuration_current(model):
            values=self.catalog.parse_form(model['id'],raw)
            require(values.get('draft')!='final','DAILY_VIDEO_DRAFT_TOPIC_REQUIRED')
            c.execute('UPDATE daily_sessions SET parameters=?,revision=revision+1 WHERE id=?',
                      (encoded(values),topic['id']))
        else:
            require(not raw,'TOPIC_CONFIGURATION_FROZEN')
        return draft_id

    def _card_action(self, c, topic, value, action, *, start_root_id):
        name = value.get('action')
        if name in ('start','submit','seedance_final'):self.admit(c,topic)
        if name in ('seedance_lookup','seedance_selected_final'):
            from .daily_seedance_drafts import lookup_input,enqueue_selected,preserve_changed_lookup
            draft_id=self._seedance_lookup_form(c,topic,action)
            card=c.execute('SELECT * FROM daily_cards WHERE id=? AND scope=? AND session_id=?',
                           (value.get('card_id'),topic['scope'],topic['id'])).fetchone()
            require(card is not None,'CARD_ACCESS_DENIED')
            if name=='seedance_lookup':
                found=lookup_input(c,topic,card,draft_id)
                return 'DAILY_VIDEO_DRAFT_FOUND' if found else 'DAILY_VIDEO_DRAFT_NOT_FOUND'
            if preserve_changed_lookup(c,topic,card,value.get('selection_id'),value.get('source_task_id'),draft_id):
                return 'DAILY_VIDEO_DRAFT_LOOKUP_CHANGED'
            enqueue_selected(self,c,topic,card,value.get('selection_id'),value.get('source_task_id'),draft_id)
            return 'DAILY_VIDEO_DRAFT_SELECTED_QUEUED'
        if name=='seedance_final':
            from .daily_seedance_drafts import FORM_FIELD,enqueue_final
            raw=action.get('form_value')
            if type(raw) is not dict or FORM_FIELD not in raw:
                return 'DAILY_VIDEO_DRAFT_CONFIRM_REFRESH_REQUIRED'
            draft_id=self._seedance_lookup_form(c,topic,action)
            card=c.execute('SELECT * FROM daily_cards WHERE id=? AND scope=? AND session_id=?',
                           (value.get('card_id'),topic['scope'],topic['id'])).fetchone()
            require(card is not None,'CARD_ACCESS_DENIED')
            queued=enqueue_final(self,c,topic,dict(card),value.get('source_task_id'),draft_id=draft_id)
            return 'DAILY_VIDEO_DRAFT_SELECTED_QUEUED' if queued else 'DAILY_VIDEO_DRAFT_LOOKUP_CHANGED'
        if name=='status':
            return
        if name=='save_parameters':
            model=json.loads(topic['model'])
            require(topic['state']=='DRAFT','TOPIC_CONFIGURATION_FROZEN')
            require(model.get('profile')=='seedance-25-el-video-v2','CARD_ACTION_UNSUPPORTED')
            require(self.configuration_current(model),'MODEL_CONFIGURATION_UPDATED_REVIEW_REQUIRED')
            draft_id=self._seedance_lookup_form(c,topic,action)
            current=self.store.topic(c,topic['id'],topic['scope'])
            from .daily_seedance_drafts import lookup_input
            card=c.execute('SELECT * FROM daily_cards WHERE id=? AND scope=? AND session_id=?',
                           (value.get('card_id'),topic['scope'],topic['id'])).fetchone()
            require(card is not None,'CARD_ACCESS_DENIED')
            # Only explicit form submission changes visibility. All other
            # unsent settings are saved together instead of being discarded.
            lookup_input(c,current,card,draft_id if json.loads(current['parameters']).get('draft')=='draft' else '',search=False)
            return
        if name=='abandon_start':
            self.store.abandon_start(c,topic)
            return
        if name=='discard_retained':
            require(topic['state']=='START_CANCELLED','DAILY_START_ALREADY_COMPLETED')
            batch=c.execute("SELECT * FROM daily_batches WHERE id=? AND session_id=? AND scope=? AND state='RETAINED'",
                            (value.get('batch_id'),topic['id'],topic['scope'])).fetchone()
            require(batch is not None and batch['task_id'] is None,'BATCH_ALREADY_FROZEN')
            require(not c.execute("SELECT 1 FROM daily_files WHERE batch_id=? AND state='DOWNLOADING'",(batch['id'],)).fetchone(),
                    'FILE_DOWNLOAD_IN_PROGRESS')
            c.execute("UPDATE daily_batches SET state='CANCELLED' WHERE id=?",(batch['id'],))
            c.execute('UPDATE daily_sessions SET revision=revision+1 WHERE id=?',(topic['id'],))
            c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                      ('topic_start',topic['id'],'RETAINED','discard-retained-draft',time.time()))
            return
        if name=='image_delivery':
            from .daily_model_support import require_ready
            model=json.loads(topic['model'])
            require(topic['state'] in ('DRAFT','ACTIVE') and is_image({'model':model}),'DAILY_IMAGE_INPUT_CARD_REQUIRED')
            require_ready(c,model)
            batch=c.execute("SELECT * FROM daily_batches WHERE session_id=? AND scope=? AND state='OPEN'",
                            (topic['id'],topic['scope'])).fetchone()
            require(batch and batch['id']==value.get('batch_id'),'BATCH_ALREADY_FROZEN')
            require(value.get('delivery') in ('link','file'),'DAILY_IMAGE_DELIVERY_INVALID')
            if topic['state']=='DRAFT':
                require(self.configuration_current(model),'MODEL_CONFIGURATION_UPDATED_REVIEW_REQUIRED')
                parameters=self.catalog.parse_form(model['id'],action.get('form_value'))
                c.execute('UPDATE daily_sessions SET parameters=? WHERE id=?',(encoded(parameters),topic['id']))
            else:
                require(action.get('form_value') in (None,{}),'TOPIC_CONFIGURATION_FROZEN')
            c.execute('UPDATE daily_batches SET image_delivery=? WHERE id=?',(value['delivery'],batch['id']))
            c.execute('UPDATE daily_sessions SET revision=revision+1 WHERE id=?',(topic['id'],))
        elif name in ('model', 'refresh_model'):
            require(topic['state'] == 'DRAFT', 'TOPIC_CONFIGURATION_FROZEN')
            model = self.catalog.get(action.get('option') if name == 'model' else json.loads(topic['model'])['id'])
            parameters = self.catalog.defaults(model['id'])
            if name == 'refresh_model':
                # A catalog refresh is explicit but must not discard saved,
                # still-supported choices. Unsaved form values are not evidence.
                for key, value in json.loads(topic['parameters']).items():
                    if key in model['parameters'] and parameter_value_supported(model['parameters'][key],value):
                        parameters[key] = value
            c.execute('UPDATE daily_sessions SET model=?,parameters=?,revision=revision+1 WHERE id=?',
                      (encoded(model), encoded(parameters), topic['id']))
            if is_image({'model':model}):
                self.store.batch(c,topic,topic['anchor_id'])
        elif name == 'start':
            require(topic['state'] == 'DRAFT', 'TOPIC_CONFIGURATION_FROZEN')
            require(topic['root_id'] is not None, 'TOPIC_ROOT_CARD_NOT_DELIVERED')
            model = json.loads(topic['model'])
            require(self.configuration_current(model), 'MODEL_CONFIGURATION_UPDATED_REVIEW_REQUIRED')
            raw=action.get('form_value',{})
            draft_id=''
            if model['id']=='Seedance-2.5-EL':
                from .daily_seedance_drafts import FORM_FIELD,lookup_input
                require(type(raw) is dict,'MODEL_PARAMETERS_INVALID')
                raw=dict(raw);draft_id=raw.pop(FORM_FIELD,'')
                require(type(draft_id) is str,'CARD_EVENT_INVALID')
            values = self.catalog.parse_form(model['id'],raw)
            require(model.get('profile')!='seedance-25-el-video-v2' or values.get('draft')!='final',
                    'DAILY_VIDEO_DRAFT_TOPIC_REQUIRED')
            if model['id']=='Seedance-2.5-EL':
                card=c.execute('SELECT * FROM daily_cards WHERE id=? AND scope=? AND session_id=?',
                               (value.get('card_id'),topic['scope'],topic['id'])).fetchone()
                require(card is not None,'CARD_ACCESS_DENIED')
                lookup_input(c,topic,card,draft_id,search=False)
                if draft_id:
                    c.execute('UPDATE daily_sessions SET parameters=?,revision=revision+1 WHERE id=?',
                              (encoded(values),topic['id']))
                    return 'DAILY_VIDEO_DRAFT_LOOKUP_REQUIRED'
            if model.get('profile')=='seedance-25-el-video-v2' and values.get('draft')=='draft':
                from .daily_seedance_drafts import available
                require(available(c),'DAILY_VIDEO_DRAFT_MIGRATION_REQUIRED')
            if (model.get('profile')=='seedance-25-el-video-v2' and values.get('draft')=='draft'
                    and values.get('resolution')!='480p'):
                c.execute('UPDATE daily_sessions SET parameters=?,revision=revision+1 WHERE id=?',
                          (encoded(values),topic['id']))
                return 'DAILY_VIDEO_DRAFT_RESOLUTION_REQUIRED'
            if is_video({'model':model}):
                files = c.execute("SELECT f.id FROM daily_files f JOIN daily_batches b ON b.id=f.batch_id "
                                  "WHERE b.session_id=? AND b.state='OPEN' AND f.state!='REMOVED'",
                                  (topic['id'],)).fetchall()
                from .daily_video_results import require_video_inputs, require_generation_ready
                try:
                    require_video_inputs(model, values, list(files))
                except BridgeError as error:
                    if error.code not in ('DAILY_VIDEO_REFERENCE_REQUIRED','DAILY_VIDEO_TEXT_MODE_HAS_FILES',
                                          'DAILY_VIDEO_FIRST_FRAME_COUNT','DAILY_VIDEO_FIRST_LAST_COUNT'):
                        raise
                    # Commit only the validated draft form. This is not a start:
                    # routing, attachments, and external actions remain untouched.
                    c.execute('UPDATE daily_sessions SET parameters=?,revision=revision+1 WHERE id=?',
                              (encoded(values),topic['id']))
                    return error.code
                require_generation_ready(c, model)
            # Only an accepted start binds the clicked configuration card as the
            # native topic root; saving a blocked draft must never rebind it.
            from .daily_model_support import require_ready
            require_ready(c, model)
            c.execute("UPDATE daily_sessions SET parameters=?,state='STARTING',root_id=?,anchor_id=?,revision=revision+1 WHERE id=?",
                      (encoded(values), start_root_id, start_root_id, topic['id']))
            topic=self.store.topic(c,topic['id'],topic['scope'])
            self.store.emit_daily(c, 'start:' + topic['id'], topic, '话题已开始：' + model['id'] + '。配置已冻结。',
                                  purpose='start_topic', in_thread=True)
        elif name in ('remove', 'clear', 'submit'):
            require(topic['state'] in ('DRAFT','ACTIVE'), 'TOPIC_PAUSED_REVIEW_REQUIRED')
            batch = c.execute("SELECT * FROM daily_batches WHERE session_id=? AND state='OPEN'", (topic['id'],)).fetchone()
            require(batch is not None, 'BATCH_ALREADY_FROZEN')
            require(batch['id'] == value.get('batch_id'), 'BATCH_ALREADY_FROZEN')
            if name == 'submit':
                self.store.queue(c, topic, dict(batch))
                c.execute('UPDATE daily_sessions SET revision=revision+1 WHERE id=?', (topic['id'],))
            else:
                require(not c.execute("SELECT 1 FROM daily_files WHERE batch_id=? AND state='DOWNLOADING'", (batch['id'],)).fetchone(),
                        'FILE_DOWNLOAD_IN_PROGRESS')
                sql, args = "UPDATE daily_files SET state='REMOVED' WHERE batch_id=? AND state!='REMOVED'", [batch['id']]
                if name == 'remove':
                    sql += ' AND id=?'
                    args.append(value.get('file_id'))
                c.execute(sql, args)
                c.execute('UPDATE daily_sessions SET revision=revision+1 WHERE id=?', (topic['id'],))
        elif name == 'new':
            from .domain import Incoming
            require(topic['state'] in ('ACTIVE','REVIEW','START_CANCELLED'), 'TOPIC_NOT_STARTED')
            scope = Scope(topic['app_id'], topic['tenant_key'], topic['user_id'], topic['chat_id'])
            require(c.execute('SELECT 1 FROM daily_pending_drafts WHERE scope=?', (topic['scope'],)).fetchone() is None,
                    'FINISH_OR_CANCEL_DRAFT_FIRST')
            msg = Incoming(scope, topic['root_id'], '')
            model, params = self.initial_config(c, topic['scope'])
            new = self.store.create_draft(c, msg, model, params)
            self.issue_card(c, new)
        elif name == 'default':
            require(topic['state']=='ACTIVE','TOPIC_NOT_STARTED')
            model=json.loads(topic['model'])
            require(self.configuration_current(model),'MODEL_CONFIGURATION_UPDATED_REVIEW_REQUIRED')
            self.catalog.validate(model['id'],json.loads(topic['parameters']))
            c.execute('INSERT OR REPLACE INTO daily_defaults VALUES(?,?,?)',
                      (topic['scope'],model['id'],topic['parameters']))
        elif name == 'cancel_task':
            tid=value.get('task_id')
            task=c.execute('SELECT t.state,j.batch_id FROM tasks t JOIN daily_jobs j ON j.task_id=t.id '
                'WHERE t.id=? AND t.scope=? AND j.session_id=?',(tid,topic['scope'],topic['id'])).fetchone()
            require(task is not None,'TASK_ACCESS_DENIED')
            if task['state']=='RUNNING':
                from .daily_answer_wait import cancel
                cancel(c,tid,topic['scope'])
                self.store.emit_daily(c,'cancelled:'+tid,topic,
                    '已停止本机等待本题结果。请求可能已提交，Poe可能继续生成；不会重发，本话题保留供核对。')
                return
            require(task['state']=='QUEUED','TASK_ALREADY_STARTED_REVIEW_REQUIRED')
            self.store.cancel_queued(c,tid,topic['scope'])
            c.execute("UPDATE daily_batches SET state='CANCELLED' WHERE id=?",(task['batch_id'],))
            c.execute('UPDATE daily_sessions SET revision=revision+1 WHERE id=?',(topic['id'],))
            self.store.emit_daily(c,'cancelled:'+tid,topic,'已取消这条排队问题，未调用Poe。')
        elif name == 'cancel_draft':
            require(topic['state']=='DRAFT','TOPIC_CONFIGURATION_FROZEN')
            require(c.execute("SELECT 1 FROM daily_files f JOIN daily_batches b ON f.batch_id=b.id "
                "WHERE b.session_id=? AND f.state='DOWNLOADING'",(topic['id'],)).fetchone() is None,'FILE_DOWNLOAD_IN_PROGRESS')
            c.execute("UPDATE daily_sessions SET state='CANCELLED',revision=revision+1 WHERE id=?",(topic['id'],))
            c.execute("UPDATE daily_batches SET state='CANCELLED' WHERE session_id=? AND state='OPEN'",(topic['id'],))
            c.execute('DELETE FROM daily_pending_drafts WHERE session_id=?',(topic['id'],))
        else:
            raise BridgeError('CARD_ACTION_UNSUPPORTED')

    def delivered_receipt(self, item, receipt):
        self.store.delivered_receipt(item, receipt, on_started=self._topic_started,
                                    on_card=self._card_delivered,on_notice=self.issue_card)

    def _card_delivered(self,c,topic,item,receipt):
        card_id=item['purpose'].split(':',1)[1]
        card=dict(c.execute('SELECT * FROM daily_cards WHERE id=? AND session_id=?',(card_id,topic['id'])).fetchone())
        data=(self.render(c,topic,card) if card['state']=='OPEN' else
              {'elements':[info('这张卡片已更新，请使用本话题的最新卡片。')]})
        # A callback can change state while PATCH is in flight. After that
        # receipt, enqueue the actual current view instead of leaving old buttons.
        if item['content']!=encoded(data):
            self.store.emit_daily(c,'refresh-after:'+item['id'],topic,data,msg_type='interactive',
                purpose='update_card:'+card_id,reply_to=receipt.message_id)

    def _topic_started(self, c, topic):
        require(topic['state'] == 'ACTIVE', 'TOPIC_NOT_STARTED')
        from .daily_model_support import require_ready
        try:
            require_ready(c, json.loads(topic['model']))
        except BridgeError as error:
            c.execute("UPDATE daily_sessions SET state='REVIEW',revision=revision+1 WHERE id=?", (topic['id'],))
            topic=self.store.topic(c,topic['id'],topic['scope'])
            self.store.emit_daily(c,'model-unavailable:'+topic['id'],topic,
                '本模型执行能力暂未就绪，问题及文件已保留，没有发送至Poe。\n'+error.code,purpose='execution_error')
            self.issue_card(c,topic)
            return
        batch = c.execute("SELECT * FROM daily_batches WHERE session_id=? AND state='OPEN'", (topic['id'],)).fetchone()
        files = batch and c.execute("SELECT 1 FROM daily_files WHERE batch_id=? AND state!='REMOVED'", (batch['id'],)).fetchone()
        video_unavailable = False
        if is_video({'model':json.loads(topic['model'])}):
            from .daily_video_results import require_generation_ready
            try:
                require_generation_ready(c, json.loads(topic['model']))
            except BridgeError:
                video_unavailable = True
        if video_unavailable:
            # An old already-dispatched start receipt is known, not UNKNOWN.
            # Preserve its native binding and batch without queuing generation.
            c.execute("UPDATE daily_sessions SET state='REVIEW',revision=revision+1 WHERE id=?", (topic['id'],))
            topic = self.store.topic(c, topic['id'], topic['scope'])
            self.store.emit_daily(c, 'video-unavailable:' + topic['id'], topic,
                                  '视频执行能力暂未就绪，本话题已暂停；问题和文件仍保留，没有发送至Poe。',
                                  purpose='execution_error')
            self.issue_card(c, topic)
        elif batch and batch['question'] and not files and not batch['requires_confirmation']:
            self.store.queue(c, topic, dict(batch))
        else:
            self.issue_card(c, topic)
        # Replace the root's temporary STARTING display after a verified receipt.
        card=c.execute('SELECT * FROM daily_cards WHERE session_id=? AND message_id=?',
                       (topic['id'],topic['root_id'])).fetchone()
        if card:
            self.store.emit_daily(c,'start-card:'+topic['id'],topic,self.render(c,topic,dict(card)),
                msg_type='interactive',purpose='update_card:'+card['id'],reply_to=card['message_id'])
