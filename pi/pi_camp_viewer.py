#!/usr/bin/env python3
"""Camp MBP Passive Pi Viewer (480x320 SPI TFT ILI9486 RGB565).

Reads ONLY public endpoints from https://camp.vannarbor.com:
  - /api/scene (every 45s)
  - /api/chapel/map & /api/chapel/soundscape (every 3 min)
  - /api/grounds/walk?place=pine_trail (gently, every 15 min, for live dead-pine carvings)
  - /api/chapel/map?room=<name> (cached room woodcuts, refreshed lazily)

PLUS runs our freshly trained 22.03M pure-C Trail Naturalist (`trail_walker.bin`)
LOCALLY on the Pi 3B+ (~5-7s per fresh woodcut, zero load on mba-server!) to carve
brand-new full-screen ASCII woodcuts right into the rotating deck.

Holds ZERO keys and touches ZERO Pinecone/Ballroom/Lodge private data.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import struct
import subprocess
import textwrap
import threading
import time
import urllib.parse
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
from PIL import Image, ImageDraw, ImageFont

W, H = 480, 320
CAMP_BASE = "https://camp.vannarbor.com"
TZ = ZoneInfo("America/Detroit")
ROTATE_S = 28.0
POLL_SCENE_S = 45.0
POLL_SLOW_S = 180.0
POLL_TREE_S = 900.0      # gentle: once every 15 min for dead-pine carvings
CARVE_LOCAL_S = 110.0    # Pi carves a fresh 22M woodcut locally every ~2 min

LOCAL_BIN = os.path.expanduser("~/camp-viewer/bin/chapel-poet")
LOCAL_MODEL = os.path.expanduser("~/camp-viewer/models/trail_walker.bin")
GEN3_BIN = os.path.expanduser("~/camp-viewer/bin/chapel-poet-v2")
GEN3_CORE = os.path.expanduser("~/camp-viewer/models/gen3/gen3_core_q8.bin")
GEN3_ENGRAM = os.path.expanduser("~/camp-viewer/models/gen3/engram_base.bin")
GEN3_DELTA = os.path.expanduser("~/camp-viewer/models/gen3/delta_naturalist.bin")
GEN3_SHELF = os.path.expanduser("~/camp-viewer/models/gen3/delta_living_shelf.bin")
HNTR_TREASURES_FILE = os.path.expanduser("~/camp-viewer/hntr_treasures.json")
WOODCUT_CUES = (
    "pine trail",
    "mirror lake",
    "basalt spiral",
    "ridge switchback",
    "summit lookout",
    "listening post",
    "legacy core",
    "moss cavern",
)

CARD_NAMES = (
    "1/10 SCENE",
    "2/10 WOODCUT",
    "3/10 CHAPEL",
    "4/10 PINE TREE",
    "5/10 MAP",
    "6/10 BLOCK PRINT",
    "7/10 SOUNDSCAPE",
    "8/10 LOOKOUT",
    "9/10 DINER 91.7",
    "10/10 ATLAS",
)
NUM_CARDS = len(CARD_NAMES)


def get_fb_device() -> str:
    try:
        with open("/proc/fb", "r", encoding="utf-8") as f:
            for line in f:
                if "ili9486" in line.lower():
                    return f"/dev/fb{line.strip().split()[0]}"
    except Exception:
        pass
    return "/dev/fb1" if os.path.exists("/dev/fb1") else "/dev/fb0"


def get_hw_rotation(fb_dev: str) -> int:
    fb_name = os.path.basename(fb_dev)
    try:
        with open(f"/sys/class/graphics/{fb_name}/rotate", "r", encoding="utf-8") as f:
            return int(f.read().strip())
    except Exception:
        return 270


def get_pi_temp() -> float:
    try:
        with open("/sys/class/thermal/thermal_zone0/temp", "r", encoding="utf-8") as f:
            return float(f.read().strip()) / 1000.0
    except Exception:
        return 0.0


def get_pi_undervolt() -> bool:
    try:
        out = subprocess.check_output(["vcgencmd", "get_throttled"], stderr=subprocess.DEVNULL).decode()
        val = int(out.strip().split("=")[1], 16)
        return bool(val & 0x1)
    except Exception:
        return False


def load_fonts() -> dict[str, ImageFont.FreeTypeFont]:
    base = "/usr/share/fonts/truetype/dejavu"
    return {
        "title": ImageFont.truetype(f"{base}/DejaVuSans-Bold.ttf", 14),
        "head": ImageFont.truetype(f"{base}/DejaVuSans-Bold.ttf", 12),
        "carve": ImageFont.truetype(f"{base}/DejaVuSerif-Bold.ttf", 16),
        "carve_sm": ImageFont.truetype(f"{base}/DejaVuSerif.ttf", 13),
        "body": ImageFont.truetype(f"{base}/DejaVuSans.ttf", 11),
        "small": ImageFont.truetype(f"{base}/DejaVuSans.ttf", 10),
        "mono_lg": ImageFont.truetype(f"{base}/DejaVuSansMono-Bold.ttf", 16),
        "mono_md": ImageFont.truetype(f"{base}/DejaVuSansMono-Bold.ttf", 14),
        "mono_b": ImageFont.truetype(f"{base}/DejaVuSansMono-Bold.ttf", 11),
        "mono": ImageFont.truetype(f"{base}/DejaVuSansMono.ttf", 10),
        "clock": ImageFont.truetype(f"{base}/DejaVuSansMono-Bold.ttf", 14),
    }


def palette(green_hour: bool) -> dict[str, tuple[int, int, int]]:
    if green_hour:
        return {
            "bg": (5, 16, 8),
            "bar": (9, 28, 13),
            "card": (11, 32, 16),
            "wood": (8, 25, 12),
            "grain": (16, 46, 23),
            "border": (34, 110, 52),
            "text": (187, 255, 202),
            "muted": (110, 205, 132),
            "dim": (64, 138, 82),
            "accent": (74, 255, 116),
            "accent2": (134, 239, 172),
            "ok": (74, 255, 116),
            "warn": (250, 204, 21),
            "err": (248, 113, 113),
        }
    return {
        "bg": (12, 20, 18),
        "bar": (17, 29, 25),
        "card": (21, 35, 31),
        "wood": (26, 23, 19),        # warm aged cedar / bark backdrop
        "grain": (40, 34, 27),       # subtle horizontal wood grain
        "border": (40, 63, 56),
        "text": (242, 239, 230),
        "muted": (155, 178, 168),
        "dim": (102, 124, 116),
        "accent": (235, 173, 82),    # lantern amber
        "accent2": (112, 196, 204),  # lake mist
        "ok": (74, 222, 128),        # pine green
        "warn": (245, 165, 36),      # check-in amber
        "err": (244, 63, 94),
    }


def is_green_hour(now: datetime) -> bool:
    return now.hour == 4 and 0 <= now.minute <= 40


def curl_json(path: str, timeout_s: int = 8) -> dict | None:
    try:
        p = subprocess.run(
            ["curl", "-fsS", "--max-time", str(timeout_s), f"{CAMP_BASE}{path}"],
            capture_output=True, text=True, check=True,
        )
        return json.loads(p.stdout)
    except Exception:
        return None


def parse_woodcut(raw: str, cue: str) -> tuple[str, str]:
    txt = (raw or "").replace("\r", "")
    lines = txt.splitlines()
    if lines and lines[0].strip().lower() == cue.strip().lower():
        lines = lines[1:]
    body = "\n".join(lines).strip()
    # Split on the last --- so multi-part sketches keep prose cleanly separated
    if "\n---" in body:
        parts = re.split(r"\n-{3,}\n?", body)
        sk = parts[0]
        note = parts[-1]
    elif "---" in body:
        sk, note = body.split("---", 1)
    else:
        pl = body.splitlines()
        sk = "\n".join(pl[:5])
        note = "\n".join(pl[5:])
    sk_lines = [l.rstrip()[:34] for l in sk.splitlines() if l.strip()][:6]
    note_lines = [l.strip() for l in note.splitlines() if re.search(r"[A-Za-z]{2,}", l)]
    clean_note = " ".join(re.sub(r"\s*-{3,}\s*", " ", " ".join(note_lines)).split())[:260].strip()
    return "\n".join(sk_lines), clean_note


def carve_local_woodcut(cue: str) -> tuple[str, str] | None:
    use_g3 = os.path.exists(GEN3_BIN) and os.path.exists(GEN3_CORE) and os.path.exists(GEN3_ENGRAM)
    if not use_g3 and not (os.path.exists(LOCAL_BIN) and os.path.exists(LOCAL_MODEL)):
        return None
    for _ in range(3):
        rng = str(secrets.randbits(31) or 1)
        try:
            if use_g3:
                cmd = [
                    GEN3_BIN, "--model", GEN3_CORE, "--engram", GEN3_ENGRAM,
                    "--loops", "2", "--seed", cue + "\n  ",
                    "--max-tokens", "130", "--max-lines", "10",
                    "--temp", "0.68", "--top-p", "0.88", "--rep-penalty", "1.06",
                    "--threads", "4", "--rng", rng,
                ]
                if os.path.exists(GEN3_DELTA):
                    cmd.extend(["--delta", GEN3_DELTA])
                if os.path.exists(GEN3_SHELF):
                    cmd.extend(["--delta", GEN3_SHELF])
            else:
                cmd = [
                    LOCAL_BIN, "--model", LOCAL_MODEL,
                    "--seed", cue + "\n",
                    "--max-tokens", "130", "--max-lines", "10",
                    "--temp", "0.68", "--top-p", "0.88", "--rep-penalty", "1.06",
                    "--threads", "2", "--rng", rng,
                ]
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if p.returncode == 0:
                sk, note = parse_woodcut(p.stdout, cue)
                if sk and len(sk.splitlines()) >= 3 and len(note.split()) >= 4:
                    return sk, note
        except Exception:
            break
    return None


def extract_tree_carvings(desc: str) -> tuple[list[str], str]:
    """Pull quoted marks carved into the dead pine tree + the tree passage itself."""
    marks = re.findall(r'"([^"]{2,100})"', desc or "")
    # Isolate the dead pine sentences for calm context
    idx = (desc or "").find("Where the footpath bends")
    passage = (desc[idx:] if idx >= 0 else desc or "").strip()
    return marks, passage


DATA_LOCK = threading.Lock()
STATE = {
    "scene": None,
    "map": None,
    "sound": None,
    "lookout": None,
    "diner": None,
    "radio": None,
    "treasures": [],
    "last_ok": 0.0,
    "sound_idx": 0,
    "print_idx": 0,
    "cue_idx": 0,
    "local_woodcut": {
        "cue": "pine trail",
        "sketch": "      ^        ^\n     /|\\      /|\\\n    / | \\    / | \\\n   =======##=======",
        "note": "Warming up the Pi's 22M pure-C Trail Naturalist...",
    },
    "tree": {
        "marks": [],
        "passage": "Where the footpath bends toward the ridge, a dead pine stands stripped of its bark.",
        "fetched_at": 0.0,
    },
    "room_prints": [
        {
            "name": "The Submerged Spiral",
            "domain": "chapel",
            "sketch": "   ~~~~~~~~~~~~~o~~~~~~~~~~~~~\n      .---[stair]---.\n    .'  .---------.  '.\n   |   |  ( o )    |   |\n    '.  '----.----'  .'",
            "stanza": "Wet basalt steps coil beneath the lake; where salt crust meets the fountain wall, an earlier spiral keeps its quiet turn.",
        },
        {
            "name": "The Old Grounds Cloister",
            "domain": "chapel",
            "sketch": "     .---.   .---.   .---.\n    /  *  \\ /  |  \\ /  ~  \\\n   | [v1]  |  [+]  | [//]  |\n   |_______|_______|_______|\n   . . . . . . . . . . . . .",
            "stanza": "What first was set by pine and dock now rests behind cool leaded glass: the hearth stone, tape reel, and slow lamp.",
        },
    ],
}

NAV_LOCK = threading.Lock()
NAV = {"card": 0, "switched_at": time.time()}


def refresh_room_prints(rooms: list[dict]) -> list[dict]:
    """Fetch saved ASCII woodblock sketches from Camp's charted rooms."""
    prints = []
    targets = ["The Submerged Spiral", "The Old Grounds Cloister"]
    charted = [r["name"] for r in rooms if int(r.get("depth") or 0) > 0 and r.get("name") not in targets]
    targets.extend(charted[-6:])
    for name in targets:
        q = urllib.parse.quote(name)
        d = curl_json(f"/api/chapel/map?room={q}", timeout_s=6)
        if isinstance(d, dict) and (d.get("ascii_sketch") or "").strip():
            prints.append({
                "name": d.get("name", name),
                "domain": d.get("domain", "chapel"),
                "sketch": d["ascii_sketch"].rstrip(),
                "stanza": (d.get("founding_stanza") or d.get("architecture") or "").strip(),
            })
    return prints


