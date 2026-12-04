"""English names for every official academic unit in data/academic_units.csv (no network, reproducible).

Sources, in this order; an English name that is already set (NTHU's catalog, the MOE English-taught programme list) is
never changed, and nothing else in the file is touched (name_zh, unit codes, colleges' Chinese names, kinds, sources):

  1. official   data/sources/units_en/official/<moe_code>.csv   moe_code,unit_code,name_en,source_url,note
                The school's own English page names this exact unit. en_status = verified, en_source = the page.
  2. moe        none found: no MOE dataset pairs an English name with a unit code (the MOE English-taught programme
                list is already in the file as verified).
  3. team       --team <file>: Pilipe's filled "Crossroads_departments_by_university" sheet (.xlsx or .csv) with the
                columns moe_code (or 學校代碼), unit_code (or 系所代碼) and name_en (or English). en_status = team.
  4. translated everything still empty: composed from data/sources/units_en/glossary.tsv (one English rendering per
                Chinese field name, so the same field reads the same at every school) and the unit's type:
                  學系/系/科 -> Department of X      研究所 -> Graduate Institute of X
                  學士/碩士/博士學位學程 -> Bachelor's / Master's / Doctoral Program in X     學位學程 -> Degree Program in X
                  碩士在職專班 -> Executive Master's Program in X       國際… -> International …
                Names that do not follow a pattern are in full_names.tsv; a glossary value starting with "=" is a
                whole name, where "{L}" stands for the degree level of the unit ("Master's ", "Doctoral "...).
                en_status = translated.
  college_en: filled from colleges.tsv where empty.

Run: python scripts/build_unit_names.py [--team file] [--check]   (--check: report only, nothing written)
Writes data/academic_units.csv in place and data/units_en_report.md.
"""
import csv, collections, os, random, re, sys, unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "..", "data")
SRC = os.path.join(DATA, "sources", "units_en")
UNITS = os.path.join(DATA, "academic_units.csv")
REPORT = os.path.join(DATA, "units_en_report.md")
GLOSSARY_SRC = "Crossroads translation: data/sources/units_en/glossary.tsv"
NF = lambda x: unicodedata.normalize("NFKC", x or "")   # the MOE list has a few compatibility ideographs (e.g. 領); matching only

SUFFIX = [("碩士學位學程在職專班", "exec_master"), ("國際碩士在職專班", "intl_exec_master"), ("碩士在職專班", "exec_master"), ("在職專班", "exec"),
          ("國際博士學位學程", "intl_phd_prog"), ("國際碩士學位學程", "intl_master_prog"), ("國際學士學位學程", "intl_bach_prog"),
          ("博士學位學程", "phd_prog"), ("碩士學位學程", "master_prog"), ("學士學位學程", "bach_prog"), ("學位學程", "prog"),
          ("碩士學程", "master_prog"), ("博士學程", "phd_prog"), ("學士學程", "bach_prog"), ("學程", "prog"),
          ("研究所", "inst"), ("系", "dept"), ("科", "dept"), ("學院", "college"), ("中心", "center")]
PATTERN = {"dept": "Department of {}", "inst": "Graduate Institute of {}", "bach_prog": "Bachelor's Program in {}",
           "master_prog": "Master's Program in {}", "phd_prog": "Doctoral Program in {}", "exec_master": "Executive Master's Program in {}",
           "prog": "Degree Program in {}", "intl_master_prog": "International Master's Program in {}",
           "intl_phd_prog": "International Doctoral Program in {}", "intl_bach_prog": "International Bachelor's Program in {}",
           "intl_exec_master": "International Executive Master's Program in {}"}
PAREN = {"台灣聯合大學系統": " (University System of Taiwan)", "IMBA": " (IMBA)", "EMBA": " (EMBA)", "MBA學位學程": " (MBA)",
         "建工校區": " (Chien Kung Campus)", "公費生": " (Government-Sponsored)", "外國學生專班": " (International Students)",
         "跨領域神經科學國際研究生博士學位學程": ""}   # a parenthesis that only repeats the name adds nothing
LEVEL = {"dept": "", "inst": "", "prog": "", "bach_prog": "Bachelor's ", "master_prog": "Master's ", "phd_prog": "Doctoral ",
         "exec_master": "Executive Master's ", "intl_master_prog": "International Master's ", "intl_phd_prog": "International Doctoral ",
         "intl_bach_prog": "International Bachelor's ", "intl_exec_master": "International Executive Master's "}
SMALL = {"of", "and", "in", "for", "the", "with", "to", "on", "a", "an", "at", "by"}
ACRONYMS = {"AI", "EMBA", "IMBA", "MBA", "EMPP", "STEM", "STEAM", "VR", "MICE", "LOHAS", "IT", "UNSW", "RMIT", "X", "PhD", "EiMBA", "IBP", "MS"}


