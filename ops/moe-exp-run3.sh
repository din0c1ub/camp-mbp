#!/usr/bin/env bash
# Round 3 of the 30B MoE test (owner, 2026-12-10 22:27: "let's do rust"): build GOBA-AI-Labs/moe-stream
# (CPU-only, pinned commit) and compare it with llama.cpp on the same Q4_K_M file.
# moe-stream reads K-quants and legacy quants only, so IQ2_XS is not tested here.
# Resumable: finished steps leave ~/moe-exp/.done3/<step>. Progress: ~/moe-exp/STATUS
#   systemd-run --user --unit=moe-exp3 --collect -p Nice=19 -p IOSchedulingClass=idle bash ~/moe-exp/run3.sh
set -uo pipefail

EXP="$HOME/moe-exp"
SRC="$HOME/moe-stream"
COMMIT="b3024b332505fa75c29010e0a10ae762a932c860"   # main on 2026-02-22, reviewed 2026-12-10
Q4="$EXP/models/Qwen_Qwen3-30B-A3B-Q4_K_M.gguf"
TOK="$EXP/models/tokenizer.json"
BIN="$SRC/target/release/moe-stream"
MIN_AVAIL_MB=500
MAX_SWAP_GROWTH_MB=1024
QUIET_PATTERN="b223_heads.py|snl-pilot"
# Same question as rounds 1-2, in Qwen3's chat format with thinking switched off (empty think block).
PROMPT=$'<|im_start|>user\nExplain why sparse MoE models stream better from SSD than dense models in 4 sentences.<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n'

cd "$EXP"; mkdir -p .done3 logs3
LOG="$EXP/logs3/run.log"
export PATH="$HOME/.cargo/bin:$PATH"
status() { echo "$(date -Is) $*" | tee -a "$LOG"; echo "$(date -Is) [round 3] $*" > "$EXP/STATUS"; }
done_() { touch "$EXP/.done3/$1"; }
is_done() { [ -e "$EXP/.done3/$1" ]; }
avail_mb() { awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo; }
swap_mb() { awk '/SwapTotal/ {t=$2} /SwapFree/ {f=$2} END {print int((t-f)/1024)}' /proc/meminfo; }
sda_read_mb() { awk '$3=="sda" {print int($6*512/1048576)}' /proc/diskstats; }

# Run a command with the memory guard; it is SIGKILLed if memory runs short or swap grows.
guarded() {
  local logfile=$1; shift
  local swap0; swap0=$(swap_mb)
  "$@" >> "$logfile" 2>&1 & local pid=$!
  ( while kill -0 "$pid" 2>/dev/null; do
      if [ "$(avail_mb)" -lt $MIN_AVAIL_MB ] || [ $(( $(swap_mb) - swap0 )) -gt $MAX_SWAP_GROWTH_MB ]; then
        echo "$(date -Is) guard: MemAvailable $(avail_mb) MB, swap +$(( $(swap_mb) - swap0 )) MB, killing $1" >> "$LOG"
        pkill -9 -P "$pid" 2>/dev/null; kill -9 "$pid"; touch "$EXP/logs3/GUARD_TRIPPED"; break
      fi
      awk '/VmHWM/ {print int($2/1024)}' /proc/$pid/status > "$EXP/logs3/peak_rss.txt" 2>/dev/null
      sleep 2; done ) & local gpid=$!
  wait "$pid"; local rc=$?
  kill "$gpid" 2>/dev/null; wait "$gpid" 2>/dev/null
  return $rc
}

wait_quiet() {
  while pgrep -f "$QUIET_PATTERN" >/dev/null; do status "waiting for the SNL training to finish"; sleep 120; done
  while awk '{exit !($1 > 1.0)}' /proc/loadavg; do status "waiting for load < 1.0 (now $(cut -d' ' -f1 /proc/loadavg))"; sleep 60; done
}

[ -f "$Q4" ] || { status "FAILED: $Q4 missing (run run2.sh first)"; exit 1; }

# ---- R10 Rust toolchain (user-local, minimal; remove later with: rustup self uninstall)
if ! is_done R10_rust; then
  if ! command -v cargo >/dev/null; then
    status "R10_rust: installing rustup (minimal profile, stable)"
    curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs -o /tmp/rustup-init.sh || { status "FAILED R10_rust: could not fetch rustup"; exit 1; }
    sh /tmp/rustup-init.sh -y --profile minimal --default-toolchain stable --no-modify-path >> "$LOG" 2>&1 \
      || { status "FAILED R10_rust: rustup install failed (see logs3/run.log)"; exit 1; }
  fi
  { cargo --version; rustc --version; } >> "$LOG" 2>&1
  done_ R10_rust
fi

# ---- R20 source at the reviewed commit
if ! is_done R20_source; then
  status "R20_source: cloning moe-stream at $COMMIT"
  [ -d "$SRC/.git" ] || git clone -q https://github.com/GOBA-AI-Labs/moe-stream.git "$SRC" >> "$LOG" 2>&1
  git -C "$SRC" fetch -q origin "$COMMIT" >> "$LOG" 2>&1
  git -C "$SRC" checkout -q "$COMMIT" >> "$LOG" 2>&1 || { status "FAILED R20_source: checkout"; exit 1; }
  [ "$(git -C "$SRC" rev-parse HEAD)" = "$COMMIT" ] || { status "FAILED R20_source: wrong commit"; exit 1; }
  done_ R20_source
