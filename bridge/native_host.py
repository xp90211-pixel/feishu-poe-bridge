"""Native diagnostics, owner text and opt-in synthetic attachments; framed stdout."""
import os
import re
import sys
from pathlib import Path
from .domain import BridgeError
from .native_protocol import read_message, write_message, respond

def main(root=None):
    if os.name == 'nt':
        import msvcrt
        msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
        msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)
    browser = None
    session_version = None
    obj = None
    messages_read = 0
    acceptance_attempted = False
    # Use the raw stream from the very first frame. A later v9 handoff must not
    # lose bytes prefetched by BufferedReader before cancellable pipe I/O starts.
    input_stream = getattr(sys.stdin.buffer,'raw',sys.stdin.buffer)
    try:
        while True:
            try:
                obj = None
                obj = read_message(input_stream,strict=True)
                if obj is None:
                    return 0
                messages_read += 1
                if session_version is not None and obj.get('v') != session_version:
                    raise BridgeError('NATIVE_SESSION_VERSION_MISMATCH')
                active_root=Path(root) if root is not None else Path(__file__).resolve().parent.parent
                if obj.get('v') == 15:
                    if messages_read != 1 or browser is not None:
                        raise BridgeError('NATIVE_SESSION_VERSION_MISMATCH')
                    from .daily_native import serve_native
                    return serve_native(active_root,obj,sys.stdin.fileno(),sys.stdout.fileno(),
                                        sys.argv[1] if len(sys.argv)>1 else '')
                if obj.get('v') == 14:
                    if messages_read != 1 or browser is not None:
                        raise BridgeError('NATIVE_SESSION_VERSION_MISMATCH')
                    from .poe_video_entry import serve_native
                    return serve_native(active_root,obj,sys.stdin.fileno(),sys.stdout.fileno(),
                                        sys.argv[1] if len(sys.argv)>1 else '')
                if obj.get('v') == 13:
                    if messages_read != 1 or browser is not None:
                        raise BridgeError('NATIVE_SESSION_VERSION_MISMATCH')
                    from .attachment_refresh_native import serve_native
                    return serve_native(active_root, obj, sys.stdin.fileno(), sys.stdout.fileno(),
                                        sys.argv[1] if len(sys.argv) > 1 else '')
                if obj.get('v') in (9,11,12) and (active_root/'.local/attachment-acceptance.json').is_file():
                    acceptance_attempted = True
                    if messages_read!=1 or browser is not None:
                        raise BridgeError('NATIVE_SESSION_VERSION_MISMATCH')
                    from .attachment_acceptance_entry import serve_acceptance_native
                    return serve_acceptance_native(active_root,obj,sys.stdin.fileno(),sys.stdout.fileno())
                if obj.get('v') == 10:
                    if browser is None:
                        if messages_read != 1:
                            raise BridgeError('NATIVE_SESSION_VERSION_MISMATCH')
                        from .extension_dev import DevControlHost
                        origin = sys.argv[1] if len(sys.argv) > 1 else ''
                        browser = DevControlHost(active_root, origin)
                        session_version = 10
                    response = browser.respond(obj)
                elif obj.get('v') in (2, 3, 4):
                    if browser is None:
                        if obj['v'] == 2:
                            from .browser_mock import BrowserMockHost as Host
                        elif obj['v'] == 3:
                            from .poe_test import PoeTextHost as Host
                        else:
                            from .owner_text_entry7 import owner_text_native_host as Host
                        browser = Host(Path(root) if root is not None else Path(__file__).resolve().parent.parent)
                        session_version = obj['v']
                    response = browser.respond(obj)
                else:
                    response = respond(obj)
            except Exception as exc:
                code = exc.code if isinstance(exc, BridgeError) else 'NATIVE_RUNTIME_FAILED'
                if acceptance_attempted and isinstance(obj,dict) and obj.get('v') in (9,11,12):
                    response={'v':obj['v'],'ok':False,'mode':'attachment_answer_completion_preview',
                        'poe_send_enabled':False,'file_selection_enabled':False,'code':code}
                elif isinstance(obj,dict) and obj.get('v') == 14:
                    response={'v':14,'ok':False,'mode':'poe_owner_video','code':code,
                              'video_submission_allowed':False,'file_selection_enabled':False,'automatic_retry':False}
                elif isinstance(obj, dict) and obj.get('v') == 13:
                    response = {'v':13, 'ok':False, 'mode':'attachment_idle_refresh_inspection',
                                'nonce':'', 'seq':0, 'poe_send_enabled':False, 'file_selection_enabled':False, 'code':code}
                elif isinstance(obj, dict) and obj.get('v') == 10:
                    response = {'v':10, 'ok':False, 'nonce':obj.get('nonce', ''),
                                'mode':'project_extension_dev', 'code':code}
                elif isinstance(obj, dict) and obj.get('v') in (2,3,4):
                    nonce = obj.get('nonce', '')
                    nonce = nonce if isinstance(nonce, str) and re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', nonce) else ''
                    seq = obj.get('seq') if type(obj.get('seq')) is int and 1 <= obj['seq'] <= 2147483647 else 0
                    response = {'v':obj['v'], 'ok':False, 'nonce':nonce, 'seq':seq, 'code':code,
                                'mode':{2:'browser_mock',3:'poe_text_test',4:'poe_owner_text'}[obj['v']],
                                'poe_send_enabled':obj['v'] in (3,4)}
                else:
                    response = {'v':1, 'ok':False, 'code':code}
                write_message(sys.stdout.buffer, response)
                return 2
            write_message(sys.stdout.buffer,response)
    finally:
        try:
            if browser is not None:
                browser.close()
        except Exception:
            # A lost lease is held by timeout/restart if final cleanup cannot write.
            pass

if __name__ == '__main__':
    raise SystemExit(main())
