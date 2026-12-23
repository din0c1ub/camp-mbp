#!/usr/bin/env python3
"""Gated generational fine-tuner for Camp MBP's Chapel Poet (Gen N -> Gen N+1).

Pulls opt-in verses from `poet_verses` on mba-server, blends them with the replay buffer
(public_domain.txt + choir.txt + previously folded verses), fine-tunes at a gentle learning rate,
rejects if loss on the ORIGINAL held-out set ends up >15% above Gen 1's (one fixed anchor, so drift cannot
compound), archives the old .bin, uploads the new .bin, and records the new row in `poet_generations`.

Guest text (verse, author, origin) is untrusted: it only ever travels as JSON on stdin and bound SQL
parameters, never inside a shell command or an SQL string.
"""
from __future__ import annotations

import hashlib
import json
import random
import shlex
import subprocess
import time
from pathlib import Path

import numpy as np
import torch

from bpe import ByteBPE
from train_poet import ChapelPoet, MAX_SEQ_LEN, encode_poems, eval_loss, export_bin, pack_stream, train_stage

ROOT = Path(__file__).resolve().parent
MBA_HOST = "mba-lan"
REMOTE_DB = "~/camp-mbp/world/camp.db"
REMOTE_BIN = "~/camp-mbp/poet/chapel_poet.bin"
REMOTE_BACKUP_DIR = "/srv/mba-data/camp/backups/poet"
SPLIT_SEED = 42      # must match train_poet.main(): keeps the held-out set unseen in every generation
MAX_VAL_RISE = 1.15  # versus Gen 1, not versus the previous generation

# Constant program run on the server; all data arrives as JSON on stdin.
REMOTE_PROMOTE = """
import json, os, sqlite3, sys
d = json.load(sys.stdin)
db, live = os.path.expanduser(d["db"]), os.path.expanduser(d["bin"])
con = sqlite3.connect(db, timeout=30)
with con:
    con.executemany("UPDATE poet_verses SET folded_gen = ? WHERE id = ? AND folded_gen IS NULL",
                    [(d["generation"], i) for i in d["verse_ids"]])
    con.execute("INSERT INTO poet_generations (generation, params, weights_mb, weights_sha, val_loss, "
                "verses_folded, contributors, note, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (d["generation"], d["params"], d["weights_mb"], d["weights_sha"], d["val_loss"],
                 len(d["verse_ids"]), json.dumps(d["contributors"]), d["note"], d["created_at"]))
    os.replace(live + ".new", live)
con.close()
"""


def fetch_pending_verses() -> tuple[int, float, list[dict]]:
    cmd = f"""sqlite3 -json -readonly {REMOTE_DB} "SELECT id, verse, author, origin FROM poet_verses WHERE folded_gen IS NULL ORDER BY id ASC;" """
    out = subprocess.check_output(["ssh", "-o", "BatchMode=yes", MBA_HOST, cmd], text=True).strip()
    pending = json.loads(out) if out else []

    meta_cmd = f"""sqlite3 -json -readonly {REMOTE_DB} "SELECT generation, val_loss FROM poet_generations ORDER BY generation DESC LIMIT 1;" """
    m_out = subprocess.check_output(["ssh", "-o", "BatchMode=yes", MBA_HOST, meta_cmd], text=True).strip()
    cur = json.loads(m_out)[0]
    return int(cur["generation"]), float(cur["val_loss"]), pending


def promote_remote(payload: dict) -> None:
    """Swap in the uploaded weights and record the generation, in one transaction on the server."""
    subprocess.run(
        ["ssh", "-o", "BatchMode=yes", MBA_HOST, "python3 -c " + shlex.quote(REMOTE_PROMOTE)],
        input=json.dumps({"db": REMOTE_DB, "bin": REMOTE_BIN, **payload}), text=True, check=True,
    )


def score(model, val_stream, device) -> float:
    """Held-out loss on the same batches every time, so generations are comparable."""
    state = np.random.get_state()
    np.random.seed(SPLIT_SEED)
    try:
        return eval_loss(model, val_stream, device, batches=48)
    finally:
        np.random.set_state(state)


