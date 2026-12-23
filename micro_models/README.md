# Camp MBP Micro-Models

Source code, tokenizers, and training/retraining scripts for Camp MBP's two sibling **2,853,312-parameter** pure-C micro-transformers (`dim=192`, `hidden_dim=512`, `n_layers=6`, `n_heads=6`, `max_seq_len=256`, custom byte-level BPE `vocab_size=1024`, RoPE + RMSNorm + SwiGLU + weight-tied embeddings, FP16 `CPOE` v1 binary format, ~`5.45 MiB` each).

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

## Rebuilding the shared pure-C binary
```bash
# Linux (mba-server)
gcc -O3 -march=native chapel_poet/chapel_poet.c -o ~/camp-mbp/bin/chapel-poet -lm

# macOS
cc -O3 chapel_poet/chapel_poet.c -o chapel-poet-mac -lm
```

## Live locations on `mba-server`
- Binary: `~/camp-mbp/bin/chapel-poet`
- Weights: `~/camp-mbp/poet/chapel_poet.bin` and `~/camp-mbp/poet/trail_walker.bin`
- Archives: `/srv/mba-data/camp/backups/poet/`