def poller_loop() -> None:
    last_slow = 0.0
    last_tree = 0.0
    prints_loaded = False
    while True:
        sc = curl_json("/api/scene")
        now = time.time()
        with DATA_LOCK:
            if isinstance(sc, dict) and "chapel" in sc:
                STATE["scene"] = sc
                STATE["last_ok"] = now

        if now - last_slow >= POLL_SLOW_S or STATE["map"] is None:
            mp = curl_json("/api/chapel/map")
            sd = curl_json("/api/chapel/soundscape")
            lo = curl_json("/api/lookout")
            di = curl_json("/api/diner")
            rd = curl_json("/api/radio")
            tr = []
            if os.path.exists(HNTR_TREASURES_FILE):
                try:
                    with open(HNTR_TREASURES_FILE, "r", encoding="utf-8") as tf:
                        raw_tr = json.load(tf)
                        if isinstance(raw_tr, list):
                            tr = raw_tr[-4:]
                except Exception:
                    pass
            with DATA_LOCK:
                if isinstance(mp, dict) and "rooms" in mp:
                    STATE["map"] = mp
                if isinstance(sd, dict) and "program" in sd:
                    STATE["sound"] = sd
                if isinstance(lo, dict):
                    STATE["lookout"] = lo
                if isinstance(di, dict):
                    STATE["diner"] = di
                if isinstance(rd, dict):
                    STATE["radio"] = rd
                STATE["treasures"] = tr
            if isinstance(mp, dict) and "rooms" in mp and not prints_loaded:
                pr = refresh_room_prints(mp["rooms"])
                if pr:
                    with DATA_LOCK:
                        STATE["room_prints"] = pr
                    prints_loaded = True
            last_slow = now

        if now - last_tree >= POLL_TREE_S or last_tree == 0.0:
            pt = curl_json("/api/grounds/walk?place=pine_trail", timeout_s=12)
            if isinstance(pt, dict) and pt.get("description"):
                marks, passage = extract_tree_carvings(pt["description"])
                with DATA_LOCK:
                    STATE["tree"] = {"marks": marks, "passage": passage, "fetched_at": now}
                last_tree = now

        time.sleep(POLL_SCENE_S)


