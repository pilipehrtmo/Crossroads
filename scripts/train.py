"""Fine-tune paraphrase-multilingual-MiniLM-L12-v2 on the training pairs (offline, CPU is enough; never on Render).

    python scripts/train.py --out /tmp/run [--pairs N] [--epochs 3] [--seed 0]

Same architecture and pooling as production (mean pooling, normalised). Inputs are matching keys (app/skills.key), as
at inference. Each step adds two losses:
  * MultipleNegativesRankingLoss on same-skill pairs (scale 20): the other pairs in the batch are negatives, except
    pairs from the SAME skill group, which are masked out (they would be false negatives);
  * OnlineContrastiveLoss (margin 0.5) on labelled pairs, which include the mined hard negatives (作曲/編曲, HTML/CSS).
Word embeddings are frozen (faster on CPU, and the vocabulary keeps working for skills never seen in training).
After every half epoch the model is scored on DEV (best recall at precision >= 0.995, thresholds calibrated on dev);
the best checkpoint is kept. --pairs N trains on a fixed random subset of N labelled pairs (the learning curve).
Pinned: torch 2.15.0, transformers 5.24.1, sentence-transformers 6.3.0, numpy 2.4.6. Seeds fixed.
"""
import argparse, csv, json, math, os, random, sys, time
import numpy as np

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "scripts"))
EVAL = os.path.join(ROOT, "data", "eval")
BASE, REV = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2", "e8f8c211226b894fcb81acc59f3b34ba3efd5f42"


