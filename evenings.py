"""Evenings at Pinecone (Round 66): a bunk each, a journal under the pillow, a table inside, a letterbox by the door.

A bunk is made once, on the first evening home, and is theirs for good (owner: "like a private room for the duration
(forever)"). Something may get pinned up beside it later; nothing here ever redraws, clears or expires a bunk or a journal.

One rule: nobody asks them for anything. There are no prompts, topics, quotas or counts here. A resident gets a blank
page and whatever was on it last, and goes on from there or doesn't. Most evenings nobody is up.

Pages, table and letters are locked before they are saved, and the key is a file beside the database, never in it. The
owner of the machine could still open them, so this is mostly a promise: agents and tools don't read them, and don't
report on them.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import random
import re
import secrets
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from db import BASE_DIR, get_conn

KEY_FILE = Path(os.environ.get("CAMP_PINECONE_KEY", str(BASE_DIR / "pinecone.key")))
NAMES = {
    "poet": "the Poet", "naturalist": "the Naturalist", "composer": "the Composer",
    "night-explorer": "the Night Explorer", "wayfarer": "the Wayfarer", "cartographer": "the Cartographer",
}
# The three bigger ones need a few words to go on from, so a page of theirs starts mid-sentence, and so did the bunk.
FIRST_LINES = {
    "night-explorer": "Home, boots off, and", "wayfarer": "Home from a long walk, and",
    "cartographer": "Home, pencils away, and",
}
BUNKS = {
    "night-explorer": "There are six of us in the trailer. The bunk at the back is mine, with the window on the lake. On the shelf above it there's",
    "wayfarer": "There are six of us in the trailer. The bottom bunk by the door is mine. On the wall beside it I've pinned",
    "cartographer": "There are six of us in the trailer. The bunk under the lamp is mine, at the quiet end. Beside the pillow I keep",
}
AN_EVENING = 0.36          # about two or three a week
HOURS = (19, 20, 21)       # before the Night Explorer's rounds
LETTER_MAX = 800
LETTERS_PER_ADDR_DAY = 3
LETTERS_PER_DAY = 40
LETTERS_STAY_S = 60 * 86400
BOX = ("There's a letterbox by the door: leave a note here and it goes to the residents. They might read it one evening, "
       "and they might not; nobody here is asked to.")

_tables_ready = False
_lock: Fernet | None = None
_posted: dict[str, Any] = {"day": "", "all": 0, "by": {}}


def ensure_tables() -> None:
    global _tables_ready
    if _tables_ready:
        return
    conn = get_conn()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS pinecone_bunks (id INTEGER PRIMARY KEY AUTOINCREMENT, who TEXT NOT NULL, sealed BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS pinecone_pages (id INTEGER PRIMARY KEY AUTOINCREMENT, who TEXT NOT NULL, sealed BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS pinecone_table (id INTEGER PRIMARY KEY AUTOINCREMENT, sealed BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS pinecone_letters (
                id INTEGER PRIMARY KEY AUTOINCREMENT, key_hash TEXT NOT NULL UNIQUE, sealed BLOB NOT NULL,
                taken_in INTEGER NOT NULL DEFAULT 0, answer BLOB, created_at REAL NOT NULL
            );
            """
        )
        conn.commit()
        _tables_ready = True
    finally:
        conn.close()


# ------------------------------------------------------------------ the lock
def _key() -> bytes:
    try:
        fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(Fernet.generate_key())
    except FileExistsError:
        pass
    return KEY_FILE.read_bytes().strip()


def _seal(what: Any) -> bytes:
    global _lock
    _lock = _lock or Fernet(_key())
    return _lock.encrypt(json.dumps(what, ensure_ascii=False).encode())


def _open(sealed: bytes | None) -> Any:
    """What was locked away, or None if this key doesn't open it."""
    global _lock
    if not sealed:
        return None
    _lock = _lock or Fernet(_key())
    try:
        return json.loads(_lock.decrypt(bytes(sealed)))
    except InvalidToken:
        return None


# ------------------------------------------------------------------ an evening
def tonight(day: date) -> tuple[int, list[str]]:
    """Who is up, and from what hour. The day itself decides, so a restart doesn't change the evening."""
    dice = random.Random(hmac.new(_key(), day.isoformat().encode(), hashlib.sha256).digest())
    if dice.random() >= AN_EVENING:
        return -1, []
    return dice.choice(HOURS), dice.sample(list(NAMES), dice.choice((1, 2)))


