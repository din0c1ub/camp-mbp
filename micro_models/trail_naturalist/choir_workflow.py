"""Generate the Trail & Woodcut Choir (~400 entries) with 8 parallel Helium agents."""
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
                    "sketch": {"type": "string"},
                    "note": {"type": "string"},
                },
                "required": ["sketch", "note"],
            },
        },
    },
    "required": ["cue", "entries"],
}

THEMES = [
    ("pine trail", "Slow Pine Trail, red pine needles, mossy mileposts, ferns, dappled shade, leaning cedar roots, quiet dirt switchback"),
    ("mirror lake", "Mirror Lake Dock, flat dark water, driftwood, weathered cedar pilings, low morning mist, skipped stone rings"),
    ("basalt spiral", "Spiral Jetty and Solitude Spiral extending into shallow water, wet dark basalt stones, pale salt crust, amber dusk reflection"),
    ("ridge switchback", "Ridgecrest Switchback and Eagle's Nest Trail, granite outcrops, wind-bent cedar groves, steep mossy steps, hawk drifting"),
    ("summit lookout", "Proton Peak Observatory, Summit Lookout platform, Resting Spot woodstove, night stars, thin pine ridge wind, distant valley haze"),
    ("listening post", "small cedar booth by the dock, reel-to-reel tape hiss, riveted aluminum Airstream in rain, canvas hammocks between birch trees"),
    ("legacy core", "circular stone clearing in the woods, mossy memory stones, quiet lantern stakes along a path at dusk, warm ash in a hearth ring"),
    ("moss cavern", "mossy stone stair descending beneath the lake, wet basalt archway, shaft of skylight water-ripples, dripping ferns, cistern pool"),
]

BANNED = (
    "tapestry", "symphony", "whispering secrets", "etched in silence",
    "echoes of eternity", "neon", "cyber", "void of despair",
    "unspoken stories", "delve", "beacon", "ethereal",
)


def make_prompt(item):
    cue, details = item
    return f"""You are one of eight naturalist-illustrators writing the Trail & Woodcut Choir for Camp MBP's tiny 2.85M-parameter pure-C Trail Naturalist micro-model.

Exact cue: {cue}
Setting & concrete imagery: {details}

Generate EXACTLY 50 distinct entries. Each entry has:
1. `sketch`: A clean, simple, evocative 4-to-5 line ASCII woodcut drawing (max 34 chars wide per line, printable ASCII ONLY — characters like / \\ | _ - ~ . : , ^ * # o = + ( ) [ ] ` ' ; no Unicode box drawing, no emojis). Vary the compositions strongly across all 50 entries: side views, horizon lines, overhead curves, trees, docks, stone spirals, arches, hills, stars, rain streaks, lanterns, footprints, cairns. Every line should look intentionally aligned as miniature art.
2. `note`: A calm, grounded 2-to-3 sentence naturalist field observation (about 110 to 230 characters total; printable ASCII only, use `--` for em-dash). Concrete sensory detail only: light angle, temperature, wet rock, pine needles, water ripples, wind direction, stillness, footsteps. Closer to Thoreau, Muir, Mary Austin, or Basho than epic prose.

Rules:
- NO titles inside `sketch` or `note`, NO numbering, NO markdown fences, NO URLs, NO emojis.
- Never repeat the same sketch shape twice in a row.
- Avoid clichés: never use "tapestry", "symphony", "whispering secrets", "etched in silence", "unspoken stories", "delve", "echoes of eternity", "beacon", or "ethereal".
- End every `note` with a period.

Call `finish` with `{{"cue": "{cue}", "entries": [50 objects with "sketch" and "note"]}}`.
"""


phase("Trail & Woodcut Choir (8 parallel Gemini Helium agents)")
results = await parallel(
    THEMES,
    lambda t: agent(make_prompt(t), schema=SCHEMA, role=f"TrailChoir: {t[0]}", model="inherit"),
)

clean_entries = []
seen = set()

for res in results:
    cue = res["cue"].strip().lower()
    kept = 0
    for item in res["entries"]:
        raw_sk = (item.get("sketch") or "").replace("\r", "").rstrip("\n")
        sk_lines = [l.rstrip() for l in raw_sk.splitlines()]
        while sk_lines and not sk_lines[0].strip():
            sk_lines.pop(0)
        while sk_lines and not sk_lines[-1].strip():
            sk_lines.pop()
        if not (3 <= len(sk_lines) <= 6):
            continue
        sk_lines = ["".join(ch for ch in l if 32 <= ord(ch) <= 126)[:36] for l in sk_lines]
        sketch = "\n".join(sk_lines)
        if len(sketch.replace(" ", "").replace("\n", "")) < 8:
            continue

        note = (item.get("note") or "").replace("\r", " ").replace("\n", " ")
        note = note.replace("\u2014", " -- ").replace("\u2013", "-").replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
        note = " ".join("".join(ch for ch in note if 32 <= ord(ch) <= 126).split()).strip()
        if not (65 <= len(note) <= 320):
            continue
        low = note.lower()
        if any(b in low for b in BANNED):
            continue
        key = (cue, sketch[:40], low[:40])
        if key in seen:
            continue
        seen.add(key)

        entry = f"{cue}\n{sketch}\n---\n{note}"
        clean_entries.append(entry)
        kept += 1
    log(f"{cue}: kept {kept}/{len(res['entries'])} entries")

OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
OUT_FILE.write_text("\n\n<|entry|>\n".join(clean_entries) + "\n", encoding="utf-8")
kb = OUT_FILE.stat().st_size / 1024
log(f"TOTAL TRAIL CHOIR: {len(clean_entries)} entries ({kb:.1f} KB) -> {OUT_FILE}")
print(json.dumps({"count": len(clean_entries), "kb": round(kb, 1), "sample": clean_entries[0] if clean_entries else ""}, indent=2))
