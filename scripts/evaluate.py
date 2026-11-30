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


LIVE_REV = "75fdf48"   # what production runs: its alias list is the baseline's


def live_skills():
    """app/skills.py as it is at LIVE_REV (aliases, RELATED), loaded as a separate module."""
    import subprocess, types
    src = subprocess.run(["git", "-C", ROOT, "show", f"{LIVE_REV}:app/skills.py"], capture_output=True, text=True, check=True).stdout
    m = types.ModuleType("skills_live"); exec(compile(src, f"{LIVE_REV}:app/skills.py", "exec"), m.__dict__); return m


THRESHOLDS = os.path.join(EVAL, "thresholds.json")   # chosen on dev by --calibrate, per method
PREC_TARGET = 0.995   # calibration target on dev: 0.99 is the floor on test, so dev keeps a margin


def make_encoder(spec):
    """onnx:<dir> = the app's encoder (int8 ONNX + SentencePiece); st:<dir> = sentence-transformers (dev machine, fp32)."""
    kind, _, path = spec.partition(":")
    if kind == "onnx":
        from app import encoder as E
        E.unload(); E.MODEL_DIR = os.path.join(ROOT, path) if not os.path.isabs(path) else path
        assert E.load(), E.stats
        return lambda texts: E.encode(texts)
    from sentence_transformers import SentenceTransformer
    m = SentenceTransformer(path, device="cpu")
    return lambda texts: m.encode(list(texts), normalize_embeddings=True, batch_size=64, convert_to_numpy=True)


def guard_fn(name, SK):
    """Which pairs the model may never merge. all = the live guards (semantic.allowed); nosubset = without the
    broader/narrower word rule; min = only the reviewed lists (two known skills, RELATED pairs)."""
    from app import semantic as SEM
    def minimal(a, b):
        if a == b: return False
        if a in SK.ALIASES and b in SK.ALIASES: return False
        return not SK.related(a, b)
    def nosubset(a, b):
        if not minimal(a, b): return False
        return not any(x.isascii() and len(x.replace(" ", "")) < 4 for x in (a, b))
    return {"all": SEM.allowed, "nosubset": nosubset, "min": minimal}[name]


def scorer(skills="branch", encoder="onnx:data/model/base", use_key=True, guards="all"):
    """Returns score(a, b) -> (kind, cosine, cross_script): kind is equal (same name/alias/key), blocked (a guard) or model."""
    from app import semantic as SEM
    SK = live_skills() if skills == "live" else __import__("app.skills", fromlist=["x"])
    SEM.SK = SK
    enc, allow = make_encoder(encoder), guard_fn(guards, SK)
    norm = (lambda t: SK.key(t)) if use_key else SK.normalize
    def prepare(rows):
        keys = sorted({norm(t) for r in rows for t in (r["a"], r["b"])})
        V = enc(keys); return dict(zip(keys, V))
    def score(vecs, a, b):
        na, nb = norm(a), norm(b)
        if na == nb: return "equal", 1.0, None
        cross = SEM.cross_script(na, nb)
        if not allow(na, nb): return "blocked", None, cross
        return "model", float(vecs[na] @ vecs[nb]), cross
    return prepare, score


METHODS = {   # name -> (scorer settings, thresholds: fixed or "calibrated")
    "baseline": (dict(skills="live", use_key=False, guards="all"), (0.90, 0.95)),
    "m1_norm": (dict(use_key=True, guards="all"), (0.90, 0.95)),
    "m3_thr_all": (dict(use_key=True, guards="all"), "calibrated"),
    "m3_thr_nosubset": (dict(use_key=True, guards="nosubset"), "calibrated"),
    "m3_thr_min": (dict(use_key=True, guards="min"), "calibrated"),
    # the shipped fine-tuned model with the rule fixed in app/encoder.py (chosen on dev; data/eval/final_model.json)
    "m4_tuned": (dict(use_key=True, guards="min", encoder="onnx:data/model/tuned"), (0.715, 0.73)),
}


