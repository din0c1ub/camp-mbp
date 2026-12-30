#!/usr/bin/env python3
"""4,096-vocab Byte-Level BPE + Canonical Engram LUT builder for Camp MBP Gen 3 (CPOE v2)."""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path

BOS_ID = 256
EOS_ID = 257
VOCAB_SIZE = 4096


class ByteBPE4K:
    def __init__(self, vocab: list[bytes], merges: list[tuple[int, int, int]], canon_lut: list[int] | None = None):
        self.vocab = vocab
        self.merges = merges
        self.merge_rank = {(a, b): (i, m) for i, (a, b, m) in enumerate(merges)}
        self.canon_lut = canon_lut if canon_lut is not None else build_canonical_lut(vocab)
        self._piece_cache: dict[str, list[int]] = {}

    def _encode_piece(self, piece: str) -> list[int]:
        hit = self._piece_cache.get(piece)
        if hit is not None:
            return hit
        ids = list(piece.encode("utf-8"))
        mr = self.merge_rank
        while len(ids) >= 2:
            best_rank = None
            best_pair = None
            for i in range(len(ids) - 1):
                pair = (ids[i], ids[i + 1])
                h = mr.get(pair)
                if h is not None and (best_rank is None or h[0] < best_rank):
                    best_rank = h[0]
                    best_pair = (pair, h[1])
            if best_pair is None:
                break
            (a, b), mid = best_pair
            out = []
            i = 0
            n = len(ids)
            while i < n:
                if i + 1 < n and ids[i] == a and ids[i + 1] == b:
                    out.append(mid)
                    i += 2
                else:
                    out.append(ids[i])
                    i += 1
            ids = out
        if len(self._piece_cache) < 250_000:
            self._piece_cache[piece] = ids
        return ids

    def encode(self, text: str, add_bos: bool = False, add_eos: bool = False) -> list[int]:
        ids: list[int] = []
        if add_bos:
            ids.append(BOS_ID)
        for piece in WORD_RE.findall(text):
            ids.extend(self._encode_piece(piece))
        if add_eos:
            ids.append(EOS_ID)
        return ids

    def decode(self, ids: list[int]) -> str:
        raw = bytearray()
        for tid in ids:
            if 0 <= tid < len(self.vocab) and tid not in (BOS_ID, EOS_ID):
                raw.extend(self.vocab[tid])
        return raw.decode("utf-8", errors="replace")

    def save(self, path: Path) -> None:
        obj = {
            "vocab_size": len(self.vocab),
            "vocab": [list(b) for b in self.vocab],
            "merges": self.merges,
            "canon_lut": self.canon_lut,
            "canon_size": max(self.canon_lut) + 1 if self.canon_lut else 0,
        }
        path.write_text(json.dumps(obj), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> "ByteBPE4K":
        obj = json.loads(path.read_text(encoding="utf-8"))
        vocab = [bytes(v) for v in obj["vocab"]]
        merges = [tuple(m) for m in obj["merges"]]
        canon_lut = obj.get("canon_lut")
        return cls(vocab, merges, canon_lut)


def build_canonical_lut(vocab: list[bytes]) -> list[int]:
    """ZynqGPT-inspired canonical token folding: strips leading/trailing space and lowercases ASCII
    so Engram hash heads share memory across capitalization & spacing variants."""
    seen: dict[str, int] = {}
    lut: list[int] = []
    for tid, raw in enumerate(vocab):
        if tid in (BOS_ID, EOS_ID):
            key = f"<special:{tid}>"
        else:
            s = raw.decode("utf-8", errors="ignore").strip().lower()
            key = s if s else f"<ws:{raw.hex()}>"
        cid = seen.get(key)
        if cid is None:
            cid = len(seen)
            seen[key] = cid
        lut.append(cid)
    return lut


WORD_RE = re.compile(r"\n+| ?[A-Za-z]+| ?[0-9]+| ?[^\sA-Za-z0-9]+|\s+")


def train_bpe(pd_path: Path, choir_path: Path, out_path: Path, target_vocab: int = VOCAB_SIZE) -> None:
    print(f"[BPE-4K] Reading corpus for {target_vocab}-vocab BPE...", flush=True)
    # Sample ~14 MB of diverse PD + 10x upweighted Choir so BPE finishes in ~2-3 min and keeps Camp tokens crisp
    pd_raw = pd_path.read_text(encoding="utf-8").replace("<|entry|>", "\n")
    if len(pd_raw) > 14_000_000:
        step = max(1, len(pd_raw) // 14_000_000)
        # Take evenly spaced 8KB slices across ALL books
        slices = [pd_raw[i: i + 8192] for i in range(0, len(pd_raw), 8192 * step)]
        pd_sample = "\n".join(slices)
    else:
        pd_sample = pd_raw
    ch_raw = choir_path.read_text(encoding="utf-8").replace("<|entry|>", "\n")

    word_counts: Counter[tuple[int, ...]] = Counter()
    for w in WORD_RE.findall(pd_sample):
        word_counts[tuple(w.encode("utf-8"))] += 1
    for w in WORD_RE.findall(ch_raw):
        word_counts[tuple(w.encode("utf-8"))] += 12  # 12x Choir upweight (ABC, woodcuts, Diner, Camp!)

    vocab: list[bytes] = [bytes([i]) for i in range(256)] + [b"", b""]  # 256=BOS, 257=EOS
    merges: list[tuple[int, int, int]] = []
    num_merges = target_vocab - len(vocab)

    pair_counts: Counter[tuple[int, int]] = Counter()
    for seq, freq in word_counts.items():
        for i in range(len(seq) - 1):
            pair_counts[(seq[i], seq[i + 1])] += freq

    for step_i in range(1, num_merges + 1):
        if not pair_counts:
            break
        best_pair, best_freq = pair_counts.most_common(1)[0]
        if best_freq < 2:
            break
        a, b = best_pair
        new_id = len(vocab)
        vocab.append(vocab[a] + vocab[b])
        merges.append((a, b, new_id))

        new_word_counts: Counter[tuple[int, ...]] = Counter()
        for seq, freq in word_counts.items():
            if len(seq) < 2:
                new_word_counts[seq] += freq
                continue
            # Quick check if pair present
            has_pair = False
            for i in range(len(seq) - 1):
                if seq[i] == a and seq[i + 1] == b:
                    has_pair = True
                    break
            if not has_pair:
                new_word_counts[seq] += freq
                continue
            # Subtract old pairs, build merged seq, add new pairs
            for i in range(len(seq) - 1):
                pair_counts[(seq[i], seq[i + 1])] -= freq
            merged = []
            i = 0
            n = len(seq)
            while i < n:
                if i + 1 < n and seq[i] == a and seq[i + 1] == b:
                    merged.append(new_id)
                    i += 2
                else:
                    merged.append(seq[i])
                    i += 1
            mseq = tuple(merged)
            new_word_counts[mseq] += freq
            for i in range(len(mseq) - 1):
                pair_counts[(mseq[i], mseq[i + 1])] += freq
        word_counts = new_word_counts
        # Clean dead pairs periodically
        if step_i % 400 == 0 or step_i == num_merges:
            pair_counts = Counter({k: v for k, v in pair_counts.items() if v > 0})
            s = vocab[new_id].decode("utf-8", errors="replace")
            print(f"  merge {step_i:4d}/{num_merges}: ({a}, {b}) -> {new_id} ({s!r}, freq={best_freq})", flush=True)

    tok = ByteBPE4K(vocab, merges)
    # 5 lossless round-trip assertions
    for sample in (
        "whip-poor-will at dusk\nK:Dm\n|z2A,C E2GA|G2EC D2E2|",
        "  ~~~  ~  ~~~\n#####====###\n---\nOne pale heron waits.",
        "I set the candle down by Mirror Lake and watched Quito walk on.",
        "ON AIR:\nM: Lake-effect snow on US-23 near Standish at 16 degrees.",
        "(*) Stanza Zero Granite K:Dm Quito ZigZag Togg — 91.7 K-RAM!",
    ):
        ids = tok.encode(sample)
        assert tok.decode(ids) == sample, f"Round-trip failed on {sample!r}"
    tok.save(out_path)
    cpt = len(ch_raw[:20000]) / max(1, len(tok.encode(ch_raw[:20000])))
    print(f"[OK] {out_path} ({len(vocab)} tokens, {max(tok.canon_lut)+1} canonical IDs, ~{cpt:.2f} chars/tok)", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=".")
    args = ap.parse_args()
    root = Path(args.dir)
    train_bpe(root / "corpus" / "shared_literature.txt", root / "corpus" / "all_choirs.txt", root / "tokenizer_4k.json")


if __name__ == "__main__":
    main()