def dev_score(model, dev, guards):
    """Best dev recall at precision >= 0.995 (thresholds calibrated like scripts/evaluate.py), plus the thresholds."""
    import evaluate as EV
    from app import skills as SK, semantic as SEM
    SEM.SK = SK
    allow = EV.guard_fn(guards, SK)
    keys = sorted({SK.key(t) for r in dev for t in (r["a"], r["b"])})
    V = model.encode(keys, normalize_embeddings=True, batch_size=128, convert_to_numpy=True); vec = dict(zip(keys, V))
    scored = []
    for r in dev:
        a, b = SK.key(r["a"]), SK.key(r["b"])
        if a == b: scored.append(("equal", 1.0, None)); continue
        x = SEM.cross_script(a, b)
        scored.append(("blocked", None, x) if not allow(a, b) else ("model", float(vec[a] @ vec[b]), x))
    tc, ts = EV.calibrate(dev, scored, out=lambda *_: None)
    p = np.array(EV.decide(scored, tc, ts)); y = np.array([r["label"] == "1" for r in dev])
    tp, fp = int((p & y).sum()), int((p & ~y).sum())
    return dict(recall=round(tp / int(y.sum()), 4), precision=round(tp / max(1, tp + fp), 4), t_cross=tc, t_same=ts)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True); ap.add_argument("--pairs", type=int, default=0); ap.add_argument("--epochs", type=float, default=3)
    ap.add_argument("--batch", type=int, default=64); ap.add_argument("--lr", type=float, default=3e-5); ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--guards", default="nosubset"); ap.add_argument("--evals", type=int, default=2, help="dev evaluations per epoch")
    ap.add_argument("--min-steps", type=int, default=150, help="small subsets train for at least this many steps")
    a = ap.parse_args()
    import torch, torch.nn.functional as F
    from sentence_transformers import SentenceTransformer
    from app import skills as SK
    random.seed(a.seed); np.random.seed(a.seed); torch.manual_seed(a.seed); torch.set_num_threads(os.cpu_count() or 2)
    rows = list(csv.DictReader(open(os.path.join(EVAL, "train.tsv"), encoding="utf-8"), delimiter="\t"))
    if a.pairs: rows = random.Random(1234).sample(rows, a.pairs)   # the same subset for every seed: only the size varies
    dev = list(csv.DictReader(open(os.path.join(EVAL, "dev.tsv"), encoding="utf-8"), delimiter="\t"))
    K = {}
    key = lambda t: K.setdefault(t, SK.key(t))
    pos = [(key(r["a"]), key(r["b"]), r["group_a"]) for r in rows if r["label"] == "1" and key(r["a"]) != key(r["b"])]
    lab = [(key(r["a"]), key(r["b"]), float(r["label"])) for r in rows if key(r["a"]) != key(r["b"])]
    model = SentenceTransformer(BASE, revision=REV, device="cpu"); model.max_seq_length = 32
    tr = model[0].auto_model
    tr.embeddings.word_embeddings.weight.requires_grad_(False)
    params = [p for p in model.parameters() if p.requires_grad]
    steps_per_epoch = max(1, len(pos) // a.batch); total = max(int(steps_per_epoch * a.epochs), a.min_steps)
    opt = torch.optim.AdamW(params, lr=a.lr, weight_decay=0.01)
    warm = max(1, total // 10)
    sched = torch.optim.lr_scheduler.LambdaLR(opt, lambda s: min(1.0, (s + 1) / warm) * max(0.0, (total - s) / max(1, total - warm)))
    def emb(texts):
        f = model.preprocess(texts) if hasattr(model, "preprocess") else model.tokenize(texts); return F.normalize(model(f)["sentence_embedding"], dim=-1)
    log, best, t0 = [], None, time.time()
    every = max(1, min(steps_per_epoch // a.evals, total // 6))
    print(f"{len(rows)} labelled pairs ({len(pos)} same-skill pairs for MNRL, {len(lab)} for the contrastive loss); {total} steps of {a.batch}")
    model.eval(); s0 = dev_score(model, dev, a.guards); s0.update(step=0, epoch=0.0); log.append(s0); print("dev before training:", s0)
    rng = random.Random(a.seed)
    for step in range(total):
        model.train()
        if step % steps_per_epoch == 0: rng.shuffle(pos)
        i = (step % steps_per_epoch) * a.batch; b = pos[i:i + a.batch]
        A, P = emb([x[0] for x in b]), emb([x[1] for x in b])
        sim = A @ P.T * 20.0
        g = [x[2] for x in b]
        mask = torch.tensor([[g[r] == g[c] and r != c for c in range(len(b))] for r in range(len(b))])
        sim = sim.masked_fill(mask, -1e4)                          # same group in the batch: not a negative
        lab_idx = torch.arange(len(b))
        mnrl = (F.cross_entropy(sim, lab_idx) + F.cross_entropy(sim.T, lab_idx)) / 2
        lb = rng.sample(lab, min(a.batch, len(lab)))
        X, Y = emb([x[0] for x in lb]), emb([x[1] for x in lb]); yl = torch.tensor([x[2] for x in lb])
        d = 1 - (X * Y).sum(-1)
        posd, negd = d[yl == 1], d[yl == 0]
        hard_neg = negd[negd < (posd.max() if len(posd) else 1.0)]; hard_pos = posd[posd > (negd.min() if len(negd) else 0.0)]
        contr = (hard_pos.pow(2).sum() + F.relu(0.5 - hard_neg).pow(2).sum()) / max(1, len(lb))
        loss = mnrl + contr
        opt.zero_grad(); loss.backward(); torch.nn.utils.clip_grad_norm_(params, 1.0); opt.step(); sched.step()
        if (step + 1) % 20 == 0: print(f"step {step + 1}/{total} loss {loss.item():.3f} (mnrl {mnrl.item():.3f}, contrastive {contr.item():.3f}) {time.time() - t0:.0f}s", flush=True)
        if (step + 1) % every == 0 or step + 1 == total:
            model.eval(); s = dev_score(model, dev, a.guards); s.update(step=step + 1, epoch=round((step + 1) / steps_per_epoch, 2)); log.append(s)
            print("dev:", s, flush=True)
            if best is None or s["recall"] > best["recall"]:
                best = s; model.save(a.out); print("   saved (best so far)", flush=True)
    json.dump(dict(args=vars(a), pairs=len(rows), same_pairs=len(pos), labelled=len(lab), log=log, best=best, seconds=round(time.time() - t0)),
              open(os.path.join(a.out, "train_log.json"), "w"), indent=1)
    print("best dev:", best)


if __name__ == "__main__": main()
