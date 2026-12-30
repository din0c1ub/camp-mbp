#!/usr/bin/env python3
"""Parity & Speed Verification for Camp MBP Gen 3 (CPOE v2):
1. Exports a tiny random CPOEv2 model to Q8_0 (CPO2) + 64 MiB INT8 Engram (ENG2) + dummy delta.
2. Compares PyTorch (with dequantized Q8_0 weights) vs pure-C chapel-poet-v2-mac across:
   - R=2 ENGRAM=ON
   - R=2 ENGRAM=OFF
   - R=3 ENGRAM=ON (Summit Lookout Fort)
   - 1 thread vs 2 threads
   - Cartridge Algebra: Base + Delta, and Base + Delta - Delta == Base
3. Benchmarks 15 MPS training steps to measure tok/s and calibrate --steps for the full run.
"""
from __future__ import annotations

import subprocess
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F

from bpe_4k import BOS_ID, ByteBPE4K
from engram_hash import (
    ENGRAM_DIM,
    ENGRAM_SCALE,
    ENGRAM_SLOTS,
    compute_engram_indices,
    dequantize_q8_0,
    quantize_q8_0,
    save_engram_int8,
)
from train_gen3 import CPOEv2, DIM, HIDDEN_DIM, N_BLOCKS, export_cpo2

ROOT = Path(".")
BIN = ROOT / "chapel-poet-v2-mac"


def parse_top5(stdout: str) -> list[tuple[int, float]]:
    out = []
    for line in stdout.strip().splitlines():
        if line.startswith("TOP"):
            parts = line.split()
            tid = int(parts[1].split("=")[1])
            val = float(parts[2].split("=")[1])
            out.append((tid, val))
    return out


def roundtrip_q8_model(model: CPOEv2) -> None:
    """Replace linear/embedding weights with their exact Q8_0 dequantized values so PyTorch matches C."""
    with torch.no_grad():
        for name, p in model.named_parameters():
            if p.ndim == 2 and p.shape[1] % 32 == 0 and ("blocks." in name or name == "tok_emb.weight"):
                w_np = p.detach().cpu().float().numpy()
                dq = dequantize_q8_0(quantize_q8_0(w_np), w_np.shape[0], w_np.shape[1])
                p.copy_(torch.from_numpy(dq))


