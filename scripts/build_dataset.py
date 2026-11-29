"""Build the labelled skill-pair dataset (data/eval/{train,dev,test}.tsv) from data/eval/skill_groups.txt.

    python scripts/build_dataset.py            # writes the three splits + spotcheck_100.csv; refuses to touch a frozen test set
    python scripts/build_dataset.py --check    # only validates skill_groups.txt

Deterministic (SEED). Labels come from the group file: two forms of one group = same (1); two forms of different groups =
different (0): a HARD negative inside one family (related but different), an EASY negative across families.
Splits are by FAMILY, so no skill, alias or near neighbour appears in two splits; hard negatives stay inside a split.
Generated variants (full-width, upper case, odd spacing, "skills"/"能力" suffix) test normalization; they inherit the
label of the form they were made from, so they need no separate review.
"""
import csv, hashlib, itertools, json, os, random, re, sys, unicodedata

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
EVAL = os.path.join(ROOT, "data", "eval")
SEED = 20261129
SPLIT_SHARE = {"train": 0.45, "dev": 0.20, "test": 0.35}   # of groups, assigned family by family
NEG_PER_POS = 2.0        # negatives per positive in each split
HARD_SHARE = 0.60        # of negatives: hard (the brief asks for >= 30%)
MAX_POS_PER_GROUP = 15   # big groups would otherwise dominate
TYPES = {"en", "es", "zh", "zs", "ab", "va", "sc"}
CJK = re.compile(r"[㐀-鿿豈-﫿]")


def light(t):
    """Only for duplicate detection while building: NFKC + case + spaces (what the app already did before this work)."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", t).lower().strip())


def parse(path=os.path.join(EVAL, "skill_groups.txt")):
    fams, fam = [], None
    for n, line in enumerate(open(path, encoding="utf-8"), 1):
        line = line.strip()
        if not line or (line.startswith("#") and not line.startswith("## ")): continue
        if line.startswith("## "):
            name = line[3:].strip(); loose = name.endswith("(loose)")
            fam = {"family": name.replace("(loose)", "").strip(), "loose": loose, "groups": []}; fams.append(fam); continue
        forms = []
        for part in line.split("|"):
            typ, _, text = part.strip().partition("=")
            assert typ in TYPES and text.strip(), f"line {n}: bad form {part!r}"
            forms.append((typ, text.strip()))
        assert forms[0][0] == "en", f"line {n}: a group starts with en="
        fam["groups"].append({"id": forms[0][1], "family": fam["family"], "forms": forms, "line": n})
    return fams


def validate(fams):
    """Errors that would make a label wrong. Checked against the repo's own reviewed lists (app/skills.py)."""
    from app import skills as SK
    errs, warns, where = [], [], {}
    for f in fams:
        for g in f["groups"]:
            for _, t in g["forms"]:
                k = light(t)
                if k in where and where[k] != g["id"]: errs.append(f"{t!r} is in two groups: {where[k]!r} and {g['id']!r}")
                where.setdefault(k, g["id"])
    # repo aliases say "same": both sides must not sit in two different groups
    for canon, alts in SK.ALIASES.items():
        gs = {where[light(x)] for x in [canon] + list(alts) if light(x) in where}
        if len(gs) > 1: warns.append(f"the repo's alias list merges {canon!r} = {list(alts)}, but these are different skills: {sorted(gs)}")
    # repo RELATED says "different": never inside one group
    for a, b in SK.RELATED:
        if light(a) in where and where[light(a)] == where.get(light(b)): errs.append(f"RELATED pair {a!r}/{b!r} inside group {where[light(a)]!r}")
    return errs, warns, where


def script(t): return "zh" if CJK.search(t) else "latin"


def category(ta, a, tb, b):
    """abbreviation if one side is one; translation if one side is Chinese and the other not (whatever the forms);
    variant if they differ only in format or Chinese script; else synonym (different words, same language)."""
    t = {ta, tb}
    if "ab" in t: return "abbreviation"
    if script(a) != script(b): return "translation"
    if t & {"va", "auto", "sc"}: return "variant"
    return "synonym"


def auto_variants(g, rnd):
    """Format variants made by rule from one form of the group (labels inherited)."""
    out, base = [], [t for typ, t in g["forms"] if typ in ("en", "zh")]
    for t in base:
        r = rnd.random()
        if t.isascii() and r < 0.25:
            out.append(("auto", "".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else ("　" if c == " " else c) for c in t)))  # full-width
        elif t.isascii() and r < 0.40: out.append(("auto", t.upper()))
        elif t.isascii() and r < 0.50 and " " in t: out.append(("auto", "  " + t.replace(" ", "   ") + " "))
        elif r < 0.62: out.append(("auto", t + ("能力" if CJK.search(t) else " skills")))
    return out


def assign_splits(fams, rnd):
    order = fams[:]; rnd.shuffle(order)
    total = sum(len(f["groups"]) for f in fams); got = {k: 0 for k in SPLIT_SHARE}; out = {}
    for f in order:   # give each family to the split furthest below its share
        k = min(SPLIT_SHARE, key=lambda s: got[s] / total - SPLIT_SHARE[s])
        out[f["family"]] = k; got[k] += len(f["groups"])
    return out