def local_carver_loop() -> None:
    """Runs our 22.03M pure-C Trail Naturalist right on the Pi to carve live woodcuts."""
    while True:
        with DATA_LOCK:
            idx = STATE["cue_idx"] % len(WOODCUT_CUES)
            STATE["cue_idx"] += 1
        cue = WOODCUT_CUES[idx]
        res = carve_local_woodcut(cue)
        if res:
            sk, note = res
            with DATA_LOCK:
                STATE["local_woodcut"] = {"cue": cue, "sketch": sk, "note": note}
        time.sleep(CARVE_LOCAL_S)


def touch_listener() -> None:
    dev = "/dev/input/event0"
    if not os.path.exists(dev):
        return
    fmt = "qqHHi"
    sz = struct.calcsize(fmt)
    last_tap = 0.0
    while True:
        try:
            with open(dev, "rb") as f:
                while True:
                    data = f.read(sz)
                    if not data or len(data) < sz:
                        break
                    _, _, ev_type, code, value = struct.unpack(fmt, data)
                    if ev_type == 1 and code == 330 and value == 1:
                        now = time.time()
                        if now - last_tap > 0.35:
                            with NAV_LOCK:
                                NAV["card"] = (NAV["card"] + 1) % NUM_CARDS
                                NAV["switched_at"] = now
                                c = NAV["card"]
                            with DATA_LOCK:
                                if c == 5:
                                    STATE["print_idx"] += 1
                                elif c == 6:
                                    STATE["sound_idx"] += 1
                            last_tap = now
        except Exception:
            time.sleep(2.0)


def wrap_lines(text: str, width: int, max_lines: int) -> list[str]:
    clean = " ".join((text or "").replace("\r", " ").split())
    if not clean:
        return []
    lines = textwrap.wrap(clean, width=width)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1][: max(1, width - 3)].rstrip(" .,;:-") + "..."
    return lines


def health_summary(snap: dict, pi_undervolt: bool) -> tuple[bool, str]:
    now = time.time()
    sc = snap.get("scene")
    if not sc or (now - snap.get("last_ok", 0.0)) > 240:
        return False, "CHECK IN: camp not answering"
    vitals = sc.get("vitals") or {}
    temp = float(vitals.get("cpu_temp_c") or 0)
    avail = int((vitals.get("mem") or {}).get("avail_mb") or 9999)
    shed = float(vitals.get("shed_free_gb") or 999)
    locked = (sc.get("ram_lock") or {}).get("locked", True)
    if temp >= 78:
        return False, f"CHECK IN: mba temp {temp:.0f}C"
    if avail < 800:
        return False, f"CHECK IN: low RAM ({avail}M)"
    if shed < 15:
        return False, f"CHECK IN: shed low ({shed:.0f}G)"
    if not locked:
        return False, "CHECK IN: ram_lock off"
    if pi_undervolt:
        return False, "CHECK IN: Pi undervolt"
    return True, "ALL CALM - nothing waiting for you"