def split(name):
    """name_zh -> (field stem, unit type, parenthesis). "(含碩士班)" style notes are dropped (they list sub-programmes)."""
    n, paren = name, ""
    m = re.match(r"^(.*?)[（(]([^()（）]*)[)）]\s*$", n)
    if m: n, paren = m.group(1), m.group(2)
    for s, k in SUFFIX:
        if n.endswith(s) and len(n) > len(s): return n[:-len(s)], k, paren
    return n, "other", paren


def tsv(path):
    with open(path, encoding="utf-8") as f:
        return {NF(a): b for a, b in (l.rstrip("\n").split("\t") for l in f if l.strip())}


def read_units():
    with open(UNITS, encoding="utf-8") as f:
        rows = list(csv.DictReader(f, delimiter="|"))
    return rows, list(rows[0].keys())


class Translator:
    def __init__(self, rows):
        self.g, self.full, self.col = tsv(os.path.join(SRC, "glossary.tsv")), tsv(os.path.join(SRC, "full_names.tsv")), tsv(os.path.join(SRC, "colleges.tsv"))
        stems = {NF(split(r["name_zh"])[0]) for r in rows}
        # "企業管理學" and "企業管理" are the same field: drop a trailing 學 when the shorter stem exists too (化學 stays 化學)
        self.norm = {s: (s[:-1] if s.endswith("學") and len(s) > 2 and s[:-1] in stems else s) for s in stems}

    def unit(self, zh):
        if NF(zh) in self.full: return self.full[NF(zh)]
        stem, kind, paren = split(zh)
        if kind in ("other", "college", "center", "exec"): return None
        g = self.g.get(self.norm.get(NF(stem), NF(stem)))
        if g is None: return None
        if g.startswith("="):   # a whole name; "{L}" takes the degree level ("Master's ", "Doctoral "...) from the unit's type
            name = g[1:].replace("{L}", LEVEL[kind])
            if kind in ("exec_master", "intl_exec_master"): name = name.replace(" (Executive)", "")   # already says Executive
            if kind == "phd_prog" and name.startswith("International Graduate Program"):
                name = "Taiwan " + name + " (Doctoral)"   # 國際研究生博士學位學程 = TIGP doctoral programmes
        else: name = PATTERN[kind].format(g)
        paren = NF(paren)
        if paren and not paren.startswith("含"):
            if paren not in PAREN: return None
            name += PAREN[paren]
        return name

    def college(self, zh): return self.col.get(NF(zh))


def read_official():
    out = {}
    d = os.path.join(SRC, "official")
    for fn in sorted(os.listdir(d)):
        if not fn.endswith(".csv"): continue
        with open(os.path.join(d, fn), encoding="utf-8") as f:
            for r in csv.DictReader(f):
                out[(r["moe_code"], r["unit_code"])] = (r["name_en"].strip(), r["source_url"].strip())
    return out


def read_team(path):
    """Pilipe's spreadsheet: any sheet/CSV with a school code, a unit code and an English name column."""
    if not path: return {}
    if path.endswith(".xlsx"):
        import openpyxl   # only needed for the .xlsx form; save as CSV if it is not installed
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        table = [[("" if c is None else str(c)).strip() for c in row] for ws in wb.worksheets for row in ws.iter_rows(values_only=True)]
    else:
        with open(path, encoding="utf-8-sig") as f: table = [[c.strip() for c in row] for row in csv.reader(f)]
    out, cols = {}, None
    for row in table:
        low = [c.lower() for c in row]
        if any(c in ("unit_code", "系所代碼") for c in low) and any("en" == c or "name_en" == c or "english" in c for c in low):
            cols = (next(i for i, c in enumerate(low) if c in ("moe_code", "學校代碼", "school_code")),
                    next(i for i, c in enumerate(low) if c in ("unit_code", "系所代碼")),
                    next(i for i, c in enumerate(low) if c in ("name_en", "en") or "english" in c)); continue
        if cols and len(row) > max(cols) and row[cols[1]] and row[cols[2]]:
            out[(row[cols[0]].zfill(4), row[cols[1]])] = row[cols[2]]
    return out


def style_problems(en):
    bad = []
    if re.search(r"\s{2,}|^\s|\s$", en): bad.append("spacing")
    for i, w in enumerate(re.findall(r"[A-Za-z][A-Za-z'’.\-]*", en)):
        if i and w in {x.capitalize() for x in SMALL}: bad.append("capitalised '" + w + "'")
        if w.isupper() and len(w) > 1 and w not in ACRONYMS: bad.append("ALL CAPS '" + w + "'")
    return bad


