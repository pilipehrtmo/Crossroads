"""Score a skill-pair decision method on one split of data/eval/.

    python scripts/evaluate.py --split dev [--method baseline]           # tuning happens on dev only
    python scripts/evaluate.py --split test --final [--method ...]        # only after data/eval/FROZEN.json exists

Metrics: precision of "same" decisions (the hard floor), recall, F1, accuracy, each with a 95% bootstrap interval that
resamples whole skill groups (pairs of one group are not independent); per category: recall for the "same" kinds,
false-match rate for the two negative kinds. Results are appended to data/eval/metrics.json.

Methods
  baseline   the live rule (75fdf48): app/skills.normalize + aliases; else MiniLM cosine >= 0.90 (cross script) /
             0.95 (same script) and semantic.allowed()
"""
import argparse, csv, datetime, json, os, sys
import numpy as np

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
EVAL = os.path.join(ROOT, "data", "eval")
POS_CATS = ("translation", "abbreviation", "variant", "synonym")
NEG_CATS = ("hard_negative", "easy_negative")


def load(split):
    return list(csv.DictReader(open(os.path.join(EVAL, f"{split}.tsv"), encoding="utf-8"), delimiter="\t"))


def baseline():
    """The live decision rule, exactly as app/semantic.close() + skills.normalize() apply it."""
    from app import skills as SK, semantic as SEM, encoder as E
    assert E.load(), E.stats
    cache = {}
    def vec(t):
        if t not in cache: cache[t] = E.encode([t])[0]
        return cache[t]
    def same(a, b):
        na, nb = SK.normalize(a), SK.normalize(b)
        if na == nb: return True, "alias/normalize", 1.0
        if not SEM.allowed(na, nb): return False, "guard", None
        c = float(vec(na) @ vec(nb))
        return c >= SEM.threshold(na, nb), "model", c
    return same


METHODS = {"baseline": baseline}


def metrics(y, p, groups, rng, n_boot=1000):
    y, p = np.asarray(y, bool), np.asarray(p, bool)
    def m(idx):
        yy, pp = y[idx], p[idx]
        tp, fp, fn = int((yy & pp).sum()), int((~yy & pp).sum()), int((yy & ~pp).sum())
        prec = tp / (tp + fp) if tp + fp else 1.0; rec = tp / (tp + fn) if tp + fn else 1.0
        f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
        return np.array([prec, rec, f1, float((yy == pp).mean())])
    point = m(np.arange(len(y)))
    ug = sorted(set(groups)); gi = {g: [] for g in ug}
    for i, g in enumerate(groups): gi[g].append(i)
    boots = []
    for _ in range(n_boot):
        pick = rng.integers(0, len(ug), len(ug))
        boots.append(m(np.concatenate([gi[ug[k]] for k in pick])))
    lo, hi = np.percentile(np.array(boots), [2.5, 97.5], axis=0)
    tp, fp, fn = int((y & p).sum()), int((~y & p).sum()), int((y & ~p).sum())
    return {k: {"value": round(float(point[i]), 4), "ci95": [round(float(lo[i]), 4), round(float(hi[i]), 4)]}
            for i, k in enumerate(("precision", "recall", "f1", "accuracy"))} | {"tp": tp, "fp": fp, "fn": fn, "n": len(y)}


def run(split, method, final=False, show=12, out=print):
    if split == "test":
        if not os.path.exists(os.path.join(EVAL, "FROZEN.json")): sys.exit("refused: the test set is not frozen yet (data/eval/FROZEN.json)")
        if not final: sys.exit("refused: scoring the test set needs --final (thresholds, aliases and training must already be fixed)")
    rows = load(split); same = METHODS[method]()
    y, p, why, groups = [], [], [], []
    for r in rows:
        d, w, c = same(r["a"], r["b"]); y.append(r["label"] == "1"); p.append(d); why.append((w, c)); groups.append(r["group_a"])
    rng = np.random.default_rng(0)
    res = {"split": split, "method": method, "when": datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z",
           "overall": metrics(y, p, groups, rng), "by_category": {}}
    for cat in POS_CATS + NEG_CATS:
        idx = [i for i, r in enumerate(rows) if r["category"] == cat]
        if not idx: continue
        hit = sum(p[i] for i in idx)
        res["by_category"][cat] = {"n": len(idx), ("recall" if cat in POS_CATS else "false_match_rate"): round(hit / len(idx), 4)}
    o = res["overall"]
    out(f"{method} on {split}: precision {o['precision']['value']:.4f} {o['precision']['ci95']}  recall {o['recall']['value']:.4f} {o['recall']['ci95']}  "
        f"F1 {o['f1']['value']:.4f} {o['f1']['ci95']}  accuracy {o['accuracy']['value']:.4f} {o['accuracy']['ci95']}  (tp {o['tp']}, fp {o['fp']}, fn {o['fn']}, n {o['n']})")
    for cat, v in res["by_category"].items(): out(f"   {cat:14s} n={v['n']:5d}  " + "  ".join(f"{k} {x:.4f}" for k, x in v.items() if k != "n"))
    if split != "test":   # error examples only on dev/train
        fps = [(r, w) for r, d, l, w in zip(rows, p, y, why) if d and not l][:show]
        fns = [(r, w) for r, d, l, w in zip(rows, p, y, why) if l and not d][:show]
        out("   false matches: " + ("; ".join(f"{r['a']} ~ {r['b']} ({w[0]}{'' if w[1] is None else f' {w[1]:.3f}'})" for r, w in fps) or "none"))
        out("   misses: " + "; ".join(f"{r['a']} ~ {r['b']} ({r['category']}{'' if w[1] is None else f' {w[1]:.3f}'})" for r, w in fns))
    path = os.path.join(EVAL, "metrics.json")
    allres = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else []
    allres = [x for x in allres if not (x["split"] == split and x["method"] == method)] + [res]
    json.dump(allres, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--split", default="dev"); ap.add_argument("--method", default="baseline")
    ap.add_argument("--final", action="store_true"); a = ap.parse_args()
    run(a.split, a.method, a.final)