def draw_box(draw: ImageDraw.ImageDraw, pal: dict, x: int, y: int, w: int, h: int, title: str = "", fonts=None) -> int:
    draw.rounded_rectangle([x, y, x + w, y + h], radius=6, fill=pal["card"], outline=pal["border"], width=1)
    if title and fonts:
        draw.text((x + 10, y + 6), title, font=fonts["head"], fill=pal["accent"])
        draw.line([(x + 8, y + 23), (x + w - 8, y + 23)], fill=pal["border"], width=1)
        return y + 28
    return y + 8


def draw_wood_plaque(draw: ImageDraw.ImageDraw, pal: dict, x: int, y: int, w: int, h: int) -> None:
    """Full-bleed warm carved-wood relief plaque with subtle wood-grain lines."""
    draw.rounded_rectangle([x, y, x + w, y + h], radius=6, fill=pal["wood"], outline=pal["accent"], width=1)
    # Inner chiseled border
    draw.rounded_rectangle([x + 4, y + 4, x + w - 4, y + h - 4], radius=4, outline=pal["border"], width=1)
    # Subtle horizontal cedar grain
    for gy in range(y + 12, y + h - 8, 9):
        draw.line([(x + 8, gy), (x + w - 8, gy)], fill=pal["grain"], width=1)


def draw_chrome(draw: ImageDraw.ImageDraw, pal: dict, fonts: dict, card_idx: int, frac: float,
                now_dt: datetime, ok: bool, health_msg: str, pi_temp: float, green_hour: bool) -> None:
    draw.rectangle([0, 0, W, 28], fill=pal["bar"])
    draw.line([(0, 28), (W, 28)], fill=pal["border"], width=1)
    dot = pal["ok"] if ok else pal["warn"]
    draw.ellipse([10, 9, 18, 17], fill=dot)
    title = "CAMP MBP  ·  4:20 PARLOR" if green_hour else "CAMP MBP"
    draw.text((24, 6), title, font=fonts["title"], fill=pal["text"])
    lbl = CARD_NAMES[card_idx]
    lw = draw.textlength(lbl, font=fonts["mono_b"])
    draw.text((W - 70 - lw, 8), lbl, font=fonts["mono_b"], fill=pal["accent2"])
    draw.text((W - 56, 6), now_dt.strftime("%H:%M"), font=fonts["clock"], fill=pal["accent"])
    pw = int(W * max(0.0, min(1.0, frac)))
    if pw > 0:
        draw.line([(0, 28), (pw, 28)], fill=pal["accent"], width=2)

    draw.rectangle([0, 290, W, H], fill=pal["bar"])
    draw.line([(0, 290), (W, 290)], fill=pal["border"], width=1)
    fcol = pal["ok"] if ok else pal["warn"]
    glyph = "●" if ok else "▲"
    draw.text((10, 298), f"{glyph} {health_msg[:42]}", font=fonts["mono_b"], fill=fcol)
    right = f"Pi {pi_temp:.0f}C · tap"
    rw = draw.textlength(right, font=fonts["mono"])
    draw.text((W - rw - 10, 299), right, font=fonts["mono"], fill=pal["dim"])


def draw_centered_ascii(draw, pal, fonts, sketch: str, top_y: int, box_h: int) -> None:
    lines = [l.rstrip() for l in (sketch or "").splitlines() if l.strip()][:6]
    if not lines:
        return
    max_len = max(len(l) for l in lines)
    # Pick biggest crisp monospace font that fits 444px cleanly
    if max_len <= 34:
        fnt, line_h = fonts["mono_lg"], 22
    elif max_len <= 42:
        fnt, line_h = fonts["mono_md"], 19
    else:
        fnt, line_h = fonts["mono_b"], 16
    block_w = max(draw.textlength(l, font=fnt) for l in lines)
    block_h = len(lines) * line_h
    sx = max(18, int((W - block_w) / 2))
    sy = top_y + max(6, int((box_h - block_h) / 2))
    for i, ln in enumerate(lines):
        # Soft carved shadow + warm ink
        draw.text((sx + 1, sy + i * line_h + 1), ln, font=fnt, fill=(6, 8, 7))
        draw.text((sx, sy + i * line_h), ln, font=fnt, fill=pal["accent"])


# ---------------- Cards ----------------
def render_card_scene(draw, pal, fonts, snap) -> None:
    sc = snap.get("scene") or {}
    ch = sc.get("chapel") or {}
    vit = sc.get("vitals") or {}
    mem = vit.get("mem") or {}

    y = draw_box(draw, pal, 8, 35, 464, 140, "THE GROUNDS RIGHT NOW", fonts)
    for label, val in (
        ("Embers:", sc.get("embers") or "..."),
        ("Hammock:", sc.get("hammock") or "Nothing is waiting for you to answer."),
        ("Porch:", sc.get("swing") or "..."),
    ):
        draw.text((18, y), label, font=fonts["head"], fill=pal["accent2"])
        lines = wrap_lines(val, 47, 2)
        for j, ln in enumerate(lines):
            draw.text((98, y + j * 14), ln, font=fonts["body"], fill=pal["text"])
        y += max(22, len(lines) * 14 + 8)

    y2 = draw_box(draw, pal, 8, 182, 228, 100, "PRESENCE", fonts)
    for k, v in (
        ("Guests in camp:", str(sc.get("guests", 0))),
        ("Last 10 min:", str(ch.get("arrived_in_the_last_10_minutes", 0))),
        ("Candles lit:", str((ch.get("candles") or {}).get("candles_lit", 0))),
        ("Flowers today:", str(ch.get("flowers_left_today", 0))),
    ):
        draw.text((18, y2), k, font=fonts["small"], fill=pal["muted"])
        draw.text((145, y2), v, font=fonts["mono_b"], fill=pal["text"])
        y2 += 16

    y3 = draw_box(draw, pal, 244, 182, 228, 100, "MBP-SERVER VITALS", fonts)
    for k, v in (
        ("CPU Temp:", f"{float(vit.get('cpu_temp_c') or 0):.1f} C"),
        ("Load 1m:", f"{float(vit.get('load_1m') or 0):.2f}"),
        ("Free RAM:", f"{mem.get('avail_mb', '--')} / {mem.get('total_mb', '--')} M"),
        ("Shed Free:", f"{float(vit.get('shed_free_gb') or 0):.0f} GB"),
    ):
        draw.text((254, y3), k, font=fonts["small"], fill=pal["muted"])
        draw.text((336, y3), v, font=fonts["mono_b"], fill=pal["ok"] if k == "Shed Free:" else pal["text"])
        y3 += 16


