#!/usr/bin/env python3
"""Download and audit public-domain naturalist & walking prose from Project Gutenberg."""
from __future__ import annotations

import re
import urllib.request
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent / "corpus"
RAW_DIR = OUT_DIR / "raw"
OUT_FILE = OUT_DIR / "public_domain.txt"

BOOKS = [
    (205, "Walden", "Thoreau"),
    (42500, "The Maine Woods", "Thoreau"),
    (9846, "Excursions", "Thoreau"),
    (32540, "My First Summer in the Sierra", "Muir"),
    (10012, "The Mountains of California", "Muir"),
    (365, "The Land of Little Rain", "Austin"),
    (1408, "The Natural History of Selborne", "White"),
    (35712, "Wake-Robin", "Burroughs"),
    (18359, "The Story of My Boyhood", "Muir"),
]

UA = {"User-Agent": "CampMBP-TrailCorpus/1.0 (https://camp.vannarbor.com)"}

START_RE = re.compile(r"\*\*\*\s*START OF (?:THE|THIS) PROJECT GUTENBERG EBOOK.*?\*\*\*", re.I | re.S)
END_RE = re.compile(r"\*\*\*\s*END OF (?:THE|THIS) PROJECT GUTENBERG EBOOK.*", re.I | re.S)

NATURE_WORDS = (
    "pine", "tree", "forest", "wood", "lake", "river", "stream", "creek", "pond", "water",
    "stone", "rock", "granite", "moss", "fern", "leaf", "leaves", "branch", "bark", "root",
    "trail", "path", "ridge", "valley", "mountain", "peak", "hill", "meadow", "canyon", "cliff",
    "bird", "hawk", "owl", "thrush", "robin", "jay", "crane", "deer", "wind", "breeze",
    "rain", "mist", "fog", "cloud", "sun", "light", "shadow", "dusk", "dawn", "morning",
    "evening", "night", "star", "moon", "frost", "snow", "cedar", "spruce", "birch", "oak",
    "hemlock", "fir", "willow", "alder", "sage", "flower", "grass", "shore", "sand", "pool",
)


def normalize_ascii(text: str) -> str:
    rep = {
        "\u2014": " -- ",
        "\u2013": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2026": "...",
        "\u00a0": " ",
    }
    for k, v in rep.items():
        text = text.replace(k, v)
    text = re.sub(r"[^\n\x20-\x7e]", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()


def extract_paragraphs(text: str) -> list[str]:
    m = START_RE.search(text)
    if m:
        text = text[m.end():]
    m = END_RE.search(text)
    if m:
        text = text[:m.start()]
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n{2,}", text)
    out: list[str] = []
    for raw in blocks:
        lines = [l.strip() for l in raw.splitlines() if l.strip()]
        if not lines:
            continue
        joined = normalize_ascii(" ".join(lines))
        if len(joined) < 120:
            continue
        # Chunk long paragraphs into calm 2-4 sentence windows (120-480 chars)
        candidates: list[str] = []
        if len(joined) <= 480:
            candidates.append(joined)
        else:
            sents = re.split(r"(?<=[.!?])\s+(?=[A-Z\"'])", joined)
            buf = ""
            for s in sents:
                s = s.strip()
                if not s:
                    continue
                if len(buf) + len(s) + 1 <= 460:
                    buf = (buf + " " + s).strip() if buf else s
                else:
                    if len(buf) >= 120:
                        candidates.append(buf)
                    buf = s[:460] if len(s) > 480 else s
            if len(buf) >= 120:
                candidates.append(buf)

        for cand in candidates:
            if not (120 <= len(cand) <= 480):
                continue
            if re.search(r"\[Illustration|CHAPTER\s+[IVXLC]+|TABLE OF CONTENTS|Transcriber|Project Gutenberg|LETTER\s+[IVXLC]+|FOOTNOTE|p\.\s*\d+", cand, re.I):
                continue
            if sum(c.isdigit() for c in cand) > 6:
                continue
            alpha = sum(c.isalpha() for c in cand)
            if alpha < 80 or sum(c.isupper() for c in cand) > alpha * 0.16:
                continue
            if cand.count("_") > 4 or cand.count("[") > 1 or cand.count("(") > 2:
                continue
            if not cand.endswith((".", "!", "?", '"', "'")):
                continue
            low = cand.lower()
            hits = sum(1 for w in NATURE_WORDS if w in low)
            if hits < 2:
                continue
            out.append(cand.replace("_", ""))
    return out


def main() -> int:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    all_paras: list[str] = []
    seen: set[str] = set()
    verified_books = 0

    for bid, expected_title, expected_author in BOOKS:
        raw_path = RAW_DIR / f"pg{bid}.txt"
        if not raw_path.exists():
            url = f"https://www.gutenberg.org/cache/epub/{bid}/pg{bid}.txt"
            req = urllib.request.Request(url, headers=UA)
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    data = r.read().decode("utf-8", errors="replace")
                raw_path.write_text(data, encoding="utf-8")
            except Exception as e:
                print(f"[SKIP] {bid} ({expected_title}): download failed: {e}")
                continue
        else:
            data = raw_path.read_text(encoding="utf-8", errors="replace")

        head = "\n".join(data.splitlines()[:60])
        tm = re.search(r"^Title:\s*(.+)$", head, re.M)
        am = re.search(r"^Author:\s*(.+)$", head, re.M)
        title = tm.group(1).strip() if tm else "(missing)"
        author = am.group(1).strip() if am else "(missing)"
        ok_title = expected_title.lower().split()[0] in title.lower() or expected_title.lower() in title.lower()
        ok_author = expected_author.lower() in author.lower()
        if not (ok_title and ok_author):
            print(f"[REJECT] {bid}: header mismatch! Title={title!r} Author={author!r} (expected {expected_title!r} / {expected_author!r})")
            raw_path.unlink(missing_ok=True)
            continue

        paras = extract_paragraphs(data)
        # Keep up to 700 richest calm paragraphs per book so no single author dominates
        kept = 0
        for p in paras[:700]:
            key = p[:70].lower()
            if key in seen:
                continue
            seen.add(key)
            all_paras.append(p)
            kept += 1
        verified_books += 1
        print(f"[OK] {bid}: Title={title!r} | Author={author!r} | kept {kept} paras (raw matched {len(paras)})")

    OUT_FILE.write_text("\n\n<|entry|>\n".join(all_paras) + "\n", encoding="utf-8")
    mb = OUT_FILE.stat().st_size / (1024 * 1024)
    print(f"\nVERIFIED BOOKS: {verified_books}/{len(BOOKS)}")
    print(f"TOTAL PARAS: {len(all_paras)} ({mb:.2f} MB) -> {OUT_FILE}")
    if verified_books < 6 or mb < 0.7:
        print("[ERROR] Insufficient verified corpus!")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
