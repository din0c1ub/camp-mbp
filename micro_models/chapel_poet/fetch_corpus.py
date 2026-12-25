#!/usr/bin/env python3
"""Fetch and clean Project Gutenberg public-domain quiet poetry & nature volumes."""
from __future__ import annotations

import re
import time
import urllib.request
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent / "corpus"
RAW_DIR = OUT_DIR / "raw"

BOOKS = [
    (12242, "Emily Dickinson — Poems"),
    (1934, "William Blake — Songs of Innocence and of Experience"),
    (1322, "Walt Whitman — Leaves of Grass"),
    (205, "Henry David Thoreau — Walden"),
    (7164, "Rabindranath Tagore — Gitanjali"),
    (6524, "Rabindranath Tagore — Stray Birds"),
    (23684, "John Keats — Poems"),
    (9622, "William Wordsworth — Lyrical Ballads"),
    (5720, "A. E. Housman — A Shropshire Lad"),
    (16950, "Christina Rossetti — Poems"),
    (29345, "Robert Frost — Mountain Interval"),
    (4800, "Percy Bysshe Shelley — Poetical Works"),
]

START_RE = re.compile(r"\*\*\*\s*START OF (?:THE|THIS) PROJECT GUTENBERG EBOOK.*?\*\*\*", re.I | re.S)
END_RE = re.compile(r"\*\*\*\s*END OF (?:THE|THIS) PROJECT GUTENBERG EBOOK.*", re.I | re.S)
ROMAN_LINE_RE = re.compile(r"^\s*[IVXLCDM]+\.?\s*$")
NUM_LINE_RE = re.compile(r"^\s*\d+\.?\s*$")
TOC_HINT_RE = re.compile(r"(?:CONTENTS|INDEX OF|TABLE OF|ILLUSTRATION|PRODUCED BY|TRANSCRIBER|PROJECT GUTENBERG|COPYRIGHT)", re.I)

CHAR_MAP = str.maketrans({
    "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
    "\u2014": " -- ", "\u2013": "-", "\u2026": "...", "\u00a0": " ",
    "\ufeff": "", "\r": "",
})


def download(book_id: int) -> str:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    cached = RAW_DIR / f"pg{book_id}.txt"
    if cached.exists() and cached.stat().st_size > 10_000:
        return cached.read_text(encoding="utf-8", errors="replace")
    urls = [
        f"https://www.gutenberg.org/cache/epub/{book_id}/pg{book_id}.txt",
        f"https://www.gutenberg.org/files/{book_id}/{book_id}-0.txt",
        f"https://www.gutenberg.org/files/{book_id}/{book_id}.txt",
    ]
    last_err = None
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "CampMBP-ChapelPoet/1.0 (public-domain study)"})
            with urllib.request.urlopen(req, timeout=25) as resp:
                data = resp.read().decode("utf-8", errors="replace")
                if len(data) > 5000:
                    cached.write_text(data, encoding="utf-8")
                    return data
        except Exception as e:
            last_err = e
    raise RuntimeError(f"Failed Gutenberg {book_id}: {last_err}")


def strip_gutenberg(text: str) -> str:
    text = text.translate(CHAR_MAP)
    m = START_RE.search(text)
    if m:
        text = text[m.end():]
    m = END_RE.search(text)
    if m:
        text = text[:m.start()]
    return text


def clean_line(line: str) -> str:
    line = re.sub(r"\[Illustration[^\]]*\]", "", line)
    line = re.sub(r"_([^_]+)_", r"\1", line)
    line = "".join(ch for ch in line if 32 <= ord(ch) <= 126 or ch == "\t")
    line = re.sub(r"[ \t]+", " ", line).strip()
    return line


