"""User-session listener. Block in ReadDirectoryChangesW; never poll or probe nodes."""
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import threading
import time

WORK = Path(__file__).resolve().parent


def relevant(data, name):
    # Zero bytes means kernel buffer overflow: reconcile the current file once.
    if not data:
        return True
    pos = 0
    while pos + 12 <= len(data):
        step, _, size = struct.unpack_from('<III', data, pos)
        if pos + 12 + size > len(data):
            return True
        entry = data[pos + 12:pos + 12 + size].decode('utf-16-le')
        if entry.casefold() == name.casefold():
            return True
        if not step:
            return False
        pos += step
    return True


def listen(path, dirty):
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    open_dir = kernel.CreateFileW
    open_dir.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                         wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    open_dir.restype = wintypes.HANDLE
    read = kernel.ReadDirectoryChangesW
    read.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, wintypes.BOOL,
                     wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID, wintypes.LPVOID]
    read.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = open_dir(str(path.parent), 1, 7, None, 3, 0x02000000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        buf = ctypes.create_string_buffer(32768)
        size = wintypes.DWORD()
        dirty.set()  # Catch changes made while logged off or the task was stopped.
        while True:
            if not read(handle, buf, len(buf), False, 0x01 | 0x08 | 0x10,
                        ctypes.byref(size), None, None):
                raise ctypes.WinError(ctypes.get_last_error())
            if relevant(buf.raw[:size.value], path.name):
                dirty.set()
    finally:
        kernel.CloseHandle(handle)


def dispatch(path, dirty, trigger, quiet=2):
    last = None
    while True:
        dirty.wait()  # No timer when idle.
        dirty.clear()
        if dirty.wait(quiet):
            continue
        try:
            digest = hashlib.sha256(path.read_bytes()).digest()
        except FileNotFoundError:
            continue  # Rename/replace produces another directory notification.
        if digest != last:
            trigger()
            last = digest


def main():
    runtime = json.loads((WORK / 'clash-guard-runtime.json').read_text(encoding='utf-8'))
    path = Path(runtime['subscription'])
    dirty = threading.Event()
    def consume():
        try:
            def trigger():
                subprocess.run(['schtasks', '/Run', '/TN', 'ClashGuard'], check=True,
                               creationflags=subprocess.CREATE_NO_WINDOW, timeout=30)
            dispatch(path, dirty, trigger)
        finally:
            os._exit(1)  # Scheduler restart policy handles transient errors.
    threading.Thread(target=consume, daemon=True).start()
    listen(path, dirty)


if __name__ == '__main__':
    main()