def pairs_for(split_fams, rnd, split):
    groups = [g for f in split_fams for g in f["groups"]]
    for g in groups: g["all"] = g["forms"] + auto_variants(g, rnd)
    pos = []
    for g in groups:   # written forms: all pairs (capped); each generated variant: paired with 2 written forms only
        ps = list(itertools.combinations(g["forms"], 2)); rnd.shuffle(ps); ps = ps[:MAX_POS_PER_GROUP]
        for v in g["all"][len(g["forms"]):]:
            ps += [(v, f) for f in rnd.sample(g["forms"], min(2, len(g["forms"])))]
        for (ta, a), (tb, b) in ps:
            pos.append(dict(a=a, b=b, label=1, category=category(ta, a, tb, b), group_a=g["id"], group_b=g["id"], family_a=g["family"], family_b=g["family"]))
    n_neg = int(len(pos) * NEG_PER_POS); n_hard = int(n_neg * HARD_SHARE)
    hard_pool = [(g1, g2) for f in split_fams if not f["loose"] for g1, g2 in itertools.combinations(f["groups"], 2)]
    def neg(g1, g2, cat):
        (ta, a), (tb, b) = rnd.choice(g1["all"]), rnd.choice(g2["all"])
        return dict(a=a, b=b, label=0, category=cat, group_a=g1["id"], group_b=g2["id"], family_a=g1["family"], family_b=g2["family"])
    seen, hard, easy = set(), [], []
    while len(hard) < n_hard and len(seen) < 50 * n_hard:
        p = neg(*rnd.choice(hard_pool), "hard_negative"); k = (light(p["a"]), light(p["b"]))
        if k not in seen: seen.add(k); hard.append(p)
    loose = {f["family"] for f in split_fams if f["loose"]}
    while len(easy) < n_neg - len(hard):
        g1, g2 = rnd.sample(groups, 2)
        if g1["family"] == g2["family"] and g1["family"] not in loose: continue
        p = neg(g1, g2, "easy_negative"); k = (light(p["a"]), light(p["b"]))
        if k not in seen: seen.add(k); easy.append(p)
    rows = pos + hard + easy; rnd.shuffle(rows)
    for i, r in enumerate(rows):
        if rnd.random() < 0.5: r["a"], r["b"], r["group_a"], r["group_b"], r["family_a"], r["family_b"] = r["b"], r["a"], r["group_b"], r["group_a"], r["family_b"], r["family_a"]
        r["id"] = f"{split}-{i + 1:05d}"; r["split"] = split
        r["verified"] = "claude-review"
    return rows


COLS = ["id", "split", "a", "b", "label", "category", "group_a", "group_b", "family_a", "family_b", "verified"]


def sha256(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def main():
    fams = parse(); errs, warns, _ = validate(fams)
    for w in warns: print("WARNING", w)
    n_groups = sum(len(f["groups"]) for f in fams)
    print(f"{len(fams)} families, {n_groups} groups, {sum(len(g['forms']) for f in fams for g in f['groups'])} written forms")
    if errs:
        print("\n".join("ERROR " + e for e in errs)); sys.exit(1)
    if "--check" in sys.argv: print("skill_groups.txt: ok"); return
    frozen = os.path.join(EVAL, "FROZEN.json")
    if os.path.exists(frozen): sys.exit("the test set is frozen (data/eval/FROZEN.json): rebuilding it is not allowed")
    rnd = random.Random(SEED)
    split_of = assign_splits(fams, rnd)
    summary = {}
    for split in ("train", "dev", "test"):
        rows = pairs_for([f for f in fams if split_of[f["family"]] == split], rnd, split)
        path = os.path.join(EVAL, f"{split}.tsv")
        with open(path, "w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, COLS, delimiter="\t", lineterminator="\n"); w.writeheader(); w.writerows(rows)
        cats = {}
        for r in rows: cats[r["category"]] = cats.get(r["category"], 0) + 1
        neg = sum(1 for r in rows if r["label"] == 0)
        summary[split] = dict(pairs=len(rows), positives=len(rows) - neg, negatives=neg, hard_share_of_negatives=round(cats.get("hard_negative", 0) / max(1, neg), 3),
                              families=sorted(f for f, s in split_of.items() if s == split), groups=sum(len(f["groups"]) for f in fams if split_of[f["family"]] == split),
                              categories=cats, sha256=sha256(path))
        print(f"{split:5s}: {len(rows)} pairs ({len(rows) - neg} same, {neg} different; hard {summary[split]['hard_share_of_negatives']:.0%} of negatives), "
              f"{summary[split]['groups']} groups in {len(summary[split]['families'])} families; {cats}")
    # leak check: no normalized form in two splits
    seen = {}
    for split in ("train", "dev", "test"):
        for r in csv.DictReader(open(os.path.join(EVAL, f"{split}.tsv"), encoding="utf-8"), delimiter="\t"):
            for t in (r["a"], r["b"]):
                k = light(t)
                assert seen.setdefault(k, split) == split, f"leak: {t!r} in {seen[k]} and {split}"
    print("leak check: no form in two splits")
    json.dump(summary, open(os.path.join(EVAL, "splits.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    # 100 random TEST pairs for the human spot-check (Excel-friendly UTF-8 with BOM)
    test = list(csv.DictReader(open(os.path.join(EVAL, "test.tsv"), encoding="utf-8"), delimiter="\t"))
    sample = random.Random(SEED + 1).sample(test, 100)
    with open(os.path.join(EVAL, "spotcheck_100.csv"), "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "skill A", "skill B", "label (1 = same skill, 0 = different)", "category", "Pilipe: correct? (y/n)", "Pilipe: note"])
        for r in sample: w.writerow([r["id"], r["a"], r["b"], r["label"], r["category"], "", ""])
    print("wrote data/eval/spotcheck_100.csv")


if __name__ == "__main__": main()