def main(team_path="", check=False):
    rows, fields = read_units()
    tr, official, team = Translator(rows), read_official(), read_team(team_path)
    per = collections.defaultdict(collections.Counter); src = collections.Counter(); missing = []
    for r in rows:
        key = (r["moe_code"], r["unit_code"])
        if r["name_en"]: how = "kept (" + (r["en_status"] or "set") + ")"   # never overwrite an existing name
        elif key in official:
            r["name_en"], r["en_source"] = official[key]; r["en_status"] = "verified"; how = "official"
        elif key in team:
            r["name_en"], r["en_status"], r["en_source"] = team[key], "team", "Team spreadsheet (Crossroads_departments_by_university)"; how = "team"
        else:
            en = tr.unit(r["name_zh"])
            if en: r["name_en"], r["en_status"], r["en_source"] = en, "translated", GLOSSARY_SRC; how = "translated"
            else: missing.append(r["name_zh"]); how = "missing"
        if not r["college_en"]: r["college_en"] = tr.college(r["college_zh"]) or ""
        per[r["moe_code"]][how] += 1; src[how] += 1
    unknown_official = [k for k in official if not any((r["moe_code"], r["unit_code"]) == k for r in rows)]
    if not check:
        with open(UNITS, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields, delimiter="|", lineterminator="\r\n"); w.writeheader(); w.writerows(rows)
        write_report(rows, per, src, missing, unknown_official, tr)
    return dict(sources=dict(src), missing=missing, unknown_official=unknown_official, schools=len(per))


def write_report(rows, per, src, missing, unknown_official, tr):
    inst = {}
    with open(os.path.join(DATA, "institutions_directory.csv"), encoding="utf-8") as f:
        for r in csv.DictReader(f, delimiter="|"): inst[r["moe_code"]] = r
    n = len(rows); with_en = sum(1 for r in rows if r["name_en"])
    # duplicates: same English name for different Chinese names within one school
    dup = collections.defaultdict(set)
    for r in rows: dup[(r["moe_code"], r["name_en"])].add(r["name_zh"])
    dups = [(k, sorted(v)) for k, v in dup.items() if len(v) > 1 and k[1]]
    style = [(r["moe_code"], r["name_en"], p) for r in rows for p in style_problems(r["name_en"])]
    # consistency: one glossary entry per Chinese field name (by construction); list field names whose translation varies
    # because a whole-name entry or an official name was used instead
    random.seed(20261204)
    trans = [r for r in rows if r["en_status"] == "translated"]
    schools = sorted({r["moe_code"] for r in trans}); random.shuffle(schools)
    sample = []
    for code in schools[:30]:
        pool = [r for r in trans if r["moe_code"] == code]; sample.append(random.choice(pool))
    rest = [r for r in trans if r not in sample]; random.shuffle(rest); sample += rest[:60 - len(sample)]
    L = ["# English names for academic units", "", "Generated by `scripts/build_unit_names.py`. Do not edit by hand.", "",
         "| | Units |", "|---|---:|", f"| Units in the MOE 114 list | {n} |", f"| With an English name | {with_en} ({with_en * 100 // n}%) |"]
    for k in ("kept (verified)", "official", "team", "translated", "missing"):
        L.append(f"| {k} | {src.get(k, 0)} |")
    L += ["", f"Duplicate English names within one school (different Chinese names): {len(dups)}",
          *[f"- {k[0]} {inst.get(k[0], {}).get('name_zh', '')}: {k[1]} ← {', '.join(v)}" for k, v in dups],
          f"", f"Capitalisation / ALL-CAPS / spacing problems: {len(style)}", *[f"- {a} {b}: {c}" for a, b, c in style],
          f"", f"Official rows that match no unit: {len(unknown_official)}", "",
          "## Per school", "", "| MOE | School | Units | Kept verified | Official | Team | Translated |", "|---|---|---:|---:|---:|---:|---:|"]
    for code in sorted(per):
        c = per[code]; L.append(f"| {code} | {inst.get(code, {}).get('name_zh', '')} | {sum(c.values())} | {c.get('kept (verified)', 0)} | {c.get('official', 0)} | {c.get('team', 0)} | {c.get('translated', 0)} |")
    L += ["", f"## Spot-check sample: 60 translated names from {len({r['moe_code'] for r in sample})} schools", "", "| MOE | School | 中文 | English |", "|---|---|---|---|"]
    for r in sorted(sample, key=lambda r: (r["moe_code"], r["unit_code"])):
        L.append(f"| {r['moe_code']} | {inst.get(r['moe_code'], {}).get('name_zh', '')} | {r['name_zh']} | {r['name_en']} |")
    with open(REPORT, "w", encoding="utf-8") as f: f.write("\n".join(L) + "\n")


if __name__ == "__main__":
    team = sys.argv[sys.argv.index("--team") + 1] if "--team" in sys.argv else ""
    print(main(team, check="--check" in sys.argv))
