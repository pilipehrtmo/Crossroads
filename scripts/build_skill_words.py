"""Build app/skill_words.json: other spellings of the same skill, from the reviewed groups in data/eval/
and data/skill_words_extra.txt.

    python scripts/build_skill_words.py [english_words.txt [tool_names.txt]]

The optional file is any list of English words, one per line: words that are one typing slip away from a skill word are
stored as "not_typos", so "painting" is never read as a slip of "printing". The second one is the same for names of real
tools and libraries (made from the top PyPI and npm packages and Simple Icons). Without them the stored list is kept.

One entry = {canonical name: [other forms]}. app/skills.py looks a written skill up here after its own short ALIASES list,
which always wins. A form that would point at two skills is left out, so a match is never a guess.
The groups are also the source of the test pairs in data/eval/: scores on those pairs say nothing about this list.
"""
import json, os, re, sys
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
from app import skills as SK


TOOLS = {"prog_core", "prog_more", "web_frameworks_js", "web_frameworks_other", "ml_libs", "data_tools", "databases", "dev_tools", "design_tools",
         "three_d_tools", "av_tools", "music_tools"}   # families of named tools and languages: "matlab programming" is matlab
TOOL_NAMES = {"flutter", "react native", "html", "css", "arduino", "raspberry pi", "unity", "unreal engine", "docker", "kubernetes", "linux", "solidity", "labview", "ansys", "solidworks",
              "autocad", "latex", "powerpoint", "microsoft word", "wordpress", "verilog", "vhdl", "ros"}
LANGS = {"languages_east_asia", "languages_other"}   # spoken languages: "fluent english", "japanese language"
NOT_TOOLS = {"database design", "database management", "database indexing", "query optimization", "regular expressions", "command line", "vector databases"}


TWO_MEANINGS = {"pr"}   # Premiere Pro or public relations: never merged


def family(names):
    """Canonical names of the skills in these families."""
    out, fam = set(), ""
    for f in ("skill_groups.txt", "train_groups_extra.txt"):
        for line in open(os.path.join(ROOT, "data", "eval", f), encoding="utf-8"):
            line = line.strip()
            if line.startswith("## "): fam = line[3:].split(" (")[0]
            elif line and line[0] != "#" and fam in names: out.add(SK.plain_key(line.split(" | ")[0].split("=", 1)[1].strip()))
    return out