def main() -> int:
    cur_gen, prev_val, pending = fetch_pending_verses()
    if not pending:
        print(f"No unfolded verses waiting (currently Gen {cur_gen}, val_loss={prev_val:.4f}).")
        return 0
    print(f"Found {len(pending)} opt-in verse(s) waiting for Gen {cur_gen + 1} (prev val_loss={prev_val:.4f}).")

    device = torch.device("mps" if torch.backends.mps.is_available() else "cpu")
    tok = ByteBPE.load(ROOT / "tokenizer.json")
    pd_seqs = encode_poems(ROOT / "corpus" / "public_domain.txt", tok)
    ch_seqs = encode_poems(ROOT / "corpus" / "choir.txt", tok)
    new_seqs = [tok.encode(v["verse"], add_bos=True, add_eos=True) for v in pending if len(v["verse"].strip()) >= 16]
    if not new_seqs:
        print("No valid verses after encoding.")
        return 0

    random.seed(SPLIT_SEED)
    random.shuffle(pd_seqs)
    random.shuffle(ch_seqs)
    np.random.seed(SPLIT_SEED + cur_gen)
    torch.manual_seed(SPLIT_SEED + cur_gen)
    pd_cut = int(len(pd_seqs) * 0.95)
    ch_cut = int(len(ch_seqs) * 0.92)
    replay_train = pack_stream(pd_seqs[:pd_cut] + ch_seqs[:ch_cut] * 2)
    val_mix = np.concatenate([pack_stream(pd_seqs[pd_cut:]), pack_stream(ch_seqs[ch_cut:]), pack_stream(ch_seqs[ch_cut:])])
    new_stream = pack_stream(new_seqs * max(1, (MAX_SEQ_LEN * 20) // max(1, sum(len(s) for s in new_seqs))))

    ckpt_dir = ROOT / "checkpoints"
    prev_pt = ckpt_dir / f"gen{cur_gen}_best.pt"
    next_pt = ckpt_dir / f"gen{cur_gen + 1}_best.pt"
    model = ChapelPoet(vocab_size=len(tok.vocab)).to(device)
    model.load_state_dict(torch.load(ckpt_dir / "gen1_best.pt", map_location=device, weights_only=True))
    anchor = score(model, val_mix, device)
    model.load_state_dict(torch.load(prev_pt, map_location=device, weights_only=True))

    train_stage(
        model, replay_train, new_stream, prob_b=0.25, val_stream=val_mix,
        steps=200, lr_max=8e-5, lr_min=1e-5, batch_size=32,
        device=device, label=f"gen{cur_gen + 1}", save_path=next_pt,
    )
    model.load_state_dict(torch.load(next_pt, map_location=device, weights_only=True))
    new_val = score(model, val_mix, device)
    ceiling = anchor * MAX_VAL_RISE
    if new_val > ceiling:
        print(f"[GATE REJECTED] val_loss {new_val:.4f} > ceiling {ceiling:.4f} (Gen 1: {anchor:.4f}); keeping Gen {cur_gen}.")
        return 1

    model.eval()
    bin_path = ROOT / "chapel_poet.bin"
    export_bin(model, tok, bin_path)
    sha = hashlib.sha256(bin_path.read_bytes()).hexdigest()[:16]
    mb = round(bin_path.stat().st_size / (1024 * 1024), 2)
    new_gen = cur_gen + 1

    # Archive old remote bin, upload new atomically, update DB
    subprocess.check_call([
        "ssh", "-o", "BatchMode=yes", MBA_HOST,
        f"mkdir -p {REMOTE_BACKUP_DIR} && cp -f {REMOTE_BIN} {REMOTE_BACKUP_DIR}/chapel_poet-gen{cur_gen}.bin"
    ])
    subprocess.check_call(["scp", "-q", str(bin_path), f"{MBA_HOST}:{REMOTE_BIN}.new"])
    origins = sorted({(v.get("origin") or "unknown").strip()[:40] for v in pending})
    promote_remote({
        "generation": new_gen,
        "params": model.param_count(),
        "weights_mb": mb,
        "weights_sha": sha,
        "val_loss": round(new_val, 4),
        "verse_ids": [int(v["id"]) for v in pending],
        "contributors": origins,
        "note": f"Folded {len(pending)} opt-in verses from: {', '.join(origins[:8])}",
        "created_at": time.time(),
    })
    print(f"[PROMOTED] Gen {cur_gen} -> Gen {new_gen} (val_loss {prev_val:.4f} -> {new_val:.4f}, {len(pending)} verses, {mb} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
