#!/usr/bin/env python3
"""Byte-level BPE tokenizer (vocab_size=1024) for Camp MBP's ~6.69M Little Composer (ABC + duets)."""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

BOS_ID = 256
EOS_ID = 257
FIRST_MERGE_ID = 258
VOCAB_SIZE = 1024

PRETOK_RE = re.compile(r"\n+| ?[A-Za-z]+| ?[0-9]+| ?[^\sA-Za-z0-9]+| +")


def _split_chunks(text: str) -> list[list[int]]:
    chunks: list[list[int]] = []
    for m in PRETOK_RE.finditer(text):
        b = list(m.group(0).encode("utf-8", errors="ignore"))
        if b:
            chunks.append(b)
    return chunks


def _merge_chunk(ids: list[int], a: int, b: int, new_id: int) -> list[int]:
    out: list[int] = []
    i = 0
    n = len(ids)
    while i < n:
        if i + 1 < n and ids[i] == a and ids[i + 1] == b:
            out.append(new_id)
            i += 2
        else:
            out.append(ids[i])
            i += 1
    return out


class ByteBPE:
    def __init__(self, vocab: list[bytes], merges: list[tuple[int, int, int]]) -> None:
        self.vocab = vocab
        self.merges = merges
        self.merge_rank = {(a, b): (idx, merged) for idx, (a, b, merged) in enumerate(merges)}

    @classmethod
    def train(cls, text: str, vocab_size: int = VOCAB_SIZE) -> "ByteBPE":
        num_merges = vocab_size - FIRST_MERGE_ID
        vocab: list[bytes] = [bytes([i]) for i in range(256)] + [b"", b""]
        chunk_counts: Counter[tuple[int, ...]] = Counter()
        for ch in _split_chunks(text):
            chunk_counts[tuple(ch)] += 1

        items: list[tuple[list[int], int]] = [(list(k), v) for k, v in chunk_counts.items()]
        merges: list[tuple[int, int, int]] = []

        for step in range(num_merges):
            pairs: Counter[tuple[int, int]] = Counter()
            for ids, cnt in items:
                for i in range(len(ids) - 1):
                    pairs[(ids[i], ids[i + 1])] += cnt
            if not pairs:
                break
            best_pair, best_cnt = pairs.most_common(1)[0]
            if best_cnt < 2:
                break
            a, b = best_pair
            new_id = len(vocab)
            vocab.append(vocab[a] + vocab[b])
            merges.append((a, b, new_id))
            new_items: list[tuple[list[int], int]] = []
            for ids, cnt in items:
                if len(ids) >= 2 and a in ids and b in ids:
                    new_items.append((_merge_chunk(ids, a, b, new_id), cnt))
                else:
                    new_items.append((ids, cnt))
            items = new_items
            if (step + 1) % 150 == 0 or step == num_merges - 1:
                sample = vocab[new_id].decode("utf-8", errors="replace")
                print(f"  merge {step + 1:3d}/{num_merges}: {best_pair} -> {new_id} ({sample!r}, freq={best_cnt})")

        return cls(vocab, merges)

    def encode(self, text: str, add_bos: bool = False, add_eos: bool = False) -> list[int]:
        out: list[int] = [BOS_ID] if add_bos else []
        for ids in _split_chunks(text):
            while len(ids) >= 2:
                best_rank = None
                best_pair = None
                best_new = None
                for i in range(len(ids) - 1):
                    p = (ids[i], ids[i + 1])
                    info = self.merge_rank.get(p)
                    if info is not None and (best_rank is None or info[0] < best_rank):
                        best_rank, best_new = info
                        best_pair = p
                if best_pair is None or best_new is None:
                    break
                ids = _merge_chunk(ids, best_pair[0], best_pair[1], best_new)
            out.extend(ids)
        if add_eos:
            out.append(EOS_ID)
        return out

    def decode(self, ids: list[int]) -> str:
        buf = bytearray()
        for tid in ids:
            if tid in (BOS_ID, EOS_ID) or tid < 0 or tid >= len(self.vocab):
                continue
            buf.extend(self.vocab[tid])
        return buf.decode("utf-8", errors="replace")

    def save(self, path: Path) -> None:
        data = {
            "vocab_size": len(self.vocab),
            "bos_id": BOS_ID,
            "eos_id": EOS_ID,
            "vocab_hex": [v.hex() for v in self.vocab],
            "merges": [[a, b, m] for a, b, m in self.merges],
        }
        path.write_text(json.dumps(data), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> "ByteBPE":
        data = json.loads(path.read_text(encoding="utf-8"))
        vocab = [bytes.fromhex(h) for h in data["vocab_hex"]]
        merges = [(int(a), int(b), int(m)) for a, b, m in data["merges"]]
        return cls(vocab, merges)


def main() -> int:
    root = Path(__file__).resolve().parent
    pd_text = (root / "corpus" / "public_domain.txt").read_text(encoding="utf-8")
    choir_text = (root / "corpus" / "choir.txt").read_text(encoding="utf-8")
    pd_clean = pd_text.replace("<|entry|>", "\n")
    choir_clean = choir_text.replace("<|entry|>", "\n")
    # Upweight Choir 5x so ABC headers, barlines, note clusters, and A:/B: duet turns merge cleanly.
    train_text = pd_clean + ("\n" + choir_clean) * 5
    print(f"Training BPE (vocab={VOCAB_SIZE}) on {len(train_text)/1e6:.2f} MB text...")
    tok = ByteBPE.train(train_text, VOCAB_SIZE)
    out = root / "tokenizer.json"
    tok.save(out)
    print(f"Saved {out} ({len(tok.vocab)} tokens, {len(tok.merges)} merges)")

    tests = [
        "clock cycle\nX:1\nM:4/4\nL:1/8\nK:Dm\n|D2FA d2AF|G2BG A4|F2DF E2CE|D4 z4|\n---\nA: Quartz counts another quiet tick.\nB: Let the register cool until dawn.",
        "mirror lake\nX:1\nM:4/4\nL:1/8\nK:G\n|G2AB d2BG|c2ec B4|A2FA G2ED|G4 z4|\n---\nA: Lanterns double on the still cove.\nB: One pebble turns the chord to rings.",
        "wedding dress\nX:1\nM:4/4\nL:1/8\nK:Am\n|A2ce a2ec|d2fd e4|c2Ac B2^GB|A4 z4|\n---\nA: Red silk catches the courtyard lamp.\nB: Two voices answer across the stone.",
        "waiting loop\nX:1\nM:4/4\nL:1/8\nK:C\n|C2EG c2GE|F2AF G4|E2CE D2B,D|C4 z4|\n---\nA: The socket stays open, saying nothing.\nB: Better patience than a hasty guess.",
        "basalt arch\nX:1\nM:4/4\nL:1/8\nK:Em\n|E2GB e2BG|A2cA B4|G2EG F2^DF|E4 z4|\n---\nA: Wet basalt rings a minor third.\nB: Every drop plays the same stone bell.",
        "warm aluminum\nX:1\nM:4/4\nL:1/8\nK:D\n|D2FA d2AF|B2dB A4|G2BG F2DF|D4 z4|\n---\nA: The copper pipe lets go of noon.\nB: Fan blades slow to an easy hum.",
        "night radio\nX:1\nM:4/4\nL:1/8\nK:Am\n|A2B2 c2A2|d2c2 B4|e2d2 c2A2|A4 z4|\n---\nA: Static drifts across the amber dial.\nB: Someone kept the carrier tone lit.",
        "quiet room\nX:1\nM:4/4\nL:1/8\nK:G\n|G4 B4|d4 B4|c2A2 F2A2|G8|\n---\nA: Nothing echoes off the cedar wall.\nB: Keep one measure blank for tomorrow.",
        "The vibration of a string depends upon its tension and length.",
        "To measure a cycle is only to notice when the wave returns.",
    ]
    for t in tests:
        enc = tok.encode(t, add_bos=True, add_eos=True)
        dec = tok.decode(enc)
        assert dec == t, f"Round-trip mismatch: {t!r} != {dec!r}"
    avg_cpt = sum(len(t) for t in tests) / sum(len(tok.encode(t)) for t in tests)
    print(f"[OK] All 10 round-trip tests exact! (~{avg_cpt:.2f} chars/token)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
