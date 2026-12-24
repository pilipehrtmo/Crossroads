"""Skill names: one spelling per skill, in English and Traditional Chinese, and which skills are related but NOT equal.

Matching compares canonical names, so "UI設計", "ui design" and "UI Design" are one skill. An alias is added only when
the two words name the same skill. Related skills ("figma" and "ui design", "python" and "machine learning") are listed
separately: they are mentioned in explanations ("related: you have figma") but never counted as covering each other.
Keep this list short and reviewed by hand; a wrong alias silently merges different skills (java is not javascript).
"""
import functools
import re
import unicodedata

# canonical name -> other spellings of exactly the same skill
ALIASES = {
    "python": ["py", "python3", "python 3"],
    "javascript": ["js", "es6", "ecmascript"],
    "typescript": ["ts"],
    "react": ["react.js", "reactjs", "react js"],
    "node.js": ["nodejs", "node"],
    "c++": ["cpp"],
    "c#": ["csharp", "c sharp"],
    "go": ["golang"],
    "sql": ["sql database"],
    "html": [], "css": [],   # different skills (2026-11 review); "html/css" written together expands to both (EXPAND)
    "machine learning": ["ml", "機器學習"],
    "deep learning": ["dl", "深度學習"],
    "data analysis": ["資料分析", "數據分析", "data analytics", "data analyst"],
    "data visualization": ["資料視覺化", "數據視覺化", "data viz", "dataviz"],
    "statistics": ["統計", "統計學"],
    "ui design": ["ui", "ui設計", "使用者介面設計", "介面設計"],
    "ux design": ["ux", "ux設計", "使用者經驗設計", "使用者體驗設計"],
    "user research": ["使用者研究", "ux research"],
    "interviews": ["訪談", "user interviews", "interviewing"],
    "graphic design": ["平面設計", "視覺設計"],
    "illustration": ["插畫", "插圖"],
    "3d modeling": ["3d建模", "3d 建模", "3d modelling"],
    "video editing": ["影片剪輯", "剪輯", "影片編輯", "video editor", "video edit"],
    "photography": ["攝影"],
    "copywriting": ["文案", "文案撰寫"],
    "translation": ["翻譯"],
    "public speaking": ["演講", "公開演講"],
    "pitching": ["pitch", "簡報提案"],
    "marketing": ["行銷"],
    "social media management": ["social media", "社群媒體", "社群經營", "community management"],   # running accounts / a community
    "social media marketing": [],   # a different skill: marketing through social media (2026-11 review)
    "branding": ["品牌", "品牌設計"],
    "financial modeling": ["financial modelling", "財務模型", "財務建模"],
    "excel": ["microsoft excel", "ms excel"],
    "project management": ["專案管理"],
    "event planning": ["活動企劃", "活動規劃"],
    "research": ["研究"],
    "web development": ["網頁開發", "web dev"],
    "frontend": ["前端", "front-end", "front end", "frontend development", "front end development", "frontend developer"],
    "backend": ["後端", "back-end", "back end", "backend development", "back end development", "backend developer"],
    "embedded systems": ["嵌入式系統"],
    "chinese": ["中文", "mandarin", "華語"],
    "english": ["英文", "英語"],
    "japanese": ["日文", "日語"],
    # translations the MiniLM threshold (semantic.SYN_T) misses: added by hand, reviewed, 2026-11
    "cloud computing": ["雲端運算", "雲端計算"],
    "image processing": ["影像處理"],
    "blockchain": ["區塊鏈"],
    "network security": ["網路安全"],
    "iot development": ["物聯網開發"],
    "interior design": ["室內設計"],
}

# related but different: shown as a hint, never counted as coverage (both directions)
RELATED = [
    ("figma", "ui design"), ("ui design", "ux design"), ("ux design", "user research"), ("user research", "interviews"),
    ("python", "machine learning"), ("machine learning", "deep learning"), ("python", "data analysis"),
    ("data analysis", "data visualization"), ("data analysis", "statistics"), ("javascript", "typescript"),
    ("javascript", "react"), ("react", "frontend"), ("html", "frontend"), ("css", "frontend"), ("html", "css"), ("node.js", "backend"),
    ("graphic design", "illustration"), ("graphic design", "branding"), ("marketing", "social media marketing"), ("social media management", "social media marketing"),
    ("marketing", "copywriting"), ("financial modeling", "excel"), ("pitching", "public speaking"),
    ("photography", "video editing"), ("arduino", "embedded systems"), ("c", "embedded systems"),
]

SPLIT = re.compile(r"[,，、;；\n]+")


def _clean(t):
    t = unicodedata.normalize("NFKC", t or "").lower().strip(" .\t")   # full-width letters and spaces become normal ones
    return re.sub(r"\s+", " ", t)


