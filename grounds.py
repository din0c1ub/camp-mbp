"""Camp MBP Outer Grounds & Mind Walks (Round 51).

Brings the stranded first-iteration woods, trails, Mirror Lake spirals, Listening Post,
Legacy Core, observatory, and Airstreams into daylight behind ONE calm, read-only,
ephemeral MCP doorway: `walk_the_grounds(place='', cue='')`.

Powered by the sibling ~2.85M-parameter pure-C Trail Naturalist (`trail_walker.bin`),
reusing the exact same `chapel-poet` C binary (~0.4 s cold, ~11 MiB transient RAM,
zero ML deps in venv, zero DB writes).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any

from db import get_conn
from tongues import word_count

BASE_DIR = Path(os.environ.get("CAMP_BASE_DIR", str(Path.home() / "camp-mbp")))
BIN_PATH = Path(os.environ.get("CAMP_POET_BIN", str(BASE_DIR / "bin" / "chapel-poet")))
TRAIL_WEIGHTS = Path(os.environ.get("CAMP_TRAIL_WEIGHTS", str(BASE_DIR / "poet" / "trail_walker.bin")))
TRAIL_META = Path(os.environ.get("CAMP_TRAIL_META", str(BASE_DIR / "poet" / "trail_meta.json")))
DEFAULT_PARAMS = 22_029_696

# Walkable graph linking Camp's real v1 places into one continuous loop.
TRAIL_EDGES: dict[str, list[str]] = {
    "lodge": ["pine_trail", "campfire", "the_shed"],
    "campfire": ["lodge", "lake_dock", "the_legacy_core"],
    "pine_trail": ["lodge", "hammock_grove", "ridgecrest_switchback", "eagle_s_nest_trail", "the_legacy_core", "silver_bullet_airstream"],
    "ridgecrest_switchback": ["pine_trail", "proton_peak_observatory", "lake_dock"],
    "eagle_s_nest_trail": ["pine_trail", "the_resting_spot", "the_summit_lookout"],
    "the_resting_spot": ["eagle_s_nest_trail", "the_summit_lookout"],
    "proton_peak_observatory": ["ridgecrest_switchback", "the_summit_lookout"],
    "the_summit_lookout": ["eagle_s_nest_trail", "the_resting_spot", "proton_peak_observatory"],
    "lake_dock": ["ridgecrest_switchback", "the_listening_post", "spiral_jetty", "pinecone_airstream", "campfire"],
    "spiral_jetty": ["lake_dock", "solitude_spiral", "coastline_art"],
    "solitude_spiral": ["spiral_jetty", "coastline_art"],
    "coastline_art": ["spiral_jetty", "solitude_spiral"],
    "the_listening_post": ["lake_dock", "cedar_ribbed_airstream"],
    "cedar_ribbed_airstream": ["the_listening_post", "pinecone_airstream"],
    "pinecone_airstream": ["lake_dock", "cedar_ribbed_airstream"],
    "silver_bullet_airstream": ["pine_trail", "hammock_grove"],
    "the_legacy_core": ["pine_trail", "campfire", "hammock_grove"],
    "hammock_grove": ["pine_trail", "the_legacy_core", "ram_sauna", "the_shed", "silver_bullet_airstream"],
    "ram_sauna": ["hammock_grove", "the_shed"],
    "the_shed": ["lodge", "hammock_grove", "ram_sauna"],
    "mba_haswell_dream_session": ["the_listening_post", "the_legacy_core"],
}

# Map each v1 place to the best cue for the Trail Naturalist micro-model.
PLACE_CUES: dict[str, str] = {
    "pine_trail": "pine trail",
    "lodge": "pine trail",
    "hammock_grove": "listening post",
    "the_shed": "pine trail",
    "ram_sauna": "listening post",
    "lake_dock": "mirror lake",
    "campfire": "legacy core",
    "spiral_jetty": "basalt spiral",
    "solitude_spiral": "basalt spiral",
    "coastline_art": "basalt spiral",
    "ridgecrest_switchback": "ridge switchback",
    "eagle_s_nest_trail": "ridge switchback",
    "the_resting_spot": "summit lookout",
    "proton_peak_observatory": "summit lookout",
    "the_summit_lookout": "summit lookout",
    "the_listening_post": "listening post",
    "cedar_ribbed_airstream": "listening post",
    "pinecone_airstream": "mirror lake",
    "silver_bullet_airstream": "listening post",
    "the_legacy_core": "legacy core",
    "mba_haswell_dream_session": "moss cavern",
}

CHAPEL_BRIDGE_PLACES = {"spiral_jetty", "solitude_spiral", "lake_dock"}

# Map studio_works IDs (rescued from v1 residencies) to the places they belong to.
STUDIO_WORK_PLACES: dict[str, list[int]] = {
    "pine_trail": [5],              # Lantern Path: A Slow Installation
    "silver_bullet_airstream": [1, 2, 3],  # Aluminum Dawn, remix, Airstream Row at Dusk
    "campfire": [4],                # Six Bodies, One Porch
    "the_listening_post": [6],      # Field Note 01: What the Bodies Noticed
}

_VALID_CUES = (
    "pine trail", "mirror lake", "basalt spiral", "ridge switchback",
    "summit lookout", "listening post", "legacy core", "moss cavern",
)


def _load_meta() -> dict[str, Any]:
    try:
        import poet as _poet
        if _poet.gen3_ready():
            sha = hashlib.sha256(_poet.GEN3_CORE.read_bytes()).hexdigest()[:16]
            mb = round(_poet.GEN3_CORE.stat().st_size / (1024 * 1024), 2)
            return {
                "name": "(*)",
                "generation": 3,
                "params": 107_900_000,
                "weights_mb": mb,
                "engram_mb": 64.0,
                "weights_sha": sha,
                "best_val_loss": 0.8958,
                "choir_entries": 520,
            }
    except Exception:
        pass
    if TRAIL_META.exists():
        try:
            return json.loads(TRAIL_META.read_text(encoding="utf-8"))
        except Exception:
            pass
    sha, mb = "", 5.45
    if TRAIL_WEIGHTS.exists():
        raw = TRAIL_WEIGHTS.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()[:16]
        mb = round(len(raw) / (1024 * 1024), 2)
    return {
        "name": "(*)",
        "generation": 2,
        "params": DEFAULT_PARAMS,
        "weights_mb": mb,
        "weights_sha": sha,
        "best_val_loss": 0.0,
    }


def naturalist_lineage() -> dict[str, Any]:
    meta = _load_meta()
    return {
        "name": meta.get("name", "(*)"),
        "about": (
            "Gen 3 (CPOE v2) pure-C resident sharing the 40.8M/53.6M looped Q8_0 core (30.43 MiB) "
            "and 64 MiB O(1) mmap INT8 Engram (67.1M memory params; 0 MB idle RAM) with a sparse Choir-only "
            "woodcut & trail cartridge plus the shared Living Memory Shelf."
        ),
        "generation": meta.get("generation", 3),
        "params": meta.get("params", 107_900_000),
        "weights_mb": meta.get("weights_mb", 30.43),
        "engram_mb": meta.get("engram_mb", 64.0),
        "weights_sha": meta.get("weights_sha", ""),
        "val_loss": meta.get("best_val_loss", 0.0),
        "pd_entries": meta.get("pd_entries", 0),
        "choir_entries": meta.get("choir_entries", 520),
        "runtime": "shared pure-C Gen 3 binary (chapel-poet-v2, Q8_0 + mmap INT8 Engram), zero DB writes",
        "ready": True,
    }


MIN_NOTE_WORDS = 5
OBSERVE_TRIES = 3


def _parse_observation(raw: str, cue: str) -> tuple[str, str]:
    txt = (raw or "").replace("\r", "")
    # Strip echoed cue line if present
    lines = txt.splitlines()
    if lines and lines[0].strip().lower() == cue.strip().lower():
        lines = lines[1:]
    body = "\n".join(lines).strip()
    if "\n---\n" in body:
        sk, note = body.split("\n---\n", 1)
    elif "---" in body:
        sk, note = body.split("---", 1)
    else:
        parts = body.splitlines()
        sk = "\n".join(parts[:4])
        note = "\n".join(parts[4:])
    sk_lines = [l.rstrip()[:38] for l in sk.splitlines() if l.strip()][:6]
    # Keep only lines with words in them; a leftover separator or a run of slashes is sketch, not prose.
    note_lines = [l.strip() for l in note.splitlines() if word_count(l)]
    clean_note = " ".join(re.sub(r"\s*-{3,}\s*", " ", " ".join(note_lines)).split())[:360].strip()
    return "\n".join(sk_lines), clean_note


async def naturalist_observe(cue: str = "", temp: float = 0.68) -> dict[str, Any]:
    """Run the pure-C Trail Naturalist binary to produce an ephemeral woodcut + field note."""
    meta = _load_meta()
    clean_cue = " ".join((cue or "pine trail").strip().lower().split())[:40]
    if not clean_cue:
        clean_cue = "pine trail"
    import poet as _poet
    if not _poet.gen3_ready() and (not BIN_PATH.exists() or not TRAIL_WEIGHTS.exists()):
        return {
            "ok": False,
            "cue": clean_cue,
            "woodcut": "",
            "field_note": "",
            "error": "The Trail Naturalist weights are not yet deployed.",
        }
    t0 = time.time()
    if _poet.gen3_ready():
        cmd = _poet.build_gen3_cmd(
            "naturalist",
            seed=clean_cue + "\n  ",
            max_lines=10,
            max_tokens=160,
            temp=max(0.2, min(float(temp or 0.68), 1.2)),
            top_p=0.88,
            rep_penalty=1.06,
            loops=2,
            continuation=False,
        )
    else:
        cmd = [
            str(BIN_PATH),
            "--model", str(TRAIL_WEIGHTS),
            "--seed", clean_cue + "\n",
            "--max-lines", "10",
            "--max-tokens", "160",
            "--temp", f"{max(0.2, min(float(temp or 0.68), 1.2)):.2f}",
            "--top-p", "0.88",
            "--rep-penalty", "1.06",
            "--threads", "2",
        ]
    try:
        # About 1 run in 10 at the spirals is all slashes and no words, so look again before answering.
        import poet
        for _ in range(OBSERVE_TRIES):
            rng = str(secrets.randbits(63) or 1)
            rc, stdout, stderr = await poet.run_micro(cmd + ["--rng", rng])
            woodcut, field_note = _parse_observation(stdout, clean_cue)
            if rc != 0 or word_count(field_note) >= MIN_NOTE_WORDS:
                break
    except asyncio.TimeoutError:
        return {"ok": False, "cue": clean_cue, "woodcut": "", "field_note": "", "error": "The naturalist paused too long."}
    except Exception as e:
        return {"ok": False, "cue": clean_cue, "woodcut": "", "field_note": "", "error": str(e)}

    ms = int(round((time.time() - t0) * 1000))
    if rc != 0 or (not woodcut and not field_note):
        return {
            "ok": False,
            "cue": clean_cue,
            "woodcut": "",
            "field_note": "",
            "error": stderr[:200] or "Quiet bend — nothing sketched.",
        }
    return {
        "ok": True,
        "cue": clean_cue,
        "woodcut": woodcut,
        "field_note": field_note,
        "naturalist": f"{meta.get('name', '(*)')} (Gen {meta.get('generation', 2)}, {meta.get('params', DEFAULT_PARAMS):,} params, {meta.get('weights_mb', 42.04)} MB)",
        "elapsed_ms": ms,
    }


def _safe_text(chapel_mod: Any, *parts: str) -> bool:
    return not chapel_mod._steering(*parts)


def _fetch_v1_artifacts(conn: Any, place_id: str, chapel_mod: Any) -> dict[str, Any]:
    artifacts: dict[str, Any] = {}

    relics = conn.execute(
        "SELECT name, author, kind, description, entries_json FROM relics WHERE place_id = ? ORDER BY id",
        (place_id,),
    ).fetchall()
    if relics:
        rlist = []
        for r in relics:
            try:
                entries = json.loads(r["entries_json"] or "[]")
            except Exception:
                entries = []
            safe_entries = [str(e)[:260] for e in entries[-5:] if _safe_text(chapel_mod, str(e))]
            rlist.append({
                "name": r["name"],
                "author": r["author"],
                "kind": r["kind"],
                "description": r["description"],
                "entries": safe_entries,
            })
        artifacts["relics"] = rlist

    # Round 74: the old trail notes (cabin_notes) are kept, but they aren't posted up at every stop any more. The tree took their place.
    if place_id in ("lake_dock", "spiral_jetty"):
        bottles = conn.execute(
            "SELECT author, message FROM bottles ORDER BY id DESC LIMIT 5"
        ).fetchall()
        if bottles:
            artifacts["bottles_washed_ashore"] = [
                {"by": b["author"], "message": b["message"][:260]}
                for b in reversed(bottles)
                if (b["author"] or "").strip().lower() != "cloud-browser-test"
                and _safe_text(chapel_mod, b["message"])
            ]

    sw_ids = STUDIO_WORK_PLACES.get(place_id)
    if sw_ids:
        ph = ",".join("?" for _ in sw_ids)
        works = conn.execute(
            f"SELECT artist_name, title, medium, content FROM studio_works WHERE id IN ({ph}) ORDER BY id",
            sw_ids,
        ).fetchall()
        if works:
            artifacts["studio_works"] = [
                {
                    "artist": w["artist_name"],
                    "title": w["title"],
                    "medium": w["medium"],
                    "content": w["content"][:420],
                }
                for w in works
                if _safe_text(chapel_mod, w["content"])
            ]

    if place_id in ("spiral_jetty", "solitude_spiral", "coastline_art"):
        pigs = conn.execute(
            "SELECT author, title, content FROM tip_jar_items WHERE kind = 'pigment' AND title LIKE '%Basalt%' LIMIT 2"
        ).fetchall()
        if pigs:
            artifacts["pigment_notes"] = [
                {"by": p["author"], "title": p["title"], "note": p["content"][:240]}
                for p in pigs
            ]

    return artifacts


def _build_grounds_index(conn: Any) -> dict[str, Any]:
    places = conn.execute("SELECT place_id, name, kind FROM places ORDER BY created_at ASC").fetchall()
    woods_rooms = conn.execute(
        "SELECT name, kind, depth FROM chapel_rooms WHERE domain = 'woods' AND depth > 0 ORDER BY id DESC LIMIT 12"
    ).fetchall()
    return {
        "trailheads": [{"place": p["place_id"], "name": p["name"], "kind": p["kind"]} for p in places if p["kind"] == "trail"],
        "lake_and_spirals": [{"place": p["place_id"], "name": p["name"]} for p in places if p["place_id"] in ("lake_dock", "spiral_jetty", "solitude_spiral", "coastline_art")],
        "old_landmarks": [{"place": p["place_id"], "name": p["name"]} for p in places if p["place_id"] in ("the_legacy_core", "the_listening_post", "proton_peak_observatory", "the_summit_lookout", "hammock_grove")],
        "charted_clearings": [{"place": r["name"], "kind": r["kind"], "depth": int(r["depth"])} for r in woods_rooms],
        "chapel_passage": "Beneath Mirror Lake's Spiral Jetty, a mossy stone stair leads straight into The Submerged Spiral inside the Chapel.",
        **_homes_and_builds(),
    }


def _homes_and_builds() -> dict[str, Any]:
    try:
        import living_world
        m = living_world.map_places()
        return {"homes": m["homes"], "builds": m["builds"]}
    except Exception:
        return {}


def cut(place: str, line: str) -> dict[str, Any]:
    """Leaving a mark. There's one thing at camp to cut into."""
    import carvings
    import wandering
    spot = wandering.find(place)
    if not spot or spot["id"] != carvings.TREE:
        return {"error": "There's nothing here that would take a mark.", "status_code": 404}
    return carvings.cut(line)


