"""MiniLM matching (app/semantic.py, app/encoder.py): fallback, the must-have rule, the synonym threshold, EN/ZH reasons,
pages while the model loads, vectors kept up to date on save, and the dry-run-first backfill.

Tests marked `needs_model` use the real int8 ONNX model and are skipped when data/model/ is missing
(python scripts/fetch_model.py). Everything else runs on hand-made vectors, so it is fast and exact."""
import os, re
from types import SimpleNamespace as NS
import numpy as np
import pytest
from app import config, encoder as E, semantic as SEM, foryou as FY
from app.matching import coverage, explain, label, order_key

HAVE_MODEL = all(os.path.exists(os.path.join(E.MODEL_DIR, f)) for f in E.RUNTIME)
needs_model = pytest.mark.skipif(not HAVE_MODEL, reason="model not downloaded (python scripts/fetch_model.py)")


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    """Every test starts with the semantic layer off and an empty vector cache, and leaves it that way."""
    saved_vec, saved_state = dict(SEM._vec), dict(SEM.state)
    SEM._vec.clear(); SEM.state.clear(); SEM.state.update(status="off", reason="", vectors=0)
    monkeypatch.setattr(config, "MATCH_MODE", "hybrid")
    yield
    SEM._vec.clear(); SEM._vec.update(saved_vec); SEM.state.clear(); SEM.state.update(saved_state)


def seat(must="", nice="", id=1, name="Seat", about=""): return NS(id=id, name=name, skills=must, nice_skills=nice, about=about, filled=False, advisor=False)
def person(skills="", id=1, interests="", roles_wanted="", bio="", hours=0): return NS(id=id, skills=skills, interests=interests, roles_wanted=roles_wanted, bio=bio, hours=hours, dept_id="", is_faculty=False)


def unit(seed):
    v = np.random.default_rng(seed).normal(size=E.DIM).astype(np.float32); return v / np.linalg.norm(v)


def put(kind, ref, text, v): SEM._vec[(kind, str(ref))] = (SEM.th(text), np.asarray(v, dtype=np.float32))


def fake_ready(): SEM.state["status"] = "ready"


def prime(*texts):
    """Real model: encode skill names straight into the cache (what a save would store)."""
    for t, v in zip(texts, E.encode(list(texts))): put("skill", t, t, v)


# ---------- fallback: everything works exactly as today ----------
def test_tags_mode_never_loads_the_model_and_logs_it(monkeypatch, capsys):
    monkeypatch.setattr(config, "MATCH_MODE", "tags")
    monkeypatch.setattr(E, "load", lambda **k: pytest.fail("the model must not load in tags mode"))
    assert SEM.load_now() is False and SEM.state["status"] == "tags"
    assert "MATCH_MODE=tags" in capsys.readouterr().out


def test_tags_mode_coverage_is_the_old_rule_even_with_vectors_around(monkeypatch):
    monkeypatch.setattr(config, "MATCH_MODE", "tags"); SEM.load_now()
    put("skill", "資料科學", "資料科學", unit(1)); put("skill", "data science", "data science", unit(1))   # identical vectors
    c = coverage("資料科學, python", seat("data science, python"), person=person())
    assert c["must_have"] == ["python"] and c["close"] == [] and c["fit"] is None and c["syn"] == 0
    assert label(c) == "50% match" and order_key(c) == (c["rank"], 0, 0.0)


