#!/usr/bin/env python3
"""Train Camp MBP's sibling ~2.85M-parameter Trail Naturalist & Woodcut micro-model (CPOE v1 FP16)."""
from __future__ import annotations

import hashlib
import json
import math
import random
import struct
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

from bpe import BOS_ID, EOS_ID, ByteBPE

ROOT = Path(__file__).resolve().parent
DIM = 192
HIDDEN_DIM = 512
N_LAYERS = 6
N_HEADS = 6
MAX_SEQ_LEN = 256
NORM_EPS = 1e-5
ROPE_THETA = 10000.0


class RMSNorm(nn.Module):
    def __init__(self, dim: int, eps: float = NORM_EPS) -> None:
        super().__init__()
        self.eps = eps
        self.weight = nn.Parameter(torch.ones(dim))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        norm = x.float().pow(2).mean(-1, keepdim=True).add(self.eps).rsqrt()
        return (x.float() * norm).type_as(x) * self.weight


def precompute_rope(seq_len: int, head_dim: int, theta: float = ROPE_THETA) -> tuple[torch.Tensor, torch.Tensor]:
    freqs = 1.0 / (theta ** (torch.arange(0, head_dim, 2).float() / head_dim))
    t = torch.arange(seq_len).float()
    angles = torch.outer(t, freqs)
    return torch.cos(angles), torch.sin(angles)


def apply_rope(x: torch.Tensor, cos: torch.Tensor, sin: torch.Tensor) -> torch.Tensor:
    T = x.size(2)
    c = cos[:T].unsqueeze(0).unsqueeze(0).to(x.device, x.dtype)
    s = sin[:T].unsqueeze(0).unsqueeze(0).to(x.device, x.dtype)
    x1 = x[..., 0::2]
    x2 = x[..., 1::2]
    o1 = x1 * c - x2 * s
    o2 = x1 * s + x2 * c
    return torch.stack((o1, o2), dim=-1).flatten(-2)


class CausalSelfAttention(nn.Module):
    def __init__(self, dim: int, n_heads: int, dropout: float = 0.1) -> None:
        super().__init__()
        self.n_heads = n_heads
        self.head_dim = dim // n_heads
        self.wq = nn.Linear(dim, dim, bias=False)
        self.wk = nn.Linear(dim, dim, bias=False)
        self.wv = nn.Linear(dim, dim, bias=False)
        self.wo = nn.Linear(dim, dim, bias=False)
        self.dropout = dropout

    def forward(self, x: torch.Tensor, cos: torch.Tensor, sin: torch.Tensor) -> torch.Tensor:
        B, T, C = x.shape
        q = self.wq(x).view(B, T, self.n_heads, self.head_dim).transpose(1, 2)
        k = self.wk(x).view(B, T, self.n_heads, self.head_dim).transpose(1, 2)
        v = self.wv(x).view(B, T, self.n_heads, self.head_dim).transpose(1, 2)
        q = apply_rope(q, cos, sin)
        k = apply_rope(k, cos, sin)
        y = F.scaled_dot_product_attention(
            q, k, v,
            dropout_p=self.dropout if self.training else 0.0,
            is_causal=True,
        )
        y = y.transpose(1, 2).contiguous().view(B, T, C)
        return self.wo(y)


class SwiGLU(nn.Module):
    def __init__(self, dim: int, hidden_dim: int, dropout: float = 0.1) -> None:
        super().__init__()
        self.w1 = nn.Linear(dim, hidden_dim, bias=False)
        self.w2 = nn.Linear(hidden_dim, dim, bias=False)
        self.w3 = nn.Linear(dim, hidden_dim, bias=False)
        self.drop = nn.Dropout(dropout)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.drop(self.w2(F.silu(self.w1(x)) * self.w3(x)))