def main() -> None:
    tok = ByteBPE4K.load(ROOT / "tokenizer_4k.json")
    canon_lut = np.asarray(tok.canon_lut, dtype=np.int64)

    torch.manual_seed(77)
    model = CPOEv2(vocab_size=len(tok.vocab)).eval()
    # Amplify Engram weights & site biases slightly so ENGRAM=ON vs OFF & Delta produce unmistakable logit diffs
    with torch.no_grad():
        model.engram_table.weight.uniform_(-0.6, 0.6)
        for s in model.engram_sites:
            s.gate_bias.fill_(0.5)
            s.wv.weight.mul_(4.0)
        model.loop_betas.copy_(torch.tensor([0.2, -0.3, 0.0, 0.0]))

    tmp_dir = ROOT / "tmp_parity"
    tmp_dir.mkdir(exist_ok=True)
    core_p = tmp_dir / "test_core.bin"
    eng_p = tmp_dir / "test_engram.bin"
    delta_p = tmp_dir / "test_delta.bin"

    export_cpo2(model, tok, core_p, eng_p)
    # Create a non-zero sparse delta cartridge
    rng = np.random.default_rng(99)
    delta_i8 = rng.integers(-40, 41, size=(ENGRAM_SLOTS, ENGRAM_DIM), dtype=np.int8)
    save_engram_int8(delta_p, delta_i8, scale=ENGRAM_SCALE)

    # Apply exact Q8_0 dequant to PyTorch copy for parity comparison
    roundtrip_q8_model(model)
    seed_str = "whip-poor-will at dusk by Mirror Lake"
    ids = [BOS_ID] + tok.encode(seed_str)
    x = torch.tensor([ids], dtype=torch.long)
    slots = torch.from_numpy(compute_engram_indices(np.array([ids], dtype=np.int64), canon_lut))

    cases = [
        ("R2_ENGRAM_ON_2T", 2, True, False, ["--engram", str(eng_p), "--loops", "2", "--threads", "2"]),
        ("R2_ENGRAM_ON_1T", 2, True, False, ["--engram", str(eng_p), "--loops", "2", "--threads", "1"]),
        ("R2_ENGRAM_OFF", 2, False, False, ["--engram", str(eng_p), "--engram-off", "--loops", "2", "--threads", "2"]),
        ("R3_LOOKOUT_ON", 3, True, False, ["--engram", str(eng_p), "--loops", "3", "--threads", "2"]),
        ("CARTRIDGE_ADD", 2, True, True, ["--engram", str(eng_p), "--delta", str(delta_p), "--loops", "2", "--threads", "2"]),
        ("CARTRIDGE_ADD_SUB", 2, True, False, ["--engram", str(eng_p), "--delta", str(delta_p), "--sub-delta", str(delta_p), "--loops", "2", "--threads", "2"]),
    ]

    base_eng_w = model.engram_table.weight.detach().clone()
    base_i8 = np.clip(np.rint(base_eng_w.numpy() / ENGRAM_SCALE), -127, 127).astype(np.int16)
    added_i8 = np.clip(base_i8 + delta_i8.astype(np.int16), -127, 127).astype(np.float32) * ENGRAM_SCALE

    print(f"=== PARITY CHECKS (seed={seed_str!r}, {len(ids)} tokens) ===", flush=True)
    for label, loops, eng_on, use_add, extra_args in cases:
        with torch.no_grad():
            if use_add:
                model.engram_table.weight.copy_(torch.from_numpy(added_i8))
            else:
                model.engram_table.weight.copy_(base_eng_w)
            pt_logits = model(x, slots if eng_on else None, loops=loops, engram_on=eng_on)[0, -1]
            top_vals, top_ids = torch.topk(pt_logits, 5)
            pt_top = [(int(i), float(v)) for i, v in zip(top_ids, top_vals)]

        cmd = [str(BIN), "--model", str(core_p), "--seed", seed_str, "--dump-logits"] + extra_args
        res = subprocess.run(cmd, capture_output=True, text=True, check=True)
        c_top = parse_top5(res.stdout)

        max_diff = max(abs(a[1] - b[1]) for a, b in zip(pt_top, c_top))
        ids_match = [a[0] for a in pt_top] == [b[0] for b in c_top]
        status = "PASS" if (ids_match and max_diff < 2e-3) else "FAIL"
        print(f"  [{status}] {label:18s} | top1 PT={pt_top[0]} vs C={c_top[0]} | max_top5_diff={max_diff:.6f}", flush=True)
        assert status == "PASS", f"Parity failed on {label}: PT={pt_top} C={c_top}"

    # Verify C generation timing (64 tokens, R=2 vs R=3)
    for loops in (2, 3):
        t0 = time.time()
        res = subprocess.run(
            [str(BIN), "--model", str(core_p), "--engram", str(eng_p), "--loops", str(loops), "--threads", "2", "--tokens", "64", "--temp", "0.0", "--seed", seed_str],
            capture_output=True,
            check=True,
        )
        dt = time.time() - t0
        print(f"  [C SPEED] loops={loops} | 64 tok in {dt:.3f}s ({64/dt:.1f} tok/s)", flush=True)

    # Benchmark 15 MPS training steps
    device = torch.device("mps" if torch.backends.mps.is_available() else "cpu")
    print(f"\n=== MPS TRAINING BENCHMARK ({device}) ===", flush=True)
    m_tr = CPOEv2(vocab_size=len(tok.vocab)).to(device)
    opt = torch.optim.AdamW(m_tr.parameters(), lr=6e-4)
    B, GA, T = 8, 2, 512
    x_b = torch.randint(0, len(tok.vocab), (B, T), device=device)
    y_b = torch.randint(0, len(tok.vocab), (B, T), device=device)
    s_b = torch.randint(0, ENGRAM_SLOTS, (B, T, 11), device=device)
    # Warmup 3 steps
    for _ in range(3):
        opt.zero_grad(set_to_none=True)
        with torch.autocast(device_type=device.type, dtype=torch.bfloat16, enabled=(device.type == "mps")):
            loss = F.cross_entropy(m_tr(x_b, s_b, loops=2, engram_on=True).float().view(-1, len(tok.vocab)), y_b.view(-1))
        loss.backward()
        opt.step()
    if device.type == "mps":
        torch.mps.synchronize()
    t0 = time.time()
    n_bench = 10
    for i in range(n_bench):
        opt.zero_grad(set_to_none=True)
        for _ in range(GA):
            loops = 3 if i == 0 else 2
            with torch.autocast(device_type=device.type, dtype=torch.bfloat16, enabled=(device.type == "mps")):
                logits = m_tr(x_b, s_b, loops=loops, engram_on=True)
                loss = F.cross_entropy(logits.float().view(-1, len(tok.vocab)), y_b.view(-1)) / GA
            loss.backward()
        opt.step()
        with torch.no_grad():
            m_tr.engram_table.weight.clamp_(-1.0, 1.0)
    if device.type == "mps":
        torch.mps.synchronize()
    dt = time.time() - t0
    sps = dt / n_bench
    tps = (n_bench * B * GA * T) / dt
    print(f"  [BENCH] B={B}xGA={GA}xT={T} ({B*GA*T:,} tok/step): {sps:.3f} s/step | {tps:,.0f} tok/s", flush=True)
    print(f"  [EST] 4000 steps = {4000*sps/60:.1f} min | 6000 steps = {6000*sps/60:.1f} min | 8000 steps = {8000*sps/60:.1f} min", flush=True)

    # Clean up temporary parity binaries
    for p in (core_p, eng_p, delta_p):
        p.unlink(missing_ok=True)
    tmp_dir.rmdir()
    print("[ALL PARITY & BENCHMARK CHECKS PASSED]", flush=True)


if __name__ == "__main__":
    main()
