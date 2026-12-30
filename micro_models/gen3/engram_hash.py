#!/usr/bin/env python3
"""Shared exact 11-head Engram hashing, Q8_0 quantization, and CPO2 binary I/O
for Camp MBP Gen 3 (CPOE v2). Bit-identical to chapel_poet_v2.c.
"""
from __future__ import annotations

import struct
from pathlib import Path
import numpy as np

ENGRAM_SLOTS = 1_048_576  # 1 << 20
ENGRAM_MASK = ENGRAM_SLOTS - 1
ENGRAM_DIM = 64
ENGRAM_HEADS = 11
ENGRAM_SCALE = 1.0 / 127.0
PAD_SENTINEL = np.uint64(0xFFFFFFFF)

_C1 = np.uint64(0x9E3779B97F4A7C15)
_M1 = np.uint64(0xBF58476D1CE4E5B9)
_M2 = np.uint64(0x94D049BB133111EB)


def _mix64(x: np.ndarray) -> np.ndarray:
    x = x ^ (x >> np.uint64(30))
    x = x * _M1
    x = x ^ (x >> np.uint64(27))
    x = x * _M2
    x = x ^ (x >> np.uint64(31))
    return x


def _hash_head_vec(head_id: int, a: np.ndarray, b: np.ndarray, d: np.ndarray, e: np.ndarray) -> np.ndarray:
    with np.errstate(over="ignore"):
        init = np.uint64((int(_C1) * (head_id + 1)) & 0xFFFFFFFFFFFFFFFF)
        h = np.full_like(a, init, dtype=np.uint64)
        h = _mix64(h ^ a)
        h = _mix64(h ^ b)
        h = _mix64(h ^ d)
        h = _mix64(h ^ e)
    return (h & np.uint64(ENGRAM_MASK)).astype(np.int64)


def compute_engram_indices(raw_ids: np.ndarray, canon_lut: np.ndarray) -> np.ndarray:
    """Compute [B, T, 11] int64 Engram slot indices for raw_ids [B, T] (or [T]).
    100% bit-identical to chapel_poet_v2.c hash_head()."""
    squeeze = False
    if raw_ids.ndim == 1:
        raw_ids = raw_ids[None, :]
        squeeze = True
    B, T = raw_ids.shape
    raw_u = raw_ids.astype(np.uint64)
    canon_u = canon_lut[raw_ids].astype(np.uint64)
    zero = np.zeros((B, T), dtype=np.uint64)

    def shift(arr: np.ndarray, k: int) -> np.ndarray:
        if k == 0:
            return arr
        out = np.full((B, T), PAD_SENTINEL, dtype=np.uint64)
        if k < T:
            out[:, k:] = arr[:, :-k]
        return out

    r0 = raw_u
    r1 = shift(raw_u, 1)
    c0 = canon_u
    c1 = shift(canon_u, 1)
    c2 = shift(canon_u, 2)
    c3 = shift(canon_u, 3)
    c4 = shift(canon_u, 4)
    c5 = shift(canon_u, 5)
    c6 = shift(canon_u, 6)
    c7 = shift(canon_u, 7)
    c8 = shift(canon_u, 8)

    out = np.empty((B, T, ENGRAM_HEADS), dtype=np.int64)
    out[:, :, 0] = _hash_head_vec(0, r1, r0, zero, zero)  # exact raw 2-gram
    out[:, :, 1] = _hash_head_vec(1, c1, c0, zero, zero)  # canonical 2-gram
    out[:, :, 2] = _hash_head_vec(2, c2, c1, c0, zero)    # canonical 3-gram
    out[:, :, 3] = _hash_head_vec(3, c3, c2, c1, c0)      # canonical 4-gram
    out[:, :, 4] = _hash_head_vec(4, c2, c0, zero, zero)  # skip span 3
    out[:, :, 5] = _hash_head_vec(5, c3, c0, zero, zero)  # skip span 4
    out[:, :, 6] = _hash_head_vec(6, c4, c0, zero, zero)  # skip span 5
    out[:, :, 7] = _hash_head_vec(7, c5, c0, zero, zero)  # skip span 6
    out[:, :, 8] = _hash_head_vec(8, c6, c0, zero, zero)  # skip span 7
    out[:, :, 9] = _hash_head_vec(9, c7, c0, zero, zero)  # skip span 8
    out[:, :, 10] = _hash_head_vec(10, c8, c4, c0, zero)  # 3-token anchor ring
    return out[0] if squeeze else out


def quantize_q8_0(w: np.ndarray) -> bytes:
    """Quantize a 2D float32 array [rows, cols] (cols % 32 == 0) into Q8_0 blocks:
    per 32-element block: float32 scale + 32 x int8."""
    w = np.ascontiguousarray(w, dtype=np.float32)
    rows, cols = w.shape
    assert cols % 32 == 0, f"cols={cols} must be divisible by 32"
    nb = cols // 32
    blocks = w.reshape(rows * nb, 32)
    max_abs = np.max(np.abs(blocks), axis=1)
    scales = np.where(max_abs > 0, max_abs / 127.0, 0.0).astype(np.float32)
    inv = np.where(scales > 0, 1.0 / scales, 0.0).astype(np.float32)
    qs = np.clip(np.rint(blocks * inv[:, None]), -127, 127).astype(np.int8)
    # Interleave [scale(4B), qs(32B)] per block cleanly using a structured dtype
    dt = np.dtype([("s", "<f4"), ("q", "i1", (32,))])
    packed = np.empty(rows * nb, dtype=dt)
    packed["s"] = scales
    packed["q"] = qs
    return packed.tobytes()


def dequantize_q8_0(raw: bytes, rows: int, cols: int) -> np.ndarray:
    nb = cols // 32
    dt = np.dtype([("s", "<f4"), ("q", "i1", (32,))])
    packed = np.frombuffer(raw, dtype=dt, count=rows * nb)
    w = packed["q"].astype(np.float32) * packed["s"][:, None]
    return w.reshape(rows, cols)


def save_engram_bin(path: Path, table_float: np.ndarray, scale: float = ENGRAM_SCALE) -> None:
    """Write ENG2 64-byte header + [ENGRAM_SLOTS, ENGRAM_DIM] int8 table."""
    assert table_float.shape == (ENGRAM_SLOTS, ENGRAM_DIM)
    q = np.clip(np.rint(table_float / scale), -127, 127).astype(np.int8)
    save_engram_int8(path, q, scale=scale)


def save_engram_int8(path: Path, table_i8: np.ndarray, scale: float = ENGRAM_SCALE) -> None:
    assert table_i8.shape == (ENGRAM_SLOTS, ENGRAM_DIM) and table_i8.dtype == np.int8
    hdr = struct.pack(
        "<4sIIIIf40x",
        b"ENG2",
        2,
        ENGRAM_SLOTS,
        ENGRAM_DIM,
        ENGRAM_HEADS,
        float(scale),
    )
    assert len(hdr) == 64
    with open(path, "wb") as f:
        f.write(hdr)
        f.write(np.ascontiguousarray(table_i8).tobytes())


def load_engram_int8(path: Path) -> tuple[np.ndarray, float]:
    with open(path, "rb") as f:
        hdr = f.read(64)
        magic, ver, slots, dim, heads, scale = struct.unpack("<4sIIIIf40x", hdr)
        assert magic == b"ENG2" and ver == 2 and slots == ENGRAM_SLOTS and dim == ENGRAM_DIM and heads == ENGRAM_HEADS
        data = np.frombuffer(f.read(slots * dim), dtype=np.int8).reshape(slots, dim).copy()
    return data, scale
