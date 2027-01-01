"""Bound subprocess trees and use a kernel-held project lock."""
import ctypes
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time


class WorkerError(RuntimeError):
    pass


NO_LINE = object()


class ProjectLock:
    def __init__(self, path):
        self.path = path

    def __enter__(self):
        self.file = self.path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise WorkerError("A task already owns this project.") from None
        return self

    def __exit__(self, *_):
        self.file.close()


# The bootstrap cannot launch the actual CLI until it belongs to the job.
BOOTSTRAP = """import json, subprocess, sys
with open(sys.stdin.fileno(), 'rb', buffering=0, closefd=False) as data:
    line = bytearray()
    while not line.endswith(b'\\n'):
        b = data.read(1)
        if not b:
            sys.exit(124)
        line.extend(b)
argv = json.loads(line)
p = subprocess.Popen(argv)
sys.exit(p.wait())
"""


class WindowsJob:
    def __init__(self, pid):
        from ctypes import wintypes as w

        class Basic(ctypes.Structure):
            _fields_ = [("processTime", ctypes.c_int64), ("jobTime", ctypes.c_int64),
                        ("flags", w.DWORD), ("min", ctypes.c_size_t), ("max", ctypes.c_size_t),
                        ("active", w.DWORD), ("affinity", ctypes.c_size_t),
                        ("priority", w.DWORD), ("scheduling", w.DWORD)]

        class Extended(ctypes.Structure):
            _fields_ = [("basic", Basic), ("io", ctypes.c_uint64 * 6),
                        ("memory", ctypes.c_size_t * 4)]

        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateJobObjectW.argtypes = [w.LPVOID, w.LPCWSTR]
        k.CreateJobObjectW.restype = w.HANDLE
        k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        k.OpenProcess.restype = w.HANDLE
        k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD]
        k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
        k.CloseHandle.argtypes = [w.HANDLE]
        self.kernel = k
        self.handle = k.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        process = k.OpenProcess(0x0101, False, pid)
        limits = Extended()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        try:
            if not process or not k.SetInformationJobObject(self.handle, 9, ctypes.byref(limits),
                                                             ctypes.sizeof(limits)):
                raise ctypes.WinError(ctypes.get_last_error())
            if not k.AssignProcessToJobObject(self.handle, process):
                raise ctypes.WinError(ctypes.get_last_error())
        except BaseException:
            self.close()
            raise
        finally:
            if process:
                k.CloseHandle(process)

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


class OwnedProcess:
    """Terminate descendants even after the client exits or the owner crashes on Windows."""
    def __init__(self, argv, cwd, env):
        self.job = None
        self.closed = threading.Event()
        self.lines = queue.Queue(maxsize=256)
        self.stderr = bytearray()
        windows = os.name == "nt"
        self.process = subprocess.Popen(
            [sys.executable, "-I", "-c", BOOTSTRAP] if windows else argv,
            cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, start_new_session=not windows,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if windows else 0,
        )
        self.readers = []
        try:
            if windows:
                self.job = WindowsJob(self.process.pid)
                self.send(json.dumps(argv, ensure_ascii=True))
            for pipe, errors in ((self.process.stdout, False), (self.process.stderr, True)):
                reader = threading.Thread(target=self.drain, args=(pipe, errors), daemon=True)
                reader.start()
                self.readers.append(reader)
        except BaseException:
            self.close()
            raise

    def send(self, line):
        self.process.stdin.write((line + "\n").encode("utf-8"))
        self.process.stdin.flush()

    def drain(self, pipe, errors):
        while not self.closed.is_set():
            line = pipe.readline(262145)
            if not line:
                break
            if errors:
                self.stderr.extend(line[-16384:])
                if len(self.stderr) > 16384:
                    del self.stderr[:-16384]
                continue
            while not self.closed.is_set():
                try:
                    self.lines.put(line, timeout=0.1)
                    break
                except queue.Full:
                    pass
        if not errors:
            while not self.closed.is_set():
                try:
                    self.lines.put(None, timeout=0.1)
                    break
                except queue.Full:
                    pass

    def receive(self, deadline, cancelled):
        while time.monotonic() < deadline:
            if cancelled():
                raise WorkerError("cancelled")
            try:
                line = self.lines.get(timeout=0.15)
            except queue.Empty:
                continue
            return line.decode("utf-8", errors="replace") if line is not None else None
        raise WorkerError("timeout")

    def poll_line(self, seconds=0.1):
        try:
            line = self.lines.get(timeout=seconds)
        except queue.Empty:
            return NO_LINE
        return line.decode("utf-8", errors="replace") if line is not None else None

    def collect(self, seconds, cancelled, limit=1048576):
        self.process.stdin.close()
        deadline = time.monotonic() + seconds
        parts = []
        size = 0
        while (line := self.receive(deadline, cancelled)) is not None:
            size += len(line)
            if size > limit:
                raise WorkerError("output limit")
            parts.append(line)
        while self.process.poll() is None:
            if cancelled():
                raise WorkerError("cancelled")
            if time.monotonic() >= deadline:
                raise WorkerError("timeout")
            time.sleep(0.05)
        for reader in self.readers:
            reader.join(timeout=0.1)
        return self.process.returncode, "".join(parts), bytes(self.stderr).decode("utf-8", "replace")

    def close(self):
        self.closed.set()
        if self.job:
            self.job.close()
        elif os.name != "nt":
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=5)
        for reader in self.readers:
            reader.join(timeout=1)
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            stream.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
