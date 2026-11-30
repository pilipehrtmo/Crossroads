"""Build the TRAINING pairs from train families only (the test and dev sets are frozen; see data/eval/FROZEN.json).

    python scripts/build_train.py          # writes data/eval/train.tsv, train_triplets.tsv, train_build.json

Sources: the train families of skill_groups.txt + data/eval/train_groups_extra.txt.
1. Leak guard: a form is dropped if it equals a dev/test form after normalization, or if the BASE model puts it at
   cosine >= LEAK_T from any dev/test form (a near-duplicate concept would leak the held-out sets into training).
2. Generated forms per group (labels inherited): Simplified Chinese (OpenCC t2s), bilingual "中文 (English)",
   upper/title case, full-width, hyphen/underscore/no-space joins, "skills"/"能力"/"技能" suffixes, typos.
3. Pairs: positives inside a group; negatives = family neighbours (hard), MINED neighbours (the base model's most
   similar forms from other groups, hard) and random others (easy). Triplets (anchor, positive, mined negative) for
   MultipleNegativesRankingLoss.
Deterministic (SEED). Requires the base model in data/model (scripts/fetch_model.py).
"""
import csv, itertools, json, os, random, re, sys, time, unicodedata
import numpy as np

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "scripts"))
from build_dataset import parse, light, category, CJK, EVAL   # same parser, normalizer and categories as the frozen set

SEED = 20261130
LEAK_T = 0.92            # base-model cosine to any dev/test form at or above which a training form is dropped
MAX_POS_PER_GROUP = 70
MINED_K = 6              # mined negatives per form
NEG_PER_POS = 1.6


def generated(forms, rnd, t2s):
    out, have = [], {light(t) for _, t in forms}
    def add(t):
        if t.strip() and light(t) not in have: have.add(light(t)); out.append(("auto", t))
    en = [t for typ, t in forms if typ in ("en", "es") and not CJK.search(t)]
    zh = [t for typ, t in forms if typ in ("zh", "zs")]
    for t in zh: add(t2s.convert(t))                                     # Simplified Chinese
    if en and zh:
        add(f"{rnd.choice(zh)} ({rnd.choice(en)})"); add(f"{rnd.choice(en)}（{rnd.choice(zh)}）")   # bilingual, as on CVs
    for t in en[:3]:
        r = rnd.random()
        if r < 0.3: add(t.upper())
        elif r < 0.6: add(t.title())
        else: add("".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else ("　" if c == " " else c) for c in t))
        if " " in t: add(t.replace(" ", rnd.choice(["-", "_", ""])))
        add(t + rnd.choice([" skills", " skill"]))
        if len(t) >= 7:                                                 # one typo: swap, drop or double a letter
            i = rnd.randrange(1, len(t) - 2); k = rnd.random()
            add(t[:i] + t[i + 1] + t[i] + t[i + 2:] if k < 0.4 else (t[:i] + t[i + 1:] if k < 0.7 else t[:i] + t[i] + t[i:]))
    for t in zh[:2]: add(t + rnd.choice(["能力", "技能"]))
    return out


