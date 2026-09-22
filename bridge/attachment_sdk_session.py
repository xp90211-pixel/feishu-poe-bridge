"""Explicit SDK lifecycle with a supplied client factory.

The pinned SDK uses a module-global event loop. One adapter may own it in this
process, and must restore it after every SDK task/connection has been drained.
The runtime keeps its gateway/executor locks until this cleanup barrier opens.
"""
import asyncio
import math
import threading
import time

from .attachment_repository import require
from .attachment_runtime import AttachmentPreviewRuntime
from .domain import BridgeError
from .feishu import require_sdk

_SDK_GUARD = threading.Lock()


class AttachmentSdkSession:
    def __init__(self, runtime, *, client_factory, startup_timeout=10, shutdown_timeout=5):
        from .card_gateway_runtime import CardOwnerTextRuntime, CardMixedOwnerRuntime
        from .poe_video_runtime import VideoGatewayRuntime
        from .daily_runtime import DailyGatewayRuntime
        require(type(runtime) in (AttachmentPreviewRuntime, CardOwnerTextRuntime, CardMixedOwnerRuntime, VideoGatewayRuntime, DailyGatewayRuntime) and callable(client_factory),
                'ATTACHMENT_SDK_CONFIGURATION_INVALID')
        for value in (startup_timeout, shutdown_timeout):
            require(type(value) in (int,float) and math.isfinite(value) and .05 <= value <= 30,
                    'ATTACHMENT_SDK_TIMING_INVALID')
        self.runtime, self._factory = runtime, client_factory
        self._startup_timeout, self._shutdown_timeout = startup_timeout, shutdown_timeout
        self._mutex = threading.RLock()
        self._stop, self._ready, self._closed, self._draining, self._sdk_stopped = [threading.Event() for _ in range(5)]
        runtime._bind_sdk(self._sdk_stopped)
        self._state, self._error = 'NEW', None
        self._loop, self._client, self._thread, self._watcher = None, None, None, None
        self._loop_closed, self._sdk_clean, self._guard_owned = True, False, False
        self._closing_connection = None
        self._ping_code = None
        self._tasks = set()

    @property
    def status(self):
        with self._mutex:
            return {'state':self._state,'code':self._error or ('ATTACHMENT_SDK_CONNECTED' if self._state=='CONNECTED'
                else 'ATTACHMENT_SDK_CLOSED' if self._state=='CLOSED' else 'ATTACHMENT_SDK_NOT_READY'),
                'loop_closed':self._loop_closed,'sdk_cleanup_complete':self._sdk_clean,
                'owned_tasks':len(self._tasks),'runtime_state':self.runtime.status['state'],
                'poe_send_enabled':self._state=='CONNECTED' and self.runtime.status['poe_send_enabled']}

    def _record(self, code):
        with self._mutex:
            if self._error is None: self._error=code

    def _fail(self, code):
        self._record(code); self._stop.set()
        self.runtime._fail('ATTACHMENT_SDK_SESSION_FAILED')
        self._stop_loop()

    def _stop_loop(self):
        loop=self._loop
        if loop is None or loop.is_closed(): return
        def stop():
            if not self._draining.is_set(): loop.stop()
        try: loop.call_soon_threadsafe(stop)
        except RuntimeError: pass  # Already closed by the owned SDK thread.

    def _watch(self):
        while not self._sdk_stopped.wait(.05):
            if self.runtime._stop.is_set():
                if not self._stop.is_set() and self.runtime._error is not None:
                    self._record('ATTACHMENT_SDK_RUNTIME_FAILED')
                self._stop.set()
            if self._stop.is_set(): self._stop_loop()

    def _task_factory(self, loop, coroutine, context=None):
        task=asyncio.Task(coroutine,loop=loop,context=context)
        # asyncio's task registry is weak. A task awaiting an otherwise
        # unreferenced Future still belongs to this session until completion.
        self._tasks.add(task)
        def done(finished):
            self._tasks.discard(finished)
            if finished.cancelled(): return
            failure=finished.exception()  # Retrieve without logging task/payload.
            if failure is not None and not self._draining.is_set(): self._fail('ATTACHMENT_SDK_TASK_FAILED')
        task.add_done_callback(done)
        return task

    def _set_connection(self, state):
        if self._stop.is_set(): return
        with self._mutex: self._state=state
        from .poe_video_runtime import VideoGatewayRuntime
        if type(self.runtime) is VideoGatewayRuntime:
            self.runtime.sdk_connection(state.lower())
        else:
            self.runtime._gateway.update_health(connection=state.lower())

    def _instrument(self, client):
        connect, write, disconnect = client._connect, client._write_message, client._disconnect
        async def checked_connect():
            await connect()
            require(client._conn is not None, 'ATTACHMENT_SDK_CONNECTION_NOT_READY')
            if self._stop.is_set(): return
            if self.runtime.status['state']=='PREPARED': self.runtime.activate()
            self._set_connection('CONNECTED'); self._ready.set()
        async def checked_write(data):
            try: return await write(data)
            except Exception:
                from .daily_runtime import DailyGatewayRuntime
                if type(self.runtime) is DailyGatewayRuntime:
                    # Daily mode pauses new submissions while the official SDK
                    # reconnects; already submitted browser work may be observed.
                    self._set_connection('RECONNECTING')
                    # A failed ACK may be swallowed by the SDK's frame handler.
                    # Close its socket so the existing receive/reconnect loop is
                    # actually awakened; changing health alone can stall forever.
                    await client._disconnect()
                else:
                    self._fail('ATTACHMENT_SDK_WRITE_FAILED')
                raise RuntimeError('ATTACHMENT_SDK_WRITE_FAILED') from None
        async def checked_disconnect():
            connection=client._conn
            if connection is not None: self._closing_connection=connection
            await disconnect()
            if connection is not None and self._closing_connection is connection:
                self._closing_connection=None
        client._connect, client._write_message, client._disconnect = checked_connect, checked_write, checked_disconnect
        client.on_reconnecting=lambda: self._set_connection('RECONNECTING')
        client.on_reconnected=lambda: self._set_connection('CONNECTED')

    async def _drain_sdk(self):
        if self._client is not None and self._closing_connection is None:
            self._closing_connection=self._client._conn
        pending=asyncio.all_tasks()-{asyncio.current_task()}
        for task in pending: task.cancel()
        if self._client is not None:
            # SDK 1.7.3's ping loop awaits the next interval in finally even
            # when cancellation interrupted a write. Cancel only that exact
            # SDK coroutine again after it has entered the final sleep. Other
            # tasks retain their own awaited cancellation cleanup.
            pings={task for task in pending if getattr(task.get_coro(),'cr_code',None) is self._ping_code}
            if pings:
                _,waiting=await asyncio.wait(pings,timeout=.05)
                for task in waiting: task.cancel()
        await asyncio.gather(*pending,return_exceptions=True)
        if self._client is not None:
            if self._closing_connection is None: self._closing_connection=self._client._conn
            if self._client._conn is not None:
                await self._client._disconnect()
                self._closing_connection=None
            elif self._closing_connection is not None:
                # SDK disconnect clears its reference in finally, including
                # close() failures. Retain our reference until close succeeds.
                await self._closing_connection.close()
                self._closing_connection=None

    def _cleanup_loop(self, loop):
        while True:
            try:
                loop.run_until_complete(self._drain_sdk())
                loop.run_until_complete(loop.shutdown_asyncgens())
                loop.run_until_complete(loop.shutdown_default_executor())
                break
            except Exception:
                self._record('ATTACHMENT_SDK_CLEANUP_FAILED')
                # Still pending; never open the runtime barrier on a failed
                # close or discard an unconfirmed connection reference.
                loop.run_until_complete(asyncio.sleep(.05))
        loop.close(); asyncio.set_event_loop(None)
        with self._mutex: self._loop_closed=True; self._sdk_clean=True

    def _run(self):
        sdk_runtime=old_loop=sdk_logger=None; old_disabled=old_level=None
        try:
            self.runtime.__enter__()
            require(not self._stop.is_set(), 'ATTACHMENT_SDK_STOPPING')
            loop=asyncio.new_event_loop(); self._loop=loop; self._loop_closed=False
            asyncio.set_event_loop(loop); loop.set_task_factory(self._task_factory)
            lark=require_sdk()
            self._ping_code=lark.ws.Client._ping_loop.__code__
            from lark_oapi.ws import client as sdk_runtime
            from lark_oapi.core.log import logger as sdk_logger
            old_loop=sdk_runtime.loop
            require(old_loop is loop or not old_loop.is_running(), 'ATTACHMENT_SDK_LOOP_IN_USE')
            sdk_runtime.loop=loop
            old_disabled,old_level=sdk_logger.disabled,sdk_logger.level; sdk_logger.disabled=True
            handler=self.runtime.build_event_handler()
            client=self._factory(lark,handler)
            owned=(isinstance(client,lark.ws.Client) and client._cache._cron.get_loop() is loop)
            if owned: self._client=client
            require(owned and client._event_handler is handler and client._conn is None,
                    'ATTACHMENT_SDK_CLIENT_INVALID')
            self._instrument(client)
            if not self._stop.is_set():
                client.start()
                if not self._stop.is_set(): self._fail('ATTACHMENT_SDK_UNEXPECTED_EXIT')
        except Exception:
            if not self._stop.is_set(): self._fail('ATTACHMENT_SDK_START_FAILED')
        finally:
            self._draining.set(); self._stop.set()
            with self._mutex: self._state='STOPPING'
            self.runtime.close(0)
            if self._loop is not None:
                self._cleanup_loop(self._loop)
            else:
                with self._mutex: self._sdk_clean=True
            if sdk_runtime is not None and sdk_runtime.loop is self._loop and old_loop is not None:
                sdk_runtime.loop=old_loop
            if sdk_logger is not None and old_disabled is not None:
                sdk_logger.disabled=old_disabled; sdk_logger.setLevel(old_level)
            self._sdk_stopped.set()
            if self._watcher is not None and self._watcher.ident is not None: self._watcher.join()
            self.runtime.wait_closed(None)
            if self.runtime.status['state']=='FAILED':
                self._record('ATTACHMENT_SDK_RUNTIME_FAILED')
            if self._guard_owned: _SDK_GUARD.release(); self._guard_owned=False
            with self._mutex: self._state='FAILED' if self._error else 'CLOSED'
            self._closed.set()

    def __enter__(self):
        with self._mutex:
            require(self._state=='NEW', 'ATTACHMENT_SDK_ALREADY_STARTED')
            self._state='STARTING'
        try:
            require(_SDK_GUARD.acquire(blocking=False), 'ATTACHMENT_SDK_SESSION_BUSY')
            self._guard_owned=True
            self._thread=threading.Thread(target=self._run,name='attachment-sdk-session',daemon=True)
            self._watcher=threading.Thread(target=self._watch,name='attachment-sdk-watch',daemon=True)
            self._thread.start(); self._watcher.start()
            deadline=time.monotonic()+self._startup_timeout
            while not self._ready.wait(.02):
                require(not self._closed.is_set() and time.monotonic()<deadline, 'ATTACHMENT_SDK_START_TIMEOUT')
            require(not self._stop.is_set() and not self._closed.is_set(), 'ATTACHMENT_SDK_START_FAILED')
            return self
        except Exception:
            self._fail('ATTACHMENT_SDK_START_FAILED')
            if self._thread is None or self._thread.ident is None:
                self._sdk_stopped.set(); self.runtime.close(0)
                if self._guard_owned: _SDK_GUARD.release(); self._guard_owned=False
                self._sdk_clean=True; self._state='FAILED'; self._closed.set()
            self.close(self._shutdown_timeout)
            raise BridgeError('ATTACHMENT_SDK_START_FAILED') from None

    def close(self, timeout=None):
        self._stop.set(); self.runtime.close(0); self._stop_loop()
        with self._mutex:
            if self._state=='NEW':
                self._sdk_clean=True; self._sdk_stopped.set(); self._state='CLOSED'; self._closed.set()
        done=self._closed.wait(self._shutdown_timeout if timeout is None else timeout)
        if done and self._thread is not None and self._thread.ident is not None and self._thread is not threading.current_thread():
            self._thread.join(.5)
        return done

    def wait_closed(self, timeout=0): return self._closed.wait(timeout)

    def __exit__(self,*_):
        if not self.close(): raise BridgeError('ATTACHMENT_SDK_SHUTDOWN_PENDING')
