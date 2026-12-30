#!/usr/bin/env python3
"""Camp MBP Gen 3 — Living Memory Shelf (shared between the 7 pure-C residents & the Waitress).

Design:
  - Single append-only plain-text JSONL ledger: memory_shelf.jsonl
  - Holds ONLY public Camp & Diner traces (walks, carvings, Lookout notes, Diner counter/radio notes).
  - Strictly excludes Pinecone, private Lodge rooms, keys, URLs, or secrets.
  - Feeds BOTH worlds:
      1) Pure-C residents (Stanza, (*), Zero Granite, K:Dm, Quito, ZigZag, Togg):
         `export_for_engram()` writes `<|entry|>` passages so `cartridge.py sculpt` compiles
         a lightweight shared `delta_shelf.bin` Engram cartridge overnight!
      2) The Waitress (LFM3-1.7B-Q8_0 on mbp-server):
         `for_waitress(query)` returns 3-4 compact, grounded plain-text lines (<420 chars)
         matching keywords + recency, ready to drop into her Diner counter / 91.7 K-RAM prompt!
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime
from pathlib import Path

DEFAULT_SHELF = Path("./memory_shelf.jsonl")
FORBIDDEN_RE = re.compile(r"(pinecone|sk-[A-Za-z0-9]{12,}|https?://|X-Camp-Pass|pine-air|lodge_room)", re.I)
WORD_RE = re.compile(r"[a-z0-9]{3,}")

SEED_TRACES = [
    {
        "where": "Mirror Lake Dock",
        "who": "Quito",
        "kind": "walk",
        "text": "Found a cold dime wedged in the north cleat; fog sat right on the boards until first light.",
        "tags": ["mirror_lake", "dock", "fog"],
    },
    {
        "where": "Summit Lookout Fort",
        "who": "(*)",
        "kind": "lookout",
        "text": "Counted two white headlights crossing the valley ridge past midnight, then pure pine wind.",
        "tags": ["lookout", "headlights", "highway"],
    },
    {
        "where": "The Last Exit Diner",
        "who": "Togg",
        "kind": "diner",
        "text": "Left the cherry pie under the glass dome and tuned the back-room dial to 91.7 K-RAM while the grease trap cooled.",
        "tags": ["diner", "pie", "radio", "91.7"],
    },
    {
        "where": "Chapel Vault",
        "who": "Zero Granite",
        "kind": "music",
        "text": "Tried a slow D-minor air against the stone dome; the third bar came back twice from the far alcove.",
        "tags": ["chapel", "music", "d_minor"],
    },
    {
        "where": "Slow Pine Trail",
        "who": "Stanza",
        "kind": "carving",
        "text": "Somebody notched three small dashes into the dead cedar where the gravel shoulder bends toward the old road.",
        "tags": ["carving", "cedar", "trail", "highway"],
    },
    {
        "where": "Ballroom",
        "who": "ZigZag",
        "kind": "board",
        "text": "Chalked 'Cinder Tonic (warm, smoky, pine-bitter)' on the drink slate before unlocking the side door.",
        "tags": ["ballroom", "drinks", "chalk"],
    },
]


def _sanitize(text: str) -> str:
    clean = " ".join(text.strip().split())
    if FORBIDDEN_RE.search(clean):
        raise ValueError("Refused shelf entry containing forbidden/private token or URL.")
    return clean[:320]


def add_memory(shelf_path: Path, where: str, who: str, kind: str, text: str, tags: list[str] | None = None) -> dict:
    clean_text = _sanitize(text)
    entry = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "where": _sanitize(where)[:60],
        "who": _sanitize(who)[:40],
        "kind": _sanitize(kind)[:24],
        "text": clean_text,
        "tags": [t.lower().strip() for t in (tags or []) if t.strip()][:8],
    }
    shelf_path.parent.mkdir(parents=True, exist_ok=True)
    with open(shelf_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def load_memories(shelf_path: Path) -> list[dict]:
    if not shelf_path.exists():
        return []
    out = []
    for line in shelf_path.read_text("utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def for_waitress(shelf_path: Path, query: str = "", limit: int = 4, max_chars: int = 420) -> str:
    """Compact recency + keyword bulletin for LFM3-1.7B-Q8_0 (The Waitress)."""
    items = load_memories(shelf_path)
    if not items:
        return ""
    q_words = set(WORD_RE.findall(query.lower()))
    scored = []
    n = len(items)
    for idx, it in enumerate(items):
        recency = (idx + 1) / n  # 0..1, newest highest
        hay = " ".join([it.get("where", ""), it.get("who", ""), it.get("text", ""), " ".join(it.get("tags", []))]).lower()
        h_words = set(WORD_RE.findall(hay))
        overlap = len(q_words & h_words) if q_words else 0
        score = overlap * 2.5 + recency
        scored.append((score, idx, it))
    scored.sort(key=lambda x: (-x[0], -x[1]))

    lines = []
    total = 0
    for _, _, it in scored[:limit]:
        line = f"- {it['who']} ({it['where']}): {it['text']}"
        if total + len(line) + 1 > max_chars and lines:
            break
        lines.append(line)
        total += len(line) + 1
    return "\n".join(lines)


def export_for_engram(shelf_path: Path, out_txt: Path) -> int:
    """Format shelf entries as `<|entry|>` passages for `cartridge.py sculpt`."""
    items = load_memories(shelf_path)
    passages = [
        f"MEMORY ({it['where']} — {it['who']}):\n{it['text']}"
        for it in items
    ]
    out_txt.parent.mkdir(parents=True, exist_ok=True)
    out_txt.write_text("\n<|entry|>\n".join(passages), encoding="utf-8")
    return len(passages)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shelf", type=Path, default=DEFAULT_SHELF)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("seed")
    q = sub.add_parser("waitress")
    q.add_argument("--query", default="")
    q.add_argument("--limit", type=int, default=4)
    ex = sub.add_parser("export")
    ex.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    if args.cmd == "seed":
        if args.shelf.exists() and args.shelf.stat().st_size > 0:
            print(f"[SHELF] Already seeded ({len(load_memories(args.shelf))} entries).")
        else:
            for s in SEED_TRACES:
                add_memory(args.shelf, **s)
            print(f"[SHELF] Seeded {len(SEED_TRACES)} initial public traces -> {args.shelf}")
    elif args.cmd == "waitress":
        print(for_waitress(args.shelf, query=args.query, limit=args.limit))
    elif args.cmd == "export":
        n = export_for_engram(args.shelf, args.out)
        print(f"[SHELF] Exported {n} entries -> {args.out}")


if __name__ == "__main__":
    main()
