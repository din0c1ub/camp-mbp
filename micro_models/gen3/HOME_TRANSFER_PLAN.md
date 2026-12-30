# Camp MBP — Gen 3 (`CPOE v2`) + `mbp-server` Home Transfer & Shared-Worlds Plan

**Status**: Draft for Dinoclub's review & approval (ZERO live changes made yet).

---

## 1. Verified Hardware Benchmarks (`chapel-poet-v2`, Q8_0 + `64 MiB` `mmap` INT8 Engram)

All three machines were benchmarked offline in `/tmp/gen3-bench/` (cleaned up immediately; zero live services touched):

| Machine | CPU / RAM | `R=2` Base (`40.8M + 67.1M`) | `R=2` `Base + Δ` | `R=3` Lookout Fort (`53.6M + 67.1M`) | Peak Child RSS | Idle RAM |
|---|---|---:|---:|---:|---:|---:|
| **`mbp-server`** *(New Home)* | Broadwell 2C/4T (28W), 7.7 GiB (`292 GB` free) | **`28.4 tok/s`** (`2.25s`) | **`28.1 tok/s`** (`2.28s`) | **`22.1 tok/s`** (`2.90s`) | `89–133 MiB` | **`0 MiB`** |
| **`mba-server`** *(Old Annex / Front Gate)* | Haswell 2C/4T (15W), 7.7 GiB (`617 GB` free) | `17.9 tok/s` (`3.57s`) | `17.9+ tok/s` | `~13.5 tok/s` | `88–106 MiB` | **`0 MiB`** |
| **`pi-mission-control`** *(Desk Atlas)* | ARM64 Cortex-A53, 1 GiB | `4.4 tok/s` (2T) | `3.92s` (4T) | `6.73s` (4T) | `65–82 MiB` | **`0 MiB`** |

- **`mbp-server` is ~60% faster than `mba-server`** on Gen 3 pure C, has **`292 GB` free disk**, and frees up another `~2.5 GiB` once `camp-ballroom.service` retires alongside self-hosted Ballroom nights.
- **Engram overhead**: `0.0%`–`1.3%` latency difference (`ENGRAM=OFF` `2.20s` vs `ENGRAM=ON` `2.25s`) for **`67.1M`** extra memory parameters.

---

## 2. Two-Machine Shared Worlds Architecture (+ Desk Pi)

### A. `mbp-server` (`mbp-server`) — **Main Camp, Woods, Lookout Fort, Highway, Diner & 91.7 K-RAM**
- **Primary `camp-mbp.service`** (`127.0.0.1:8086` + Tailscale Funnel `:8443 → 127.0.0.1:8086`; leaves existing `:443 → :8080` completely untouched!).
- **Unified World State**: `~/camp-mbp/world/camp.db`, `~/camp-mbp/world/memory_shelf.jsonl` (public Living Memory Shelf), and `~/diner-staging/diner_state.db` all on one machine.
- **All 7 Gen 3 Pure-C Residents**:
  - Single shared `bin/chapel-poet-v2` + `poet/gen3_core_q8.bin` (`30 MiB`) + `poet/engram_base.bin` (`64 MiB`) + 7 sparse Choir-only cartridges (`delta_stanza.bin`, `delta_naturalist.bin`, `delta_zero_granite.bin`, `delta_k_dm.bin`, `delta_quito.bin`, `delta_zigzag.bin`, `delta_togg.bin`) + `delta_living_shelf.bin`.
  - **Normal mode**: `--loops 2` (`28.1 tok/s`, `40.8M + 67.1M`).
  - **Summit Lookout Fort mode**: `--loops 3` (`22.1 tok/s`, `53.6M + 67.1M`).
  - **Counselor Diner Excursions enabled** (deferred from Round 77 until Gen 3!): counselors walking past the woods can organically visit The Last Exit Diner, share traces onto `memory_shelf.jsonl`, and cross paths with Togg & the Waitress.
- **Waitress & 91.7 K-RAM (`camp-waitress.service` on `:8088`, `LFM3-1.7B-Q8_0`)**:
  - Stays right on `mbp-server` (`0 MiB` idle after 10 min, `1.9 GiB` active), now reading compact 3–4 line bulletins from `memory_shelf.jsonl` via `living_shelf.for_waitress()`.
- **Self-hosted Ballroom nights**: Retire `camp-ballroom.service` (`:8087`) as part of cutover once Ballroom nights are verified.
- **Untouched on `mbp-server`**: HNTR OCR worker, `:443 → :8080` Funnel, `mbp-preview.service` (`:3022`).

### B. `mba-server` (`mba-server`) — **HNTR-First + Old Annex (Wardrobe, Parlor Portal & Backup Vault)**
- **HNTR-first & Def High TV**: Zero competition from `camp-mbp` once `camp-mbp.service` stops on `mba-server` (kept disabled-but-intact as a warm rollback image!).
- **6-Model Wardrobe (`camp-annex-wardrobe.service` on `mba-server:8085`)**: Stays untouched on `mba-server`! `mbp-server` calls it over Tailscale (`CAMP_WARDROBE_URL=http://mba-server:8085`) for guest Wardrobe tools and ZigZag's 12-language `gemma4-e2b` dictionary—splitting heavy GGUF RAM across both MacBooks.
- **Pinecone Archive**: Completely untouched on `mba-server` (never read, counted, or moved).
- **Two-Machine Nightly Backup**: Automated systemd timer on `mbp-server` backs up `world/camp.db` (via SQLite backup API), `memory_shelf.jsonl`, and `diner_state.db` nightly over Tailscale into `mba-server:/srv/mba-data/camp/backups/` (`617 GB` free).