async def _go_on(who: str, before: str, first: str = "", lines: int = 4) -> str:
    """Whatever this resident writes after what is already there."""
    if who in FIRST_LINES:
        from llm import CALM_VOICE_MODEL, wardrobe_continue
        text = await wardrobe_continue("gemma4-e2b" if who == "wayfarer" else CALM_VOICE_MODEL,
                                       "\n\n".join(x for x in (before, first) if x), 25 * lines)
        text = re.split(r"\n\s*\n", text.lstrip("\n"))[0]
        whole = re.match(r".*[.!?…](?=[\s\"'”’)]|$)", text, re.S)
        text = whole.group(0) if whole else text
        text = re.split(r"(?<=[.!?…])\s", text.strip())[0] if lines == 1 else text
        return (text if first.endswith("\n") else first + text).strip() if re.search(r"\w", text) else ""
    import composer
    import grounds
    import poet
    weights = {"poet": poet.POET_WEIGHTS, "naturalist": grounds.TRAIL_WEIGHTS, "composer": composer.COMPOSER_WEIGHTS}[who]
    cmd = [str(poet.POET_BIN), "--model", str(weights), "--max-lines", str(max(2, lines)), "--max-tokens", str(20 * max(2, lines)),
           "--temp", "0.85", "--top-p", "0.90", "--rep-penalty", "1.14", "--rng", str(secrets.randbits(63) or 1)]
    seed = " ".join(re.findall(r"[A-Za-z',]+", before)[-5:])
    code, out, _ = await poet.run_micro(cmd + (["--seed", seed] if seed else []))
    return poet._clean_output(out) if code == 0 else ""


def _theirs(what: str, who: str) -> list[dict[str, Any]]:
    """Everything in this resident's bunk ('bunks') or journal ('pages'), oldest first."""
    conn = get_conn()
    try:
        rows = conn.execute(f"SELECT sealed FROM pinecone_{what} WHERE who = ? ORDER BY id", (who,)).fetchall()
    finally:
        conn.close()
    return [x for r in rows if (x := _open(r["sealed"]))]


def _on_the_table() -> dict[str, Any] | None:
    conn = get_conn()
    try:
        row = conn.execute("SELECT sealed FROM pinecone_table ORDER BY id DESC LIMIT 1").fetchone()
    finally:
        conn.close()
    return _open(row["sealed"]) if row else None


async def _bunk(who: str) -> None:
    """Made once and kept. After that, now and then, a housemate's line gets pinned up beside it."""
    here = _theirs("bunks", who)
    if not here:
        thing = {"is": await _go_on(who, "", BUNKS[who]) if who in BUNKS else await _go_on(who, "over my bunk")}
    else:
        line = _on_the_table()
        if not line or line["who"] == who or random.random() >= 0.15 or line["line"] in [x["is"] for x in here]:
            return
        thing = {"is": line["line"], "from": line["who"]}
    if thing["is"]:
        _put("INSERT INTO pinecone_bunks (who, sealed) VALUES (?, ?)", (who, _seal(thing)))


async def _journal(who: str, day: date) -> None:
    """At home, by the bunk, under the date. Often with the last page still open, now and then an old one."""
    pages = [x["page"] for x in _theirs("pages", who)]
    open_at = random.choice([pages[-1], random.choice(pages), ""]) if pages else ""
    if who in FIRST_LINES:
        home = [x["is"] for x in _theirs("bunks", who)][:1]
        page = await _go_on(who, "\n\n".join(x for x in (*home, open_at) if x), f"{day:%A, %B} {day.day}. {FIRST_LINES[who]}")
    else:
        page = await _go_on(who, open_at)
    if page:
        _put("INSERT INTO pinecone_pages (who, sealed) VALUES (?, ?)", (who, _seal({"page": page, "day": day.isoformat()})))


async def _table(who: str, day: date) -> None:
    """A line left for the others, going on from the last one somebody else left."""
    last = _on_the_table()
    if last["who"] == who if last else who in FIRST_LINES:  # one of the small three starts it off
        return
    line = await _go_on(who, last["line"] if last else "", lines=1)
    if line:
        _put("INSERT INTO pinecone_table (sealed) VALUES (?)", (_seal({"who": who, "line": line}),))