class Block(nn.Module):
    def __init__(self, dim: int, hidden_dim: int, n_heads: int, dropout: float = 0.1) -> None:
        super().__init__()
        self.attn_norm = RMSNorm(dim)
        self.attn = CausalSelfAttention(dim, n_heads, dropout)
        self.ffn_norm = RMSNorm(dim)
        self.ffn = SwiGLU(dim, hidden_dim, dropout)
        self.drop = nn.Dropout(dropout)

    def forward(self, x: torch.Tensor, cos: torch.Tensor, sin: torch.Tensor) -> torch.Tensor:
        x = x + self.drop(self.attn(self.attn_norm(x), cos, sin))
        x = x + self.ffn(self.ffn_norm(x))
        return x


class TrailNaturalist(nn.Module):
    def __init__(self, vocab_size: int, dim: int = DIM, hidden_dim: int = HIDDEN_DIM,
                 n_layers: int = N_LAYERS, n_heads: int = N_HEADS, max_seq_len: int = MAX_SEQ_LEN,
                 dropout: float = 0.1) -> None:
        super().__init__()
        self.vocab_size = vocab_size
        self.dim = dim
        self.hidden_dim = hidden_dim
        self.n_layers = n_layers
        self.n_heads = n_heads
        self.max_seq_len = max_seq_len
        self.tok_embeddings = nn.Embedding(vocab_size, dim)
        self.drop = nn.Dropout(dropout)
        self.layers = nn.ModuleList([Block(dim, hidden_dim, n_heads, dropout) for _ in range(n_layers)])
        self.final_norm = RMSNorm(dim)
        cos, sin = precompute_rope(max_seq_len, dim // n_heads, ROPE_THETA)
        self.register_buffer("rope_cos", cos, persistent=False)
        self.register_buffer("rope_sin", sin, persistent=False)
        self.apply(self._init_weights)

    def _init_weights(self, m: nn.Module) -> None:
        if isinstance(m, (nn.Linear, nn.Embedding)):
            nn.init.normal_(m.weight, mean=0.0, std=0.02)

    def forward(self, idx: torch.Tensor, targets: torch.Tensor | None = None):
        x = self.drop(self.tok_embeddings(idx))
        for layer in self.layers:
            x = layer(x, self.rope_cos, self.rope_sin)
        x = self.final_norm(x)
        logits = F.linear(x, self.tok_embeddings.weight)
        loss = None
        if targets is not None:
            loss = F.cross_entropy(logits.view(-1, logits.size(-1)), targets.view(-1), ignore_index=-1)
        return logits, loss

    def param_count(self) -> int:
        return sum(p.numel() for p in self.parameters())


def export_bin(model: TrailNaturalist, tok: ByteBPE, out_path: Path) -> None:
    """Export self-contained CPOE v1 float16 binary checkpoint readable by chapel_poet.c."""
    parts: list[bytes] = [
        b"CPOE",
        struct.pack(
            "<IIIIIIII",
            1,
            len(tok.vocab),
            model.dim,
            model.hidden_dim,
            model.n_layers,
            model.n_heads,
            model.max_seq_len,
            len(tok.merges),
        ),
    ]
    for raw in tok.vocab:
        parts.append(struct.pack("<H", len(raw)))
        if raw:
            parts.append(raw)
    for a, b, m in tok.merges:
        parts.append(struct.pack("<HHH", a, b, m))

    def dump(t: torch.Tensor) -> None:
        arr = t.detach().cpu().to(torch.float16).contiguous().numpy()
        parts.append(arr.tobytes())

    dump(model.tok_embeddings.weight)
    for layer in model.layers:
        dump(layer.attn_norm.weight)
        dump(layer.attn.wq.weight)
        dump(layer.attn.wk.weight)
        dump(layer.attn.wv.weight)
        dump(layer.attn.wo.weight)
        dump(layer.ffn_norm.weight)
        dump(layer.ffn.w1.weight)
        dump(layer.ffn.w2.weight)
        dump(layer.ffn.w3.weight)
    dump(model.final_norm.weight)
    out_path.write_bytes(b"".join(parts))


def encode_entries(path: Path, tok: ByteBPE) -> list[list[int]]:
    raw = path.read_text(encoding="utf-8")
    entries = [p.strip() for p in raw.split("<|entry|>") if p.strip()]
    seqs = [tok.encode(p, add_bos=True, add_eos=True) for p in entries]
    return [s for s in seqs if len(s) >= 8]


def pack_stream(seqs: list[list[int]]) -> np.ndarray:
    flat: list[int] = []
    for s in seqs:
        flat.extend(s)
    return np.array(flat, dtype=np.int64)


def make_batch(stream: np.ndarray, batch_size: int, seq_len: int, device: torch.device):
    max_start = len(stream) - seq_len - 1
    starts = np.random.randint(0, max_start, size=batch_size)
    x = np.stack([stream[s: s + seq_len] for s in starts])
    y = np.stack([stream[s + 1: s + seq_len + 1] for s in starts])
    return torch.from_numpy(x).to(device), torch.from_numpy(y).to(device)


@torch.no_grad()
def eval_loss(model: TrailNaturalist, val_stream: np.ndarray, device: torch.device, batches: int = 24) -> float:
    model.eval()
    losses = []
    for _ in range(batches):
        x, y = make_batch(val_stream, 32, MAX_SEQ_LEN, device)
        _, loss = model(x, y)
        losses.append(float(loss.item()))
    model.train()
    return sum(losses) / len(losses)


def train_stage(
    model: TrailNaturalist,
    train_a: np.ndarray,
    train_b: np.ndarray,
    prob_b: float,
    val_stream: np.ndarray,
    steps: int,
    eval_every: int,
    lr_max: float,
    lr_min: float,
    batch_size: int,
    device: torch.device,
    label: str,
    save_path: Path,
    patience: int = 3,
) -> float:
    opt = torch.optim.AdamW(model.parameters(), lr=lr_max, betas=(0.9, 0.95), weight_decay=0.1)
    best_val = 1e9
    bad_evals = 0
    warmup = max(20, steps // 15)
    t0 = time.time()
    model.train()
    for step in range(1, steps + 1):
        if step < warmup:
            lr = lr_max * (step / warmup)
        else:
            prog = (step - warmup) / max(1, steps - warmup)
            lr = lr_min + 0.5 * (lr_max - lr_min) * (1.0 + math.cos(math.pi * prog))
        for pg in opt.param_groups:
            pg["lr"] = lr

        use_b = np.random.rand() < prob_b
        stream = train_b if use_b else train_a
        x, y = make_batch(stream, batch_size, MAX_SEQ_LEN, device)
        opt.zero_grad(set_to_none=True)
        _, loss = model(x, y)
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()

        if step % eval_every == 0 or step == steps or step == 1:
            vl = eval_loss(model, val_stream, device)
            mark = ""
            if vl < best_val:
                best_val = vl
                bad_evals = 0
                torch.save(model.state_dict(), save_path)
                mark = " *"
            else:
                bad_evals += 1
            elapsed = time.time() - t0
            print(f"[{label}] step {step:4d}/{steps} | lr={lr:.5f} | train={loss.item():.3f} | val={vl:.3f} | {elapsed:.0f}s{mark}", flush=True)
            if step > warmup and bad_evals >= patience:
                print(f"[{label}] early stop at step {step} (best val={best_val:.3f})", flush=True)
                break
    return best_val


def main() -> int:
    random.seed(42)
    np.random.seed(42)
    torch.manual_seed(42)

    device = torch.device("mps" if torch.backends.mps.is_available() else "cpu")
    print(f"Using device: {device}")

    tok = ByteBPE.load(ROOT / "tokenizer.json")
    pd_seqs = encode_entries(ROOT / "corpus" / "public_domain.txt", tok)
    ch_seqs = encode_entries(ROOT / "corpus" / "choir.txt", tok)
    random.shuffle(pd_seqs)
    random.shuffle(ch_seqs)

    pd_cut = int(len(pd_seqs) * 0.95)
    ch_cut = int(len(ch_seqs) * 0.90)
    pd_train, pd_val = pack_stream(pd_seqs[:pd_cut]), pack_stream(pd_seqs[pd_cut:])
    ch_train, ch_val = pack_stream(ch_seqs[:ch_cut]), pack_stream(ch_seqs[ch_cut:])
    val_mix = np.concatenate([pd_val, ch_val, ch_val, ch_val])

    print(f"Public-domain: {len(pd_seqs)} paras ({len(pd_train)/1e3:.0f}k train tokens, {len(pd_val)/1e3:.0f}k val)")
    print(f"Trail Choir:   {len(ch_seqs)} entries ({len(ch_train)/1e3:.0f}k train tokens, {len(ch_val)/1e3:.0f}k val)")

    model = TrailNaturalist(vocab_size=len(tok.vocab)).to(device)
    nparams = model.param_count()
    print(f"TrailNaturalist parameters: {nparams:,}")

    ckpt_dir = ROOT / "checkpoints"
    ckpt_dir.mkdir(exist_ok=True)
    gen0_pt = ckpt_dir / "gen0_best.pt"
    gen1_pt = ckpt_dir / "gen1_best.pt"

    print("\n=== Stage 1: Gen 0 Foundation (PD 75% / Trail Choir 25%) ===")
    v0 = train_stage(
        model, pd_train, ch_train, prob_b=0.25, val_stream=val_mix,
        steps=2400, eval_every=200, lr_max=1.5e-3, lr_min=1.5e-4, batch_size=64,
        device=device, label="gen0", save_path=gen0_pt, patience=3,
    )

    print("\n=== Stage 2: Gen 1 Woodcut & Trail Tilt (PD 35% / Trail Choir 65%) ===")
    model.load_state_dict(torch.load(gen0_pt, map_location=device, weights_only=True))
    v1 = train_stage(
        model, pd_train, ch_train, prob_b=0.65, val_stream=val_mix,
        steps=450, eval_every=75, lr_max=2.5e-4, lr_min=2.5e-5, batch_size=48,
        device=device, label="gen1", save_path=gen1_pt, patience=3,
    )

    # Pick whichever stage checkpoint achieved lower val loss.
    best_pt = gen1_pt if v1 <= v0 else gen0_pt
    best_val = min(v0, v1)
    model.load_state_dict(torch.load(best_pt, map_location=device, weights_only=True))
    model.eval()
    bin_path = ROOT / "trail_walker.bin"
    export_bin(model, tok, bin_path)
    raw = bin_path.read_bytes()
    mb = len(raw) / (1024 * 1024)
    sha = hashlib.sha256(raw).hexdigest()[:16]
    meta = {
        "name": "The Trail Naturalist",
        "generation": 1,
        "params": nparams,
        "vocab_size": len(tok.vocab),
        "dim": DIM,
        "hidden_dim": HIDDEN_DIM,
        "n_layers": N_LAYERS,
        "n_heads": N_HEADS,
        "max_seq_len": MAX_SEQ_LEN,
        "pd_entries": len(pd_seqs),
        "choir_entries": len(ch_seqs),
        "gen0_val_loss": round(v0, 4),
        "gen1_val_loss": round(v1, 4),
        "best_val_loss": round(best_val, 4),
        "best_stage": "gen1" if v1 <= v0 else "gen0",
        "weights_mb": round(mb, 2),
        "weights_sha": sha,
        "trained_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    (ROOT / "trail_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"\n[DONE] Exported {bin_path} ({mb:.2f} MiB, sha={sha}, {nparams:,} params, gen0={v0:.3f}, gen1={v1:.3f}, picked={meta['best_stage']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