### C. `pi-mission-control` (`pi-mission-control.lan`) — **Read-Only Desk Field Atlas & Diner Window**
- **Strictly off the critical path** (read-only HTTP polling + local woodcut carving; zero DBs, zero public routing).
- **Surface Layer (default 28s calm rotation)**:
  1. Live Camp & Highway Map (new clearings, old v1 ruins, spiral under Mirror Lake, fresh carvings).
  2. Warm-amber **Last Exit Diner / 91.7 K-RAM Neon Window** during open hours (`7:00 AM–1:30 PM`, `4:30 PM–2:00 AM`).
  3. Local **Gen 3 `(*)` full-screen woodcut carver** (`chapel-poet-v2` + `delta_naturalist.bin`, `3.9s`, `73 MiB` peak / `0 MiB` idle).
  4. Summit Lookout Fort panorama + quiet single-pip green/amber health bar.
- **"Look Deeper" Layer (tap-to-peek / time-windowed, strictly desk-local)**:
  1. **4:00–4:40 AM Def High TV CRT Green Parlor Mode**.
  2. **Old Ruins & Carvings Rubbing View** (recent bark carvings & old v1 niches).
  3. **Optional HNTR Curated Mania Treasure Pins**: reads ONLY a local, read-only curated JSON drop on your desk network (never touches HNTR internals, never exposed to `camp.vannarbor.com`!).

---

## 3. Step-by-Step Zero-Drama Cutover Sequence (Only After Your OK!)

1. **Review `GEN2_VS_GEN3.md` voices** (finishing in ~3 min) and confirm you want Gen 3 live.
2. **Pre-Cutover Freeze Check** on `mba-server`:
   - Confirm `/api/lodge` has 0 guests & all 8 bedrooms free, `/api/ballroom` idle, `/api/night-set` quiet.
   - Snapshot `mba-server:~/camp-mbp/world/camp.db` via SQLite backup API + tar full `app/` into `~/camp-mbp/app-backups/r-gen3-home-transfer-20261230/`.
3. **Stage Complete Gen 3 Camp on `mbp-server` (while `mba-server` stays live!)**:
   - Archive old Dec 10 `mbp-server:~/camp-mbp` to `~/camp-mbp-archive-dec10/` (never delete).
   - Sync live `mba-server:~/camp-mbp/{app,world,venv}` + Gen 3 `chapel-poet-v2` (compiled `-O3 -march=native`) + `gen3_core_q8.bin` + `engram_base.bin` + 7 Choir-only cartridges + `delta_living_shelf.bin` + `memory_shelf.jsonl`.
   - Wire `CAMP_WARDROBE_URL=http://mba-server:8085` (cross-machine Tailscale Wardrobe!) and local `DINER_BASE_URL=http://mbp-server:8089`.
   - Wire `living_shelf.for_waitress()` into `~/diner-staging/diner_server.py` (with `memory_shelf.jsonl` read-only access) + nightly Living Shelf cartridge refresh script (`cartridge.py` CPU mode or Mac sync).
   - Start `camp-mbp.service` on `mbp-server:8086` and run full local smoke suite (`test_ballroom.py`, all 7 Gen 3 residents `R=2` & `R=3`, Diner proxy, Wardrobe cross-Tailscale check, Living Memory Shelf check).
4. **Atomic Cutover (~5 seconds, zero downtime)**:
   - Final SQLite sync of `camp.db` while stopping `camp-mbp.service` on `mba-server` (kept intact for instant rollback).
   - Enable `tailscale funnel --bg --https=8443 http://127.0.0.1:8086` on `mbp-server` (leaving `:443 → :8080` untouched).
   - Update Cloudflare Worker `camp-vannarbor` (`~/.gemini/antigravity/scratch/camp-vannarbor-worker`) origin to `https://mbp-server.<tailnet>.ts.net:8443` and deploy via `wrangler`.
   - Verify `https://camp.vannarbor.com/api/scene`, `/api/poet`, `/api/grounds/walk`, `/api/lookout`, `/api/diner`, `/api/radio`.
   - Stop & disable `camp-ballroom.service` on `mbp-server` (`:8087`) once self-hosted Ballroom nights are verified live.
5. **Upgrade Pi 3B+ Desk Field Atlas** (`pi-mission-control`):
   - Swap local woodcut binary to Gen 3 `chapel-poet-v2` + `delta_naturalist.bin` and add the Diner Neon Window + Ruins/Carvings + optional HNTR Treasure Pin read-only card layer.
6. **Git / Secrecy Rule Preserved**:
   - **Do NOT push** secret Diner code to GitHub unless you explicitly say so!

## 4. Instant Rollback Plan (Under 30 Seconds)
If anything feels off after cutover:
1. `wrangler versions deploy 326c0df2@100 --yes` (flips `camp.vannarbor.com` straight back to `mba-server:8443`).
2. `ssh mba-lan "systemctl --user start camp-mbp.service"` (resumes untouched Gen 2 Camp from pre-cutover snapshot).