_INDEX = {}
for _canon, _alts in ALIASES.items():
    _INDEX[_clean(_canon)] = _canon
    for _a in _alts: _INDEX[_clean(_a)] = _canon
_REL = {}
for _a, _b in RELATED:
    _REL.setdefault(_a, set()).add(_b); _REL.setdefault(_b, set()).add(_a)


_S2T = None


def _longest(text, table, single=None):
    out, i = [], 0
    while i < len(text):
        for n in (4, 3, 2):
            if text[i:i + n] in table: out.append(table[text[i:i + n]]); i += n; break
        else:
            out.append(single.get(text[i], text[i]) if single else text[i]); i += 1
    return "".join(out)


_TW_FORMS = str.maketrans("羣峯牀衆", "群峰床眾")   # the table's rare variants -> what people write in Taiwan


def s2t(text):
    """Simplified -> Traditional Chinese with Taiwan words (软件工程 -> 軟體工程), only for text that has at least one
    character never used in Traditional Chinese, so Taiwan text (干涉, 皇后, 程序正義) is never touched.
    Table: app/s2t.json, from OpenCC; longest phrase first, then per character; 台 stays 台."""
    global _S2T
    if _S2T is None:
        import json, os
        d = json.load(open(os.path.join(os.path.dirname(__file__), "s2t.json"), encoding="utf-8"))
        _S2T = (d["chars"], set(d["pure"]) - set("群峰床"), d["phrases"], d["tw"])   # 群, 峰, 床 are the normal Taiwan forms
    chars, pure, phrases, tw = _S2T
    if not any(c in pure for c in text): return text
    return _longest(_longest(text, phrases, chars), tw).translate(_TW_FORMS)


_KEEP_SUFFIX = {"soft", "hard", "people", "life", "social", "basic", "core", "technical", "transferable", "interpersonal", "language"}   # "soft skills" is a name
_SUFFIX = re.compile(r"(?:\s+skills?|\s+abilit(?:y|ies)|能力|技能|技巧)$")


def plain_key(tag):
    """Cleaned, Simplified -> Traditional, '-'/'_' as spaces, a trailing "skills" / "能力" / "技能" / "技巧" dropped."""
    t = re.sub(r"[\s_\-\u2013\u2014]+", " ", s2t(_clean(tag)).replace("臺", "台")).strip(" .,;:")
    k = _SUFFIX.sub("", t).strip()
    return k if len(k) >= 2 and k not in _KEEP_SUFFIX else t


@functools.lru_cache(maxsize=16384)   # a pure function of the string; the board calls it for every seat on every page
def key(tag):
    """Matching key: plain_key, then the canonical name if that is a known form of a skill (or one typing slip away from
    one). So 機器學習能力, 机器学习 and Machine-Learning skills share a key. Never displayed for an unknown skill."""
    k = plain_key(tag)
    return _FORMS.get(k) or _shape(k) or _loose(k) or _typo(k) or _words(k) or k


_TOOL_TAIL = re.compile(r"(?:\s+(?:programming|programing|programmer|coding|code|scripting|development|developer|dev|language|framework|library|software|app|tool|tools|design|editing|containers?|3d)|\s*(?:程式語言|程式設計|程式開發|程式|開發|語言|軟體))$")
_TOOL_HEAD = re.compile(r"^(?:adobe|microsoft|ms|autodesk|google|apache)\s+")
_LANG_TAIL = re.compile(r"(?:\s+(?:speaking|speaker|language|conversation|fluency)|\s*(?:口說|會話))$")
_LANG_HEAD = re.compile(r"^(?:fluent|native|speaking|spoken)\s+(?:in\s+)?")


def _shape(k):
    """Known skills written in a longer way: "matlab programming", "adobe illustrator", "fluent english", "song writing".
    Extra words are dropped only around a named tool or a spoken language, never around a general word ("game design")."""
    for cut, ok in (((_TOOL_HEAD, _TOOL_TAIL), _TOOLS), ((_LANG_HEAD, _LANG_TAIL), _LANGS)):
        h = cut[0].sub("", k).strip()
        for v in (h, cut[1].sub("", k).strip(), cut[1].sub("", h).strip()):
            if v and v != k and _FORMS.get(v) in ok: return _FORMS[v]
    if k.isascii():
        c = _JOINED.get(k.replace(" ", ""), ())
        if len(c) == 1: return next(iter(c))
    return None


