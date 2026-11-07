"""Display only a task's verified Seedance draft identity, never a global ID."""
import json

from .daily_execution import matches
from .daily_seedance_drafts import (DRAFT_ID, PROFILE, _final_configuration,
                                    _source_configuration, _topic_identity, available)
from .daily_store import require


def draft_id_notice(c, job, topic, *, answer_id=None):
    snapshot = json.loads(job['snapshot'])
    if snapshot.get('model', {}).get('profile') != PROFILE:
        return ''
    mode = snapshot.get('parameters', {}).get('draft')
    if mode == 'final':
        record, _ = _final_configuration(c, job, topic, snapshot)
        return '本次完成的 Draft ID: ' + record['draft_id']
    if mode != 'draft':
        return ''
    require(available(c), 'DAILY_VIDEO_DRAFT_MIGRATION_REQUIRED')
    record = c.execute('SELECT * FROM daily_seedance_drafts WHERE source_task_id=? AND scope=? AND session_id=?',
                       (job['id'], job['scope'], topic['id'])).fetchone()
    require(record is not None and matches(DRAFT_ID, record['draft_id'])
            and _topic_identity(topic, snapshot, job['scope']) and _source_configuration(snapshot, topic)
            and record['snapshot'] == job['snapshot'] and record['poe_url'] == topic['poe_url']
            and all(record[key] == job[key] for key in ('document_id', 'tab_id', 'submission_id', 'question_id'))
            and record['answer_id'] == (answer_id or job['answer_id']),
            'DAILY_VIDEO_DRAFT_SOURCE_CHANGED')
    return ('Draft ID: ' + record['draft_id']
            + '\n可在卡片填写此编号查找本人的草稿，或直接完成本话题草稿。')


def video_link_text(c, job, topic, url, *, answer_id=None):
    from .daily_video_links import link_text
    notice = draft_id_notice(c, job, topic, answer_id=answer_id)
    return (notice + '\n\n' if notice else '') + link_text(url)
