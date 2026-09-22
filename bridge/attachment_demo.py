"""Standalone local draft demonstration with generated identities and memory IO."""
from contextlib import contextmanager, closing
import hashlib
import io
import json
from pathlib import Path
import re
import tempfile

from .config import FeishuConfig
from .domain import Catalog, Incoming, Scope
from .feishu import Gateway
from .feishu_files import FileReference
from .poe_text import authorize_text, load_text_policy
from .service import Service
from .store import Store


def demo():
    root = Path(__file__).resolve().parent.parent
    data = (root/'examples/attachment-test.txt').read_bytes()

    class Source:
        calls = 0
        @contextmanager
        def open(self, message_id, file_key):
            assert (message_id, file_key) == ('file-message', 'synthetic-resource')
            self.calls += 1
            with io.BytesIO(data) as stream:
                yield stream, len(data)

    with tempfile.TemporaryDirectory() as tmp:
        project = Path(tmp)
        store = Store(project/'.local/state.sqlite3')
        allowed = [{'app_id':'demo-app','tenant_key':'demo-tenant','user_id':'demo-owner'}]
        scope = Scope('demo-app','demo-tenant','demo-owner','demo-chat')
        catalog = Catalog(json.loads((root/'config/bots.example.json').read_text(encoding='utf-8')))
        Service(store,catalog,allowed).handle(Incoming(scope,'setup','/settings'))
        (project/'.local/access.json').write_text(json.dumps(allowed),encoding='utf-8')
        authorize_text(project,3,1,confirmed=True)
        policy,_ = load_text_policy(project,'demo-app')
        source = Source()
        gateway = Gateway(store,catalog,FeishuConfig('demo-app','not-a-real-secret','demo-tenant',allowed),
                          object(),executor='browser_text',poe_policy=policy,parameters_enabled=True,
                          attachment_drafts=True,resource_source=source)
        service, drafts = gateway.service, gateway.attachment_drafts
        for n, text in enumerate(('/set web_search false','/set verbosity "low"','/set reasoning_effort "low"')):
            assert service.handle(Incoming(scope,'parameter-'+str(n),text))['ok']
        assert service.handle(Incoming(scope,'draft-command','/files new'))['ok']
        msg = Incoming(scope,'file-message','',kind='file',source_kind='file',
                       file_reference=FileReference('synthetic-resource','attachment-test.txt',len(data)),
                       reply_to='draft-command')
        first = service.handle(msg)
        assert first['ok'] and service.handle(msg)['duplicate']
        drafts.poll_once()
        assert service.handle(Incoming(scope,'question','/files question 只回复附件中的测试代号。'))['ok']
        review = service.handle(Incoming(scope,'review','/files review'))
        token = re.search(r'/files confirm ([0-9a-f]{12})',review['text']).group(1)
        assert service.handle(Incoming(scope,'confirm','/files confirm '+token))['ok']
        with closing(store.connect()) as c:
            draft = c.execute('SELECT * FROM attachment_drafts').fetchone()
            manifest = json.loads(draft['manifest'])
            assert draft['state'] == 'SEALED'
            assert manifest['files'][0]['sha256'] == hashlib.sha256(data).hexdigest()
            assert c.execute('SELECT COUNT(*) FROM tasks').fetchone()[0] == 0
            assert c.execute('SELECT used FROM poe_text_grants').fetchone()[0] == 0
        assert drafts._path(first['file_id']).read_bytes() == data
        assert service.handle(Incoming(scope,'clear','/files clear'))['ok']
        drafts.sweep()
        assert list(drafts.directory.iterdir()) == []
        print(json.dumps({'status':'PASS_LOCAL_DRAFT_DEMO','files':1,'bytes':len(data),
            'source_sha256':hashlib.sha256(data).hexdigest(),'original_bytes_preserved':True,
            'parameter_version':4,'sealed_before_clear':True,'duplicate_downloads':source.calls-1,
            'poe_questions_created':0,'poe_questions_charged':0,'cache_cleaned':True,
            'network_requests':0},ensure_ascii=False,indent=2))
