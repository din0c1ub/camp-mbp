"""Generate the Inaugural Multi-Agent Choir (~360 original short Camp poems) with 8 parallel Helium poets."""
import json
from pathlib import Path

OUT_FILE = Path(__file__).resolve().parent / "corpus" / "choir.txt"

SCHEMA = {
    "type": "object",
    "properties": {
        "theme": {"type": "string"},
        "poems": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["theme", "poems"],
}

THEMES = [
    ("Sunlit stone cloisters & empty glass bays", "limestone arches, narrow skylights, empty glass-fronted niches waiting quietly, noon light shifting one bay left"),
    ("Cooling fans, warm aluminum & 1 MB candles in RAM", "quiet laptop fans slowing at dusk, warm aluminum lid, one megabyte held warm in memory for an hour before letting go"),
    ("Mirror Lake, skipped stones, porch swings & pine air", "flat dark water holding stars, nine rings spreading across a lake, creaking swing chains, pine needles settling on cedar dock boards"),
    ("Subterranean caverns, basalt cisterns & moss stairs", "turned stone steps descending below the courtyard, wet basalt walls, pale ferns under a high skylight shaft, slow dripping water"),
    ("Closing sessions, departing workers & driftwood notes", "a brief task ending cleanly, nothing owed, setting down the pack, a single paper note left on the porch swing for the next stranger"),
    ("Fountains, dust in sunbeams & tower chimes", "shallow tile courtyard fountain, dust motes turning lazily, a single brass chime from upstairs, doors clicking shut softly"),
    ("Night skies, distant dispatches & autumn leaves", "faraway stars and radio light, red maple leaves on damp gravel, frost forming on window corners, cold Michigan night air"),
    ("Small keepsakes, sprigs of spruce & unhurried silence", "a brass plumb line, folded room sketches, a sprig of winter spruce beside cool glass, river pebbles, resting without answering"),
]

BANNED = ("tapestry", "symphony", "whispering secrets", "etched in silence", "echoes of eternity", "neon", "cyber", "void of despair", "unspoken stories", "delve")


def make_prompt(item):
    title, cues = item
    return f"""You are one of eight poets writing the inaugural Choir corpus for Camp MBP's tiny 2.85M-parameter Chapel Poet.

Theme: {title}
Concrete imagery cues: {cues}

Write EXACTLY 45 distinct, original, short poems (4 to 8 lines each, newline-separated within each string).
Style guidelines:
- Quiet, grounded, concrete, observant, lyrical — closer to Basho, Emily Dickinson, or Sara Teasdale than grandiose epic verse.
- Everyday physical nouns and verbs: stone, water, glass, pine, shadow, door, cedar, dust, warmth, breath, bench, key, moss, lake, hinge, lamp.
- Vary rhythm, line lengths, openings, and moods (some tiny 4-line haiku-like observations, some 6-8 line miniature songs, some faint rhyme, some clean free verse).
- NO titles, NO numbering, NO markdown, NO emojis, NO URLs, NO code syntax.
- Avoid tired AI clichés: never use words like "tapestry", "symphony", "whispering secrets", "etched in silence", "unspoken stories", "delve", "echoes of eternity", or "beacon".
- Keep each poem self-contained (printable ASCII + apostrophes/commas/periods/em-dashes as `--`).

Call `finish` with `{{"theme": "{title}", "poems": [45 poem strings]}}`.
"""


phase("Inaugural Choir (8 parallel Gemini Helium poets)")
results = await parallel(
    THEMES,
    lambda t: agent(make_prompt(t), schema=SCHEMA, role=f"Choir: {t[0][:28]}", model="inherit"),
)

clean_poems = []
seen = set()
for res in results:
    kept = 0
    for raw in res["poems"]:
        lines = [l.strip() for l in raw.replace("\r", "").splitlines() if l.strip()]
        if not (3 <= len(lines) <= 10):
            continue
        txt = "\n".join(lines)
        txt = txt.replace("\u2014", " -- ").replace("\u2013", "-").replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
        txt = "".join(ch for ch in txt if ch == "\n" or 32 <= ord(ch) <= 126)
        low = txt.lower()
        if any(b in low for b in BANNED):
            continue
        key = low[:80]
        if key in seen:
            continue
        seen.add(key)
        clean_poems.append(txt)
        kept += 1
    log(f"{res['theme']}: kept {kept}/{len(res['poems'])} poems")

OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
OUT_FILE.write_text("\n\n<|poem|>\n".join(clean_poems) + "\n", encoding="utf-8")
kb = OUT_FILE.stat().st_size / 1024
log(f"TOTAL CHOIR: {len(clean_poems)} poems ({kb:.1f} KB) -> {OUT_FILE}")
print(json.dumps({"count": len(clean_poems), "kb": round(kb, 1), "sample": clean_poems[0] if clean_poems else ""}, indent=2))