def main():
    import opencc
    from app import encoder as E
    E.MODEL_DIR = os.path.join(ROOT, "data", "model", "base")   # the leak guard and mining use the BASE model
    assert E.load(), E.stats
    t2s = opencc.OpenCC("t2s"); rnd = random.Random(SEED)
    frozen = json.load(open(os.path.join(EVAL, "FROZEN.json"), encoding="utf-8"))
    train_fams = set(frozen["families"]["train"])
    fams = [f for f in parse() if f["family"] in train_fams] + parse(os.path.join(EVAL, "train_groups_extra.txt"))
    held = sorted({t for s in ("dev", "test") for r in csv.DictReader(open(os.path.join(EVAL, f"{s}.tsv"), encoding="utf-8"), delimiter="\t") for t in (r["a"], r["b"])})
    held_light = {light(t) for t in held}
    t0 = time.time()
    hv = E.encode(held)
    # 1. leak guard on written forms
    dropped, seen = [], {}
    for f in fams:
        for g in f["groups"]:
            keep = []
            for typ, t in g["forms"]:
                k = light(t)
                if k in held_light: dropped.append((t, "equals a dev/test form", None)); continue
                if k in seen and seen[k] != g["id"]: dropped.append((t, f"also in train group {seen[k]!r}", None)); continue
                c = hv @ E.encode([t])[0]; j = int(c.argmax())
                if c[j] >= LEAK_T: dropped.append((t, f"close to dev/test form {held[j]!r}", round(float(c[j]), 3))); continue
                seen[k] = g["id"]; keep.append((typ, t))
            g["forms"] = keep
        f["groups"] = [g for g in f["groups"] if g["forms"]]
    groups = [g for f in fams for g in f["groups"]]
    fam_of = {g["id"]: g["family"] for g in groups}; loose = {f["family"] for f in fams if f.get("loose")}
    print(f"{len(fams)} families, {len(groups)} groups after the leak guard; dropped {len(dropped)} forms ({time.time() - t0:.0f}s)")
    # 2. generated forms (also leak-guarded by exact match)
    for g in groups:
        g["all"] = g["forms"] + [(typ, t) for typ, t in generated(g["forms"], rnd, t2s) if light(t) not in held_light]
    # 3. positives
    pos = []
    for g in groups:
        ps = list(itertools.combinations(g["all"], 2)); rnd.shuffle(ps)
        written = [p for p in ps if p[0][0] != "auto" and p[1][0] != "auto"]; other = [p for p in ps if p not in written]
        for (ta, a), (tb, b) in (written + other)[:MAX_POS_PER_GROUP]:
            pos.append(dict(a=a, b=b, label=1, category=category(ta, a, tb, b), group_a=g["id"], group_b=g["id"]))
    # 4. mined hard negatives: base-model nearest forms from OTHER groups
    allf = [(t, g["id"]) for g in groups for _, t in g["all"]]
    V = E.encode([t for t, _ in allf])
    mined, trip = [], []
    gid = np.array([x[1] for x in allf])
    for i in range(len(allf)):
        s = V @ V[i]; s[gid == allf[i][1]] = -1
        for j in np.argsort(-s)[:MINED_K]:
            mined.append(dict(a=allf[i][0], b=allf[j][0], label=0, category="mined_negative", group_a=allf[i][1], group_b=allf[j][1], sim=round(float(s[j]), 3)))
    print(f"mined {len(mined)} negatives from {len(allf)} forms; highest similarities (check for grouping errors):")
    for m in sorted(mined, key=lambda m: -m["sim"])[:40]: print(f"   {m['sim']:.3f}  {m['a']}  ~  {m['b']}")
    by_g = {}
    for g in groups: by_g[g["id"]] = g
    best_neg = {}
    for m in mined: best_neg.setdefault(m["a"], m["b"])
    for g in groups:
        forms = [t for _, t in g["all"]]
        for a, b in itertools.combinations(forms, 2):
            if a in best_neg and rnd.random() < 0.6: trip.append((a, b, best_neg[a]))
    # 5. family + easy negatives, to NEG_PER_POS
    seen_pairs, negs = set(), []
    def add(r):
        k = tuple(sorted((light(r["a"]), light(r["b"]))))
        if k not in seen_pairs: seen_pairs.add(k); negs.append(r)
    rnd.shuffle(mined)
    for m in mined[: int(len(pos) * NEG_PER_POS * 0.5)]: add(m)
    fam_groups = {}
    for g in groups: fam_groups.setdefault(g["family"], []).append(g)
    hard_pool = [(a, b) for fam, gs in fam_groups.items() if fam not in loose for a, b in itertools.combinations(gs, 2)]
    while len(negs) < int(len(pos) * NEG_PER_POS * 0.75):
        g1, g2 = rnd.choice(hard_pool)
        add(dict(a=rnd.choice(g1["all"])[1], b=rnd.choice(g2["all"])[1], label=0, category="hard_negative", group_a=g1["id"], group_b=g2["id"]))
    while len(negs) < int(len(pos) * NEG_PER_POS):
        g1, g2 = rnd.sample(groups, 2)
        if g1["family"] == g2["family"] and g1["family"] not in loose: continue
        add(dict(a=rnd.choice(g1["all"])[1], b=rnd.choice(g2["all"])[1], label=0, category="easy_negative", group_a=g1["id"], group_b=g2["id"]))
    rows = pos + negs; rnd.shuffle(rows)
    cols = ["id", "split", "a", "b", "label", "category", "group_a", "group_b", "verified"]
    with open(os.path.join(EVAL, "train.tsv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, cols, delimiter="\t", lineterminator="\n", extrasaction="ignore"); w.writeheader()
        for i, r in enumerate(rows):
            w.writerow(dict(r, id=f"train-{i + 1:06d}", split="train", verified="claude-review" if r["category"] not in ("mined_negative",) else "rule:different-groups"))
    rnd.shuffle(trip)
    with open(os.path.join(EVAL, "train_triplets.tsv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n"); w.writerow(["anchor", "positive", "negative"]); w.writerows(trip)
    cats = {}
    for r in rows: cats[r["category"]] = cats.get(r["category"], 0) + 1
    rep = dict(families=len(fams), groups=len(groups), written_forms=sum(len(g["forms"]) for g in groups), all_forms=len(allf),
               pairs=len(rows), positives=len(pos), negatives=len(negs), triplets=len(trip), categories=cats, leak_t=LEAK_T,
               dropped=[dict(form=t, why=w, sim=s) for t, w, s in dropped])
    json.dump(rep, open(os.path.join(EVAL, "train_build.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"train.tsv: {len(rows)} pairs ({len(pos)} same, {len(negs)} different) {cats}; {len(trip)} triplets")
    print("dropped by the leak guard:"); [print(f"   {t!r}: {w}" + (f" ({s})" if s else "")) for t, w, s in dropped]


if __name__ == "__main__": main()