_FILLER = re.compile(r"^(?:(?:very |really |pretty )?good (?:at|in|with)|great at|(?:experienced?|proficient|proficiency|fluency|knowledgeable|skilled|competent) (?:in|with|at|of)|"
                     r"(?:knowledge|understanding|mastery) of|familiar with|(?:able|ability) to(?: use)?|can use|know(?:s|ing)?(?: how to)?(?: use)?|expert (?:in|at)|"
                     r"passionate about|bisa|jago|mahir|pandai|menguasai)\s+|^(?:我會|擅長|精通|熟悉|熟練|會|懂|使用)\s*")
_FILLER_TAIL = re.compile(r"\s*(?:experience|knowledge|proficiency|expertise|stuff|相關經驗|經驗|專長)$")
_LEVEL = re.compile(r"basic|begin|element|entry|learn|little|初|基礎|入門|學習中|[abc][12]\b|n[1-5]\b|dasar|pemula")


def _loose(k):
    """A known skill inside a small phrase: "good at python", "擅長攝影", "java experience", "python (pandas)", "presentations".
    Only when what is left is exactly a known form. A stated beginner level ("chinese (basic)") is never dropped."""
    m = re.fullmatch(r"(.+?)\s*[(\[].*[)\]]", k)
    if m and not _LEVEL.search(k):
        b = m.group(1); r = _FORMS.get(b)
        if r in _TOOLS or r in _LANGS: return r
    h = _FILLER.sub("", k)
    for v in (h, _FILLER_TAIL.sub("", k), _FILLER_TAIL.sub("", h)):
        if v and v != k and len(v) >= 2:
            r = _FORMS.get(v) or _shape(v)
            if r: return r
    if k.isascii() and len(k) >= 6 and k.endswith("s") and not k.endswith("ss"):
        r = _FORMS.get(k[:-1])
        return None if r in _TOOLS else r   # "canvas" is not canva
    return None


# Reviewed other spellings (scripts/build_skill_words.py). The hand-made ALIASES above always win.
def _load_words():
    import json, os
    p = os.path.join(os.path.dirname(__file__), "skill_words.json")
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}
_FILE = _load_words()
_WORDS, _REAL = _FILE.get("skills", {}), set(_FILE.get("not_typos", []))   # not_typos: real English words one slip away from a skill word
_FORMS = dict(_INDEX)   # every known form, for key() only: what a person wrote is still shown as written
for _canon, _alts in _WORDS.items():
    for _a in (_canon, *_alts): _FORMS.setdefault(_a, _canon)
_TOOLS, _LANGS = set(_FILE.get("tools", [])), set(_FILE.get("languages", []))
_JOINED = {}   # "wordpress" / "word press", "songwriting" / "song writing": the same letters without spaces
for _f, _c in _FORMS.items():
    if _f.isascii() and len(_f.replace(" ", "")) >= 7 and len(_f.split()[0]) >= 3: _JOINED.setdefault(_f.replace(" ", ""), set()).add(_c)
KNOWN = set(ALIASES) | set(_WORDS)   # reviewed skills: two different names in here are two different skills


# Typing slips: "pyhton", "javascrip". Only one slip, only in long enough Latin words, only when exactly one known skill
# fits; two neighbouring letters swapped is allowed from 6 letters, a missing, extra or wrong letter from 8.
_SLIP_FORMS = [f for f in _FORMS if f.isascii() and len(f) >= 6 and not re.search(r"[^a-z ]", f)]


def _slip(a, b):
    """'swap' | 'edit' when a and b differ by exactly one typing slip, else None."""
    if abs(len(a) - len(b)) > 1 or not a or not b or a[0] != b[0]: return None
    i = next((n for n in range(min(len(a), len(b))) if a[n] != b[n]), min(len(a), len(b)))
    if len(a) == len(b):
        if a[i:i + 2] == b[i:i + 2][::-1] and a[i + 2:] == b[i + 2:]: return "swap"
        return "edit" if a[i + 1:] == b[i + 1:] else None
    s, l = sorted((a, b), key=len)
    return "edit" if s[i:] == l[i + 1:] else None


def _one_s(k): return " ".join(w[:-1] if len(w) >= 6 and w.endswith("s") and not w.endswith("ss") else w for w in k.split())
_NO_S = {}   # "physic laboratory", "principle of management": the same words with or without a final s; never for tool names
for _f, _c in _FORMS.items():
    if _f.isascii() and _c not in _TOOLS: _NO_S.setdefault(_one_s(_f), set()).add(_c)


@functools.lru_cache(maxsize=8192)
def _typo(k):
    if len(k) < 6 or not re.fullmatch(r"[a-z ]+", k): return None
    c = _NO_S.get(_one_s(k), ())
    if len(c) == 1: return next(iter(c))
    hits = {}
    for f in _SLIP_FORMS:
        s = _slip(k, f)
        if s and len(k.split()) < 3 and (set(k.split()) - set(f.split())) & _REAL: continue   # "painting" is a word, not a slip of "printing"
        if s == "edit" and any(len(w) == 1 for w in set(k.split()) ^ set(f.split())): continue   # objective j is not objective c
        if s == "swap" or (s == "edit" and min(len(k), len(f)) >= 8): hits.setdefault(s, set()).add(_FORMS[f])
    best = hits.get("swap") or hits.get("edit") or set()
    return next(iter(best)) if len(best) == 1 else None


