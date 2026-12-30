#!/usr/bin/env python3
"""Camp MBP Gen 3 — Birdshot-style Sparsity-Protected Engram Cartridge Algebra.

Commands:
  sculpt  Freeze the CPOE v2 core brain and train ONLY sparse Engram slot deltas (Δ)
          via Proximal MAP-SGD on a resident's Choir + personal books (or Living Shelf).
  add     Compose two or more INT8 Engram files (Base + Δ_A + Δ_B -> out.bin).
  sub     Surgically subtract a cartridge (Composite - Δ_A -> out.bin).
  stats   Inspect sparsity, non-zero slot count, and L2 norm of a delta cartridge.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F

from bpe_4k import ByteBPE4K
from engram_hash import (
    ENGRAM_DIM,
    ENGRAM_SCALE,
    ENGRAM_SLOTS,
    compute_engram_indices,
    load_engram_int8,
    save_engram_int8,
)
from train_gen3 import CPOEv2

ROOT = Path(".")
BASE22 = Path("../counselors-22m")
DINER22 = Path("../camp-diner")

RESIDENTS: dict[str, dict] = {
    "stanza": {
        "display": "Stanza",
        "choir": BASE22 / "poet" / "corpus" / "choir.txt",
        "pd": BASE22 / "poet" / "corpus" / "pd.txt",
        "gen2_bin": BASE22 / "poet" / "chapel_poet.bin",
        "seed": "whip-poor-will at dusk",
    },
    "naturalist": {
        "display": "(*)",
        "choir": BASE22 / "naturalist" / "corpus" / "choir.txt",
        "pd": BASE22 / "naturalist" / "corpus" / "pd.txt",
        "gen2_bin": BASE22 / "naturalist" / "trail_walker.bin",
        "seed": "mirror lake dock\n",
    },
    "zero_granite": {
        "display": "Zero Granite",
        "choir": BASE22 / "composer" / "corpus" / "choir.txt",
        "pd": BASE22 / "composer" / "corpus" / "pd.txt",
        "gen2_bin": BASE22 / "composer" / "composer.bin",
        "seed": "rain on cedar\nX:1\nM:4/4\nL:1/8\nK:Dm\n",
    },
    "k_dm": {
        "display": "K:Dm",
        "choir": BASE22 / "night_explorer" / "corpus" / "choir.txt",
        "pd": BASE22 / "night_explorer" / "corpus" / "pd.txt",
        "gen2_bin": BASE22 / "night_explorer" / "night_explorer.bin",
        "seed": "I went out walking after dark, as I do.",
    },
    "quito": {
        "display": "Quito",
        "choir": BASE22 / "cartographer" / "corpus" / "choir.txt",
        "pd": BASE22 / "cartographer" / "corpus" / "pd.txt",
        "gen2_bin": BASE22 / "cartographer" / "cartographer.bin",
        "seed": "I'd nothing to do tonight, so I took a candle and walked out to",
    },
    "zigzag": {
        "display": "ZigZag",
        "choir": BASE22 / "wayfarer" / "corpus" / "choir.txt",
        "pd": BASE22 / "wayfarer" / "corpus" / "pd.txt",
        "gen2_bin": BASE22 / "wayfarer" / "wayfarer.bin",
        "seed": "I'd nothing to do tonight, so I took a candle and walked out to",
    },
    "togg": {
        "display": "Togg",
        "choir": DINER22 / "corpus" / "choir.txt",
        "pd": DINER22 / "corpus" / "pd.txt",
        "gen2_bin": DINER22 / "night_cook.bin",
        "seed": "ON AIR: fresh urn\n",
    },
}


def load_resident_tokens(choir_path: Path, pd_path: Path | None, tok: ByteBPE4K, choir_weight: int = 8) -> tuple[np.ndarray, np.ndarray]:
    rng = random.Random(101)
    ch_entries = [e.strip() for e in choir_path.read_text("utf-8").split("<|entry|>") if e.strip()]
    rng.shuffle(ch_entries)
    if len(ch_entries) <= 24:
        val_entries = list(ch_entries)
        tr_entries = ch_entries * max(choir_weight, 12)
    else:
        n_val = max(20, int(len(ch_entries) * 0.08))
        val_entries = ch_entries[:n_val]
        tr_entries = ch_entries[n_val:] * choir_weight

    if pd_path is not None and pd_path.exists():
        pd_entries = [e.strip() for e in pd_path.read_text("utf-8").split("<|entry|>") if e.strip()]
        rng.shuffle(pd_entries)
        # Mix ~250 personal-shelf book chunks alongside Choir so voice stays grounded in personal reading
        tr_entries.extend(pd_entries[: min(250, len(pd_entries))])
    rng.shuffle(tr_entries)

    tr_ids: list[int] = []
    for e in tr_entries:
        tr_ids.extend(tok.encode(e, add_bos=True, add_eos=True))
    va_ids: list[int] = []
    for e in val_entries:
        va_ids.extend(tok.encode(e, add_bos=True, add_eos=True))
    return np.asarray(tr_ids, dtype=np.int64), np.asarray(va_ids, dtype=np.int64)


def sculpt_cartridge(
    ckpt_path: Path,
    tok_path: Path,
    choir_path: Path,
    pd_path: Path | None,
    out_path: Path,
    steps: int = 350,
    lr: float = 0.08,
    prox_lambda: float = 0.02,
    batch_size: int = 8,
    seq_len: int = 256,
    choir_weight: int = 8,
    label: str = "custom",
) -> dict:
    t0 = time.time()
    tok = ByteBPE4K.load(tok_path)
    canon_lut = np.asarray(tok.canon_lut, dtype=np.int64)
    device = torch.device("mps" if torch.backends.mps.is_available() else "cpu")

    ckpt = torch.load(ckpt_path, map_location="cpu", weights_only=False)
    model = CPOEv2(vocab_size=len(tok.vocab))
    model.load_state_dict(ckpt["model"])
    model.to(device).eval()

    # Freeze ALL core parameters + base Engram table
    for p in model.parameters():
        p.requires_grad_(False)

    # Quantized base Engram table (fixed anchor in [-1, 1])
    base_table = torch.round(model.engram_table.weight.detach().clamp(-1.0, 1.0) * 127.0) / 127.0
    delta = torch.zeros_like(base_table, requires_grad=True)

    tr_toks, va_toks = load_resident_tokens(choir_path, pd_path, tok, choir_weight=choir_weight)
    eff_seq = min(seq_len, max(16, len(tr_toks) - 2))
    eff_val_seq = min(seq_len, max(16, len(va_toks) - 2))
    rng = np.random.default_rng(707)

    # Track exact set of slots touched during sculpting (sparsity mask!)
    touched_mask = torch.zeros(ENGRAM_SLOTS, dtype=torch.bool, device=device)

    def forward_with_delta(x_t: torch.Tensor, s_t: torch.Tensor, add_delta: bool = True) -> torch.Tensor:
        # Custom lookup using base + delta with QAT-STE
        e_base = F.embedding(s_t, base_table)
        if add_delta:
            e_d = F.embedding(s_t, delta)
            e = (e_base + e_d).clamp(-1.0, 1.0)
        else:
            e = e_base
        e_q = torch.round(e * 127.0) / 127.0
        e_ste = e + (e_q - e).detach()
        e_raw = e_ste.mean(dim=2)

        x = model.tok_emb(x_t)
        e_raw = e_raw.type_as(x)
        x = model.blocks[0](x, model.rope_cos, model.rope_sin)
        x = model.engram_sites[0](x, e_raw)
        x = model.blocks[1](x, model.rope_cos, model.rope_sin)
        h_pre = x
        for r in range(2):
            if r > 0:
                beta = torch.sigmoid(model.loop_betas[r - 1]).type_as(x)
                x = x + beta * h_pre
            for bi in range(2, 6):
                x = model.blocks[bi](x, model.rope_cos, model.rope_sin)
        x = model.engram_sites[1](x, e_raw)
        for bi in range(6, 8):
            x = model.blocks[bi](x, model.rope_cos, model.rope_sin)
        x = model.rms_final(x)
        return F.linear(x, model.tok_emb.weight)

    @torch.no_grad()
    def eval_val(use_delta: bool) -> float:
        vrng = np.random.default_rng(42)
        losses = []
        n_ev = min(10, max(2, len(va_toks) // (batch_size * eff_val_seq) + 1))
        for _ in range(n_ev):
            starts = vrng.integers(0, len(va_toks) - eff_val_seq - 1, size=batch_size)
            x_np = np.stack([va_toks[s: s + eff_val_seq] for s in starts])
            y_np = np.stack([va_toks[s + 1: s + eff_val_seq + 1] for s in starts])
            s_np = compute_engram_indices(x_np, canon_lut)
            x_t = torch.from_numpy(x_np).to(device)
            y_t = torch.from_numpy(y_np).to(device)
            s_t = torch.from_numpy(s_np).to(device)
            with torch.autocast(device_type=device.type, dtype=torch.bfloat16, enabled=(device.type == "mps")):
                logits = forward_with_delta(x_t, s_t, add_delta=use_delta)
                loss = F.cross_entropy(logits.float().view(-1, logits.size(-1)), y_t.view(-1))
            losses.append(loss.item())
        return float(np.mean(losses))

    val_before = eval_val(use_delta=False)

    # Proximal MAP-SGD: pure sparse slot SGD + L2 proximal pull toward 0 on touched rows only!
    # We use SGD with per-slot gradient normalization (no dense Adam state!) so untouched slots remain EXACTLY 0.0!
    for step in range(1, steps + 1):
        starts = rng.integers(0, len(tr_toks) - eff_seq - 1, size=batch_size)
        x_np = np.stack([tr_toks[s: s + eff_seq] for s in starts])
        y_np = np.stack([tr_toks[s + 1: s + eff_seq + 1] for s in starts])
        s_np = compute_engram_indices(x_np, canon_lut)

        x_t = torch.from_numpy(x_np).to(device)
        y_t = torch.from_numpy(y_np).to(device)
        s_t = torch.from_numpy(s_np).to(device)

        if delta.grad is not None:
            delta.grad.zero_()
        with torch.autocast(device_type=device.type, dtype=torch.bfloat16, enabled=(device.type == "mps")):
            logits = forward_with_delta(x_t, s_t, add_delta=True)
            loss = F.cross_entropy(logits.float().view(-1, logits.size(-1)), y_t.view(-1))
        loss.backward()

        with torch.no_grad():
            uniq = torch.unique(s_t)
            touched_mask[uniq] = True
            g = delta.grad[uniq]
            # Per-slot RMS normalization (sparse AdaGrad-like step without touching zero rows)
            g_norm = g.norm(dim=-1, keepdim=True).clamp(min=1e-4)
            step_lr = lr * (0.2 + 0.8 * 0.5 * (1.0 + np.cos(np.pi * step / steps)))
            d_new = delta[uniq] - step_lr * (g / g_norm) * 0.15
            # Proximal L2 pull toward 0 (Birdshot retention protection)
            d_new = d_new / (1.0 + step_lr * prox_lambda)
            # Clamp delta so base + delta stays valid and delta fits cleanly in int8
            d_new = d_new.clamp(-0.95, 0.95)
            delta[uniq] = d_new

        if step % 100 == 0 or step == steps:
            print(f"  [sculpt:{label}] step {step:4d}/{steps} | loss={loss.item():.4f} | touched={int(touched_mask.sum()):,}", flush=True)

    # Quantize delta to INT8 (soft-thresholding tiny <1-LSB noise to exact 0)
    delta_np = delta.detach().cpu().float().numpy()
    delta_i8 = np.clip(np.rint(delta_np / ENGRAM_SCALE), -127, 127).astype(np.int8)
    # Zero out untouched rows strictly
    untouched = ~touched_mask.cpu().numpy()
    delta_i8[untouched] = 0

    # Measure post-quantization val loss with exact INT8 delta
    with torch.no_grad():
        delta.copy_(torch.from_numpy(delta_i8.astype(np.float32) * ENGRAM_SCALE).to(device))
    val_after = eval_val(use_delta=True)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_p = out_path.with_suffix(".bin.tmp")
    save_engram_int8(tmp_p, delta_i8, scale=ENGRAM_SCALE)
    os.replace(tmp_p, out_path)

    nz_rows = int(np.any(delta_i8 != 0, axis=1).sum())
    pct_rows = 100.0 * nz_rows / ENGRAM_SLOTS
    elapsed = time.time() - t0
    info = {
        "label": label,
        "out": str(out_path),
        "val_before": round(val_before, 4),
        "val_after": round(val_after, 4),
        "val_gain": round(val_before - val_after, 4),
        "nonzero_slots": nz_rows,
        "nonzero_pct": round(pct_rows, 2),
        "elapsed_s": round(elapsed, 1),
    }
    print(
        f"[CARTRIDGE READY] {label}: val {val_before:.4f} -> {val_after:.4f} "
        f"(gain {val_before-val_after:+.4f}) | active slots {nz_rows:,} ({pct_rows:.2f}%) in {elapsed:.1f}s",
        flush=True,
    )
    return info


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    sc = sub.add_parser("sculpt")
    sc.add_argument("--resident", choices=list(RESIDENTS.keys()), help="Named Camp resident")
    sc.add_argument("--choir", type=Path, help="Custom choir/corpus text path")
    sc.add_argument("--pd", type=Path, default=None, help="Optional personal books text path")
    sc.add_argument("--out", type=Path, required=True)
    sc.add_argument("--ckpt", type=Path, default=ROOT / "checkpoints" / "base_best.pt")
    sc.add_argument("--tok", type=Path, default=ROOT / "tokenizer_4k.json")
    sc.add_argument("--steps", type=int, default=350)
    sc.add_argument("--lr", type=float, default=0.08)
    sc.add_argument("--prox", type=float, default=0.02)

    ad = sub.add_parser("add")
    ad.add_argument("--inputs", nargs="+", type=Path, required=True)
    ad.add_argument("--out", type=Path, required=True)

    sb = sub.add_parser("sub")
    sb.add_argument("--base", type=Path, required=True)
    sb.add_argument("--delta", type=Path, required=True)
    sb.add_argument("--out", type=Path, required=True)

    st = sub.add_parser("stats")
    st.add_argument("path", type=Path)

    args = ap.parse_args()
    if args.cmd == "sculpt":
        if args.resident:
            spec = RESIDENTS[args.resident]
            choir, pd, label = spec["choir"], spec["pd"], spec["display"]
        else:
            assert args.choir is not None
            choir, pd, label = args.choir, args.pd, args.out.stem
        sculpt_cartridge(
            args.ckpt, args.tok, choir, pd, args.out,
            steps=args.steps, lr=args.lr, prox_lambda=args.prox, label=label,
        )
    elif args.cmd == "add":
        acc = np.zeros((ENGRAM_SLOTS, ENGRAM_DIM), dtype=np.int32)
        scale = ENGRAM_SCALE
        for p in args.inputs:
            t, scale = load_engram_int8(p)
            acc += t.astype(np.int32)
        res = np.clip(acc, -127, 127).astype(np.int8)
        save_engram_int8(args.out, res, scale=scale)
        print(f"[ADD] {len(args.inputs)} tables -> {args.out}")
    elif args.cmd == "sub":
        b, scale = load_engram_int8(args.base)
        d, _ = load_engram_int8(args.delta)
        res = np.clip(b.astype(np.int32) - d.astype(np.int32), -127, 127).astype(np.int8)
        save_engram_int8(args.out, res, scale=scale)
        print(f"[SUB] {args.base.name} - {args.delta.name} -> {args.out}")
    elif args.cmd == "stats":
        t, scale = load_engram_int8(args.path)
        nz_rows = int(np.any(t != 0, axis=1).sum())
        l2 = float(np.sqrt(np.mean((t.astype(np.float32) * scale) ** 2)))
        print(f"{args.path.name}: slots={ENGRAM_SLOTS:,} | nonzero_rows={nz_rows:,} ({100*nz_rows/ENGRAM_SLOTS:.2f}%) | rms={l2:.4f} | max_i8={int(np.max(np.abs(t)))}")


if __name__ == "__main__":
    main()
