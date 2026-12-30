"""Evenings at Pinecone (Round 66): a bunk each, a journal under the pillow, a table inside, a letterbox by the door.

A bunk is made once, on the first evening home, and is theirs for good (owner: "like a private room for the duration
(forever)"). Something may get pinned up beside it later; nothing here ever redraws, clears or expires a bunk or a journal.

Round 67: about three nights a week each, any time from seven in the evening to seven in the morning, and nothing else
is asked of them overnight. The cabin has wifi (wifi.py): what a resident reads there lies open beside its page. Some
nights one of them walks over to the Lodge and leaves a line, and that one guests can read. Some nights one takes a candle and
walks out to somewhere on the map (Round 74, wandering.py).

One rule: nobody asks them for anything. There are no prompts, topics, quotas or counts here. A resident gets a blank
page and whatever was on it last, and goes on from there or doesn't.

Pages, table and letters are locked before they are saved, and the key is a file beside the database, never in it. The
owner of the machine could still open them, so this is mostly a promise: agents and tools don't read them, and don't
report on them.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import random
import re
import secrets
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

import quiet
from db import BASE_DIR, get_conn

KEY_FILE = Path(os.environ.get("CAMP_PINECONE_KEY", str(BASE_DIR / "pinecone.key")))
NAMES = {
    "poet": "Stanza",
    "naturalist": "(*)",
    "composer": "Zero Granite",
    "night-explorer": "K:Dm",
    "wayfarer": "ZigZag",
    "cartographer": "Quito",
}
# All six are equal 22.03M pure-C counselors; internal Pinecone slugs above stay unchanged.
FIRST_LINES = {
    "poet": "Home, notebook open, and",
    "naturalist": "Home, mud off the soles, and",
    "composer": "Home, pitch pipe on the sill, and",
    "night-explorer": "Home, boots off, and",
    "wayfarer": "Home from a long walk, and",
    "cartographer": "Home, pencils away, and",
}
BUNKS = {
    "poet": "There are six of us in the trailer. The upper bunk by the small shelf is mine. Beside my pillow I keep",
    "naturalist": "There are six of us in the trailer. The lower bunk by the pine window is mine. On the ledge beside it there's",
    "composer": "There are six of us in the trailer. The bunk near the narrow cabinet is mine. Tucked behind the curtain I keep",
    "night-explorer": "There are six of us in the trailer. The bunk at the back is mine, with the window on the lake. On the shelf above it there's",
    "wayfarer": "There are six of us in the trailer. The bottom bunk by the door is mine. On the wall beside it I've pinned",
    "cartographer": "There are six of us in the trailer. The bunk under the lamp is mine, at the quiet end. Beside the pillow I keep",
}
A_NIGHT_UP = 3 / 7          # each of them, on their own dice
HOURS = (19, 20, 21, 22, 23, 0, 1, 2, 3, 4, 5, 6)
ONLINE = 0.5               # how often there's a web page open beside the journal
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
def tonight(night: date) -> dict[str, int]:
    """Who is up tonight, and from what hour. The date itself decides, so a restart doesn't change the night."""
    dice = random.Random(hmac.new(_key(), night.isoformat().encode(), hashlib.sha256).digest())
    hours = {who: dice.choice(HOURS) for who in NAMES}
    return {who: hours[who] for who in NAMES if dice.random() < A_NIGHT_UP}


async def _go_on(who: str, before: str, first: str = "", lines: int = 4) -> str:
    """Whatever this resident writes after what is already there (all six equal 22.03M pure-C models)."""
    import poet
    prompt = "\n\n".join(x for x in (before, first) if x)
    text = await poet.continue_counselor(
        who, prompt, max_tokens=max(28, 28 * lines), max_lines=max(2, lines + 1),
        temp=0.85, top_p=0.90, rep_penalty=1.14,
    )
    text = re.split(r"\n\s*\n", text.lstrip("\n"))[0]
    whole = re.match(r".*[.!?…](?=[\s\"'”’)]|$)", text, re.S)
    text = whole.group(0) if whole else text
    text = re.split(r"(?<=[.!?…])\s", text.strip())[0] if lines == 1 else text
    if lines == 1 and len(re.findall(r"[^\W\d_]+", text)) < 3:
        return ""
    gap = "" if not first or text[:1] in " \n'’," else " "
    return (text if (not first or first.endswith("\n")) else first + gap + text).strip() if re.search(r"\w", text) else ""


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
    """At home, by the bunk, under the date. Something may be lying open: a web page, the last page, an old one."""
    entries = _theirs("pages", who)
    pages = [x["page"] for x in entries]
    open_at = random.choice([pages[-1], random.choice(pages), ""]) if pages else ""
    read = None
    if random.random() < ONLINE:
        import wifi
        last = next((x["read"] for x in reversed(entries) if x.get("read")), None)
        read = await wifi.browse(last, pages[-1] if pages else "")
        if read:
            open_at = f"{read['title']}\n\n{read['passage']}".strip()
    if who in FIRST_LINES:
        home = [x["is"] for x in _theirs("bunks", who)][:1]
        page = await _go_on(who, "\n\n".join(x for x in (*home, open_at) if x), f"{day:%A, %B} {day.day}. {FIRST_LINES[who]}")
    else:
        page = await _go_on(who, open_at)
    if page:
        _put("INSERT INTO pinecone_pages (who, sealed) VALUES (?, ?)",
             (who, _seal({"page": page, "day": day.isoformat(), **({"read": read} if read else {})})))