def extract_blocks(text: str, is_prose: bool = False) -> list[str]:
    text = strip_gutenberg(text)
    raw_paras = re.split(r"\n\s*\n+", text)
    blocks: list[str] = []
    for para in raw_paras:
        lines = [clean_line(l) for l in para.splitlines()]
        lines = [l for l in lines if l and not ROMAN_LINE_RE.match(l) and not NUM_LINE_RE.match(l)]
        if not lines:
            continue
        joined = "\n".join(lines)
        if TOC_HINT_RE.search(joined[:160]) and len(lines) <= 15:
            continue
        if sum(ch.isalpha() for ch in joined) < 40:
            continue
        # Drop heavily uppercase headers/TOC lines
        alpha = [ch for ch in joined if ch.isalpha()]
        if alpha and sum(ch.isupper() for ch in alpha) / len(alpha) > 0.45:
            continue
        if is_prose:
            # Break quiet nature prose (Walden/Gitanjali) into poetic 3-6 sentence/phrase lines
            flat = " ".join(lines)
            if len(flat) < 120 or len(flat) > 900:
                continue
            sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", flat) if len(s.strip()) > 12]
            if not (2 <= len(sents) <= 8):
                continue
            # Wrap gently around ~60-72 chars for rhythmic line breaks
            wrapped: list[str] = []
            for s in sents[:6]:
                while len(s) > 76:
                    cut = s.rfind(" ", 30, 74)
                    if cut == -1:
                        break
                    wrapped.append(s[:cut].strip())
                    s = s[cut:].strip()
                if s:
                    wrapped.append(s)
            if 3 <= len(wrapped) <= 12:
                blocks.append("\n".join(wrapped))
        else:
            if not (2 <= len(lines) <= 14):
                continue
            # Skip prose-like walls or tables with excessive dots
            if any(len(l) > 92 for l in lines) or joined.count("...") > 4 or joined.count("   ") > 3:
                continue
            if len(joined) < 70 or len(joined) > 900:
                continue
            # Cap Walden-like long prose lines, keep verse tidy
            blocks.append(joined)
    return blocks


def strip_line_numbers(block: str) -> str:
    """The Shelley edition prints line numbers as "_90" at line ends, and its editor's notes as "_219 Conduct edition
    1816…". The Poet learned both (Round 57), so numbers are removed and note blocks dropped."""
    if re.search(r"^_\d{1,4}\b", block, re.M) or re.match(r"\s*(?:Editor's )?Notes?:", block, re.I):
        return ""
    return re.sub(r"[ \t]*_\d{1,4}\b", "", block).strip("\n")


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    all_blocks: list[str] = []
    seen: set[str] = set()
    for book_id, label in BOOKS:
        try:
            raw = download(book_id)
            is_prose = book_id in (205, 7164)
            blocks = extract_blocks(raw, is_prose=is_prose)
            # Keep Leaves of Grass / Shelley / Walden balanced
            if book_id == 205:
                blocks = blocks[:700]
            if book_id == 1322:
                blocks = blocks[:1300]
            if book_id == 4800:
                blocks = blocks[:1000]
            kept = 0
            for b in blocks:
                key = b.lower()[:120]
                if key in seen:
                    continue
                seen.add(key)
                all_blocks.append(b)
                kept += 1
            kb = sum(len(b) for b in blocks[:kept]) / 1024
            print(f"[OK] {book_id:5d} {label}: {kept} blocks (~{kb:.0f} KB)")
            time.sleep(0.3)
        except Exception as e:
            print(f"[WARN] {book_id:5d} {label}: {e}")

    all_blocks = [c for c in (strip_line_numbers(b) for b in all_blocks) if c]
    out_path = OUT_DIR / "public_domain.txt"
    out_text = "\n\n<|poem|>\n".join(all_blocks) + "\n"
    out_path.write_text(out_text, encoding="utf-8")
    size_mb = out_path.stat().st_size / (1024 * 1024)
    print(f"\nTOTAL: {len(all_blocks)} blocks, {size_mb:.2f} MB -> {out_path}")
    print("\n--- SAMPLE BLOCKS ---")
    for idx in (len(all_blocks) // 5, len(all_blocks) // 2, (len(all_blocks) * 4) // 5):
        print(f"\n[{idx}]\n{all_blocks[idx]}")
    return 0 if size_mb >= 1.2 else 1


if __name__ == "__main__":
    raise SystemExit(main())