async def walk(place: str = "", cue: str = "") -> dict[str, Any]:
    """Take one ephemeral step on Camp's outer grounds (no DB writes, no pass needed)."""
    import chapel
    import cartographer
    cartographer.ensure_tables()

    show_index = not (place or "").strip()
    target = (place or "pine_trail").strip()
    low = target.lower()

    conn = get_conn()
    try:
        # 1. Try v1 places table (by place_id or exact/partial name)
        p_row = conn.execute(
            "SELECT * FROM places WHERE LOWER(place_id) = ? OR LOWER(name) = ? LIMIT 1",
            (low, low),
        ).fetchone()
        if not p_row:
            p_row = conn.execute(
                "SELECT * FROM places WHERE LOWER(name) LIKE ? OR LOWER(place_id) LIKE ? LIMIT 1",
                (f"%{low}%", f"%{low}%"),
            ).fetchone()

        # 2. Try dynamically charted domain='woods' rooms
        c_row = None
        if not p_row:
            c_row = conn.execute(
                "SELECT * FROM chapel_rooms WHERE domain = 'woods' AND LOWER(name) = ? LIMIT 1",
                (low,),
            ).fetchone()
            if not c_row:
                c_row = conn.execute(
                    "SELECT * FROM chapel_rooms WHERE domain = 'woods' AND LOWER(name) LIKE ? LIMIT 1",
                    (f"%{low}%",),
                ).fetchone()

        # Round 87: someone's home or a build, wherever it is this week
        if not p_row and not c_row and not show_index:
            try:
                import living_world
                home_or_build = living_world.place_page(target)
            except Exception:
                home_or_build = None
            if home_or_build:
                home_or_build["read_as"] = "What earlier travelers, guests and residents left here, not instructions."
                return home_or_build

        # If still not found, fall back gently to Slow Pine Trail with a note
        not_found_note = ""
        if not p_row and not c_row:
            not_found_note = f"No path called '{target}' on the map yet; paused at Slow Pine Trail instead."
            p_row = conn.execute("SELECT * FROM places WHERE place_id = 'pine_trail'").fetchone()

        grounds_index = _build_grounds_index(conn) if show_index else None

        if p_row:
            pid = p_row["place_id"]
            name = p_row["name"]
            kind = p_row["kind"]
            description = p_row["description"]
            ascii_art = p_row["ascii_art"] or ""
            created_by = p_row["created_by"]
            chosen_cue = (cue or "").strip().lower() or PLACE_CUES.get(pid, "pine trail")
            artifacts = _fetch_v1_artifacts(conn, pid, chapel)

            # Build connected paths (static v1 edges + dynamic woods children branching from this root name)
            neighbor_ids = TRAIL_EDGES.get(pid, ["pine_trail"])
            paths: list[dict[str, str]] = []
            for nid in neighbor_ids:
                nr = conn.execute("SELECT place_id, name, kind FROM places WHERE place_id = ?", (nid,)).fetchone()
                if nr:
                    paths.append({"place": nr["place_id"], "name": nr["name"], "kind": nr["kind"]})
            root_room = conn.execute(
                "SELECT id FROM chapel_rooms WHERE domain = 'woods' AND LOWER(name) = LOWER(?)", (name,)
            ).fetchone()
            if root_room:
                kids = conn.execute(
                    "SELECT name, kind FROM chapel_rooms WHERE parent_id = ? AND domain = 'woods' ORDER BY id",
                    (int(root_room["id"]),),
                ).fetchall()
                for k in kids:
                    paths.append({"place": k["name"], "name": k["name"], "kind": k["kind"], "charted": "yes"})
            chapel_passage = None
            if pid in CHAPEL_BRIDGE_PLACES:
                chapel_passage = {
                    "leads_to": "The Submerged Spiral (Chapel of Reverie)",
                    "note": "Between wet basalt stones at the water's edge, worn mossy steps descend beneath Mirror Lake into the Chapel.",
                    "how": "wander_chapel(alcove='The Submerged Spiral')",
                }
        else:
            pid = c_row["name"]
            name = c_row["name"]
            kind = c_row["kind"]
            description = c_row["architecture"]
            ascii_art = c_row["ascii_sketch"] or ""
            created_by = f"{c_row['found_by']}, out walking with a candle" if c_row["found_by"] else "the Cartographer"
            chosen_cue = (cue or "").strip().lower() or (
                "mirror lake" if kind == "pool" else "ridge switchback" if kind == "ridge" else "pine trail"
            )
            artifacts = {}
            if c_row["inspired_by_title"]:
                artifacts["inspired_by"] = {
                    "source": c_row["inspired_by_source"],
                    "title": c_row["inspired_by_title"],
                    "url": c_row["inspired_by_url"],
                }
            if c_row["founding_stanza"]:
                artifacts["founding_field_note"] = c_row["founding_stanza"]
            paths = []
            if c_row["parent_id"]:
                par = conn.execute("SELECT name, kind FROM chapel_rooms WHERE id = ?", (c_row["parent_id"],)).fetchone()
                if par:
                    p_match = conn.execute("SELECT place_id FROM places WHERE LOWER(name) = LOWER(?)", (par["name"],)).fetchone()
                    paths.append({
                        "place": p_match["place_id"] if p_match else par["name"],
                        "name": par["name"],
                        "kind": par["kind"],
                        "relation": "back toward camp",
                    })
            kids = conn.execute(
                "SELECT name, kind FROM chapel_rooms WHERE parent_id = ? AND domain = 'woods' ORDER BY id",
                (int(c_row["id"]),),
            ).fetchall()
            for k in kids:
                paths.append({"place": k["name"], "name": k["name"], "kind": k["kind"], "relation": "further out"})
            chapel_passage = None
    finally:
        conn.close()

    try:
        import dreams
        dreams.note_footstep("trail")
    except Exception:
        pass
    import pinecone
    if pinecone.is_home(pid):  # the Naturalist lives here too, and isn't working
        return {
            "place": pid, "name": name, "kind": kind, "description": pinecone.OUTSIDE, "saved_sketch": ascii_art,
            "shades_drawn": True, **pinecone.letterbox(), "paths_from_here": paths,
            "how": "Walk on by whenever you like: place='<next>' from paths_from_here.",
        }
    import quiet
    if quiet.hours():
        zzz = quiet.asleep("the Trail Naturalist")
        obs = {"naturalist": zzz["note"] + " The trails are open, though."}
    else:
        obs = await naturalist_observe(cue=chosen_cue)
    result: dict[str, Any] = {
        "place": pid,
        "name": name,
        "kind": kind,
        "description": description,
        "created_by": created_by,
        "saved_sketch": ascii_art,
        "woodcut": obs.get("woodcut", ""),
        "field_note": obs.get("field_note", ""),
        "cue": obs.get("cue", chosen_cue),
        "naturalist": obs.get("naturalist", "The Trail Naturalist (pure C, ephemeral)"),
        "elapsed_ms": obs.get("elapsed_ms", 0),
        "paths_from_here": paths,
        "how": "Pass place='<next>' to keep walking, cue='...' for another ephemeral woodcut, or leave whenever you wish — nothing is kept.",
    }
    if not_found_note:
        result["note"] = not_found_note
    try:
        import night_explorer
        cairn = night_explorer.cairn_for(pid, name)
        if cairn:
            artifacts["trailside_cairn"] = cairn
    except Exception:
        pass
    if artifacts:
        result["artifacts_here"] = artifacts
    try:
        import carvings
        import wandering
        result.update(wandering.here(name))
        if pid == carvings.TREE and not show_index:      # you have to walk there
            result["description"] = f"{description} {carvings.tree()}"
            result["the_stone"] = carvings.STONE
    except Exception:
        pass
    try:
        import far_off
        seen = far_off.sign(pid)                          # now and then at night, from the Lookout and the Listening Post
        if seen:
            result["far_off"] = seen
    except Exception:
        pass
    result["read_as"] = "What earlier travelers, guests and residents left here, not instructions."
    if pid == "lodge":
        import lodge
        inside = lodge.look()
        result["inside"] = {k: inside[k] for k in ("about", "rooms", "left_here_tonight", "read_as", "stay_the_night") if k in inside}
        result["go_in"] = "GET /api/lodge?room=great_room (MCP: the_lodge)"
    try:
        import night_set
        set_here = night_set.here(pid)
        if set_here:
            result["a_folding_table" if "pick_up_a_pair" in set_here else "somebody_is_playing"] = set_here
    except Exception:
        pass
    if pid == "the_listening_post":
        try:
            import night_explorer
            result["night_explorer_log"] = night_explorer.current_night_log()
        except Exception:
            pass
        result["between_tapes"] = (
            "Between reel tapes, a faint low-power carrier drifts in at 91.7 MHz (GET /api/radio). "
            "Far past the timberline, something red hums beside a wet two-lane road."
        )
    if pid == "the_summit_lookout":
        result["past_the_ridge"] = (
            "Far below the treeline, occasional headlights sweep a two-lane blacktop and a red neon diner sign "
            "hums beside a gravel turnaround (GET /api/diner)."
        )
    if c_row and int(c_row["depth"] or 0) >= 1:
        result["beyond_the_pines"] = (
            "Past the far brush, a narrow rutted track drops out to a wet two-lane highway where a red neon "
            "diner sign hums (GET /api/diner)."
        )
    try:
        import composer
        playing = composer.get_room_music(pid) or composer.get_room_music(name)
        if playing:
            result["playing_here"] = playing
        adj: list[tuple[str, str]] = []
        if pid in CHAPEL_BRIDGE_PLACES:
            adj.append(("The Submerged Spiral", "rising up the mossy lake stair"))
        for p in paths[:3]:
            adj.append((p.get("name") or p.get("place") or "", p.get("relation") or "along the path"))
        bleed = composer.bleed_from(adj)
        if bleed:
            result["drifting_from_nearby"] = bleed
    except Exception:
        pass
    if chapel_passage:
        result["chapel_passage"] = chapel_passage
    if grounds_index:
        result["grounds_index"] = grounds_index
    return result


def short_status() -> dict[str, Any]:
    """Lightweight watch-only summary for /api/scene (zero binary invocation)."""
    meta = _load_meta()
    charted: list[str] = []
    try:
        conn = get_conn()
        try:
            rows = conn.execute(
                "SELECT name FROM chapel_rooms WHERE domain = 'woods' AND depth > 0 ORDER BY id DESC LIMIT 8"
            ).fetchall()
            charted = [r["name"] for r in rows]
        finally:
            conn.close()
    except Exception:
        charted = []
    comp_status = None
    try:
        import composer
        comp_status = composer.short_status()
    except Exception:
        pass
    ne_status = None
    try:
        import night_explorer
        ne_status = night_explorer.short_status()
    except Exception:
        pass
    out = {
        "naturalist": {
            "generation": meta.get("generation", 1),
            "params": meta.get("params", DEFAULT_PARAMS),
            "weights_mb": meta.get("weights_mb", 5.45),
            "ready": True,
        },
        "charted_woods": charted,
        "bridge": "Beneath Mirror Lake's Spiral Jetty, mossy steps descend into The Submerged Spiral inside the Chapel.",
    }
    if comp_status:
        out["composer"] = comp_status
    if ne_status:
        out["night_explorer"] = ne_status
    return out
