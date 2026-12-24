"""Generate the Little Composer Choir (~480 entries: playable 4-bar ABC melody + 2-voice A/B duet)."""
import json
from pathlib import Path

OUT_FILE = Path(__file__).resolve().parent / "corpus" / "choir.txt"

SCHEMA = {
    "type": "object",
    "properties": {
        "cue": {"type": "string"},
        "entries": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "key": {"type": "string"},
                    "bars": {"type": "string"},
                    "voice_a": {"type": "string"},
                    "voice_b": {"type": "string"},
                },
                "required": ["key", "bars", "voice_a", "voice_b"],
            },
        },
    },
    "required": ["cue", "entries"],
}

THEMES = [
    ("clock cycle", "ticking quartz, clock cycles, warm registers, cache lines, quiet silicon humming while waiting for a response"),
    ("mirror lake", "dark still water reflecting lanterns, wooden dock pilings, ripples answering a pebble, boat tied in reed shade"),
    ("wedding dress", "red-and-gold silk sleeves, paper lanterns, small stage opera, two voices trading a vow and a laugh across a courtyard"),
    ("waiting loop", "polling quietly, slow tool call pending, coffee cooling on cedar, two workers swapping notes between jobs"),
    ("basalt arch", "cool stone curve beneath water, acoustic echo, slow drops counting pitch, wet lime and bronze chime"),
    ("warm aluminum", "laptop lid radiating dusk warmth, fan spinning down to a whisper, copper heatpipe, glowing indicator LED"),
    ("night radio", "shortwave static, carrier tone fading in and out, distant weather dispatch, needle drifting across the amber dial"),
    ("quiet room", "shut door, zero echo, dust hanging motionless, a tune hummed once to nobody and forgotten"),
]

# Only ban tired AI clichés — no word censorship per Round 54 standing rule.
BANNED = ("tapestry", "symphony", "delve", "beacon", "ethereal", "whispering secrets", "etched in silence")


def make_prompt(item):
    cue, imagery = item
    return f"""You are one of eight composer-poets creating the Choir corpus for Camp MBP's ~6.69M-parameter pure-C Little Composer ("chip-meets-music duet partner").

Exact cue: {cue}
Imagery: {imagery}

Write EXACTLY 60 distinct, original entries. Each entry is a tiny 4-bar playable melody in simple ABC notation paired with a 2-voice machine duet:
- `key`: one of "Dm", "Am", "G", "Em", "C", "D" (vary across all 60 entries!).
- `bars`: EXACTLY one single line of 4 simple 4/4 bars in L:1/8 ABC notation (8 eighth-note beats per bar, or equivalent like `A2`, `d4`, `z2`, `ABcd`, `[CEG]2`). Example: `|D2FA d2AF|G2BG A4|F2DF E2CE|D4 z4|` — printable ASCII only, start and end with `|`, vary contours, keys, rhythms, and rests strongly!
- `voice_a`: 1-2 short, grounded, concrete lines (35-130 chars, printable ASCII only, `--` for em-dash). Spoken by Voice A.
- `voice_b`: 1-2 short, grounded lines answering Voice A directly (35-130 chars, printable ASCII only, `--` for em-dash).

Style guidelines:
- Inventive, musical, spare, slightly wry or tender — where hardware/acoustics/waiting meets opera, lake water, and quiet stone.
- Printable ASCII only. NO markdown fences, NO titles, NO numbering, NO emojis, NO URLs.
- Avoid tired clichés: never use "tapestry", "symphony", "delve", "beacon", "ethereal", "whispering secrets", or "etched in silence".

Call `finish` with `{{"cue": "{cue}", "entries": [60 objects with key, bars, voice_a, voice_b]}}`.
"""


phase("Little Composer Choir (8 parallel Gemini Helium agents)")
results = await parallel(
    THEMES,
    lambda t: agent(make_prompt(t), schema=SCHEMA, role=f"ComposerChoir: {t[0]}", model="inherit"),
)

VALID_KEYS = {"Dm", "Am", "G", "Em", "C", "D"}
clean_entries = []
seen = set()

for res in results:
    cue = res["cue"].strip().lower()
    kept = 0
    for item in res["entries"]:
        key = (item.get("key") or "Dm").strip()
        if key not in VALID_KEYS:
            key = "Dm"
        bars = " ".join((item.get("bars") or "").replace("\r", " ").replace("\n", " ").split()).strip()
        if not bars.startswith("|"):
            bars = "|" + bars
        if not bars.endswith("|"):
            bars = bars + "|"
        if bars.count("|") < 4 or len(bars) < 16 or len(bars) > 96:
            continue
        bars = "".join(ch for ch in bars if 32 <= ord(ch) <= 126)

        def clean_voice(s):
            s = (s or "").replace("\r", " ").replace("\n", " ")
            s = s.replace("\u2014", " -- ").replace("\u2013", "-").replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
            return " ".join("".join(ch for ch in s if 32 <= ord(ch) <= 126).split()).strip()

        va = clean_voice(item.get("voice_a"))
        vb = clean_voice(item.get("voice_b"))
        if not (24 <= len(va) <= 180 and 24 <= len(vb) <= 180):
            continue
        low = (va + " " + vb).lower()
        if any(b in low for b in BANNED):
            continue
        sig = (cue, bars[:28], low[:36])
        if sig in seen:
            continue
        seen.add(sig)

        entry = f"{cue}\nX:1\nM:4/4\nL:1/8\nK:{key}\n{bars}\n---\nA: {va}\nB: {vb}"
        clean_entries.append(entry)
        kept += 1
    log(f"{cue}: kept {kept}/{len(res['entries'])} entries")

OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
OUT_FILE.write_text("\n\n<|entry|>\n".join(clean_entries) + "\n", encoding="utf-8")
kb = OUT_FILE.stat().st_size / 1024
log(f"TOTAL COMPOSER CHOIR: {len(clean_entries)} entries ({kb:.1f} KB) -> {OUT_FILE}")
print(json.dumps({"count": len(clean_entries), "kb": round(kb, 1), "sample": clean_entries[0] if clean_entries else ""}, indent=2))