def render_card_live_woodcut(draw, pal, fonts, snap) -> None:
    """Full-screen live ASCII woodcut carved locally by the Pi's 22.03M Trail Naturalist."""
    wc = snap.get("local_woodcut") or {}
    cue = (wc.get("cue") or "pine trail").upper()
    draw_wood_plaque(draw, pal, 8, 35, 464, 248)
    # Corner relief tag
    tag = f"WOODCUT · {cue}"
    draw.text((20, 44), tag, font=fonts["mono_b"], fill=pal["accent2"])
    sub = "carved live on Pi · Gen 3 C" if os.path.exists(GEN3_CORE) else "carved live on Pi · 22M C"
    sw = draw.textlength(sub, font=fonts["mono"])
    draw.text((W - sw - 20, 44), sub, font=fonts["mono"], fill=pal["dim"])
    draw.line([(18, 61), (W - 18, 61)], fill=pal["border"], width=1)

    draw_centered_ascii(draw, pal, fonts, wc.get("sketch", ""), top_y=64, box_h=142)

    draw.line([(28, 212), (W - 28, 212)], fill=pal["border"], width=1)
    note_lines = wrap_lines(wc.get("note") or "", 64, 4)
    ny = 219
    for ln in note_lines:
        lw = draw.textlength(ln, font=fonts["body"])
        draw.text((max(18, int((W - lw) / 2)), ny), ln, font=fonts["body"], fill=pal["text"])
        ny += 15


def render_card_chapel(draw, pal, fonts, snap) -> None:
    sc = snap.get("scene") or {}
    ch = sc.get("chapel") or {}
    gr = sc.get("grounds") or {}
    niche = ch.get("quiet_niche") or {}
    poet = ch.get("poet") or {}
    nat = gr.get("naturalist") or {}
    comp = gr.get("composer") or {}
    ne = gr.get("night_explorer") or {}

    y = draw_box(draw, pal, 8, 35, 464, 136, "CHAPEL OF REVERIE", fonts)
    for ln in wrap_lines(ch.get("now") or "Quiet stone and skylight.", 62, 2):
        draw.text((18, y), ln, font=fonts["body"], fill=pal["accent2"])
        y += 15
    y += 4
    if niche:
        hdr = f"Quiet niche #{niche.get('id', '?')} — {niche.get('name', '')} ({niche.get('alcove', '')})"
        draw.text((18, y), hdr[:62], font=fonts["head"], fill=pal["accent"])
        y += 16
        for ln in wrap_lines(niche.get("first_line") or "", 62, 3):
            draw.text((18, y), ln, font=fonts["small"], fill=pal["text"])
            y += 14

    y2 = draw_box(draw, pal, 8, 178, 464, 104, "RESIDENT COUNSELORS", fonts)
    p_m = round((poet.get("params") or 0) / 1e6, 2)
    n_m = round((nat.get("params") or 0) / 1e6, 2)
    c_m = round((comp.get("params") or 0) / 1e6, 2)
    for ln in (
        f"Stanza       Gen {poet.get('generation',2)} · {p_m}M · bowl {poet.get('bowl_waiting',0)}/25",
        f"(*)          Gen {nat.get('generation',2)} · {n_m}M · {'ready' if nat.get('ready') else 'resting'}",
        f"Zero Granite Gen {comp.get('generation',2)} · {c_m}M · {'ready' if comp.get('ready') else 'resting'}",
        f"K:Dm         last: {ne.get('last_night','--')} · cairns: {ne.get('cairns_placed',0)}",
    ):
        draw.text((18, y2), ln, font=fonts["mono"], fill=pal["text"])
        y2 += 17


def render_card_pine_carving(draw, pal, fonts, snap) -> None:
    """Full-screen Dead Pine Tree wood carving showing real marks cut on Slow Pine Trail."""
    tree = snap.get("tree") or {}
    marks = tree.get("marks") or []

    draw_wood_plaque(draw, pal, 8, 35, 464, 248)
    # Draw vertical silver-pine trunk band across center with weathered grain
    trunk_x1, trunk_x2 = 34, 446
    draw.rounded_rectangle([trunk_x1, 48, trunk_x2, 232], radius=8, fill=pal["card"], outline=pal["border"], width=1)
    for gx in range(trunk_x1 + 14, trunk_x2 - 10, 18):
        draw.line([(gx, 52), (gx, 228)], fill=pal["bg"], width=1)

    hdr = "THE DEAD PINE TREE  ·  SLOW PINE TRAIL"
    hw = draw.textlength(hdr, font=fonts["mono_b"])
    draw.text((int((W - hw) / 2), 56), hdr, font=fonts["mono_b"], fill=pal["accent2"])
    draw.line([(54, 73), (426, 73)], fill=pal["border"], width=1)

    if marks:
        shown = marks[-4:]
        # Scale nicely: 1 huge carving or up to 4 stacked carved lines
        if len(shown) == 1:
            lines = wrap_lines(f'"{shown[0]}"', 34, 3)
            sy = 118 - (len(lines) - 1) * 12
            for ln in lines:
                lw = draw.textlength(ln, font=fonts["carve"])
                lx = max(44, int((W - lw) / 2))
                draw.text((lx + 1, sy + 1), ln, font=fonts["carve"], fill=(4, 6, 5))
                draw.text((lx, sy), ln, font=fonts["carve"], fill=pal["accent"])
                sy += 26
        else:
            sy = 84
            for mk in shown:
                ln = wrap_lines(f'"{mk}"', 44, 1)[0]
                lw = draw.textlength(ln, font=fonts["carve_sm"])
                lx = max(44, int((W - lw) / 2))
                draw.text((lx + 1, sy + 1), ln, font=fonts["carve_sm"], fill=(4, 6, 5))
                draw.text((lx, sy), ln, font=fonts["carve_sm"], fill=pal["accent"])
                sy += 32
    else:
        ln = "Smooth silver grain — no marks cut yet."
        lw = draw.textlength(ln, font=fonts["carve_sm"])
        draw.text((int((W - lw) / 2), 134), ln, font=fonts["carve_sm"], fill=pal["muted"])

    cap = "Stripped of bark, smooth and silver · a soft pale stone rests on the roots"
    cw = draw.textlength(cap, font=fonts["small"])
    draw.text((max(18, int((W - cw) / 2)), 248), cap, font=fonts["small"], fill=pal["muted"])


