#!/usr/bin/env python3
"""Camp MBP Gen 3 (CPOE v2) Trainer & Q8_0 + INT8 Engram Exporter.
Architecture:
  - Shared 4,096-vocab Byte-BPE + canonical LUT
  - Looped Transformer Core: dim=512, hidden=1408, heads=8, max_seq_len=512
    Prelude (B0, B1) -> Looped Core (B2..B5 x R, prelude anchor betas) -> Coda (B6, B7)
    R=2 normal (~40.8M effective core), R=3 Lookout Fort (~53.6M effective core)
  - External 64 MiB O(1) INT8 Engram (1,048,576 x 64 = 67.1M memory params)
    11 multi-granularity hash heads, DeepSeek-style contextual gate after B0 and before B6
    15% ENGRAM=OFF training dropout + QAT-STE in [-1, 1] at 1/127 grid.
100% resumable (--resume) with atomic checkpointing and live logging.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import struct
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

from bpe_4k import BOS_ID, EOS_ID, ByteBPE4K
from engram_hash import (
    ENGRAM_DIM,
    ENGRAM_HEADS,
    ENGRAM_SCALE,
    ENGRAM_SLOTS,
    compute_engram_indices,
    quantize_q8_0,
    save_engram_bin,
)

DIM = 512
HIDDEN_DIM = 1408
N_HEADS = 8
HEAD_DIM = DIM // N_HEADS
N_PRE = 2
N_LOOP = 4
N_CODA = 2
N_BLOCKS = N_PRE + N_LOOP + N_CODA  # 8 unique blocks
MAX_SEQ_LEN = 512
ROPE_THETA = 10000.0


class RMSNorm(nn.Module):
    def __init__(self, dim: int, eps: float = 1e-5):
        super().__init__()
        self.eps = eps
        self.weight = nn.Parameter(torch.ones(dim))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        norm = torch.rsqrt(x.float().pow(2).mean(-1, keepdim=True) + self.eps)
        return (x.float() * norm).type_as(x) * self.weight


def precompute_rope(head_dim: int, max_seq: int, theta: float = ROPE_THETA, device: torch.device | None = None):
    freqs = 1.0 / (theta ** (torch.arange(0, head_dim, 2, dtype=torch.float32, device=device) / head_dim))
    t = torch.arange(max_seq, dtype=torch.float32, device=device)
    angles = torch.outer(t, freqs)  # [T, hd/2]
    return torch.cos(angles), torch.sin(angles)


def apply_rope(x: torch.Tensor, cos: torch.Tensor, sin: torch.Tensor) -> torch.Tensor:
    # x: [B, H, T, hd], interleaved pairs (2i, 2i+1) to match chapel_poet_v2.c
    T = x.shape[2]
    c = cos[:T].unsqueeze(0).unsqueeze(0)  # [1, 1, T, hd/2]
    s = sin[:T].unsqueeze(0).unsqueeze(0)
    xf = x.float()
    x0 = xf[..., 0::2]
    x1 = xf[..., 1::2]
    out0 = x0 * c - x1 * s
    out1 = x0 * s + x1 * c
    out = torch.stack((out0, out1), dim=-1).flatten(-2)
    return out.type_as(x)


class EngramSite(nn.Module):
    def __init__(self, dim: int = DIM, engram_dim: int = ENGRAM_DIM):
        super().__init__()
        self.engram_dim = engram_dim
        self.wv = nn.Linear(engram_dim, dim, bias=False)
        self.wq = nn.Linear(dim, engram_dim, bias=False)
        self.wk = nn.Linear(engram_dim, engram_dim, bias=False)
        self.q_norm = RMSNorm(engram_dim)
        self.k_norm = RMSNorm(engram_dim)
        self.gate_bias = nn.Parameter(torch.tensor([-2.0], dtype=torch.float32))
        nn.init.normal_(self.wv.weight, std=0.02)
        nn.init.normal_(self.wq.weight, std=0.02)
        nn.init.normal_(self.wk.weight, std=0.02)

    def forward(self, x: torch.Tensor, e_raw: torch.Tensor) -> torch.Tensor:
        v = self.wv(e_raw)
        q = self.q_norm(self.wq(x))
        k = self.k_norm(self.wk(e_raw))
        dot = (q.float() * k.float()).sum(dim=-1, keepdim=True) / math.sqrt(self.engram_dim)
        gate = torch.sigmoid(dot + self.gate_bias).type_as(x)
        return x + gate * v


class TransformerBlock(nn.Module):
    def __init__(self, dim: int = DIM, hidden_dim: int = HIDDEN_DIM, n_heads: int = N_HEADS):
        super().__init__()
        self.n_heads = n_heads
        self.head_dim = dim // n_heads
        self.rms_att = RMSNorm(dim)
        self.wq = nn.Linear(dim, dim, bias=False)
        self.wk = nn.Linear(dim, dim, bias=False)
        self.wv = nn.Linear(dim, dim, bias=False)
        self.wo = nn.Linear(dim, dim, bias=False)
        self.rms_ffn = RMSNorm(dim)
        self.w1 = nn.Linear(dim, hidden_dim, bias=False)
        self.w2 = nn.Linear(hidden_dim, dim, bias=False)
        self.w3 = nn.Linear(dim, hidden_dim, bias=False)

    def forward(self, x: torch.Tensor, cos: torch.Tensor, sin: torch.Tensor) -> torch.Tensor:
        B, T, C = x.shape
        h = self.rms_att(x)
        q = self.wq(h).view(B, T, self.n_heads, self.head_dim).transpose(1, 2)
        k = self.wk(h).view(B, T, self.n_heads, self.head_dim).transpose(1, 2)
        v = self.wv(h).view(B, T, self.n_heads, self.head_dim).transpose(1, 2)
        q = apply_rope(q, cos, sin)
        k = apply_rope(k, cos, sin)
        attn = F.scaled_dot_product_attention(q, k, v, is_causal=True)
        attn = attn.transpose(1, 2).contiguous().view(B, T, C)
        x = x + self.wo(attn)

        h2 = self.rms_ffn(x)
        x = x + self.w2(F.silu(self.w1(h2)) * self.w3(h2))
        return x


class CPOEv2(nn.Module):
    def __init__(self, vocab_size: int = 4096):
        super().__init__()
        self.vocab_size = vocab_size
        self.tok_emb = nn.Embedding(vocab_size, DIM)
        self.engram_table = nn.Embedding(ENGRAM_SLOTS, ENGRAM_DIM)
        self.engram_sites = nn.ModuleList([EngramSite(DIM, ENGRAM_DIM) for _ in range(2)])
        self.blocks = nn.ModuleList([TransformerBlock(DIM, HIDDEN_DIM, N_HEADS) for _ in range(N_BLOCKS)])
        self.loop_betas = nn.Parameter(torch.full((4,), -2.0, dtype=torch.float32))
        self.rms_final = RMSNorm(DIM)

        # Init
        nn.init.normal_(self.tok_emb.weight, std=0.02)
        nn.init.normal_(self.engram_table.weight, std=0.02)
        for blk in self.blocks:
            for lin in (blk.wq, blk.wk, blk.wv, blk.w1, blk.w3):
                nn.init.normal_(lin.weight, std=0.02)
            # Residual output scaling for 12-layer effective depth
            for lin in (blk.wo, blk.w2):
                nn.init.normal_(lin.weight, std=0.02 / math.sqrt(2 * 12))

        cos, sin = precompute_rope(HEAD_DIM, MAX_SEQ_LEN, ROPE_THETA)
        self.register_buffer("rope_cos", cos, persistent=False)
        self.register_buffer("rope_sin", sin, persistent=False)

    def lookup_engram(self, slot_ids: torch.Tensor) -> torch.Tensor:
        # slot_ids: [B, T, 11]
        e = self.engram_table(slot_ids)  # [B, T, 11, 64]
        e_clamped = e.clamp(-1.0, 1.0)
        e_q = torch.round(e_clamped * 127.0) / 127.0
        e_ste = e_clamped + (e_q - e_clamped).detach()
        return e_ste.mean(dim=2)  # [B, T, 64]

    def forward(
        self,
        input_ids: torch.Tensor,
        slot_ids: torch.Tensor | None = None,
        loops: int = 2,
        engram_on: bool = True,
    ) -> torch.Tensor:
        x = self.tok_emb(input_ids)
        e_raw = self.lookup_engram(slot_ids).type_as(x) if (engram_on and slot_ids is not None) else None

        # Prelude: B0 -> Engram site 0 -> B1
        x = self.blocks[0](x, self.rope_cos, self.rope_sin)
        if e_raw is not None:
            x = self.engram_sites[0](x, e_raw)
        x = self.blocks[1](x, self.rope_cos, self.rope_sin)
        h_pre = x

        # Looped Core: B2..B5 x loops with prelude anchor on r >= 1
        for r in range(loops):
            if r > 0:
                beta = torch.sigmoid(self.loop_betas[r - 1]).type_as(x)
                x = x + beta * h_pre
            for bi in range(N_PRE, N_PRE + N_LOOP):
                x = self.blocks[bi](x, self.rope_cos, self.rope_sin)

        # Coda: Engram site 1 -> B6 -> B7
        if e_raw is not None:
            x = self.engram_sites[1](x, e_raw)
        for bi in range(N_PRE + N_LOOP, N_BLOCKS):
            x = self.blocks[bi](x, self.rope_cos, self.rope_sin)

        x = self.rms_final(x)
        return F.linear(x, self.tok_emb.weight)


def export_cpo2(model: CPOEv2, tok: ByteBPE4K, core_out: Path, engram_out: Path | None = None) -> None:
    """Export CPOEv2 to pure-C Q8_0 binary (CPO2) + standalone 64 MiB INT8 Engram (ENG2)."""
    sd = {k: v.detach().cpu().float().numpy() for k, v in model.state_dict().items()}
    betas = sd["loop_betas"]
    hdr = struct.pack(
        "<4sIIIIIIIIIIIIIfffff",
        b"CPO2",
        2,  # version
        len(tok.vocab),
        DIM,
        HIDDEN_DIM,
        N_BLOCKS,
        N_PRE,
        N_LOOP,
        N_CODA,
        N_HEADS,
        MAX_SEQ_LEN,
        ENGRAM_DIM,
        ENGRAM_SLOTS,
        len(tok.merges),
        float(ROPE_THETA),
        float(betas[0]),
        float(betas[1]),
        float(betas[2]),
        float(betas[3]),
    )
    tmp_core = core_out.with_suffix(".bin.tmp")
    with open(tmp_core, "wb") as f:
        f.write(hdr)
        # Tokenizer vocab + merges + canonical LUT
        for b in tok.vocab:
            f.write(struct.pack("<H", len(b)))
            f.write(b)
        for a, b, m in tok.merges:
            f.write(struct.pack("<HHH", a, b, m))
        f.write(np.asarray(tok.canon_lut, dtype="<u2").tobytes())

        # 1. tok_emb (Q8_0)
        f.write(quantize_q8_0(sd["tok_emb.weight"]))
        # 2. Engram sites (FP32)
        for s in range(2):
            for name in ("wv.weight", "wq.weight", "wk.weight", "q_norm.weight", "k_norm.weight", "gate_bias"):
                f.write(np.ascontiguousarray(sd[f"engram_sites.{s}.{name}"], dtype="<f4").tobytes())
        # 3. 8 Transformer blocks
        for bi in range(N_BLOCKS):
            p = f"blocks.{bi}."
            f.write(np.ascontiguousarray(sd[p + "rms_att.weight"], dtype="<f4").tobytes())
            for wname in ("wq.weight", "wk.weight", "wv.weight", "wo.weight"):
                f.write(quantize_q8_0(sd[p + wname]))
            f.write(np.ascontiguousarray(sd[p + "rms_ffn.weight"], dtype="<f4").tobytes())
            for wname in ("w1.weight", "w2.weight", "w3.weight"):
                f.write(quantize_q8_0(sd[p + wname]))
        # 4. rms_final
        f.write(np.ascontiguousarray(sd["rms_final.weight"], dtype="<f4").tobytes())
    os.replace(tmp_core, core_out)

    if engram_out is not None:
        tmp_eng = engram_out.with_suffix(".bin.tmp")
        save_engram_bin(tmp_eng, np.clip(sd["engram_table.weight"], -1.0, 1.0), scale=ENGRAM_SCALE)
        os.replace(tmp_eng, engram_out)


def prepare_token_caches(root: Path, tok: ByteBPE4K) -> tuple[np.ndarray, np.ndarray]:
    train_p = root / "corpus" / "train_tokens.npy"
    val_p = root / "corpus" / "val_tokens.npy"
    if train_p.exists() and val_p.exists():
        tr = np.load(train_p, mmap_mode="r")
        va = np.load(val_p, mmap_mode="r")
        print(f"[CACHE] Loaded train={len(tr):,} tok, val={len(va):,} tok", flush=True)
        return tr, va

    t0 = time.time()
    print("[TOK] Tokenizing shared literature + 6x Choir into cached uint16 arrays...", flush=True)
    pd_entries = [e.strip() for e in (root / "corpus" / "shared_literature.txt").read_text("utf-8").split("<|entry|>") if e.strip()]
    ch_entries = [e.strip() for e in (root / "corpus" / "all_choirs.txt").read_text("utf-8").split("<|entry|>") if e.strip()]

    rng = random.Random(42)
    rng.shuffle(pd_entries)
    rng.shuffle(ch_entries)

    n_val_pd = max(200, int(len(pd_entries) * 0.03))
    n_val_ch = max(100, int(len(ch_entries) * 0.05))
    val_entries = pd_entries[:n_val_pd] + ch_entries[:n_val_ch]
    train_entries = pd_entries[n_val_pd:] + ch_entries[n_val_ch:] * 6  # 6x Choir presence in shared base
    rng.shuffle(train_entries)

    def encode_list(entries: list[str], label: str) -> np.ndarray:
        ids: list[int] = []
        for idx, e in enumerate(entries):
            ids.extend(tok.encode(e, add_bos=True, add_eos=True))
            if (idx + 1) % 5000 == 0:
                print(f"  [{label}] {idx+1}/{len(entries)} entries ({len(ids):,} tok) in {time.time()-t0:.1f}s", flush=True)
        return np.asarray(ids, dtype=np.uint16)

    tr_arr = encode_list(train_entries, "train")
    va_arr = encode_list(val_entries, "val")
    np.save(train_p, tr_arr)
    np.save(val_p, va_arr)
    print(f"[TOK DONE] train={len(tr_arr):,} tok ({train_p.stat().st_size/1e6:.1f} MB), val={len(va_arr):,} tok in {time.time()-t0:.1f}s", flush=True)
    return np.load(train_p, mmap_mode="r"), np.load(val_p, mmap_mode="r")


def sample_batch(tokens: np.ndarray, canon_lut: np.ndarray, batch_size: int, seq_len: int, rng: np.random.Generator):
    max_start = len(tokens) - seq_len - 1
    starts = rng.integers(0, max_start, size=batch_size)
    x = np.stack([tokens[s: s + seq_len] for s in starts], axis=0).astype(np.int64)
    y = np.stack([tokens[s + 1: s + seq_len + 1] for s in starts], axis=0).astype(np.int64)
    slots = compute_engram_indices(x, canon_lut)
    return x, y, slots


@torch.no_grad()
def evaluate(model: CPOEv2, val_toks: np.ndarray, canon_lut: np.ndarray, device: torch.device, batch_size: int, seq_len: int, n_batches: int = 16):
    model.eval()
    rng = np.random.default_rng(1234)
    results = {}
    for name, loops, eng_on in (("r2_on", 2, True), ("r2_off", 2, False), ("r3_on", 3, True)):
        losses = []
        for _ in range(n_batches):
            x_np, y_np, s_np = sample_batch(val_toks, canon_lut, batch_size, seq_len, rng)
            x = torch.from_numpy(x_np).to(device)
            y = torch.from_numpy(y_np).to(device)
            s = torch.from_numpy(s_np).to(device) if eng_on else None
            with torch.autocast(device_type=device.type, dtype=torch.bfloat16, enabled=(device.type == "mps")):
                logits = model(x, s, loops=loops, engram_on=eng_on)
                loss = F.cross_entropy(logits.float().view(-1, logits.size(-1)), y.view(-1))
            losses.append(loss.item())
        results[name] = float(np.mean(losses))
    model.train()
    return results


def append_log(log_path: Path, line: str) -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(f"- `{ts}` {line}\n")


def write_status(status_path: Path, payload: dict) -> None:
    tmp = status_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp, status_path)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=".")
    ap.add_argument("--steps", type=int, default=6000)
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--grad-accum", type=int, default=2)
    ap.add_argument("--seq-len", type=int, default=512)
    ap.add_argument("--lr", type=float, default=6e-4)
    ap.add_argument("--engram-lr", type=float, default=3e-3)
    ap.add_argument("--save-every", type=int, default=200)
    ap.add_argument("--eval-every", type=int, default=200)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--export-only", action="store_true")
    args = ap.parse_args()

    root = Path(args.dir)
    ckpt_dir = root / "checkpoints"
    out_dir = root / "models"
    ckpt_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    tok = ByteBPE4K.load(root / "tokenizer_4k.json")
    canon_lut = np.asarray(tok.canon_lut, dtype=np.int64)
    device = torch.device("mps" if torch.backends.mps.is_available() else "cpu")

    model = CPOEv2(vocab_size=len(tok.vocab)).to(device)
    state_path = ckpt_dir / "base_state.pt"
    best_path = ckpt_dir / "base_best.pt"
    log_path = root / "GEN3_LOG.md"
    status_path = root / "gen3_status.json"

    if args.export_only:
        src = best_path if best_path.exists() else state_path
        ckpt = torch.load(src, map_location="cpu", weights_only=False)
        model.load_state_dict(ckpt["model"])
        export_cpo2(model, tok, out_dir / "gen3_core_q8.bin", out_dir / "engram_base.bin")
        print(f"[EXPORTED] from {src} -> {out_dir}", flush=True)
        return

    tr_toks, va_toks = prepare_token_caches(root, tok)

    engram_params = [model.engram_table.weight]
    core_params = [p for n, p in model.named_parameters() if n != "engram_table.weight"]
    opt = torch.optim.AdamW(
        [
            {"params": core_params, "lr": args.lr, "weight_decay": 0.1},
            {"params": engram_params, "lr": args.engram_lr, "weight_decay": 0.0},
        ],
        betas=(0.9, 0.95),
    )

    start_step = 0
    best_val = float("inf")
    if args.resume and state_path.exists():
        ckpt = torch.load(state_path, map_location="cpu", weights_only=False)
        model.load_state_dict(ckpt["model"])
        opt.load_state_dict(ckpt["opt"])
        start_step = int(ckpt["step"])
        best_val = float(ckpt.get("best_val", float("inf")))
        print(f"[RESUME] Resumed from step {start_step} (best_val={best_val:.4f})", flush=True)
        append_log(log_path, f"Resumed Gen 3 Base training at step `{start_step}/{args.steps}` (best val `{best_val:.4f}`).")
    else:
        n_core = sum(p.numel() for p in core_params)
        n_eng = sum(p.numel() for p in engram_params)
        print(f"[INIT] CPOE v2 on {device} | unique core={n_core:,} | engram={n_eng:,} | steps={args.steps}", flush=True)
        append_log(
            log_path,
            f"Started Gen 3 Base (`CPOE v2`) on `{device}`: unique core `{n_core:,}` (`~40.8M` eff R=2 / `~53.6M` eff R=3) + Engram `{n_eng:,}` (`64 MiB`), target `{args.steps}` steps.",
        )

    rng = np.random.default_rng(2026 + start_step)
    warmup = min(300, max(50, args.steps // 20))
    t_start = time.time()
    t_window = time.time()
    win_loss = 0.0
    win_n = 0

    for step in range(start_step + 1, args.steps + 1):
        # Cosine LR schedule
        if step <= warmup:
            lr_mult = step / warmup
        else:
            prog = (step - warmup) / max(1, args.steps - warmup)
            lr_mult = 0.1 + 0.9 * 0.5 * (1.0 + math.cos(math.pi * min(1.0, prog)))
        opt.param_groups[0]["lr"] = args.lr * lr_mult
        opt.param_groups[1]["lr"] = args.engram_lr * lr_mult

        opt.zero_grad(set_to_none=True)
        step_loss = 0.0
        for _ in range(args.grad_accum):
            x_np, y_np, s_np = sample_batch(tr_toks, canon_lut, args.batch_size, args.seq_len, rng)
            x = torch.from_numpy(x_np).to(device)
            y = torch.from_numpy(y_np).to(device)
            engram_on = rng.random() >= 0.15  # 15% ENGRAM=OFF dropout
            loops = 3 if rng.random() < 0.15 else 2  # 85% R=2, 15% R=3 Lookout Fort
            s = torch.from_numpy(s_np).to(device) if engram_on else None
            with torch.autocast(device_type=device.type, dtype=torch.bfloat16, enabled=(device.type == "mps")):
                logits = model(x, s, loops=loops, engram_on=engram_on)
                loss = F.cross_entropy(logits.float().view(-1, logits.size(-1)), y.view(-1)) / args.grad_accum
            loss.backward()
            step_loss += loss.item()

        torch.nn.utils.clip_grad_norm_(core_params, 1.0)
        opt.step()
        # Keep Engram table clamped inside [-1, 1] so QAT-STE matches INT8 export tightly
        with torch.no_grad():
            model.engram_table.weight.clamp_(-1.0, 1.0)

        win_loss += step_loss
        win_n += 1

        if step % 25 == 0 or step == start_step + 1:
            dt = max(1e-3, time.time() - t_window)
            toks_per_sec = (win_n * args.batch_size * args.grad_accum * args.seq_len) / dt
            avg_l = win_loss / win_n
            eta_min = ((args.steps - step) / max(1e-3, win_n / dt)) / 60.0
            print(
                f"step {step:5d}/{args.steps} | train={avg_l:.4f} | lr={opt.param_groups[0]['lr']:.2e} | "
                f"{toks_per_sec:,.0f} tok/s | ETA {eta_min:.1f}m",
                flush=True,
            )
            win_loss = 0.0
            win_n = 0
            t_window = time.time()

        if step % args.eval_every == 0 or step == args.steps:
            ev = evaluate(model, va_toks, canon_lut, device, args.batch_size, args.seq_len, n_batches=12)
            gates = [round(float(torch.sigmoid(s.gate_bias).item()), 3) for s in model.engram_sites]
            betas = [round(float(torch.sigmoid(b).item()), 3) for b in model.loop_betas[:2]]
            msg = (
                f"Step `{step}/{args.steps}` | val R2+Eng=`{ev['r2_on']:.4f}` "
                f"(OFF=`{ev['r2_off']:.4f}`, Δ=`{ev['r2_off']-ev['r2_on']:+.4f}`) | "
                f"R3+Eng=`{ev['r3_on']:.4f}` | gates=`{gates}` betas=`{betas}`"
            )
            print(f"[EVAL] {msg}", flush=True)
            append_log(log_path, msg)

            is_best = ev["r2_on"] < best_val
            if is_best:
                best_val = ev["r2_on"]
                tmp_b = best_path.with_suffix(".pt.tmp")
                torch.save({"model": model.state_dict(), "step": step, "val": ev, "best_val": best_val}, tmp_b)
                os.replace(tmp_b, best_path)

            write_status(
                status_path,
                {
                    "phase": "base_training",
                    "step": step,
                    "target_steps": args.steps,
                    "best_val_r2_on": round(best_val, 4),
                    "latest_eval": {k: round(v, 4) for k, v in ev.items()},
                    "gates": gates,
                    "betas": betas,
                    "updated_at": datetime.now().isoformat(timespec="seconds"),
                },
            )

        if step % args.save_every == 0 or step == args.steps:
            tmp_s = state_path.with_suffix(".pt.tmp")
            torch.save(
                {"model": model.state_dict(), "opt": opt.state_dict(), "step": step, "best_val": best_val},
                tmp_s,
            )
            os.replace(tmp_s, state_path)

    # Final export from best checkpoint
    ckpt = torch.load(best_path if best_path.exists() else state_path, map_location="cpu", weights_only=False)
    model.load_state_dict(ckpt["model"])
    export_cpo2(model, tok, out_dir / "gen3_core_q8.bin", out_dir / "engram_base.bin")
    elapsed_m = (time.time() - t_start) / 60.0
    print(f"[DONE] Base training finished in {elapsed_m:.1f}m | best_val={best_val:.4f} | exported Q8_0 + ENG2!", flush=True)
    append_log(log_path, f"**Base training complete** in `{elapsed_m:.1f}m`! Best val R2+Eng=`{best_val:.4f}`. Exported `gen3_core_q8.bin` + `engram_base.bin`.")


if __name__ == "__main__":
    main()