fi

# ---- R30 build (CPU-only; cargo resumes an interrupted build)
if ! is_done R30_build; then
  status "R30_build: cargo build --release (CPU-only, 2 jobs); this takes a while on 2 cores"
  T0=$(date +%s)
  ( cd "$SRC" && export CARGO_BUILD_JOBS=2 && guarded "$EXP/logs3/build.log" cargo build --release -p moe-stream-core --bin moe-stream )
  rc=$?
  [ -e logs3/GUARD_TRIPPED ] && { status "FAILED R30_build: memory guard stopped the build"; exit 1; }
  [ $rc -eq 0 ] && [ -x "$BIN" ] || { status "FAILED R30_build: see logs3/build.log (tail below)"; tail -20 logs3/build.log >> "$LOG"; exit 1; }
  echo "{\"build_s\": $(( $(date +%s) - T0 )), \"target_mb\": $(du -sm "$SRC/target" | cut -f1)}" > logs3/build.json
  done_ R30_build
fi

# ---- R40 tokenizer.json from the base model repo
if ! is_done R40_tokenizer; then
  status "R40_tokenizer: fetching tokenizer.json from Qwen/Qwen3-30B-A3B"
  curl -L -sS --fail -o "$TOK.part" "https://huggingface.co/Qwen/Qwen3-30B-A3B/resolve/main/tokenizer.json" >> "$LOG" 2>&1 \
    && python3 -c "import json;json.load(open('$TOK.part'))" && mv "$TOK.part" "$TOK" \
    || { status "FAILED R40_tokenizer"; exit 1; }
  done_ R40_tokenizer
fi

# ---- R50 benchmark: moe-stream on Q4_K_M, 4 threads, CPU, 128 tokens, 2 runs (cold, warm)
if ! is_done R50_bench; then
  wait_quiet
  rm -f logs3/bench_* logs3/GUARD_TRIPPED
  for run in 1 2; do
    status "R50_bench: moe-stream run $run of 2 (Q4_K_M, 4 threads, 128 tokens)"
    vmstat 2 > "logs3/bench_run${run}_vmstat.txt" & VM=$!
    r0=$(sda_read_mb); t0=$(date +%s)
    rm -f logs3/peak_rss.txt
    export RAYON_NUM_THREADS=4
    guarded "logs3/bench_run$run.txt" "$BIN" "$Q4" 128 --device cpu --no-preload --tokenizer "$TOK" --prompt "$PROMPT"
    rc=$?
    kill $VM 2>/dev/null
    echo "{\"rc\": $rc, \"wall_s\": $(( $(date +%s) - t0 )), \"ssd_read_mb\": $(( $(sda_read_mb) - r0 )), \"avail_mb_after\": $(avail_mb), \"swap_mb_after\": $(swap_mb), \"peak_rss_mb\": $(cat logs3/peak_rss.txt 2>/dev/null || echo 0)}" > "logs3/bench_run${run}_sys.json"
    [ -e logs3/GUARD_TRIPPED ] && { status "FAILED R50_bench: memory guard stopped moe-stream in run $run"; exit 1; }
    [ $rc -eq 0 ] || { status "FAILED R50_bench: moe-stream exited $rc in run $run (see logs3/bench_run$run.txt)"; exit 1; }
  done
  done_ R50_bench
fi

# ---- summary
python3 - "$EXP" <<'PY'
import json, re, sys, pathlib
e = pathlib.Path(sys.argv[1]); L = e / "logs3"
b = json.loads((L / "build.json").read_text())
out = ["# Result, round 3: moe-stream (Rust, CPU) vs llama.cpp on Qwen3-30B-A3B Q4_K_M", "",
       f"- build: {b['build_s']//60} min, target dir {b['target_mb']} MB", ""]
for run in (1, 2):
    t = (L / f"bench_run{run}.txt").read_text(errors="replace"); s = json.loads((L / f"bench_run{run}_sys.json").read_text())
    g = re.search(r"Generated (\d+) tokens in ([\d.]+)s \(([\d.]+) tok/s\)", t)
    ans = t.split("Generating", 1)[-1].split("\nGenerated", 1)[0].split("\n", 2)[-1].strip()
    out += [f"## moe-stream run {run} ({'cold' if run == 1 else 'warm'})",
            f"- {g.group(1)} tokens in {g.group(2)} s = {g.group(3)} tok/s including the prompt" if g else "- no timing line found",
            f"- wall {s['wall_s']} s (with load); SSD read {s['ssd_read_mb']} MB; peak RSS {s.get('peak_rss_mb', '?')} MB; "
            f"free after {s['avail_mb_after']} MB; swap {s['swap_mb_after']} MB", "", "Answer:", "", "> " + ans[:1500].replace("\n", "\n> "), ""]
out += ["## llama.cpp, same file, --no-repack, -t 4 (round 2, C2)",
        "- run 1: 31-token prompt at 2.17 tok/s + 94 tokens at 2.34 tok/s, 54 s for the request",
        "- run 2: 31-token prompt at 2.37 tok/s + 99 tokens at 2.39 tok/s, 55 s for the request", ""]
(e / "RESULT3.md").write_text("\n".join(out) + "\n"); print("\n".join(out))
PY
done_ summary
status "DONE: see ~/moe-exp/RESULT3.md"
