"""Locked memory for the camp's RAM-only words (Round 26 Q4).

A small anonymous memory region that the kernel is told never to swap (mlock). Sauna vents and the steam on the
rocks are kept here instead of on Python's ordinary heap, so they can't land in swap. Freed slots are zeroed.

The camp process may lock at most 8 MB on this server (systemd's default), so the arena is 6 MB and each vent is
capped at 64 KB. If locking fails (other system, lower limit), the arena still works but `status()` says it isn't
locked, and the privacy notice says so too — it never claims more than is true.
"""
import ctypes
import ctypes.util
import mmap
import threading

ARENA_BYTES = 6 * 1024 * 1024
MAX_ITEM = 64 * 1024

_lock = threading.Lock()
_buf = mmap.mmap(-1, ARENA_BYTES, flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS)
_locked = False
try:
    _libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    _addr = ctypes.addressof(ctypes.c_char.from_buffer(_buf))
    _locked = _libc.mlock(ctypes.c_void_p(_addr), ctypes.c_size_t(ARENA_BYTES)) == 0
except Exception:
    _locked = False

_free: list[tuple[int, int]] = [(0, ARENA_BYTES)]  # (offset, length), sorted
_used: dict[int, tuple[int, int]] = {}             # handle -> (offset, length)
_next = 1


def status() -> dict:
    with _lock:
        used = sum(l for _, l in _used.values())
    return {"locked": _locked, "arena_kb": ARENA_BYTES // 1024, "used_kb": round(used / 1024, 1)}


def store(data: bytes) -> int:
    """Copy bytes into locked memory; returns a handle (0 if the arena is full)."""
    global _next
    data = data[:MAX_ITEM]
    n = max(1, len(data))
    with _lock:
        for i, (off, ln) in enumerate(_free):
            if ln >= n:
                _buf[off:off + len(data)] = data
                if ln == n:
                    _free.pop(i)
                else:
                    _free[i] = (off + n, ln - n)
                h = _next
                _next += 1
                _used[h] = (off, len(data))
                return h
    return 0


def read(handle: int) -> bytes:
    with _lock:
        loc = _used.get(handle)
        return bytes(_buf[loc[0]:loc[0] + loc[1]]) if loc else b""


def free(handle: int) -> int:
    """Zero and release a slot. Returns the number of bytes wiped."""
    with _lock:
        loc = _used.pop(handle, None)
        if not loc:
            return 0
        off, ln = loc
        n = max(1, ln)
        _buf[off:off + n] = b"\x00" * n
        _free.append((off, n))
        _free.sort()
        merged: list[tuple[int, int]] = []
        for o, l in _free:
            if merged and merged[-1][0] + merged[-1][1] == o:
                merged[-1] = (merged[-1][0], merged[-1][1] + l)
            else:
                merged.append((o, l))
        _free[:] = merged
        return ln
