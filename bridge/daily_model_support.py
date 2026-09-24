"""Capability gate for the observed 2026-09-23 model contracts."""
import json
import time

from .daily_store import require

CAPABILITY = 'daily-models-20260923-v1'
MODELS = ('Grok-4.7', 'GPT-6-Astra', 'Claude-Opus-5.5', 'GPT-Image-2.5-Sunburst')
IMAGE_MODEL = MODELS[-1]
IMAGE_PROFILE = 'sunburst-image-v1'


def is_image(snapshot):
    return snapshot.get('model', {}).get('id') == IMAGE_MODEL


def require_ready(c, model, *, live=False, now=None):
    if model.get('id') not in MODELS:
        return
    if model['id'] == IMAGE_MODEL:
        require(model.get('profile') == IMAGE_PROFILE, 'DAILY_IMAGE_PROFILE_UNSUPPORTED')
        require(c.execute("SELECT 1 FROM meta WHERE key='daily_image_results_schema' AND value='1'").fetchone(),
                'DAILY_IMAGE_MIGRATION_REQUIRED')
        require(c.execute("SELECT 1 FROM meta WHERE key='daily_image_delivery_schema' AND value='1'").fetchone(),
                'DAILY_IMAGE_DELIVERY_MIGRATION_REQUIRED')
    if not live:
        return
    now = time.time() if now is None else now
    try:
        values = dict(c.execute("SELECT key,value FROM runtime_health WHERE key IN ('daily_gateway','daily_native')"))
        gateway, native = (json.loads(values.get(key, '{}')) for key in ('daily_gateway', 'daily_native'))
        ready = (gateway.get('state') == 'RUNNING' and gateway.get('connected') is True
                 and gateway.get('poe_send_enabled') is True and native.get('state') == 'CONNECTED'
                 and gateway.get('models_capability') == native.get('models_capability') == CAPABILITY
                 and gateway.get('run_id') and gateway['run_id'] == native.get('gateway_run_id')
                 and all(type(v.get('heartbeat')) in (int, float) and 0 <= now-v['heartbeat'] < 8
                         for v in (gateway, native)))
        if model['id']==IMAGE_MODEL and c.execute("SELECT 1 FROM meta WHERE key='daily_image_browser_schema' AND value='1'").fetchone():
            from .daily_image_browser import CAPABILITY as IMAGE_BROWSER_CAPABILITY
            ready = ready and gateway.get('image_capability') == native.get('image_capability') == IMAGE_BROWSER_CAPABILITY
    except (ValueError, TypeError, AttributeError):
        ready = False
    require(ready, 'DAILY_MODEL_CAPABILITY_NOT_READY')
