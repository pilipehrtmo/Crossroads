"""Run: python -m app.train compare     tags-only vs MiniLM on data/match_eval.csv (the live rule, see below)
     python -m app.train               (older) leave-one-student-out ranker training on data/labels.csv

compare: every person in data/match_eval.csv against every seat in it. Seats are ranked the way the site ranks them:
  tags   = matching.coverage() as production runs it today (must-have share, nice-to-have breaks ties)
  minilm = the same coverage with semantic.py on (very close synonyms count, profile fit breaks ties): matching.order_key
  fit    = profile-to-seat similarity alone (for reference only; never used alone on the site)
Reports Hit@1, Recall@3, MRR and Precision@3 per person with bootstrap 95% intervals, the precision of the badge
("50%+ match" on a seat labelled not a fit is a false claim), every synonym the model counted, and pairs that changed.
Leave-one-student-out evaluation with bootstrap 95% intervals over students, so a small sample is reported honestly."""
import csv, os, random, sys
import numpy as np
from .matching import similarity, features, load_now, RANKER_PATH
CSV = os.path.join(os.path.dirname(__file__), "..", "data", "labels.csv")

def load():
    X, y, g = [], [], []
    for r in csv.DictReader(open(CSV, encoding="utf-8-sig")):
        sim = similarity(r["student_text"], r["seat_text"]) or 0.0
        X.append(features(sim, r["student_tags"], r["seat_tags"], float(r["hours_ok"]), float(r["cross_faculty"])))
        y.append(int(r["label"])); g.append(r["group"])
    return np.array(X), np.array(y), np.array(g)

def per_student(scores, y, g):
    """One row per student: Hit@1, Recall@3, MRR. Ties broken randomly."""
    rnd = random.Random(0); out = []
    for grp in sorted(set(g)):
        idx = [i for i in range(len(g)) if g[i] == grp]
        if not any(y[i] for i in idx): continue
        order = sorted(idx, key=lambda i: (-scores[i], rnd.random()))
        out.append((float(y[order[0]]), sum(y[i] for i in order[:3]) / sum(y[i] for i in idx), 1 / next(j + 1 for j, i in enumerate(order) if y[i])))
    return np.array(out)

def boot(arr, n=1000):
    rng = np.random.default_rng(0); m = len(arr)
    b = np.array([arr[rng.integers(0, m, m)].mean(axis=0) for _ in range(n)])
    return arr.mean(axis=0), np.percentile(b, 2.5, axis=0), np.percentile(b, 97.5, axis=0)

def main():
    from sklearn.linear_model import LogisticRegression
    import joblib
    if not load_now(): raise SystemExit("Embedding model not available. Run: pip install -r requirements.txt")
    X, y, g = load(); groups = sorted(set(g)); names = ["tag overlap (baseline)", "embeddings only", "embeddings + ranker"]
    S = {k: np.zeros(len(y)) for k in names}
    for grp in groups:
        te = g == grp; tr = ~te
        clf = LogisticRegression(max_iter=1000).fit(X[tr], y[tr])
        S[names[0]][te] = X[te][:, 1]; S[names[1]][te] = X[te][:, 0]; S[names[2]][te] = clf.predict_proba(X[te])[:, 1]
    P = {k: per_student(S[k], y, g) for k in names}
    print(f"{len(groups)} students, {len(y)} rows, leave-one-student-out, mean [95% bootstrap interval over students]\n")
    for k in names:
        m, lo, hi = boot(P[k]); print(f"{k:24s} Hit@1 {m[0]:.2f} [{lo[0]:.2f}-{hi[0]:.2f}]  Recall@3 {m[1]:.2f} [{lo[1]:.2f}-{hi[1]:.2f}]  MRR {m[2]:.2f} [{lo[2]:.2f}-{hi[2]:.2f}]")
    print()
    rng = np.random.default_rng(1)
    for k in names[1:]:
        d = P[k][:, 2] - P[names[0]][:, 2]; b = [d[rng.integers(0, len(d), len(d))].mean() for _ in range(1000)]; lo, hi = np.percentile(b, [2.5, 97.5])
        verdict = "no clear difference" if lo <= 0 <= hi else ("better" if lo > 0 else "worse")
        print(f"MRR vs baseline, {k}: {d.mean():+.2f} [{lo:+.2f}, {hi:+.2f}] -> {verdict}")
    clf = LogisticRegression(max_iter=1000).fit(X, y); joblib.dump(clf, RANKER_PATH); print("\nsaved", RANKER_PATH)
EVAL = os.path.join(os.path.dirname(__file__), "..", "data", "match_eval.csv")