def groups():
    for name in ("skill_groups.txt", "train_groups_extra.txt"):
        for line in open(os.path.join(ROOT, "data", "eval", name), encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#"): yield [p.split("=", 1)[1].strip() for p in line.split(" | ")]


def extra():
    for line in open(os.path.join(ROOT, "data", "skill_words_extra.txt"), encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#"): yield [p.strip() for p in line.split(" | ")]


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
    first = {k: next(iter(c)) for k, c in owner.items() if len(c) == 1}
    for forms in extra():
        keys = [SK.plain_key(f) for f in forms]
        canon = known.get(keys[0]) or first.get(keys[0]) or keys[0]
        out.setdefault(canon, [])
        for k in keys[1:]:
            if k == canon or known.get(k) == canon: continue
            if k in known or k in out: dropped.append([k, known.get(k) or k, canon]); continue   # already another skill
            owner.setdefault(k, set()).add(canon)
    for k, cs in owner.items():
        if len(cs) == 1 and k not in out and k not in TWO_MEANINGS: out[next(iter(cs))].append(k)
        else: dropped.append([k, *sorted(cs)])
    return {c: sorted(v) for c, v in sorted(out.items())}, dropped


UPPER = set("sql html css php sas spss vba aws gis bim cpr cfa etl fpga gin hvac ifrs jax jmp knime nlp nmr nft obs pcb pcr plc seo sem tcp/ip esg crm mlops vhdl 2d 3d ui ux ai ic ros dbt iot cnc ar vr".split())
CASED = {"javascript": "JavaScript", "typescript": "TypeScript", "github": "GitHub", "gitlab": "GitLab", "powerpoint": "PowerPoint", "latex": "LaTeX", "matlab": "MATLAB", "pytorch": "PyTorch", "tensorflow": "TensorFlow",
         "opencv": "OpenCV", "numpy": "NumPy", "wordpress": "WordPress", "postgresql": "PostgreSQL", "mysql": "MySQL", "mongodb": "MongoDB", "sqlite": "SQLite", "fastapi": "FastAPI", "autocad": "AutoCAD", "solidworks": "SolidWorks",
         "labview": "LabVIEW", "chatgpt": "ChatGPT", "capcut": "CapCut", "ios development": "iOS development", "devops": "DevOps", "indesign": "InDesign", "sketchup": "SketchUp", "youtube content creation": "YouTube content creation",
         "tiktok content creation": "TikTok content creation", "davinci resolve": "DaVinci Resolve", "scikit learn": "scikit-learn", "pandas": "pandas", "jquery": "jQuery", "node.js": "Node.js", "next.js": "Next.js", "net": ".NET", "pycharm": "PyCharm", "statsmodels": "statsmodels", "intellij idea": "IntelliJ IDEA", "vs code": "VS Code", "graphql": "GraphQL", "xgboost": "XGBoost", "lightgbm": "LightGBM", "catboost": "CatBoost", "ci/cd": "CI/CD", "a/b testing": "A/B testing", "langchain": "LangChain", "bigquery": "BigQuery", "asp.net": "ASP.NET", "webgl": "WebGL", "llama.cpp": "llama.cpp", "spacy": "spaCy", "scikit-learn": "scikit-learn", "zbrush": "ZBrush", "eviews": "EViews", "onenote": "OneNote", "endnote": "EndNote", "dynamodb": "DynamoDB", "mariadb": "MariaDB", "nosql": "NoSQL", "fintech": "FinTech"}


def write_names(index):
    """app/static/skill-names.json: [name to show, matching forms...] per skill, for the suggestions while typing."""
    from app import validate as V
    tools = json.load(open(os.path.join(ROOT, "app", "skill_words.json"), encoding="utf-8"))
    named = set(tools["tools"]) | set(tools["languages"])
    def show(c):
        if c in CASED: return CASED[c]
        if c in V.CANON_BY_KEY: return V.CANON_BY_KEY[c]
        w = [x.upper() if x in UPPER else x.capitalize() if c in named else x for x in c.split()]
        return " ".join([w[0][:1].upper() + w[0][1:], *w[1:]])
    forms = {}
    for f, c in index.items(): forms.setdefault(c, set()).add(f)
    out = [[show(c), *sorted(forms.get(c, set()) | {c}, key=lambda f: (f != c, f))] for c in sorted(set(index.values()))]
    json.dump(out, open(os.path.join(ROOT, "app", "static", "skill-names.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    words, dropped = build()
    path = os.path.join(ROOT, "app", "skill_words.json")
    real = json.load(open(path, encoding="utf-8")).get("not_typos", []) if os.path.exists(path) else []
    if len(sys.argv) > 1:
        english = [w for w in open(sys.argv[1], encoding="utf-8").read().split() if len(w) >= 4]
        parts = {w for forms in ([*words, *SK._INDEX], *words.values()) for f in forms if f.isascii() for w in f.split() if w.isalpha() and len(w) >= 4}
        near = {}
        for p in parts: near.setdefault(p[0], []).append(p)
        tools = open(os.path.join(ROOT, "data", "real_tools.txt"), encoding="utf-8").read().split() + (open(sys.argv[2], encoding="utf-8").read().split() if len(sys.argv) > 2 else [])   # real product names, not misspellings
        real = sorted({w for w in [*english, *tools] if w not in parts and any(SK._slip(w, p) or (len(w) >= 9 and len(p) >= 9 and SK._far(w, p) <= 2) for p in near.get(w[0], []))})
        real += sorted(parts & set(english))
    index = {**{f: c for c, v in words.items() for f in (c, *v)}, **SK._INDEX}
    tools = sorted({index.get(t, t) for t in (family(TOOLS) | TOOL_NAMES) - NOT_TOOLS}); langs = sorted({index.get(t, t) for t in family(LANGS)})
    json.dump(dict(skills=words, tools=tools, languages=langs, not_typos=real), open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=0)
    write_names(index)
    print(len(words), "skills,", sum(map(len, words.values())), "other forms,", len(dropped), "left out:", dropped)