def test_missing_model_file_falls_back_with_a_log_line(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(E, "MODEL_DIR", str(tmp_path)); monkeypatch.setattr(E, "_sess", None)
    assert SEM.load_now() is False and SEM.state["status"] == "failed"
    assert "skill coverage only" in capsys.readouterr().out
    assert coverage("python", seat("python, sql"))["must_have"] == ["python"]


def test_missing_onnxruntime_falls_back(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "onnxruntime", None)   # import fails as if it were not installed
    monkeypatch.setattr(E, "_sess", None)
    assert SEM.load_now() is False and "ImportError" in SEM.state["reason"] or "ModuleNotFoundError" in SEM.state["reason"]


def test_nothing_is_used_until_the_model_is_ready():
    put("skill", "a", "a", unit(1)); put("skill", "b", "b", unit(1))
    SEM.state["status"] = "loading"
    assert SEM.close(["a"], ["b"]) == [] and SEM.fit(person(), seat()) is None


# ---------- the must-have rule ----------
def test_semantic_fit_never_beats_a_missing_must_have():
    fake_ready()
    s = seat("figma, ui design", id=7, name="UI designer", about="design app screens")
    has_must, close_bio = person("figma, ui design", id=1, bio="I cook."), person("figma", id=2, bio="I design app screens all day.")
    put("role", 7, SEM.role_text(s), unit(5)); put("user", 1, SEM.user_text(has_must), unit(6)); put("user", 2, SEM.user_text(close_bio), unit(5))
    a, b = coverage(has_must.skills, s, person=has_must), coverage(close_bio.skills, s, person=close_bio)
    assert b["fit"] > 0.99 and a["fit"] < 0.3
    assert order_key(a) > order_key(b) and label(a) == "100% match" and label(b) == "50% match"


def test_fit_breaks_ties_between_equal_coverage():
    fake_ready(); s = seat("python", id=3)
    p1, p2 = person("python", id=1), person("python", id=2)
    put("role", 3, SEM.role_text(s), unit(9)); put("user", 1, SEM.user_text(p1), unit(9)); put("user", 2, SEM.user_text(p2), unit(10))
    assert order_key(coverage(p1.skills, s, person=p1)) > order_key(coverage(p2.skills, s, person=p2))


def test_exact_skill_ranks_before_the_same_skill_through_a_synonym():
    fake_ready(); s = seat("data science, python", id=4)
    put("skill", "data science", "data science", unit(2)); put("skill", "資料科學", "資料科學", unit(2)); put("skill", "python", "python", unit(3))
    exact, syn = coverage("data science, python", s), coverage("資料科學, python", s)
    assert exact["rank"] == syn["rank"] == 1000 and syn["syn"] == 1 and order_key(exact) > order_key(syn)


def test_a_stale_vector_is_never_used():
    fake_ready(); p = person("python", id=1, bio="old bio"); s = seat("python", id=2)
    put("user", 1, SEM.user_text(p), unit(1)); put("role", 2, SEM.role_text(s), unit(1))
    assert SEM.fit(p, s) > 0.99
    p.bio = "a new bio nobody encoded yet"
    assert SEM.fit(p, s) is None


# ---------- synonym threshold (real model) ----------
TRUE_PAIRS = [("software engineering", "軟體工程"), ("mathematical modeling", "數學建模"), ("market research", "市場調查"),
              ("database management", "資料庫管理"), ("product management", "產品管理"), ("psychology", "心理學")]
FALSE_PAIRS = [("ui design", "ux design"), ("frontend", "backend"), ("javascript", "java"), ("ui design", "design"), ("nosql", "sql"),
               ("frontend", "react"), ("deep learning", "machine learning"), ("c++", "c"), ("data analysis", "data"), ("azure", "aws"),
               ("android development", "ios development"), ("化學", "物理"), ("hardware engineering", "software engineering"),
               ("市場行銷", "市場調查"), ("後端開發", "前端開發"), ("web design", "graphic design"), ("平面設計", "室內設計"),
               ("financial modeling", "financial analysis"),
               # second held-out set (2026-11-28): every one must stay false
               ("cloud computing", "edge computing"), ("image processing", "signal processing"), ("blockchain", "cryptocurrency trading"),
               ("network security", "network engineering"), ("interior design", "architecture"), ("mechanical design", "mechanical engineering"),
               ("e-commerce", "marketing"), ("bioinformatics", "biology"), ("speech recognition", "speech writing"), ("news writing", "copywriting"),
               ("animation", "illustration"), ("civil engineering", "architecture"), ("supply chain management", "logistics"),
               ("量子計算", "量子物理"), ("作曲", "編曲"), ("會計", "審計"), ("前端開發", "全端開發"), ("資料工程", "資料分析"),
               ("photo editing", "video editing"), ("unity", "unreal engine"), ("public relations", "public speaking"),
               ("recommender systems", "search engines")]


@needs_model
@pytest.mark.parametrize("need,have", TRUE_PAIRS)
def test_close_translation_counts_as_covered(need, have):
    assert E.load(); fake_ready(); prime(need, have)
    c = coverage(have, seat(need))
    assert c["must_have"] == [need] and c["close"][0][:2] == (need, have) and c["close"][0][2] >= SEM.SYN_T
    assert label(c) == "100% match"


@needs_model
@pytest.mark.parametrize("need,have", FALSE_PAIRS)
def test_different_skills_never_count(need, have):
    assert E.load(); fake_ready(); prime(need, have)
    c = coverage(have, seat(need))
    assert c["must_have"] == [] and c["close"] == []


def test_guards_hold_even_for_identical_vectors(monkeypatch):
    """The hand-made skill list wins over the model, whatever the similarity (the base model's rule: all guards)."""
    monkeypatch.setattr(SEM, "GUARDS", "all"); fake_ready()
    for a, b in [("ui design", "ux design"), ("frontend", "backend"), ("figma", "ui design"), ("ui design", "design"), ("c++", "c"), ("介面設計", "設計")]:
        put("skill", a, a, unit(1)); put("skill", b, b, unit(1))
        assert SEM.close([a], [b]) == [], (a, b)


@needs_model
def test_encoder_matches_sentence_transformers_method():
    """Mean pooling + L2 norm: unit length, and a text's vector never depends on what else is encoded with it
    (the int8 model quantizes activations per call, so encoder.encode runs one text per call)."""
    assert E.load()
    v = E.encode(["機器學習", "machine learning", "機器學習"])
    assert np.allclose(np.linalg.norm(v, axis=1), 1, atol=1e-5) and np.allclose(v[0], v[2], atol=1e-6)
    assert np.array_equal(E.encode(["machine learning"])[0], v[1])
    assert float(v[0] @ v[1]) > SEM.SYN_T


# ---------- plain-language reasons, English and Chinese ----------
def test_reason_names_the_close_skill_in_both_languages():
    fake_ready(); put("skill", "public speaking", "public speaking", unit(4)); put("skill", "公眾演說", "公眾演說", unit(4))
    c = coverage("公眾演說", seat("public speaking"))
    assert "Your skill 公眾演說 counts as public speaking" in explain(c)
    assert "你的技能「公眾演說」視同「public speaking」" in explain(c, "zh")
    assert explain(c)[0] == "Covers 1 of 1 must-have skills: public speaking"


def test_no_model_reason_when_the_model_did_nothing():
    fake_ready(); c = coverage("python", seat("python"))
    assert not any("close to" in w for w in explain(c))


def proj(): return NS(title="Campus map", description="An app", category="", kind="Side project", tags="", needs="", hours_per_week=4)


def test_for_you_counts_a_translation_and_says_so():
    fake_ready()
    for t in ("game development", "遊戲開發"): put("skill", t, t, unit(8))
    me = FY.Me(person("遊戲開發, unity"))
    ok, why, _ = FY.project(me, proj(), [seat("game development, unity", name="Game developer")], None)
    assert ok and "Your skill 遊戲開發 counts as game development" in why
    ok, why, _ = FY.project(me, proj(), [seat("game development, unity", name="Game developer")], None, "zh")
    assert ok and "你的技能「遊戲開發」視同「game development」" in why


def test_for_you_fit_reason_only_when_the_fit_made_the_pick():
    fake_ready(); s = seat("python, sql", id=5, name="Backend developer", about="Keep the API running")
    p = person("python", id=1, bio="I keep APIs running")       # one shared skill (2) + fit (2) = 4: picked because of the fit
    put("role", 5, SEM.role_text(s), unit(3)); put("user", 1, SEM.user_text(p), unit(3))
    ok, why, _ = FY.project(FY.Me(p), proj(), [s], None)
    assert ok and "Your profile reads close to what the Backend developer seat describes" in why
    ok, why, _ = FY.project(FY.Me(p), proj(), [s], None, "zh")
    assert ok and "你的個人檔案和「Backend developer」職位的描述很接近" in why
    strong = person("python, sql", id=2, bio="I keep APIs running")   # two shared skills: picked anyway, so no fit reason
    put("user", 2, SEM.user_text(strong), unit(3))
    ok, why, _ = FY.project(FY.Me(strong), proj(), [s], None)
    assert ok and not any("reads close" in w for w in why)
    SEM.state["status"] = "tags"                                     # without the model the weak profile is not picked
    assert FY.project(FY.Me(p), proj(), [s], None)[0] is False


# ---------- pages, saves and the backfill (real routes and database) ----------
from fastapi.testclient import TestClient
from sqlmodel import Session, select
from app.main import app
from app.db import engine, init_db
from app.models import User, Project, Role, Application, Embedding
from app.security import hash_password

PW = "Tr0ub4dor&3xyz"


@pytest.fixture()
def db():
    init_db()
    from app.main import HITS; HITS.clear()
    with Session(engine) as s:
        for t in (Embedding, Application, Role, Project):
            for row in s.exec(select(t)).all(): s.delete(row)
        s.commit()
        for u in s.exec(select(User).where(User.email.like("sem-%"))).all(): s.delete(u)
        s.commit()
    yield


def mk(s, h, **kw):
    d = dict(email=f"sem-{h}@x.tw", handle=f"sem-{h}", name=h.title(), password_hash=hash_password(PW), email_verified=True, verified=True)
    d.update(kw); u = User(**d); s.add(u); s.commit(); s.refresh(u); return u


def login(email):
    c = TestClient(app)
    t = re.search(r'name="csrf" value="([^"]+)"', c.get("/login").text)[1]
    c.post("/login", data=dict(csrf=t, email=email, password=PW)); return c


def board_setup():
    with Session(engine) as s:
        lead = mk(s, "lead"); me = mk(s, "me", skills="公眾演說, python", bio="辯論社社長")
        pr = Project(owner_id=lead.id, title="Pitch team", description="A pitch", kind="Competition"); s.add(pr); s.commit(); s.refresh(pr)
        s.add(Role(project_id=pr.id, name="Pitcher", skills="public speaking, python")); s.commit()
        return me.email


def unknown_skill(monkeypatch):
    """公眾演說 is a reviewed spelling of public speaking; these tests need a word only the model could judge."""
    monkeypatch.setattr(SK, "_FORMS", {k: v for k, v in SK._FORMS.items() if k != "公眾演說"}); SK.key.cache_clear()


def test_pages_render_while_the_model_is_still_loading(db, monkeypatch):
    unknown_skill(monkeypatch); SEM.state["status"] = "loading"
    c = login(board_setup())
    r = c.get("/"); SK.key.cache_clear()
    assert r.status_code == 200 and "Pitch team" in r.text and "50% match" in r.text and "1 of 2 must-have skills" in r.text   # plain coverage meanwhile
    assert "is close to" not in r.text


def test_pages_render_when_the_model_failed(db, monkeypatch):
    unknown_skill(monkeypatch); SEM.state.update(status="failed", reason="test")
    r = login(board_setup()).get("/"); SK.key.cache_clear()
    assert r.status_code == 200 and "50% match" in r.text and "1 of 2 must-have skills" in r.text


def test_a_known_other_spelling_counts_without_the_model(db):
    SEM.state.update(status="failed", reason="test")
    r = login(board_setup()).get("/")
    assert r.status_code == 200 and "100% match" in r.text and "Your skill 公眾演說 counts as public speaking" in r.text


def test_project_page_explains_each_seat(db, monkeypatch):
    unknown_skill(monkeypatch); SEM.state["status"] = "tags"
    c = login(board_setup())
    with Session(engine) as s: pid = s.exec(select(Project)).first().id
    r = c.get(f"/projects/{pid}"); SK.key.cache_clear()
    assert r.status_code == 200 and 'class="covwhy"' in r.text and "Covers 1 of 2 must-have skills: python" in r.text


@needs_model
def test_board_uses_the_synonym_once_ready_and_saves_keep_vectors_fresh(db):
    assert E.load(); SEM.install(); fake_ready()
    email = board_setup(); assert SEM.drain()
    with Session(engine) as s:
        kinds = {(e.kind, e.ref) for e in s.exec(select(Embedding))}
        me = s.exec(select(User).where(User.email == email)).first(); role = s.exec(select(Role)).first()
        assert ("user", str(me.id)) in kinds and ("role", str(role.id)) in kinds and ("skill", "公眾演說") in kinds
        uid, rid = me.id, role.id
        old = s.exec(select(Embedding).where(Embedding.kind == "user", Embedding.ref == str(uid))).first().text_hash
        me.bio = "我也會寫程式"; s.add(me); s.commit()
    assert SEM.drain()
    with Session(engine) as s:
        assert s.exec(select(Embedding).where(Embedding.kind == "user", Embedding.ref == str(uid))).first().text_hash != old
    c = login(email); r = c.get("/")
    assert r.status_code == 200 and "100% match" in r.text and "2 of 2 must-have skills" in r.text and "Your skill 公眾演說 counts as public speaking" in r.text
    c.cookies.set("lang", "zh"); r = c.get("/")
    assert r.status_code == 200 and "你的技能「公眾演說」視同「public speaking」" in r.text
    with Session(engine) as s:
        s.delete(s.get(Role, rid)); s.commit()
    assert SEM.drain()
    with Session(engine) as s:
        assert s.exec(select(Embedding).where(Embedding.kind == "role", Embedding.ref == str(rid))).first() is None


@needs_model
def test_backfill_is_a_dry_run_unless_applied(db):
    with Session(engine) as s:
        mk(s, "bf1", skills="資料科學", bio="hello"); mk(s, "bf2", skills="python")
        lines = []
        p = SEM.backfill(s, apply=False, out=lines.append)
        assert p["written"] == 0 and not s.exec(select(Embedding)).all() and "dry run: nothing written (add --apply)" in lines
        assert any(k == "skill" and r == "資料科學" for k, r, _ in p["todo"])
        assert SEM.backfill(s, apply=True, out=lines.append)["written"] == len(p["todo"])
        assert SEM.plan(s)["todo"] == []   # a second run has nothing left to do


# ---------- curated translations and the same-script threshold ----------
@pytest.mark.parametrize("zh,en", [("雲端運算", "cloud computing"), ("影像處理", "image processing"), ("區塊鏈", "blockchain"),
                                   ("網路安全", "network security"), ("物聯網開發", "iot development"), ("室內設計", "interior design")])
def test_translations_the_model_missed_are_curated_aliases(zh, en):
    """Below the 0.90 threshold on the first held-out set, so added to skills.ALIASES by hand: covered with or without the model."""
    c = coverage(zh, seat(en))
    assert c["must_have"] == [en] and c["close"] == [] and label(c) == "100% match"


def test_same_script_pairs_need_the_higher_threshold(monkeypatch):
    monkeypatch.setattr(SEM, "SYN_T", 0.90); monkeypatch.setattr(SEM, "SYN_SAME_T", 0.95); fake_ready()   # the base model's rule
    a = unit(11); b = unit(12); b = b - (a @ b) * a; b /= np.linalg.norm(b)                    # b orthogonal to a
    mix = (0.93 * a + np.sqrt(1 - 0.93 ** 2) * b).astype(np.float32); assert abs(float(a @ mix) - 0.93) < 1e-5
    for x, y in [("作曲", "編曲"), ("music composition", "music arranging")]:
        put("skill", x, x, a); put("skill", y, y, mix)
        assert SEM.close([x], [y]) == [], (x, y)                       # same script: needs 0.95
    put("skill", "music composition", "music composition", a); put("skill", "作曲", "作曲", mix)
    assert SEM.close(["music composition"], ["作曲"])[0][:2] == ("music composition", "作曲")   # translation: 0.90 is enough
    assert SEM.threshold("作曲", "編曲") == SEM.SYN_SAME_T and SEM.threshold("作曲", "composition") == SEM.SYN_T == 0.90


# ---------- CPU self-check ----------
@needs_model
def test_selfcheck_passes_on_this_cpu():
    assert E.load(); ok, why, cos = E.selfcheck()
    assert ok and cos >= E.CHECK_T, why


@needs_model
def test_selfcheck_mismatch_falls_back(monkeypatch, tmp_path, capsys):
    import json
    ref = json.load(open(E.REFERENCE, encoding="utf-8")); ref["vector"] = [-x for x in ref["vector"]]   # a CPU that computes nonsense
    p = tmp_path / "ref.json"; p.write_text(json.dumps(ref), encoding="utf-8")
    monkeypatch.setattr(E, "REFERENCE", str(p))
    assert SEM.load_now() is False and SEM.state["status"] == "failed" and "self-check" in SEM.state["reason"]
    assert not E.ready() and "skill coverage only" in capsys.readouterr().out   # the model was dropped again
    assert coverage("公眾演說", seat("public speaking"))["must_have"] == ["public speaking"]   # a reviewed spelling needs no model


@needs_model
def test_selfcheck_error_falls_back(monkeypatch):
    assert E.load()
    def boom(texts): raise RuntimeError("Illegal instruction in MatMulInteger")
    monkeypatch.setattr(E, "encode", boom)
    assert SEM.load_now() is False and SEM.state["status"] == "failed" and "Illegal instruction" in SEM.state["reason"]


def test_cpu_without_avx2_never_loads_the_model(monkeypatch):
    monkeypatch.setattr(E, "_sess", None); monkeypatch.setattr(E, "cpu_flags", lambda: {"sse2", "sse4_2"})
    assert SEM.load_now() is False and SEM.state["status"] == "failed" and "AVX2" in SEM.state["reason"]


# ---------- the automatic backfill and the admin status page ----------
@needs_model
def test_startup_backfill_encodes_everything_without_a_manual_step(db, monkeypatch, capsys):
    monkeypatch.setattr(SEM, "BACKFILL_PAUSE", 0.0)
    SEM.state["status"] = "tags"; email = board_setup()      # rows saved before the model exists: no vectors yet
    with Session(engine) as s:
        users = [u.id for u in s.exec(select(User)).all()]; roles = [r.id for r in s.exec(select(Role)).all()]
        assert not s.exec(select(Embedding)).all()
    SEM.state["status"] = "off"; SEM.last_backfill.clear(); SEM.last_backfill["status"] = "none"
    SEM.warm()                                               # what start-up does in hybrid mode
    import time
    t = time.time() + 30
    while SEM.last_backfill.get("status") not in ("done", "failed") and time.time() < t: time.sleep(0.05)
    assert SEM.last_backfill["status"] == "done" and SEM.last_backfill["errors"] == 0 and SEM.drain()
    with Session(engine) as s:
        have = {(e.kind, e.ref) for e in s.exec(select(Embedding))}
        for u in s.exec(select(User)).all():
            if SEM.user_text(u).strip(): assert ("user", str(u.id)) in have
    assert all(("role", str(r)) in have for r in roles) and ("skill", "公眾演說") in have and ("skill", "public speaking") in have
    out = capsys.readouterr().out
    assert re.search(r">>> matching: backfill \d+ texts queued", out) and re.search(r">>> matching: backfill done in [0-9.]+s", out)
    r = login(email).get("/")
    assert "100% match" in r.text and "2 of 2 must-have skills" in r.text and "Your skill 公眾演說 counts as public speaking" in r.text
    with Session(engine) as s: assert SEM.plan(s)["todo"] == []   # nothing left; a restart queues nothing
    SEM.last_backfill.clear(); SEM.last_backfill["status"] = "none"; SEM.auto_backfill()
    assert SEM.last_backfill["status"] == "done" and SEM.last_backfill["texts"] == 0


def test_admin_matching_status_is_for_admins_only(db):
    with Session(engine) as s:
        mk(s, "plain", skills="zymurgy-skill-777"); mk(s, "boss", is_admin=True, bio="secret bio 12345")
    assert TestClient(app).get("/admin/matching", follow_redirects=False).status_code == 403
    assert login("sem-plain@x.tw").get("/admin/matching").status_code == 403
    SEM.state.update(status="failed", reason="self-check: cosine 0.5000 with the fp32 reference, below 0.98 (CPU or model mismatch)")
    SEM.last_backfill.clear(); SEM.last_backfill.update(status="done", texts=60, written=60, errors=0, removed=0, items=60, done=60,
                                                        started=1.0e9, finished=1.0e9 + 4.1)
    c = login("sem-boss@x.tw"); r = c.get("/admin/matching")
    assert r.status_code == 200 and "Matching model" in r.text and "self-check: cosine 0.5000" in r.text
    assert "Vectors written" in r.text and ">60<" in r.text and "4.1 s" in r.text
    for private in ("sem-plain@x.tw", "secret bio 12345", "Plain", "zymurgy-skill-777"):
        assert private not in r.text.split("<main")[-1], private    # counts only, nothing about people
    c.cookies.set("lang", "zh"); r = c.get("/admin/matching")
    assert r.status_code == 200 and "配對模型" in r.text and "已寫入的向量" in r.text


# ---------- matching key: normalization before the model (semantic layer only) ----------
from app import skills as SK


@pytest.mark.parametrize("text,key", [
    ("机器学习", "machine learning"), ("機器學習能力", "machine learning"), ("Machine-Learning skills", "machine learning"),
    ("ＭＡＣＨＩＮＥ　ＬＥＡＲＮＩＮＧ", "machine learning"), ("后端开发", "backend"), ("软件工程", "software engineering"), ("数据分析", "data analysis"),
    ("网络安全", "network security"), ("台湾大学", "台灣大學"), ("臺灣大學", "台灣大學"), ("头发", "頭髮"),
    ("干涉", "干涉"), ("皇后", "皇后"), ("程序正義", "程序正義"),          # valid Traditional text is never converted
    ("soft skills", "soft skills"), ("people skills", "interpersonal skills"), ("python skills", "python"), ("簡報技巧", "presentation"),
    ("front_end development", "frontend"), ("c++", "c++"), ("a/b testing", "a/b testing")])
def test_matching_key(text, key):
    assert SK.key(text) == key


def test_same_key_counts_without_the_model_vectors():
    fake_ready()   # no vectors at all: the key alone decides
    c = coverage("机器学习, 數據分析能力", seat("machine learning, data analysis"))
    assert c["must_have"] == ["machine learning", "data analysis"] and {x[0] for x in c["close"]} == {"machine learning", "data analysis"}


def test_tags_mode_ignores_the_key(monkeypatch):
    monkeypatch.setattr(config, "MATCH_MODE", "tags"); SEM.load_now()
    c = coverage("机器学习", seat("machine learning"))
    assert c["must_have"] == [] and c["close"] == []   # exactly the old rule: plain names and aliases only


# ---------- the decision rule follows the model ----------
def test_every_model_has_a_complete_rule():
    for name, v in E.VARIANTS.items():
        assert v["url"].startswith("https://") and v["model_id"] and v["reference"], name
        assert set(v["runtime"]) >= {"model.onnx", "model.onnx.data", "sentencepiece.bpe.model"}, name
    b = E.VARIANTS["base"]; assert (b["t_cross"], b["t_same"], b["guards"]) == (0.90, 0.95, "all")


def test_base_model_rule_after_a_rollback():
    import importlib
    before = os.environ.get("MATCH_MODEL")
    os.environ["MATCH_MODEL"] = "base"
    try:
        importlib.reload(E); importlib.reload(SEM)
        assert E.VARIANT == "base" and E.MODEL_ID.startswith("minilm-l12-multi-q8") and E.MODEL_DIR.endswith("base")
        assert (SEM.SYN_T, SEM.SYN_SAME_T, SEM.GUARDS) == (0.90, 0.95, "all")
    finally:   # back to whatever this test run uses
        if before is None: os.environ.pop("MATCH_MODEL", None)
        else: os.environ["MATCH_MODEL"] = before
        importlib.reload(E); importlib.reload(SEM)


@pytest.mark.parametrize("guards,blocked", [
    ("all", {("ui design", "design"), ("c++", "cpp"), ("介面設計", "設計")}),
    ("nosubset", {("c++", "cpp")}),
    ("min", set())])
def test_guard_levels(monkeypatch, guards, blocked):
    monkeypatch.setattr(SEM, "GUARDS", guards)
    for a, b in [("ui design", "design"), ("c++", "cpp"), ("介面設計", "設計")]:
        assert SEM.allowed(a, b) == ((a, b) not in blocked), (guards, a, b)
    assert not SEM.allowed("html", "css") and not SEM.allowed("figma", "ui design")   # reviewed lists hold at every level


# ---------- a model change re-encodes everything by itself, gently ----------
@needs_model
def test_model_change_reencodes_and_forgets_the_old_vectors(db, monkeypatch):
    monkeypatch.setattr(SEM, "BACKFILL_PAUSE", 0.0)
    assert E.load(); SEM.state["status"] = "tags"; board_setup()
    with Session(engine) as s:   # vectors of a previous model, as after an upgrade
        for u in s.exec(select(User)).all():
            if SEM.user_text(u).strip(): s.add(Embedding(kind="user", ref=str(u.id), model="old-model@v0", text_hash=SEM.th(SEM.user_text(u)), vec=unit(1).tobytes()))
        s.commit()
        old = len(s.exec(select(Embedding).where(Embedding.model == "old-model@v0")).all()); assert old >= 1
    SEM.state["status"] = "off"; SEM.last_backfill.clear(); SEM.last_backfill["status"] = "none"; SEM._vec.clear()
    SEM.warm()
    import time
    t = time.time() + 30
    while SEM.last_backfill.get("status") not in ("done", "failed") and time.time() < t: time.sleep(0.05)
    assert SEM.last_backfill["status"] == "done" and SEM.last_backfill["old_removed"] == old and SEM.drain()
    with Session(engine) as s:
        assert {e.model for e in s.exec(select(Embedding))} == {E.MODEL_ID}
        assert SEM.plan(s)["todo"] == []


@pytest.mark.parametrize("a,b", [("ui-design", "UI Design"), ("Pyhton", "python"), ("javascrip", "javascript"), ("Adobe Photoshop", "photoshop"), ("video editor", "video editing"),
                                 ("唱歌", "singing"), ("phyton", "python"), ("photographer", "photography"), ("小編", "social media management"), ("matlab programming", "matlab"), ("fluent english", "english"), ("word press", "wordpress"), ("project managment", "project management"), ("机器学习", "machine learning"), ("React JS", "react"), ("copy writing", "copywriting")])
def test_other_spellings_share_a_key(a, b): assert SK.key(a) == SK.key(b)


@pytest.mark.parametrize("a,b", [("java", "javascript"), ("painting", "printing"), ("topography", "typography"), ("composting", "composing"), ("statics", "statistics"),
                                 ("ui design", "ux design"), ("react", "react native"), ("mandarin", "cantonese"), ("biology", "geology"), ("banking", "baking"), ("git", "github"), ("game design", "game development"), ("english literature", "english"), ("statistics", "statics"), ("casting", "coating"), ("netapp", ".net")])
def test_different_skills_never_share_a_key(a, b): assert SK.key(a) != SK.key(b)


def test_what_people_wrote_is_not_rewritten():
    assert SK.tags("唱歌, Adobe Photoshop, pyhton") == ["唱歌", "adobe photoshop", "pyhton"]
    assert SK.tags("UI/UX design") == ["ui design", "ux design"]


def test_team_gap_and_skill_sets_know_other_spellings():
    from types import SimpleNamespace as N
    from app.matching import team_gap
    g = team_gap([N(skills="唱歌")], [N(skills="singing, guitar", nice_skills="", filled=False)])
    assert g["must_missing"] == ["guitar"] and g["have"] == ["唱歌"]
    assert "video editing" in SEM.Skills(["video editor"]) and "java" not in SEM.Skills(["javascript"])


def test_no_two_different_skills_of_the_test_set_are_merged():
    """Every "different" pair in data/eval stays different, also with typing slips and longer names."""
    import csv, os
    root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "eval")
    for f in ("dev.tsv", "test.tsv"):
        with open(os.path.join(root, f), encoding="utf-8") as fh:
            merged = [(r["a"], r["b"]) for r in csv.DictReader(fh, delimiter="\t") if r["label"] == "0" and SK.key(r["a"]) == SK.key(r["b"])]
        assert merged == []
