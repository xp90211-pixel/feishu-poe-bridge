"""Guarded v14 Native entry bound to the fixed server-side control record.

The only target source is an already dispatched, exact local control command.
Ordinary browser frames cannot supply a grant, callback, script or target URL.
"""
import time

from .domain import BridgeError
from .poe_video_native import VideoNativeSession, serve_video
from .poe_video_records import require
from .poe_video_service import MODE
from .poe_video_start import inspect_video_start, owner_store, registered_params, validate_video_target
from . import poe_video_wire as wire


def serve(root, transport, origin, *, clock=time.time, monotonic=time.monotonic):
    first = None
    try:
        first = transport.read()
        if first is None:return 0
        wire.encode(first);wire.shape(first,wire.ENVELOPE,'POE_VIDEO_NATIVE_HELLO_INVALID')
        require(first['action']=='hello' and first['native_session'] is None, 'POE_VIDEO_NATIVE_HELLO_INVALID')
        require(wire.matches(first['command_id'],wire.UUID) and wire.matches(first['browser_instance'],wire.UUID),
                'POE_VIDEO_NATIVE_HELLO_INVALID')
        params=registered_params(root,first['command_id'],first['browser_instance'])
        target=validate_video_target(params)
        wire.check_frame(first,target,seq=1,native_session=None,seen=set())
        initial=inspect_video_start(root,params,phase='dispatch',origin=origin,clock=clock)
        store,owner=owner_store(root)
        require(owner.key()==initial['scope'],'POE_VIDEO_START_OWNER_CHANGED')
        def authority(*,opening):
            current=inspect_video_start(root,params,phase='dispatch' if opening else 'active',origin=origin,clock=clock)
            require(current['boot_id']==initial['boot_id'] and current['scope']==initial['scope'],
                    'POE_VIDEO_START_CLIENT_CHANGED')
        session=VideoNativeSession(store,owner,target,origin,clock=clock,monotonic=monotonic,authority_validator=authority)
    except Exception as exc:
        code=exc.code if isinstance(exc,BridgeError) else 'POE_VIDEO_NATIVE_ENTRY_UNAVAILABLE'
        try:transport.write({'v':14,'mode':MODE,'ok':False,'code':code,'video_submission_allowed':False,
                             'file_selection_enabled':False,'automatic_retry':False})
        except Exception:pass
        return 2
    from .attachment_acceptance_entry import InitialFrameTransport
    return serve_video(session,InitialFrameTransport(first,transport))


def serve_native(root, first, input_fd, output_fd, origin):
    from .attachment_acceptance_entry import InitialFrameTransport
    from .attachment_native_preview import CancellablePipeIO
    wire.encode(first)
    transport=InitialFrameTransport(first,CancellablePipeIO(input_fd,output_fd,read_timeout=25,write_timeout=3))
    return serve(root,transport,origin)
