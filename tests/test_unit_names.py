"""English names for every official academic unit: the data (100%, sourced, consistent), the picker, profiles in both
languages, and the versioned start-up step that brings the names to a database whose department table is already filled."""
import csv, collections, json, os, re, shutil, subprocess
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select
from app.main import app
from app.db import engine, init_db
from app import academics as AC, config, storage
from app.models import (User, Institution, InstitutionDomain, StudentIdRule, Affiliation, AcademicUnit, StudentVerification,
                        VerificationEvent, Invitation, Block, Report, Application, Role, Project, DataVersion)
from tests.test_academics import signup

ROOT = os.path.join(os.path.dirname(__file__), "..")


@pytest.fixture()
def db(tmp_path, monkeypatch):
    init_db()
    from app.main import HITS; HITS.clear()
    storage.set_verify_backend(storage.LocalStorage(str(tmp_path / "v")))
    monkeypatch.setattr(config, "MULTI_SCHOOL", True)
    with Session(engine) as s:
        for t in (VerificationEvent, StudentVerification, Invitation, Block, Report, Application, Role, Project, Affiliation,
                  StudentIdRule, InstitutionDomain, AcademicUnit, Institution, User, DataVersion):
            for row in s.exec(select(t)).all(): s.delete(row)
        s.commit()
        AC.do_import(s, apply=True); AC.do_names(s, apply=True); AC.do_units(s, apply=True); AC.forget_ident()
        yield s
    storage.set_verify_backend(None)


def inst(s, moe): return s.exec(select(Institution).where(Institution.moe_code == moe)).first()


def unit(s, moe, zh):
    return s.exec(select(AcademicUnit).where(AcademicUnit.institution_id == inst(s, moe).id, AcademicUnit.name_zh == zh)).first()


def production_like(s):
    """A database filled before this release: Chinese names only, except the verified ones (NTHU catalog, MOE list)."""
    for u in s.exec(select(AcademicUnit)).all():
        if u.en_status != "verified" or u.en_source.startswith("https://www.ntu.edu.tw") or u.en_source.startswith("https://www.ncu.edu.tw"):
            u.name_en, u.en_status, u.en_source = "", "", ""
        u.college_en = ""; s.add(u)
    for v in s.exec(select(DataVersion)).all(): s.delete(v)
    s.commit(); AC.forget_ident()


# ---------- the data ----------
def rows(): return AC._read_pipe(AC.UNITS_CSV)


def test_every_unit_has_a_sourced_english_name():
    r = rows()
    assert len(r) == 3585 and all(x["name_en"] and x["en_source"] for x in r)
    assert {x["en_status"] for x in r} <= {"verified", "team", "translated"}
    assert all(x["college_en"] for x in r)
    # official names carry the school page they came from; translations point at the glossary
    for x in r:
        if x["en_status"] == "verified": assert x["en_source"].startswith("http")
        if x["en_status"] == "translated": assert "glossary.tsv" in x["en_source"]


