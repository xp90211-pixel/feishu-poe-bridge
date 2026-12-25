"""Capability gate for the observed, versioned model contracts."""
import json
import time

from .daily_store import require

CAPABILITY = 'daily-models-20261123-v1'
# Old workers may connect for controlled maintenance, but cannot claim the new
# catalog's jobs until the actual worker and gateway advertise this capability.
PREVIOUS_CAPABILITY = 'daily-models-20261111-v1'
MODELS = ('Grok-4.7', 'GPT-6-Astra', 'Claude-Opus-5.5', 'GPT-Image-2.5-Sunburst',
          'Gemini-4-Argon', 'Muse-Wonder-1.0', 'Claude-Sonnet-5.5', 'GPT-Image-2.6-Sunburst',
          'Gemini-Omni-1.2-Flash', 'Seedance-2.5-EL', 'Claude-Fable-5.2', 'Gemini-4-Carbon', 'Gemini-4-Neon')
IMAGE_MODEL = 'GPT-Image-2.6-Sunburst'
IMAGE_PROFILE = 'sunburst-26-image-v1'
IMAGE_PROFILES = {'GPT-Image-2.5-Sunburst': 'sunburst-image-v1',
                  'GPT-Image-2.6-Sunburst': 'sunburst-26-image-v1'}
IMAGE_MODELS = tuple(IMAGE_PROFILES)


def is_image(snapshot):
    return snapshot.get('model', {}).get('id') in IMAGE_PROFILES


def require_ready(c, model, *, live=False, now=None):
    if model.get('id') not in MODELS:
        return
    if model['id'] in IMAGE_PROFILES:
        require(model.get('profile') == IMAGE_PROFILES[model['id']], 'DAILY_IMAGE_PROFILE_UNSUPPORTED')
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
        if model['id'] in IMAGE_PROFILES and c.execute("SELECT 1 FROM meta WHERE key='daily_image_browser_schema' AND value='1'").fetchone():
            from .daily_image_browser import CAPABILITY as IMAGE_BROWSER_CAPABILITY
            ready = ready and gateway.get('image_capability') == native.get('image_capability') == IMAGE_BROWSER_CAPABILITY
    except (ValueError, TypeError, AttributeError):
        ready = False
    require(ready, 'DAILY_MODEL_CAPABILITY_NOT_READY')
