#!/usr/bin/env python3
"""Download and strictly audit public-domain computing, acoustics, optics, and music/libretto books."""
from __future__ import annotations

import re
import urllib.request
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent / "corpus"
RAW_DIR = OUT_DIR / "raw"
OUT_FILE = OUT_DIR / "public_domain.txt"

BOOKS = [
    (14474, "Chemical History", "Faraday"),
    (52869, "Connexion", "Somerville"),
    (14725, "Treatise on Light", "Huygens"),
    (33504, "Opticks", "Newton"),
    (1041, "Sonnets", "Shakespeare"),
    (20203, "Autobiography", "Franklin"),
    (931, "Bab", "Gilbert"),
    (933, "Bab", "Gilbert"),
    (54452, "Savoyard", "Gilbert"),
    (7953, "Gilbert", "Gilbert"),
    (97, "Flatland", "Abbott"),
    (201, "Flatland", "Abbott"),
    (4238, "Economy of Machinery", "Babbage"),
    (29850, "Analytical Engine", "Menabrea"),
]

UA = {"User-Agent": "CampMBP-ComposerCorpus/1.0 (https://camp.vannarbor.com)"}
START_RE = re.compile(r"\*\*\*\s*START OF (?:THE|THIS) PROJECT GUTENBERG EBOOK.*?\*\*\*", re.I | re.S)
END_RE = re.compile(r"\*\*\*\s*END OF (?:THE|THIS) PROJECT GUTENBERG EBOOK.*", re.I | re.S)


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


def extract_chunks(text: str, is_verse: bool = False) -> list[str]:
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
        if is_verse and 4 <= len(lines) <= 16:
            joined = normalize_ascii("\n".join(lines))
            if 100 <= len(joined) <= 520 and not re.search(r"Transcriber|Project Gutenberg|Illustration", joined, re.I):
                out.append(joined.replace("_", ""))
            continue

        joined = normalize_ascii(" ".join(lines))
        if len(joined) < 140:
            continue
        candidates: list[str] = []
        if len(joined) <= 520:
            candidates.append(joined)
        else:
            sents = re.split(r"(?<=[.!?])\s+(?=[A-Z\"'])", joined)
            buf = ""
            for s in sents:
                s = s.strip()
                if not s:
                    continue
                if len(buf) + len(s) + 1 <= 500:
                    buf = (buf + " " + s).strip() if buf else s
                else:
                    if len(buf) >= 140:
                        candidates.append(buf)
                    buf = s[:500] if len(s) > 520 else s
            if len(buf) >= 140:
                candidates.append(buf)

        for cand in candidates:
            if not (140 <= len(cand) <= 520):
                continue
            if re.search(r"\[Illustration|CHAPTER\s+[IVXLC]+|TABLE OF CONTENTS|Transcriber|Project Gutenberg|FOOTNOTE|FIG\.\s*\d+|PLATE\s+[IVXLC]+", cand, re.I):
                continue
            if sum(c.isdigit() for c in cand) > 12:
                continue
            alpha = sum(c.isalpha() for c in cand)
            if alpha < 95 or sum(c.isupper() for c in cand) > alpha * 0.16:
                continue
            if cand.count("_") > 4 or cand.count("[") > 2:
                continue
            if not cand.endswith((".", "!", "?", '"', "'")):
                continue
            out.append(cand.replace("_", ""))
    return out


def main() -> int:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    all_chunks: list[str] = []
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
                print(f"[SKIP] {bid} ({expected_title}): {e}")
                continue
        else:
            data = raw_path.read_text(encoding="utf-8", errors="replace")

        head = "\n".join(data.splitlines()[:65])
        tm = re.search(r"^Title:\s*(.+)$", head, re.M)
        am = re.search(r"^Author:\s*(.+)$", head, re.M)
        title = tm.group(1).strip() if tm else "(missing)"
        author = am.group(1).strip() if am else "(missing)"
        ok_title = expected_title.lower() in title.lower()
        ok_author = expected_author.lower() in author.lower() or expected_author.lower() in title.lower()
        if not (ok_title and ok_author):
            print(f"[REJECT] {bid}: header mismatch! Title={title!r} Author={author!r} (expected {expected_title!r} / {expected_author!r})")
            raw_path.unlink(missing_ok=True)
            continue

        is_verse = any(w in title.lower() for w in ("sonnet", "ballad", "savoyard"))
        chunks = extract_chunks(data, is_verse=is_verse)
        kept = 0
        # Cap each book so corpus stays rich and balanced (~1,000 chunks max per book)
        for p in chunks[:1000]:
            key = p[:75].lower()
            if key in seen:
                continue
            seen.add(key)
            all_chunks.append(p)
            kept += 1
        verified_books += 1
        print(f"[OK] {bid}: Title={title!r} | Author={author!r} | kept {kept} chunks (raw {len(chunks)})")

    OUT_FILE.write_text("\n\n<|entry|>\n".join(all_chunks) + "\n", encoding="utf-8")
    mb = OUT_FILE.stat().st_size / (1024 * 1024)
    print(f"\nVERIFIED BOOKS: {verified_books}/{len(BOOKS)}")
    print(f"TOTAL CHUNKS: {len(all_chunks)} ({mb:.2f} MB) -> {OUT_FILE}")
    if verified_books < 7 or mb < 1.8:
        print("[WARN/ERROR] Check corpus size!")
        return 1 if verified_books < 7 else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