def add_tuned(name, encoder_spec, guards="all"):
    METHODS[name] = (dict(use_key=True, guards=guards, encoder=encoder_spec), "calibrated")


def decide(scored, t_cross, t_same):
    return [k == "equal" or (k == "model" and c >= (t_cross if x else t_same)) for k, c, x in scored]


def calibrate(rows, scored, out=print):
    """Highest dev recall with dev precision >= PREC_TARGET, over a grid of (cross-script, same-script) thresholds."""
    y = np.array([r["label"] == "1" for r in rows])
    best = None
    grid = np.round(np.arange(0.50, 1.0001, 0.005), 3)
    for tc in grid:
        for ts in grid:
            p = np.array(decide(scored, tc, ts)); tp = int((p & y).sum()); fp = int((p & ~y).sum())
            prec = tp / (tp + fp) if tp + fp else 1.0; rec = tp / y.sum()
            if prec >= PREC_TARGET and (best is None or rec > best[0] + 1e-9 or (abs(rec - best[0]) < 1e-9 and tc + ts > best[1] + best[2])):
                best = (rec, float(tc), float(ts), prec)
    out(f"   calibrated on dev: cross-script >= {best[1]:.3f}, same-script >= {best[2]:.3f} (dev precision {best[3]:.4f}, recall {best[0]:.4f})")
    return best[1], best[2]


def curve(rows, scored):
    """Precision/recall trade-off on this split: one threshold for both pair types (for the report's curve)."""
    y = np.array([r["label"] == "1" for r in rows]); pts = []
    for t in np.round(np.arange(0.60, 1.0001, 0.01), 2):
        p = np.array(decide(scored, t, t)); tp = int((p & y).sum()); fp = int((p & ~y).sum())
        pts.append({"threshold": float(t), "precision": round(tp / (tp + fp), 4) if tp + fp else 1.0, "recall": round(tp / int(y.sum()), 4)})
    return pts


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