def render_card_map(draw, pal, fonts, snap) -> None:
    mp = snap.get("map") or {}
    rooms = mp.get("rooms") or []
    total = mp.get("total_rooms_charted", len(rooms))
    chapel_n = sum(1 for r in rooms if r.get("domain") == "chapel")
    woods_n = sum(1 for r in rooms if r.get("domain") == "woods")

    y = draw_box(draw, pal, 8, 35, 464, 62, "THE LIVING MAP", fonts)
    draw.text((18, y), f"{total} places charted  ({chapel_n} Chapel · {woods_n} Woods)", font=fonts["mono_b"], fill=pal["text"])
    draw.text((18, y + 17), "Bridge: Spiral Jetty (Mirror Lake) <-> The Submerged Spiral", font=fonts["small"], fill=pal["accent2"])

    y2 = draw_box(draw, pal, 8, 104, 464, 178, "RECENTLY UNCOVERED BEYOND THE EDGE", fonts)
    charted = [r for r in rooms if int(r.get("depth") or 0) > 0][-4:]
    charted.reverse()
    if not charted:
        draw.text((18, y2), "Waiting for map data...", font=fonts["body"], fill=pal["muted"])
        return
    for r in charted:
        nm = r.get("name", "?")
        kind = r.get("kind", "")
        par = r.get("parent") or "camp"
        who = r.get("found_by") or ""
        draw.text((18, y2), f"• {nm}"[:24], font=fonts["head"], fill=pal["accent"])
        meta = f"[{kind} off {par}]" + (f" · {who}" if who else "")
        draw.text((186, y2 + 1), meta[:44], font=fonts["small"], fill=pal["muted"])
        fl = r.get("founding_line") or r.get("light") or ""
        if fl:
            fl_ln = wrap_lines(fl, 70, 1)[0]
            draw.text((28, y2 + 16), fl_ln, font=fonts["small"], fill=pal["text"])
        y2 += 36


def render_card_block_print(draw, pal, fonts, snap) -> None:
    """Full-screen architectural woodblock print from Camp's saved Chapel & Woods rooms."""
    prints = snap.get("room_prints") or []
    draw_wood_plaque(draw, pal, 8, 35, 464, 248)
    if not prints:
        return
    cur = prints[snap.get("print_idx", 0) % len(prints)]
    title = cur.get("name", "Camp Room").upper()
    dom = cur.get("domain", "chapel")
    draw.text((20, 44), f"BLOCK PRINT · {title[:32]}", font=fonts["mono_b"], fill=pal["accent2"])
    dw = draw.textlength(dom, font=fonts["mono"])
    draw.text((W - dw - 20, 44), dom, font=fonts["mono"], fill=pal["dim"])
    draw.line([(18, 61), (W - 18, 61)], fill=pal["border"], width=1)

    draw_centered_ascii(draw, pal, fonts, cur.get("sketch", ""), top_y=64, box_h=142)

    draw.line([(28, 212), (W - 28, 212)], fill=pal["border"], width=1)
    stanza_lines = wrap_lines(cur.get("stanza") or "", 64, 4)
    ny = 219
    for ln in stanza_lines:
        lw = draw.textlength(ln, font=fonts["body"])
        draw.text((max(18, int((W - lw) / 2)), ny), ln, font=fonts["body"], fill=pal["text"])
        ny += 15