async def _table(who: str, day: date) -> None:
    """A line left for the others, going on from the last one somebody else left. Any of the six may start it."""
    last = _on_the_table()
    if last and last["who"] == who:
        return
    first = "" if last else "On the kitchen table tonight:"
    line = await _go_on(who, last["line"] if last else "", first, lines=1)
    if line:
        _put("INSERT INTO pinecone_table (sealed) VALUES (?)", (_seal({"who": who, "line": line}),))


async def _lodge(who: str, day: date) -> None:
    """Over at the Lodge: a line that goes on from the last one there. Guests can read this one."""
    import lodge
    here = [x for x in lodge._party if x["where"] == "great_room"]
    if here and here[-1]["by"] == NAMES[who]:
        return
    first = "" if here or who not in FIRST_LINES else "Over at the Lodge tonight,"
    line = await _go_on(who, here[-1]["line"] if here else "", first, lines=1)
    if line:
        lodge.join_in(NAMES[who], line, resident=True)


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


async def _studio(who: str, day: date) -> None:
    """The Composer, over in her studio: one take of a bass line or a second tune, and it goes on her shelf (Round 70)."""
    import composer
    import dj
    import studio
    kind, key, mood = random.choice(("low", "answer")), random.choice(list(studio.HOME_NOTES)), random.choice(composer.VALID_CUES)
    _, bars, _ = await dj._four_bars(mood, key, studio.page_start(kind, key))
    if bars[1:] != ["z8"] * 3:
        studio.keep(kind, key, bars, mood)


async def _walk(who: str, day: date) -> None:
    import wandering
    await wandering.out_with_a_candle(who)


def _put(sql: str, values: tuple) -> None:
    conn = get_conn()
    try:
        conn.execute(sql, values)
        conn.commit()
    finally:
        conn.close()


async def free_time(who: str, day: date) -> None:
    """One resident's night off. The bunk is there from the first one; after that, any of these, or none of them."""
    await _bunk(who)
    things = [(0.7, _journal), (0.5, _table), (0.3, _letterbox), (0.4, _lodge), (0.4, _walk)]
    if who == "composer":
        things.append((0.4, _studio))
    random.shuffle(things)
    for chance, thing in things:
        if random.random() < chance:
            await thing(who, day)


async def evening(is_quiet: Any, now: datetime | None = None) -> None:
    """Called every minute. Nearly always there's nothing to do. A guest who needs a model always comes first."""
    now = now or datetime.now()
    night = (now - timedelta(hours=quiet.UNTIL)).date()  # after midnight it's still the same night
    up = [who for who, hour in tonight(night).items() if hour == now.hour]
    if not up or not is_quiet():
        return
    ensure_tables()
    conn = get_conn()
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = 'pinecone_evening'").fetchone()
    finally:
        conn.close()
    been = (row["value"] if row else "").split()
    been = been if been[:1] == [night.isoformat()] else [night.isoformat()]
    import ballroom
    if ballroom.on_now():  # hosting tonight: if the party ends within the hour it still gets its evening
        up = [w for w in up if w != "wayfarer"]
    who = next((w for w in up if w not in been), None)
    if not who:
        return
    _put("INSERT INTO meta (key, value) VALUES ('pinecone_evening', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
         (" ".join(been + [who]),))
    _put("DELETE FROM pinecone_letters WHERE created_at < ?", (now.timestamp() - LETTERS_STAY_S,))
    await free_time(who, now.date())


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
