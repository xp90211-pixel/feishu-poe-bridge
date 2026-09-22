"""Synthetic reply-worker quiescence for pending-notice restart fixtures."""
import threading


class ReplyPollGate:
    def __init__(self):
        self._lock = threading.Lock()
        self._paused = False

    def wrap(self, poll):
        def guarded(*args, **kwargs):
            with self._lock:
                if not self._paused:
                    return poll(*args, **kwargs)
        return guarded

    def pause(self):
        # Complete any current poll before acknowledging that later polls are
        # held. The production worker and shutdown implementation are unchanged.
        if not self._lock.acquire(timeout=4):
            raise RuntimeError('SYNTHETIC_REPLY_PAUSE_TIMEOUT')
        try:
            self._paused = True
        finally:
            self._lock.release()
