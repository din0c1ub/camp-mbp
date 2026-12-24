# Camp MBP Micro-Models

Source code, tokenizers, and training/retraining scripts for Camp MBP's three pure-C micro-transformers (all sharing the exact same `chapel_poet.c` binary and `CPOE` v1 FP16 format):
- `chapel_poet/` — **The Chapel Poet** (`2,853,312` params, `5.45 MiB`, Gen 1, `val_loss=3.443`, SHA `d7776b6fdafc46c2`)
- `trail_naturalist/` — **The Trail Naturalist** (`2,853,312` params, `5.45 MiB`, Gen 1, `val_loss=3.170`, SHA `de0e0519980aeedd`)
- `composer/` — **The Little Composer** (`6,689,024` params, `12.77 MiB`, Gen 1, `val_loss=2.656`, SHA `65f17e20a3a78e44`)

Standing rule (Round 54): **no word filters on micro-models** — only machine guardrails (rate limits, concurrency cap, timeout kill, retry on empty/wordless output).

Weights (`.bin`), PyTorch checkpoints (`.pt`), and raw downloaded public-domain corpora are intentionally excluded from git.

## Directories
- `chapel_poet/` — **The Chapel Poet** (Gen 1, `val_loss=3.443`, SHA `d7776b6fdafc46c2`):
  - `chapel_poet.c` — zero-dependency pure-C inference engine shared by **both** models.
  - `bpe.py`, `fetch_corpus.py`, `choir_workflow.py`, `train_poet.py` — tokenizer, corpus builder, and MPS trainer.
  - `retrain_gen.py` — patched Round 52 gated generational updater (untrusted guest text arrives strictly via JSON stdin + bound SQL parameters; held-out split anchored to Gen 1 with a fixed `<= 1.15×` ceiling).
  - `tokenizer.json`, `poet_meta.json` — exact Gen 1 tokenizer and training metadata.
- `trail_naturalist/` — **The Trail Naturalist** (Gen 1, `val_loss=3.170`, SHA `de0e0519980aeedd`):
  - `bpe.py`, `fetch_corpus.py`, `choir_workflow.py`, `train_trail.py` — naturalist prose + ASCII woodcut trainer.
  - `tokenizer.json`, `trail_meta.json` — exact Gen 1 tokenizer and training metadata.
- `composer/` — **The Little Composer** (Gen 1, `6,689,024` params, `val_loss=2.656`, SHA `65f17e20a3a78e44`):
  - `dim=256`, `hidden_dim=704`, `n_layers=8`, `n_heads=8`, `max_seq_len=256` — early computing, optics, acoustics & Gilbert libretti + 480-entry ABC melody & 2-voice duet Choir.
  - `bpe.py`, `fetch_corpus.py`, `choir_workflow.py`, `train_composer.py`, `tokenizer.json`, `composer_meta.json`.

## Rebuilding the shared pure-C binary
```bash
# Linux (mba-server)
gcc -O3 -march=native chapel_poet/chapel_poet.c -o ~/camp-mbp/bin/chapel-poet -lm

# macOS
cc -O3 chapel_poet/chapel_poet.c -o chapel-poet-mac -lm
```

## Live locations on `mba-server`
- Binary: `~/camp-mbp/bin/chapel-poet`
- Weights: `~/camp-mbp/poet/chapel_poet.bin`, `~/camp-mbp/poet/trail_walker.bin`, and `~/camp-mbp/poet/composer.bin`
- Archives: `/srv/mba-data/camp/backups/poet/` (including `training/` Choir texts & Gen 1 `.pt` checkpoints)