def test_existing_verified_names_unchanged_and_chinese_untouched():
    """Against the file as it was at 8be5492 (git), when git is available: no verified name, Chinese name, code or
    college changed."""
    if not shutil.which("git"): pytest.skip("git not available")
    try: old = subprocess.run(["git", "show", "8be5492:data/academic_units.csv"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    except Exception: pytest.skip("commit 8be5492 not in this checkout")
    before = {(x["moe_code"], x["unit_code"]): x for x in csv.DictReader(old.splitlines(), delimiter="|")}
    after = {(x["moe_code"], x["unit_code"]): x for x in rows()}
    assert before.keys() == after.keys()
    for k, b in before.items():
        a = after[k]
        assert (a["name_zh"], a["college_zh"], a["kind"], a["source"], a["source_year"]) == (b["name_zh"], b["college_zh"], b["kind"], b["source"], b["source_year"])
        if b["name_en"]: assert (a["name_en"], a["en_status"], a["en_source"]) == (b["name_en"], b["en_status"], b["en_source"])


def test_no_duplicate_english_names_within_a_school():
    seen = collections.defaultdict(set)
    for x in rows(): seen[(x["moe_code"], x["name_en"])].add(x["name_zh"])
    assert not [k for k, v in seen.items() if len(v) > 1]


def test_style_no_all_caps_and_small_words_lower_case():
    import importlib.util
    spec = importlib.util.spec_from_file_location("bun", os.path.join(ROOT, "scripts", "build_unit_names.py"))
    bun = importlib.util.module_from_spec(spec); spec.loader.exec_module(bun)
    assert [(x["name_en"], bun.style_problems(x["name_en"])) for x in rows() if bun.style_problems(x["name_en"])] == []
    assert all(not re.search(r"[㐀-鿿]", x["name_en"]) for x in rows())          # no Chinese left in an English name


def test_same_field_same_english_everywhere():
    """資訊工程學系 reads the same at every school that has no official name of its own."""
    by = collections.defaultdict(set)
    for x in rows():
        if x["en_status"] == "translated": by[x["name_zh"]].add(x["name_en"])
    assert all(len(v) == 1 for v in by.values())
    assert by["資訊工程學系"] == {"Department of Computer Science and Information Engineering"}
    assert by["企業管理學系"] == {"Department of Business Administration"} and by["電機工程學系"] == {"Department of Electrical Engineering"}


def test_rebuild_is_idempotent():
    import importlib.util
    spec = importlib.util.spec_from_file_location("bun", os.path.join(ROOT, "scripts", "build_unit_names.py"))
    bun = importlib.util.module_from_spec(spec); spec.loader.exec_module(bun)
    out = bun.main(check=True)                                                    # report only
    assert out["missing"] == [] and set(out["sources"]) <= {"kept (verified)", "kept (translated)", "kept (team)"}


# ---------- the start-up step ----------
def snapshot(s):
    return ({(u.id, u.name_zh, u.unit_code, u.institution_id, u.college_zh, u.kind, u.active) for u in s.exec(select(AcademicUnit)).all()},
            {(a.id, a.user_id, a.institution_id, a.unit_key, a.unit_text, a.current) for a in s.exec(select(Affiliation)).all()})


def test_refresh_fills_empty_only_and_never_overwrites_verified(db):
    production_like(db)
    hand = unit(db, "0005", "資訊工程學系"); hand.name_en, hand.en_status, hand.en_source = "Hand-checked name", "verified", "https://example.edu.tw/en"
    db.add(hand); db.commit()
    nthu_cs = unit(db, "0002", "資訊工程學系"); assert nthu_cs.name_en == "Department of Computer Science"
    signup(TestClient(app), email="y@ncku.edu.tw", student_id="E14000002", institution="0005", unit_key="moe:" + unit(db, "0005", "電機工程學系").unit_code, vmode="skip")
    before = snapshot(db)
    r = AC.refresh_units(db)
    assert r["version"] == AC.UNITS_EN_VERSION and r["filled_en"] > 3000 and r["by_status"]["translated"] > 3000 and r["by_status"]["verified"] == 155
    db.expire_all()
    assert unit(db, "0005", "資訊工程學系").name_en == "Hand-checked name"                  # verified name kept
    assert unit(db, "0002", "資訊工程學系").name_en == "Department of Computer Science"     # NTHU catalog name kept
    ee = unit(db, "0005", "電機工程學系"); assert (ee.name_en, ee.en_status) == ("Department of Electrical Engineering", "translated")
    ntu = unit(db, "0003", "資訊工程學系"); assert (ntu.en_status, ntu.en_source) == ("verified", "https://www.ntu.edu.tw/english/academics/academics_list.html")
    assert ee.college_en == "College of Electrical Engineering and Computer Science"
    assert snapshot(db) == before                                                          # nothing added, renamed, moved; affiliations untouched
    assert db.get(DataVersion, AC.UNITS_EN_KEY).version == AC.UNITS_EN_VERSION


def test_refresh_runs_once_per_version_and_does_nothing_on_second_start(db, monkeypatch):
    production_like(db)
    assert AC.refresh_units(db)["filled_en"] > 0
    names = {(u.id, u.name_en, u.en_status, u.college_en) for u in db.exec(select(AcademicUnit)).all()}
    at = db.get(DataVersion, AC.UNITS_EN_KEY).applied_at
    assert AC.refresh_units(db) is None                                                    # second start: nothing
    assert {(u.id, u.name_en, u.en_status, u.college_en) for u in db.exec(select(AcademicUnit)).all()} == names
    assert db.get(DataVersion, AC.UNITS_EN_KEY).applied_at == at
    monkeypatch.setattr(AC, "UNITS_EN_VERSION", "units-en-test-2")                       # a new data version runs once more
    r = AC.refresh_units(db); assert r["filled_en"] == 0 and r["previous"] != "units-en-test-2"
    assert AC.refresh_units(db) is None


def test_refresh_never_adds_units_and_skips_empty_table(db):
    production_like(db)
    gone = unit(db, "0005", "歷史學系"); code = gone.unit_code; db.delete(gone); db.commit()
    AC.refresh_units(db)
    assert not db.exec(select(AcademicUnit).where(AcademicUnit.unit_code == code, AcademicUnit.institution_id == inst(db, "0005").id)).first()
    for u in db.exec(select(AcademicUnit)).all(): db.delete(u)
    for v in db.exec(select(DataVersion)).all(): db.delete(v)
    db.commit()
    assert AC.refresh_units(db) is None and db.get(DataVersion, AC.UNITS_EN_KEY) is None   # bootstrap's job, not this step's


def test_dry_run_writes_nothing(db):
    production_like(db)
    r = AC.refresh_units(db, apply=False)
    assert r["applied"] is False and r["filled_en"] > 3000
    db.expire_all()
    assert unit(db, "0005", "電機工程學系").name_en == "" and db.get(DataVersion, AC.UNITS_EN_KEY) is None


def test_bootstrap_then_refresh_on_a_fresh_database(db):
    for u in db.exec(select(AcademicUnit)).all(): db.delete(u)
    db.commit()
    assert AC.bootstrap(db)["units_added"] == 3585
    r = AC.refresh_units(db); assert r["filled_en"] == 0                                  # names came with the units
    assert AC.refresh_units(db) is None


# ---------- picker, search and profiles ----------
def test_picker_api_gives_english_and_chinese_with_translation_flag(db):
    j = TestClient(app).get("/api/units/0005").json()["units"]
    assert j and all(u["zh"] and u["en"] for u in j)
    cs = next(u for u in j if u["zh"] == "資訊工程學系")
    assert cs["en"] == "Department of Computer Science and Information Engineering" and cs["tr"] is True and cs["col_en"]
    ntu = TestClient(app).get("/api/units/0003").json()["units"]
    assert next(u for u in ntu if u["zh"] == "資訊工程學系")["tr"] is False                 # NTU's own English name


def test_needs_review_names_stay_hidden(db):
    u = unit(db, "0005", "歷史學系"); u.en_status = "needs_review"; db.add(u); db.commit()
    j = TestClient(app).get("/api/units/0005").json()["units"]
    assert next(x for x in j if x["zh"] == "歷史學系")["en"] == ""


def test_profile_shows_english_in_english_and_chinese_in_chinese(db):
    ee = unit(db, "0005", "電機工程學系")
    signup(TestClient(app), email="y@ncku.edu.tw", student_id="E14000002", institution="0005", unit_key="moe:" + ee.unit_code, vmode="skip")
    u = db.exec(select(User).where(User.email == "y@ncku.edu.tw")).first(); AC.forget_ident()
    from app import departments as DEP
    assert DEP.display(u, "en") == "Department of Electrical Engineering"
    assert DEP.display(u, "zh") == "電機工程學系"
    c = TestClient(app); h = c.get(f"/u/{u.handle}")
    assert "Department of Electrical Engineering" in h.text
    c.cookies.set("lang", "zh"); h = c.get(f"/u/{u.handle}")
    assert "電機工程學系" in h.text and "Department of Electrical Engineering" not in h.text


def test_chinese_ui_stays_chinese(db):
    c = TestClient(app); c.cookies.set("lang", "zh")
    t = c.get("/signup").text
    assert "從你學校的官方清單" in t and "English names marked" not in t
    assert TestClient(app).get("/signup").text.count("English names marked “(translation)” are ours") == 1


NODE = shutil.which("node") or ("/opt/node22/bin/node" if os.path.exists("/opt/node22/bin/node") else None)


@pytest.mark.skipif(not NODE, reason="node is needed to run the picker's own search code")
def test_picker_search_finds_units_by_english(db):
    """Runs the real search functions from app/static/app.js (norm, toks, score, prep) on the API's list."""
    src = open(os.path.join(ROOT, "app", "static", "app.js"), encoding="utf-8").read()
    start = src.index('const ZH = { "台"'); end = src.index("/* one listbox engine")
    units = TestClient(app).get("/api/units/0005").json()["units"]
    js = src[start:end] + """
const U = %s;
const items = U.map(u => prep({ v: u.k, zh: u.zh, en: u.en, extra: u.col }));
const find = q => items.map(it => [score(it, toks(q), q), it]).filter(x => x[0] > 0).sort((a, b) => b[0] - a[0]).map(x => x[1].zh);
console.log(JSON.stringify({ee: find("electrical engineering")[0], cs: find("computer science")[0], hist: find("history")[0], zh: find("資訊工程")[0]}));
""" % json.dumps(units, ensure_ascii=False)
    out = json.loads(subprocess.run([NODE, "-e", js], capture_output=True, text=True, check=True).stdout)
    assert out == {"ee": "電機工程學系", "cs": "資訊工程學系", "hist": "歷史學系", "zh": "資訊工程學系"}
