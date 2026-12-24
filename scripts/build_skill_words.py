"""Build app/skill_words.json: other spellings of the same skill, from the reviewed groups in data/eval/.

    python scripts/build_skill_words.py [english_words.txt]

The optional file is any list of English words, one per line: words that are one typing slip away from a skill word are
stored as "not_typos", so "painting" is never read as a slip of "printing". Without it the stored list is kept.

One entry = {canonical name: [other forms]}. app/skills.py looks a written skill up here after its own short ALIASES list,
which always wins. A form that would point at two skills is left out, so a match is never a guess.
The groups are also the source of the test pairs in data/eval/: scores on those pairs say nothing about this list.
"""
import json, os, re, sys
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
from app import skills as SK


def groups():
    for name in ("skill_groups.txt", "train_groups_extra.txt"):
        for line in open(os.path.join(ROOT, "data", "eval", name), encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#"): yield [p.split("=", 1)[1].strip() for p in line.split(" | ")]


def build():
    owner, out, dropped = {}, {}, []
    known = SK._INDEX   # the hand-made list only
    for forms in groups():
        keys = [SK.plain_key(f) for f in forms]
        hand = {known[k] for k in keys if k in known}
        if len(hand) > 1: dropped.append(forms); continue   # the hand-made list calls these different skills
        canon = hand.pop() if hand else keys[0]
        for k in keys:
            if known.get(k) or k == canon: continue
            owner.setdefault(k, set()).add(canon)
        out.setdefault(canon, [])
    for k, cs in owner.items():
        if len(cs) == 1 and k not in out: out[next(iter(cs))].append(k)
        else: dropped.append([k, *sorted(cs)])
    return {c: sorted(v) for c, v in sorted(out.items())}, dropped


if __name__ == "__main__":
    words, dropped = build()
    path = os.path.join(ROOT, "app", "skill_words.json")
    real = json.load(open(path, encoding="utf-8")).get("not_typos", []) if os.path.exists(path) else []
    if len(sys.argv) > 1:
        english = [w for w in open(sys.argv[1], encoding="utf-8").read().split() if len(w) >= 4]
        parts = {w for forms in ([*words, *SK._INDEX], *words.values()) for f in forms if f.isascii() for w in f.split() if w.isalpha() and len(w) >= 4}
        near = {}
        for p in parts: near.setdefault(p[0], []).append(p)
        real = sorted(w for w in english if w not in parts and any(SK._slip(w, p) for p in near.get(w[0], [])))
        real += sorted(parts & set(english))
    json.dump(dict(skills=words, not_typos=real), open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=0)
    print(len(words), "skills,", sum(map(len, words.values())), "other forms,", len(dropped), "left out:", dropped[:12])
