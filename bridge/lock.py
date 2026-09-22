"""Single local gateway process. OS releases the lock on process exit."""
from pathlib import Path
from .domain import BridgeError

class ProcessLock:
    def __init__(self, path):
        self.path, self.file = Path(path), None
    def __enter__(self):
        import os
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # On Windows even reading a byte locked by another process raises
        # PermissionError. Inspect its size without touching the locked region.
        self.file = self.path.open('a+b', buffering=0)
        try:
            if os.fstat(self.file.fileno()).st_size == 0:
                self.file.write(b'0')
            self.file.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close(); self.file = None
            raise BridgeError('GATEWAY_ALREADY_RUNNING') from None
        return self
    def __exit__(self, *args):
        if self.file:
            self.file.close()
            self.file = None