def draw_abc_contour(draw, pal, x, y, w, h, bars: str) -> None:
    draw.rounded_rectangle([x, y, x + w, y + h], radius=4, fill=pal["bg"], outline=pal["border"], width=1)
    for i in range(5):
        sy = y + 10 + i * ((h - 20) // 4)
        draw.line([(x + 8, sy), (x + w - 8, sy)], fill=pal["border"], width=1)
    tokens = re.findall(r"(\||z[0-9/]*|[\^_=]?[A-Ga-g][,']*)", bars or "")
    if not tokens:
        return
    pitch_map = {"C": 0, "D": 1, "E": 2, "F": 3, "G": 4, "A": 5, "B": 6}
    step = max(8, (w - 24) // max(1, min(len(tokens), 32)))
    cx = x + 14
    prev = None
    for tok in tokens[:32]:
        if tok == "|":
            draw.line([(cx, y + 8), (cx, y + h - 8)], fill=pal["dim"], width=1)
            prev = None
        elif tok.startswith("z"):
            draw.ellipse([cx - 2, y + h // 2 - 2, cx + 2, y + h // 2 + 2], fill=pal["dim"])
            prev = None
        else:
            core = tok.lstrip("^_=")
            ch = core[0]
            base = pitch_map.get(ch.upper(), 3)
            oct_shift = -7 if "," in core else (7 if ch.islower() else 0)
            p = max(-5, min(12, base + oct_shift))
            ny = int(y + h - 10 - ((p + 5) / 17.0) * (h - 20))
            if prev is not None:
                draw.line([prev, (cx, ny)], fill=pal["accent2"], width=2)
            draw.ellipse([cx - 3, ny - 3, cx + 3, ny + 3], fill=pal["accent"])
            prev = (cx, ny)
        cx += step


def render_card_soundscape(draw, pal, fonts, snap) -> None:
    sd = snap.get("sound") or {}
    prog = sd.get("program") or []
    y = draw_box(draw, pal, 8, 35, 464, 247, f"GARDEN SOUNDSCAPE  ({len(prog)} rooms playing)", fonts)
    if not prog:
        draw.text((18, y + 10), "Listening for the Composer's program...", font=fonts["body"], fill=pal["muted"])
        return
    idx = snap.get("sound_idx", 0) % len(prog)
    cur = prog[idx]
    draw.text((18, y + 2), cur.get("room", "?"), font=fonts["title"], fill=pal["text"])
    tag = f"{cur.get('domain','')} · {cur.get('kind','')} · Key {cur.get('key','?')} · {cur.get('composed','')}"
    draw.text((18, y + 22), tag, font=fonts["mono"], fill=pal["accent2"])
    for j, ln in enumerate(wrap_lines(cur.get("acoustic_note") or "", 60, 2)):
        draw.text((18, y + 40 + j * 14), ln, font=fonts["small"], fill=pal["muted"])

    bars = cur.get("bars") or ""
    draw_abc_contour(draw, pal, 18, y + 74, 444, 72, bars)
    draw.text((18, y + 154), bars[:56], font=fonts["mono_b"], fill=pal["accent"])

    nxt = prog[(idx + 1) % len(prog)]
    draw.line([(18, y + 178), (462, y + 178)], fill=pal["border"], width=1)
    draw.text((18, y + 186), f"Drifting nearby: {nxt.get('room','?')} ({nxt.get('key','?')})  {nxt.get('bars','')[:24]}", font=fonts["small"], fill=pal["dim"])


def render_card_lookout(draw, pal, fonts, snap) -> None:
    sc = snap.get("scene") or {}
    lo_sc = sc.get("lookout") or {}
    lo = snap.get("lookout") or lo_sc
    wf = lo_sc.get("wayfarer") or lo.get("the_wayfarer_brought") or {}

    y = draw_box(draw, pal, 8, 35, 464, 142, "THE WAYFARER'S LINE", fonts)
    if wf:
        lang = wf.get("language", "?")
        subj = (wf.get("found_at") or {}).get("about", "")
        draw.text((18, y), f"{lang}  ·  about \"{subj}\"  ({wf.get('day','')})", font=fonts["head"], fill=pal["accent2"])
        y += 18
        reading = wf.get("wayfarers_reading") or ""
        for ln in wrap_lines(f"\"{reading}\"", 60, 4):
            draw.text((18, y), ln, font=fonts["body"], fill=pal["text"])
            y += 15
        orig = wf.get("original") or ""
        if orig:
            y += 4
            for ln in wrap_lines(orig, 64, 2):
                draw.text((18, y), ln, font=fonts["small"], fill=pal["muted"])
                y += 13
    else:
        draw.text((18, y + 6), "The Wayfarer hasn't brought today's line home yet.", font=fonts["body"], fill=pal["muted"])

    y2 = draw_box(draw, pal, 8, 184, 464, 98, "SUMMIT LOOKOUT FORT", fonts)
    lo_txt = lo.get("panorama") or lo.get("view") or "Clear ridge air."
    if lo.get("view") and "climbed up to the Summit Lookout Fort" in str(lo.get("view")):
        lo_txt = lo["view"]
    for ln in wrap_lines(lo_txt, 64, 4):
        draw.text((18, y2), ln, font=fonts["small"], fill=pal["text"])
        y2 += 15


def render_card_diner(draw, pal, fonts, snap) -> None:
    """Card 9: The Last Exit Diner & 91.7 K-RAM Neon Window (read-only)."""
    di = snap.get("diner") or {}
    rd = snap.get("radio") or {}
    open_now = bool(di.get("open_now"))
    neon = (255, 110, 82) if open_now else pal["dim"]
    hdr_title = "THE LAST EXIT DINER  ·  NEON ON" if open_now else "THE LAST EXIT DINER  ·  CLOSED SIGN"
    y = draw_box(draw, pal, 8, 35, 464, 134, hdr_title, fonts)
    # Red neon indicator pip inside diner box
    draw.ellipse([454, 42, 464, 52], fill=neon)
    stools = di.get("stools") or {}
    seated = stools.get("whos_sitting_here") or []
    stool_txt = f"Red stools: {stools.get('occupied', 0)}/6" + (f" ({', '.join(seated[:3])})" if seated else " (quiet vinyl)")
    draw.text((18, y), stool_txt[:62], font=fonts["mono_b"], fill=pal["accent"] if open_now else pal["muted"])
    y += 18
    ptw = di.get("pass_through_window") or {}
    pie = (ptw.get("pie_case") or di.get("right_now") or "Coffee pot #2 warming.").replace("PIE CASE:", "").strip()
    for ln in wrap_lines(f"Togg: {pie}", 64, 4):
        draw.text((18, y), ln, font=fonts["body"], fill=pal["text"])
        y += 15

    y2 = draw_box(draw, pal, 8, 176, 464, 106, "91.7 K-RAM  ·  BACK-STOREROOM PIRATE RADIO", fonts)
    bcast = (rd.get("broadcast") or di.get("radio_91_7_k_ram") or "Unattended tape loop humming next to the mop sink.").replace("ON AIR:", "").strip()
    for ln in wrap_lines(bcast, 64, 4):
        draw.text((18, y2), ln, font=fonts["small"], fill=pal["accent2"] if open_now else pal["muted"])
        y2 += 15


def render_card_atlas(draw, pal, fonts, snap) -> None:
    """Card 10: Old Ruins, Submerged Spiral & Optional Desk-Local HNTR Treasure Pins."""
    sc = snap.get("scene") or {}
    ch = sc.get("chapel") or {}
    tree = snap.get("tree") or {}
    treasures = snap.get("treasures") or []

    y = draw_box(draw, pal, 8, 35, 464, 118, "OLD RUINS & HIDDEN PASSAGES", fonts)
    bridge = (sc.get("grounds") or {}).get("bridge") or "Beneath Mirror Lake's Spiral Jetty, mossy steps descend into The Submerged Spiral."
    for ln in wrap_lines(bridge, 64, 2):
        draw.text((18, y), ln, font=fonts["body"], fill=pal["accent2"])
        y += 15
    y += 4
    marks = tree.get("marks") or []
    latest_mark = f'Latest bark carving: "{marks[-1]}"' if marks else "No fresh carvings on the dead cedar yet."
    for ln in wrap_lines(latest_mark, 64, 2):
        draw.text((18, y), ln, font=fonts["small"], fill=pal["text"])
        y += 14
    draw.text((18, y + 4), "Parlor door (Vault Alcove): opens 4:00 - 4:40 AM CRT green", font=fonts["mono"], fill=pal["dim"])

    y2 = draw_box(draw, pal, 8, 160, 464, 122, "DESK TREASURE MAP  (LOCAL READ-ONLY PINS)", fonts)
    if treasures:
        for item in treasures[:3]:
            title = str(item.get("title") or item.get("name") or "Field Clipping")[:34]
            note = str(item.get("note") or item.get("where") or "")[:44]
            draw.text((18, y2), f"★ {title}", font=fonts["head"], fill=pal["accent"])
            if note:
                draw.text((28, y2 + 15), note, font=fonts["small"], fill=pal["text"])
                y2 += 30
            else:
                y2 += 18
    else:
        draw.text((18, y2 + 4), "Read-only corkboard for your desk (never sent to Camp).", font=fonts["small"], fill=pal["muted"])
        draw.text((18, y2 + 22), "Drop pins anytime into:", font=fonts["small"], fill=pal["dim"])
        draw.text((18, y2 + 38), "~/camp-viewer/hntr_treasures.json", font=fonts["mono"], fill=pal["accent2"])
        draw.text((18, y2 + 58), "Format: [{\"title\": \"...\", \"note\": \"...\"}]", font=fonts["mono"], fill=pal["dim"])


def render_frame(card_idx: int, frac: float, snap: dict, fonts: dict, now_dt: datetime,
                 pi_temp: float, pi_undervolt: bool, force_green: bool = False) -> Image.Image:
    green = force_green or is_green_hour(now_dt)
    pal = palette(green)
    im = Image.new("RGB", (W, H), pal["bg"])
    draw = ImageDraw.Draw(im)
    ok, health_msg = health_summary(snap, pi_undervolt)

    draw_chrome(draw, pal, fonts, card_idx, frac, now_dt, ok, health_msg, pi_temp, green)
    if card_idx == 0:
        render_card_scene(draw, pal, fonts, snap)
    elif card_idx == 1:
        render_card_live_woodcut(draw, pal, fonts, snap)
    elif card_idx == 2:
        render_card_chapel(draw, pal, fonts, snap)
    elif card_idx == 3:
        render_card_pine_carving(draw, pal, fonts, snap)
    elif card_idx == 4:
        render_card_map(draw, pal, fonts, snap)
    elif card_idx == 5:
        render_card_block_print(draw, pal, fonts, snap)
    elif card_idx == 6:
        render_card_soundscape(draw, pal, fonts, snap)
    elif card_idx == 7:
        render_card_lookout(draw, pal, fonts, snap)
    elif card_idx == 8:
        render_card_diner(draw, pal, fonts, snap)
    else:
        render_card_atlas(draw, pal, fonts, snap)
    return im


def write_fb(fb, im: Image.Image, fb_dev: str) -> None:
    hw_rot = get_hw_rotation(fb_dev)
    soft_rot = (270 - hw_rot) % 360
    if soft_rot != 0:
        im = im.rotate(soft_rot)
    arr = np.array(im, dtype=np.uint16)
    r = (arr[:, :, 0] >> 3) << 11
    g = (arr[:, :, 1] >> 2) << 5
    b = (arr[:, :, 2] >> 3)
    rgb565 = (r | g | b).astype("<u2").tobytes()
    fb.seek(0)
    fb.write(rgb565)
    fb.flush()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--preview-dir", default="", help="Render preview PNGs of the woodcut/carving cards and exit")
    args = ap.parse_args()

    fonts = load_fonts()

    if args.preview_dir:
        os.makedirs(args.preview_dir, exist_ok=True)
        sc = curl_json("/api/scene")
        mp = curl_json("/api/chapel/map")
        sd = curl_json("/api/chapel/soundscape")
        pt = curl_json("/api/grounds/walk?place=pine_trail", timeout_s=12) or {}
        marks, passage = extract_tree_carvings(pt.get("description") or "")
        wc = carve_local_woodcut("pine trail") or ("  ^  ^\n /|\\/|\\", "Quiet pine trail.")
        snap = {
            "scene": sc, "map": mp, "sound": sd, "last_ok": time.time(),
            "sound_idx": 0, "print_idx": 0,
            "local_woodcut": {"cue": "pine trail", "sketch": wc[0], "note": wc[1]},
            "tree": {"marks": marks, "passage": passage, "fetched_at": time.time()},
            "room_prints": STATE["room_prints"],
        }
        now_dt = datetime.now(TZ)
        pi_temp = get_pi_temp()
        for idx, nm in ((1, "woodcut_live.png"), (3, "pine_carving.png"), (5, "block_print.png")):
            im = render_frame(idx, 0.4, snap, fonts, now_dt, pi_temp, False)
            im.save(os.path.join(args.preview_dir, nm))
        print(f"PREVIEW_OK: {args.preview_dir}")
        return

    fb_dev = get_fb_device()
    fb = open(fb_dev, "wb")
    threading.Thread(target=poller_loop, daemon=True).start()
    threading.Thread(target=local_carver_loop, daemon=True).start()
    threading.Thread(target=touch_listener, daemon=True).start()

    while True:
        now = time.time()
        with NAV_LOCK:
            elapsed = now - NAV["switched_at"]
            if elapsed >= ROTATE_S:
                NAV["card"] = (NAV["card"] + 1) % NUM_CARDS
                NAV["switched_at"] = now
                elapsed = 0.0
                c = NAV["card"]
                if c == 5:
                    with DATA_LOCK:
                        STATE["print_idx"] += 1
                elif c == 6:
                    with DATA_LOCK:
                        STATE["sound_idx"] += 1
            card_idx = NAV["card"]
        with DATA_LOCK:
            snap = dict(STATE)
        now_dt = datetime.now(TZ)
        im = render_frame(card_idx, elapsed / ROTATE_S, snap, fonts, now_dt, get_pi_temp(), get_pi_undervolt())
        write_fb(fb, im, fb_dev)
        time.sleep(1.0)


if __name__ == "__main__":
    main()