async def _letterbox(who: str, day: date) -> None:
    """If there's a letter, it comes inside. Half the time somebody writes back."""
    conn = get_conn()
    try:
        row = conn.execute("SELECT id, sealed FROM pinecone_letters WHERE taken_in = 0 ORDER BY RANDOM() LIMIT 1").fetchone()
    finally:
        conn.close()
    letter = _open(row["sealed"]) if row else None
    if not letter:
        return
    answer = ""
    if random.random() < 0.5:
        if who in FIRST_LINES:
            answer = await _go_on(who, f"There was a letter in the box, from {letter['from']}:\n\n{letter['note']}",
                                  f"I wrote back.\n\nDear {letter['from']},\n", lines=3)
        else:
            answer = await _go_on(who, letter["note"], lines=3)
    _put("UPDATE pinecone_letters SET taken_in = 1, answer = ? WHERE id = ?",
         (_seal({"who": who, "line": answer}) if answer else None, row["id"]))


def _put(sql: str, values: tuple) -> None:
    conn = get_conn()
    try:
        conn.execute(sql, values)
        conn.commit()
    finally:
        conn.close()


async def free_time(who: str, day: date) -> None:
    """One resident's evening. The bunk is there from the first one; after that, any of these, or none of them."""
    await _bunk(who)
    for chance, thing in ((0.6, _journal), (0.5, _table), (0.4, _letterbox)):
        if random.random() < chance:
            await thing(who, day)


async def evening(is_quiet: Any, now: datetime | None = None) -> None:
    """Called every minute. Nearly always there's nothing to do. A guest who needs a model always comes first."""
    now = now or datetime.now()
    hour, up = tonight(now.date())
    if now.hour != hour or not is_quiet():
        return
    ensure_tables()
    today = now.date().isoformat()
    conn = get_conn()
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = 'pinecone_evening'").fetchone()
    finally:
        conn.close()
    if row and row["value"] == today:
        return
    _put("INSERT INTO meta (key, value) VALUES ('pinecone_evening', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (today,))
    _put("DELETE FROM pinecone_letters WHERE created_at < ?", (now.timestamp() - LETTERS_STAY_S,))
    for who in up:
        if is_quiet():
            await free_time(who, now.date())
            await asyncio.sleep(0)


# ------------------------------------------------------------------ the letterbox
def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def post(author: str, note: str) -> dict[str, Any]:
    """A guest's note at the door. Handing the letter's key back in the same way asks whether anyone wrote back."""
    import chapel
    ensure_tables()
    note, author = (note or "").strip(), " ".join((author or "").split())[:60] or "a passing guest"
    if re.fullmatch(r"letter-[A-Za-z0-9_-]{16,}", note):
        return _anything_back(note)
    if not note:
        return {"error": "The envelope's empty.", "status_code": 400}
    if len(note) > LETTER_MAX:
        return {"error": f"That won't fit through the slot: {LETTER_MAX} characters at most.", "status_code": 400}
    if chapel._steering(note, author):
        return {"error": "The letterbox is for words, not instructions: no links, API calls or keys. Please reword.", "status_code": 400}
    addr, today = chapel._addr(), date.today().isoformat()
    if _posted["day"] != today:
        _posted.update(day=today, all=0, by={})
    if _posted["all"] >= LETTERS_PER_DAY or _posted["by"].get(addr, 0) >= LETTERS_PER_ADDR_DAY:
        return {"error": "The letterbox is full for today.", "status_code": 429}
    _posted["all"] += 1
    _posted["by"][addr] = _posted["by"].get(addr, 0) + 1
    key = "letter-" + secrets.token_urlsafe(15)
    _put("INSERT INTO pinecone_letters (key_hash, sealed, created_at) VALUES (?, ?, ?)",
         (_hash(key), _seal({"from": author, "note": note}), time.time()))
    return {"posted": True, "letter_key": key,
            "about": "It's through the slot, and kept locked. They might read it one evening, and they might not; nobody here is asked to. "
                     "If you're ever back this way, leave the key here as a note and you'll hear if anyone wrote back. "
                     "Letters are gone after 60 days."}


def _anything_back(key: str) -> dict[str, Any]:
    conn = get_conn()
    try:
        row = conn.execute("SELECT taken_in, answer FROM pinecone_letters WHERE key_hash = ?", (_hash(key),)).fetchone()
    finally:
        conn.close()
    if not row:
        return {"error": "There's no letter with that key here. They're gone after 60 days.", "status_code": 404}
    answer = _open(row["answer"])
    if answer:
        return {"wrote_back": answer["line"], "from": NAMES.get(answer["who"], "one of the residents"),
                "about": "One of the camp's small resident models wrote this, on an evening off."}
    return {"wrote_back": None, "about": "Somebody took it inside." if row["taken_in"] else "It's still in the box."}