def _far(a, b):
    """Typing slips between two words (a swap of neighbours is one), counted up to 3."""
    if abs(len(a) - len(b)) > 2: return 3
    p2, p = None, list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        c = [i]
        for j in range(1, len(b) + 1):
            v = min(p[j] + 1, c[j - 1] + 1, p[j - 1] + (a[i - 1] != b[j - 1]))
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]: v = min(v, p2[j - 2] + 1)
            c.append(v)
        if min(c) > 2: return 3
        p2, p = p, c
    return p[-1]


_VOCAB = {}   # every word (5+ letters) inside a known form, by first letter
for _w in {w for f in _FORMS if f.isascii() for w in f.split() if len(w) >= 5 and w.isalpha()}: _VOCAB.setdefault(_w[0], []).append(_w)
_ALL_WORDS = {w for f in _FORMS for w in f.split()}


@functools.lru_cache(maxsize=8192)
def _word(w):
    """The skill word that `w` is a misspelling of, or None. Never for a real English word or the name of another real tool or
    library (not_typos). One slip from 5 letters, two from 9 (first letter right); None when two words fit equally well."""
    if len(w) < 4 or not (w.isascii() and w.isalpha()) or w in _REAL: return None
    best, names = 3, set()
    for v in _VOCAB.get(w[0], []):
        d = _far(w, v)
        if d <= (2 if min(len(w), len(v)) >= 9 else 1) and d <= best: names = {v} if d < best else names | {v}; best = d
    return next(iter(names)) if len(names) == 1 else (None if len({_FORMS.get(n, n) for n in names}) != 1 else sorted(names)[0])


_MISSPELT = {w: r for r, ws in {"video": "vedio vidio vidoe viedo vdeo", "graphic": "grafic grafik grapic graphik grahpic", "design": "desing dezign disign desgin deisgn dsign",
                                "photo": "poto fhoto", "public": "publik pubic pulic", "digital": "digitl digtal", "web": "wab", "social": "sosial soical",
                                "music": "musik", "speaking": "speking", "game": "gmae", "writing": "writting writeing", "programming": "programing progamming programmming", "modeling": "modeing", "management": "managment mangement"}.items() for w in ws.split()}


def _words(k):
    """Every misspelled word in a phrase put right ("machne lerning"), then looked up again."""
    ws = [_MISSPELT.get(w, w) for w in k.split()]
    if not ws or len(ws) > 5: return None
    fixed = " ".join(w if w in _ALL_WORDS else (_word(w) or w) for w in ws)
    return None if fixed == k else (_FORMS.get(fixed) or _shape(fixed) or _loose(fixed))


@functools.lru_cache(maxsize=16384)   # pure; the board normalizes the same strings on every page
def normalize(tag):
    """One canonical spelling for a skill; unknown skills keep their cleaned spelling."""
    t = _clean(tag)
    return _INDEX.get(t, t)


EXPAND = {_clean(k): v for k, v in {   # one written entry that names several skills
    "html/css": ["html", "css"], "html css": ["html", "css"], "html and css": ["html", "css"], "html & css": ["html", "css"],
    "html+css": ["html", "css"], "html、css": ["html", "css"],
    **{w: ["ui design", "ux design"] for w in ("ui/ux", "ui/ux design", "ui/ux設計", "uiux", "uiux design", "ui ux", "ui ux design", "ui & ux", "ui & ux design", "ui and ux design", "ui/ux designer", "ui ux designer", "uiux designer", "ux/ui", "ux/ui design", "ux/ui designer", "ux ui", "ux ui design", "desain ui/ux", "ui/ux設計師")}}.items()}


def tags(text):
    """Canonical skills from a comma list (English or Chinese commas), duplicates removed, order kept."""
    return list(_tags(text or ""))   # a fresh list: callers may change it without touching the cache


@functools.lru_cache(maxsize=8192)
def _tags(text):
    out = []
    for part in SPLIT.split(text):
        c = _clean(part)
        for t in EXPAND.get(c) or [normalize(c)]:
            if t and t not in out: out.append(t)
    return tuple(out)


def related(a, b):
    """True when two canonical skills are related but different."""
    return b in _REL.get(a, set())


def related_to(skill, have):
    """Skills in `have` that are related to `skill` (never equal to it)."""
    return sorted(h for h in have if related(skill, h))
