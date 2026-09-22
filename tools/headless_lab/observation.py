"""Read-only Windows sampling for an explicitly launched isolated test process."""
import ctypes
from ctypes import wintypes
import time


def processes():
    class Entry(ctypes.Structure):
        _fields_=[('size',wintypes.DWORD),('usage',wintypes.DWORD),('pid',wintypes.DWORD),
                  ('heap',ctypes.c_size_t),('module',wintypes.DWORD),('threads',wintypes.DWORD),
                  ('parent',wintypes.DWORD),('priority',wintypes.LONG),('flags',wintypes.DWORD),
                  ('exe',wintypes.WCHAR*260)]
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes=[wintypes.DWORD,wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype=wintypes.HANDLE
    kernel.Process32FirstW.argtypes=kernel.Process32NextW.argtypes=[wintypes.HANDLE,ctypes.POINTER(Entry)]
    kernel.CloseHandle.argtypes=[wintypes.HANDLE]
    handle=kernel.CreateToolhelp32Snapshot(2,0)
    if handle==ctypes.c_void_p(-1).value:raise RuntimeError('PROCESS_SNAPSHOT_FAILED')
    result={}
    try:
        entry=Entry();entry.size=ctypes.sizeof(entry)
        ok=kernel.Process32FirstW(handle,ctypes.byref(entry))
        if not ok:raise RuntimeError('PROCESS_SNAPSHOT_FAILED')
        while ok:
            result[int(entry.pid)]=(int(entry.parent),entry.exe.lower())
            ok=kernel.Process32NextW(handle,ctypes.byref(entry))
        if ctypes.get_last_error()!=18:raise RuntimeError('PROCESS_SNAPSHOT_FAILED')
        return result
    finally:kernel.CloseHandle(handle)


def window_sample(pids):
    user=ctypes.WinDLL('user32',use_last_error=True)
    callback=ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    user.EnumWindows.argtypes=[callback,wintypes.LPARAM]
    user.GetWindowThreadProcessId.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.DWORD)]
    user.IsWindowVisible.argtypes=[wintypes.HWND]
    user.GetForegroundWindow.restype=wintypes.HWND
    visible=[];total=[]
    def inspect(hwnd,_):
        pid=wintypes.DWORD();user.GetWindowThreadProcessId(hwnd,ctypes.byref(pid))
        if pid.value in pids:
            total.append(int(hwnd))
            if user.IsWindowVisible(hwnd):visible.append(int(hwnd))
        return True
    if not user.EnumWindows(callback(inspect),0):raise RuntimeError('WINDOW_SAMPLE_FAILED')
    active=wintypes.DWORD();user.GetWindowThreadProcessId(user.GetForegroundWindow(),ctypes.byref(active))
    return {'visible_count':len(visible),'top_level_count':len(total),'owns_foreground':active.value in pids}



def observe(process, seconds=40):
    started=time.monotonic();owned={process.pid};samples=[]
    while process.poll() is None and time.monotonic()-started<seconds:
        current=processes()
        for _ in range(6):
            owned.update(pid for pid,item in current.items() if item[0] in owned)
        samples.append({"elapsed":time.monotonic()-started,**window_sample(owned)})
        time.sleep(.05)
    remaining=owned.intersection(processes())
    return {"pid":process.pid,"exit_code":process.poll(),"normal_exit":process.poll()==0,
            "elapsed_seconds":time.monotonic()-started,"samples":samples,"remaining_owned_processes":sorted(remaining)}