def compare(path=EVAL, show=10, out=print):
    from types import SimpleNamespace as NS
    from . import semantic as SEM, encoder as E
    from .matching import coverage, order_key, pct, explain
    rows = list(csv.DictReader(open(path, encoding="utf-8")))
    people, seats, label = {}, {}, {}
    for r in rows:
        people.setdefault(r["group"], NS(id=r["group"], skills=r["person_skills"], interests=r["person_interests"],
                                         roles_wanted=r["person_roles"], bio=r["person_bio"]))
        seats.setdefault(r["seat_id"], NS(id=r["seat_id"], name=r["seat_name"], skills=r["seat_skills"], nice_skills=r["seat_nice"],
                                          about=r["seat_about"], filled=False, advisor=False))
        label[(r["group"], r["seat_id"])] = int(r["label"])
    if not E.load(): raise SystemExit(f"model not available: {E.stats.get('error')} (python scripts/fetch_model.py)")
    from .skills import tags
    texts = [("user", p.id, SEM.user_text(p)) for p in people.values()] + [("role", x.id, SEM.role_text(x)) for x in seats.values()]
    sk = sorted({t for p in people.values() for t in tags(p.skills)} | {t for x in seats.values() for t in tags(x.skills) + tags(x.nice_skills)})
    texts += [("skill", t, t) for t in sk]
    saved, saved_state = dict(SEM._vec), dict(SEM.state)
    try:
        for (k, ref, t), v in zip(texts, E.encode([t for *_, t in texts])): SEM._vec[(k, str(ref))] = (SEM.th(t), v)
        res = {}
        for mode in ("tags", "minilm"):
            SEM.state["status"] = "ready" if mode == "minilm" else "tags"
            res[mode] = {(p.id, x.id): coverage(p.skills, x, person=p) for p in people.values() for x in seats.values()}
        SEM.state["status"] = "ready"
        fitonly = {k: (c["fit"] or 0.0) for k, c in res["minilm"].items()}
    finally:
        SEM._vec.clear(); SEM._vec.update(saved); SEM.state.clear(); SEM.state.update(saved_state)
    keys = {"tags": lambda k: order_key(res["tags"][k]), "minilm": lambda k: order_key(res["minilm"][k]), "fit": lambda k: fitonly[k]}
    rnd = random.Random(0); per = {m: [] for m in keys}; order = {}
    for p in people:
        ks = [(p, x) for x in seats]; tie = {k: rnd.random() for k in ks}
        for m, f in keys.items():
            o = sorted(ks, key=lambda k: (f(k), tie[k]), reverse=True); order[(m, p)] = o
            y = [label[k] for k in o]
            per[m].append((y[0], sum(y[:3]) / sum(y), 1 / (y.index(1) + 1), sum(y[:3]) / 3))
    out(f"{len(people)} people x {len(seats)} seats = {len(rows)} pairs, {sum(label.values())} labelled a good fit; model {E.MODEL_ID}")
    out("mean [95% bootstrap interval over people]      Hit@1              Recall@3           MRR                Precision@3")
    for m in keys:
        mean, lo, hi = boot(np.array(per[m]))
        out(f"  {m:7s} " + "  ".join(f"{mean[i]:.2f} [{lo[i]:.2f}-{hi[i]:.2f}]" for i in range(4)))
    d = np.array(per["minilm"])[:, 2] - np.array(per["tags"])[:, 2]; rng = np.random.default_rng(1)
    b = [d[rng.integers(0, len(d), len(d))].mean() for _ in range(1000)]; lo, hi = np.percentile(b, [2.5, 97.5])
    out(f"MRR minilm - tags: {d.mean():+.2f} [{lo:+.2f}, {hi:+.2f}] -> " + ("no clear difference" if lo <= 0 <= hi else ("better" if lo > 0 else "worse")))
    for m in ("tags", "minilm"):
        claim = [k for k, c in res[m].items() if (pct(c) or 0) >= 50]
        pos = [k for k in label if label[k]]
        out(f"badge >= 50% ({m}): {len(claim)} pairs, precision {sum(label[k] for k in claim) / max(1, len(claim)):.2f}, "
            f"recall {sum(1 for k in pos if (pct(res[m][k]) or 0) >= 50) / len(pos):.2f}")
    syn = sorted({(n, h, sv) for c in res["minilm"].values() for n, h, sv in c["close"]}, key=lambda z: -z[2])
    out(f"synonyms counted by the model ({len(syn)}): " + "; ".join(f"{h} -> {n} ({sv:.2f})" for n, h, sv in syn))
    changed = []
    for p in people:
        pos_t = {k: i + 1 for i, k in enumerate(order[("tags", p)])}; pos_m = {k: i + 1 for i, k in enumerate(order[("minilm", p)])}
        for k in order[("minilm", p)][:5]:
            ct, cm = res["tags"][k], res["minilm"][k]
            if pct(ct) != pct(cm) or pos_t[k] != pos_m[k]: changed.append((label[k], pos_t[k] - pos_m[k], k, ct, cm, pos_t[k], pos_m[k]))
    changed.sort(key=lambda z: (-(z[0] == 1 and z[1] > 0), -abs(z[1])))
    picked = [z for z in changed if z[0] == 1][:show - 3] + [z for z in changed if z[0] == 0][:3]
    out(f"\n{len(changed)} top-5 placements changed; {len(picked)} examples (label 1 = a good fit):")
    for lab, _, (pid, sid), ct, cm, a, b2 in picked[:show]:
        p, x = people[pid], seats[sid]
        out(f"- {pid} [{p.skills}] -> seat '{x.name}' [{x.skills}] label {lab}: place {a} -> {b2}; badge {pct(ct)}% -> {pct(cm)}%; "
            f"fit {cm['fit']:.2f}" + (f"; {explain(cm)[-1] if cm['close'] else ''}" if cm["close"] else ""))
    return per, res


if __name__ == "__main__":
    if sys.argv[1:2] == ["compare"]: compare()
    else: main()