def run(split, method, final=False, show=12, out=print, calib=False):
    if split == "test":
        if not os.path.exists(os.path.join(EVAL, "FROZEN.json")): sys.exit("refused: the test set is not frozen yet (data/eval/FROZEN.json)")
        if not final: sys.exit("refused: scoring the test set needs --final (thresholds, aliases and training must already be fixed)")
        if calib: sys.exit("refused: thresholds are calibrated on dev only")
    rows = load(split); settings, thr = METHODS[method]
    prepare, score = scorer(**settings)
    vecs = prepare(rows); scored = [score(vecs, r["a"], r["b"]) for r in rows]
    saved = json.load(open(THRESHOLDS, encoding="utf-8")) if os.path.exists(THRESHOLDS) else {}
    if thr == "calibrated":
        if calib: saved[method] = calibrate(rows, scored, out); json.dump(saved, open(THRESHOLDS, "w"), indent=1)
        if method not in saved: sys.exit(f"{method}: no thresholds yet; run --split dev --calibrate first")
        thr = tuple(saved[method])
    p = decide(scored, *thr); y = [r["label"] == "1" for r in rows]; groups = [r["group_a"] for r in rows]
    rng = np.random.default_rng(0)
    res = {"split": split, "method": method, "settings": settings, "thresholds": {"cross_script": thr[0], "same_script": thr[1]},
           "when": datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z", "overall": metrics(y, p, groups, rng), "by_category": {},
           "curve": curve(rows, scored)}
    for cat in POS_CATS + NEG_CATS:
        idx = [i for i, r in enumerate(rows) if r["category"] == cat]
        if not idx: continue
        hit = sum(p[i] for i in idx)
        res["by_category"][cat] = {"n": len(idx), ("recall" if cat in POS_CATS else "false_match_rate"): round(hit / len(idx), 4)}
    o = res["overall"]
    out(f"{method} on {split} (thresholds {thr[0]:.3f}/{thr[1]:.3f}): precision {o['precision']['value']:.4f} {o['precision']['ci95']}  recall {o['recall']['value']:.4f} {o['recall']['ci95']}  "
        f"F1 {o['f1']['value']:.4f} {o['f1']['ci95']}  accuracy {o['accuracy']['value']:.4f} {o['accuracy']['ci95']}  (tp {o['tp']}, fp {o['fp']}, fn {o['fn']}, n {o['n']})")
    out("   " + "  ".join(f"{cat} {list(v.values())[1]:.3f} (n {v['n']})" for cat, v in res["by_category"].items()))
    if split != "test":   # error examples only on dev
        fps = [(r, w) for r, d, l, w in zip(rows, p, y, scored) if d and not l][:show]
        fns = [(r, w) for r, d, l, w in zip(rows, p, y, scored) if l and not d][:show]
        out("   false matches: " + ("; ".join(f"{r['a']} ~ {r['b']} ({w[0]}{'' if w[1] is None else f' {w[1]:.3f}'})" for r, w in fps) or "none"))
        out("   misses: " + "; ".join(f"{r['a']} ~ {r['b']} ({r['category']}, {w[0]}{'' if w[1] is None else f' {w[1]:.3f}'})" for r, w in fns))
    path = os.path.join(EVAL, "metrics.json")
    allres = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else []
    allres = [x for x in allres if not (x["split"] == split and x["method"] == method)] + [res]
    json.dump(allres, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return res


def ranking_cases(split="test", n=240, seed=7):
    """Person-seat cases from the groups of one split (the frozen test families by default), deterministic.
    Each case: a person with the skills of the TARGET seat written in other forms (+1 unrelated skill), the target
    (2 must-haves, both covered by meaning), a DECOY (2 must-haves, only 1 covered, and its description copied from the
    person's bio, so profile fit favours it), and 2 seats asking for related-but-different skills (same family)."""
    import random
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    from build_dataset import parse
    fams = json.load(open(os.path.join(EVAL, "FROZEN.json"), encoding="utf-8"))["families"][split]
    groups = [g for f in parse() if f["family"] in fams for g in f["groups"] if len(g["forms"]) >= 2]
    by_fam = {}
    for g in groups: by_fam.setdefault(g["family"], []).append(g)
    rnd = random.Random(seed); cases = []
    while len(cases) < n:
        fam = rnd.choice([f for f, gs in by_fam.items() if len(gs) >= 6])
        g = rnd.sample(by_fam[fam], 6)
        t1, t2, d_other, r1, r2, extra = g
        f = lambda grp: rnd.sample(grp["forms"], 2)   # two different written forms: one for the seat, one for the person
        (s1, p1), (s2, p2) = f(t1), f(t2)
        d_other_form = rnd.choice(d_other["forms"])[1]
        bio = f"I have done {p1[1]} and {p2[1]} in two projects; I like teams that ship."
        person = dict(id=f"case{len(cases)}", skills=", ".join([p1[1], p2[1], rnd.choice(extra['forms'])[1]]), interests="", roles_wanted="", bio=bio)
        seats = [dict(id=f"c{len(cases)}-target", name="Member", skills=f"{s1[1]}, {s2[1]}", nice_skills="", about="Help the team.", label="target"),
                 dict(id=f"c{len(cases)}-decoy", name="Member", skills=f"{rnd.choice(t1['forms'])[1]}, {d_other_form}", nice_skills="", about=bio, label="decoy"),
                 dict(id=f"c{len(cases)}-r1", name="Member", skills=f"{rnd.choice(r1['forms'])[1]}, {rnd.choice(r2['forms'])[1]}", nice_skills="", about="Help the team.", label="related"),
                 dict(id=f"c{len(cases)}-r2", name="Member", skills=f"{rnd.choice(r2['forms'])[1]}, {rnd.choice(d_other['forms'])[1]}", nice_skills="", about="Help the team.", label="related")]
        cases.append(dict(person=person, seats=seats, family=fam))
    return cases


def ranking(method, split="test", final=False, out=print):
    """Does the target seat come first? Does profile fit ever beat must-have coverage? (Must never.)"""
    if split == "test" and not final: sys.exit("refused: the ranking check on test families needs --final")
    from types import SimpleNamespace as NS
    from app import semantic as SEM, matching as M
    settings, thr = METHODS[method]
    if thr == "calibrated": thr = tuple(json.load(open(THRESHOLDS))[method])
    SK = live_skills() if settings.get("skills") == "live" else __import__("app.skills", fromlist=["x"])
    use_key = settings.get("use_key", True)
    enc = make_encoder(settings.get("encoder", "onnx:data/model/base"))
    allow = guard_fn(settings.get("guards", "all"), SK)
    cases = ranking_cases(split)
    saved = (dict(SEM._vec), dict(SEM.state), SEM.SK, M.SK, SEM.SYN_T, SEM.SYN_SAME_T, SEM.allowed, getattr(SK, "key", None))
    try:
        SEM.SK = SK; M.SK = SK; SEM.SYN_T, SEM.SYN_SAME_T = thr; SEM.allowed = allow
        if not use_key or not hasattr(SK, "key"): SK.key = SK.normalize   # the live system had no matching key
        texts = {}
        for c in cases:
            p = NS(**c["person"]); texts[("user", p.id)] = SEM.user_text(p)
            for t in SK.tags(p.skills): texts[("skill", t)] = SK.key(t)
            for st in c["seats"]:
                r = NS(**st); texts[("role", r.id)] = SEM.role_text(r)
                for t in SK.tags(r.skills): texts[("skill", t)] = SK.key(t)
        ks = list(texts); V = enc([texts[k] for k in ks])
        SEM._vec.clear(); SEM._vec.update({(k, str(r)): (SEM.th(texts[(k, r)]), v) for (k, r), v in zip(ks, V)})
        SEM.state["status"] = "ready"
        top1 = violations = decoy_first = ties = 0
        for c in cases:
            p = NS(**c["person"])
            res = [(M.coverage(p.skills, NS(**st, filled=False, advisor=False), person=p), st["label"]) for st in c["seats"]]
            order = sorted(res, key=lambda x: M.order_key(x[0]), reverse=True)
            top1 += order[0][1] == "target"; decoy_first += order[0][1] == "decoy"
            for i in range(len(order)):
                for j in range(i + 1, len(order)):
                    if (order[i][0]["rank"] or -1) < (order[j][0]["rank"] or -1): violations += 1   # fit put lower coverage above
                    if order[i][0]["rank"] == order[j][0]["rank"]: ties += 1
    finally:
        (vec, st, SEM.SK, M.SK, SEM.SYN_T, SEM.SYN_SAME_T, SEM.allowed, k0) = saved
        if k0 is not None: SK.key = k0
        SEM._vec.clear(); SEM._vec.update(vec); SEM.state.clear(); SEM.state.update(st)
    r = {"method": method, "split": split, "cases": len(cases), "target_first": round(top1 / len(cases), 4), "decoy_first": decoy_first,
         "coverage_violations": violations, "equal_coverage_pairs_ordered_by_fit": ties}
    out(f"ranking ({method}, {split}): target first in {top1}/{len(cases)} ({r['target_first']:.1%}); decoy (more fit, less coverage) first {decoy_first}; "
        f"lower coverage above higher coverage: {violations} (must be 0)")
    path = os.path.join(EVAL, "metrics.json"); allres = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else []
    allres = [x for x in allres if not (x.get("kind") == "ranking" and x["split"] == split and x["method"] == method)] + [dict(r, kind="ranking")]
    json.dump(allres, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return r


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--split", default="dev"); ap.add_argument("--method", default="baseline")
    ap.add_argument("--final", action="store_true"); ap.add_argument("--calibrate", action="store_true")
    ap.add_argument("--tuned", help="register method 'tuned' with this encoder spec, e.g. onnx:data/model_tuned or st:/path")
    ap.add_argument("--guards", default="all")
    ap.add_argument("--ranking", action="store_true", help="the person-seat ranking check instead of the pair metrics"); a = ap.parse_args()
    if a.tuned: add_tuned(a.method, a.tuned, a.guards)
    if a.ranking: ranking(a.method, a.split, a.final)
    else: run(a.split, a.method, a.final, calib=a.calibrate)
