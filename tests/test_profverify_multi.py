"""Professor verification at every university (app/profverify.py, app/faculty.py, academics.seed_domains).

The automatic check needs ALL of: confirmed email on a reviewed domain of the professor's own university, and our own
fetch of a page on that university's official website showing their email, name and title or department.
An email code alone never verifies. Pages on other sites are never fetched. Admin domain changes are logged."""
import re
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select
from app.main import app
from app.db import engine, init_db
from app import academics as AC, profverify as PV, faculty as F
from app.models import User, Institution, InstitutionDomain, DomainEvent, Affiliation, FacultyAudit, DataVersion, StudentIdRule, AcademicUnit
from app.security import hash_password

PW = "Tr0ub4dor&3xyz"
pytestmark = pytest.mark.skipif(not str(engine.url).startswith("sqlite"), reason="needs the test SQLite database")
PAGE = "<html><body><h2>Faculty</h2><p>Lin, Mei-Ling 林美玲 · Associate Professor · Department of Psychology · mllin@ntu.edu.tw</p></body></html>"


def mk(s, h, email=None, **kw):
    d = dict(email=email or f"{h}@x.tw", handle=h, name=h.title(), password_hash=hash_password(PW), email_verified=True)
    d.update(kw); u = User(**d); s.add(u); s.commit(); s.refresh(u); return u


@pytest.fixture()
def w(monkeypatch):
    init_db()
    from app.main import HITS; HITS.clear()
    with Session(engine) as s:
        for t in (FacultyAudit, DomainEvent, Affiliation, StudentIdRule, InstitutionDomain, AcademicUnit, Institution, User):
            for row in s.exec(select(t)).all(): s.delete(row)
        dv = s.get(DataVersion, AC.DOMAINS_KEY)
        if dv: s.delete(dv)
        s.commit()
        AC.do_import(s, apply=True)
        assert AC.seed_domains(s)["added"] > 100
        ntu = s.exec(select(Institution).where(Institution.moe_code == "0003")).first()
        nthu = AC.nthu(s)
        prof = mk(s, "mllin", email="mllin@ntu.edu.tw", name="Mei-Ling Lin", role="faculty", faculty_status="pending", title="Associate Professor",
                  faculty="Department of Psychology", faculty_url="https://psy.ntu.edu.tw/faculty")
        admin = mk(s, "boss", is_admin=True)
        AC.attach(s, prof, ntu, kind="professor"); s.commit(); AC.forget_ident()
        return dict(ntu=ntu.id, nthu=nthu.id, prof=prof.id, admin=admin.id)


def fake_fetch(calls, page=PAGE):
    def f(url, timeout=8.0, allowed=None):
        calls.append(url)
        assert allowed is not None and allowed(url)   # the caller always passes the university's own sites
        return page, url, ""
    return f


def test_every_institution_has_a_reviewed_domain(w):
    with Session(engine) as s:
        insts = s.exec(select(Institution).where(Institution.active == True)).all()
        assert len(insts) == 139
        assert all(F.domains_of(s, i.id) for i in insts)
        assert AC.seed_domains(s) is None   # once per data version: a second start adds nothing


def test_email_domain_matching_is_on_whole_labels(w):
    with Session(engine) as s:
        assert F.institution_of_email(s, "a@ntu.edu.tw")[0].moe_code == "0003"
        assert F.institution_of_email(s, "a@ee.ntu.edu.tw")[0].moe_code == "0003"
        assert F.institution_of_email(s, "a@evilntu.edu.tw")[0] is None
        assert F.institution_of_email(s, "a@gmail.com")[0] is None
        assert F.institution_of_email(s, "a@edu.tw")[0] is None
        assert F.official_url(s, "https://psy.ntu.edu.tw/x", w["ntu"])
        assert not F.official_url(s, "https://psy.ntu.edu.tw.evil.com/x", w["ntu"])
        assert not F.official_url(s, "https://ntu.edu.tw@evil.com/x", w["ntu"])
        assert not F.official_url(s, "ftp://psy.ntu.edu.tw/x", w["ntu"])
        assert not F.official_url(s, "https://www.nthu.edu.tw/x", w["ntu"])   # another university's site


def test_auto_verified_when_email_page_name_and_title_match(w, monkeypatch):
    calls = []; monkeypatch.setattr(PV, "fetch_page", fake_fetch(calls))
    with Session(engine) as s:
        u = s.get(User, w["prof"]); PV.run_check(s, u); s.refresh(u)
        assert calls == ["https://psy.ntu.edu.tw/faculty"]
        assert u.faculty_status == "verified" and u.is_faculty
        assert set(u.faculty_match.split(",")) >= {"email", "name", "title", "dept"}
        acts = [a.action for a in s.exec(select(FacultyAudit).where(FacultyAudit.user_id == u.id)).all()]
        assert "auto_check" in acts


def test_email_code_alone_never_verifies(w, monkeypatch):
    calls = []; monkeypatch.setattr(PV, "fetch_page", fake_fetch(calls, "<p>Nothing about this person.</p>"))
    with Session(engine) as s:
        u = s.get(User, w["prof"]); u.faculty_url = ""; s.add(u); s.commit()
        PV.on_email_verified(s, u, "code"); s.refresh(u)
        assert u.faculty_status == "pending" and not u.is_faculty and calls == []
        u.faculty_url = "https://psy.ntu.edu.tw/faculty"; s.add(u); s.commit(); PV.run_check(s, u); s.refresh(u)
        assert u.faculty_status == "pending"   # page opened, but it doesn't list them


def test_name_and_email_without_title_or_department_waits_for_an_admin(w, monkeypatch):
    monkeypatch.setattr(PV, "fetch_page", fake_fetch([], "<p>Mei-Ling Lin mllin@ntu.edu.tw</p>"))
    with Session(engine) as s:
        u = s.get(User, w["prof"]); PV.run_check(s, u); s.refresh(u)
        assert u.faculty_status == "pending"


def test_unconfirmed_email_waits(w, monkeypatch):
    monkeypatch.setattr(PV, "fetch_page", fake_fetch([]))
    with Session(engine) as s:
        u = s.get(User, w["prof"]); u.email_verified = False; s.add(u); s.commit(); PV.run_check(s, u); s.refresh(u)
        assert u.faculty_status == "pending"


def test_email_of_another_university_is_flagged_not_verified(w, monkeypatch):
    monkeypatch.setattr(PV, "fetch_page", fake_fetch([], PAGE.replace("mllin@ntu.edu.tw", "mllin@nthu.edu.tw")))
    with Session(engine) as s:
        u = s.get(User, w["prof"]); u.email = "mllin@nthu.edu.tw"; s.add(u); s.commit(); PV.run_check(s, u); s.refresh(u)
        assert u.faculty_status == "pending" and PV.email_fit(s, u) == "other"
        row = [r for r in PV.queue(s) if r["u"].id == u.id][0]
        assert any("another university" in f for f in row["flags"])


def test_page_off_the_university_site_is_never_fetched(w, monkeypatch):
    calls = []; monkeypatch.setattr(PV, "fetch_page", fake_fetch(calls))
    with Session(engine) as s:
        u = s.get(User, w["prof"]); u.faculty_url = "http://169.254.169.254/latest/meta-data"; s.add(u); s.commit()
        PV.run_check(s, u); s.refresh(u)
        assert calls == [] and u.faculty_status == "pending" and "not on your university's official website" in u.faculty_note


def test_fetch_page_refuses_a_site_outside_the_allowed_list():
    text, url, err = F.fetch_page("http://127.0.0.1/admin", allowed=lambda x: False)
    assert text == "" and err


def test_nthu_shared_address_still_needs_an_admin(w, monkeypatch):
    monkeypatch.setattr(PV, "fetch_page", fake_fetch([], "<p>Chen Wei 陳偉 Professor Computer Science chenw@gapp.nthu.edu.tw</p>"))
    with Session(engine) as s:
        p = mk(s, "chenw", email="chenw@gapp.nthu.edu.tw", name="Wei Chen", role="faculty", faculty_status="pending", title="Professor",
               faculty="Computer Science", faculty_url="https://cs.nthu.edu.tw/people")
        AC.attach(s, p, s.get(Institution, w["nthu"]), kind="professor"); s.commit()
        PV.run_check(s, p); s.refresh(p)
        assert p.faculty_status == "pending" and PV.email_fit(s, p) == "student"


def test_unverified_professor_is_shown_as_a_claim(w):
    with Session(engine) as s:
        u = s.get(User, w["prof"]); AC.forget_ident()
        assert AC.ident(u)["role_label"] == "Professor · not verified yet"
        u.is_faculty = True; u.faculty_status = "verified"; s.add(u); s.commit()
        assert AC.ident(u)["role_label"] == "Professor"


def login(email):
    c = TestClient(app)
    tok = re.search(r'name="csrf" value="([^"]+)"', c.get("/login").text)[1]
    c.post("/login", data=dict(csrf=tok, email=email, password=PW))
    return c, tok


def test_admin_domain_management(w):
    c, _ = login("mllin@ntu.edu.tw")
    assert c.get("/admin/domains").status_code == 404                       # admins only
    c, tok = login("boss@x.tw")
    page = c.get("/admin/domains?q=0003")
    assert page.status_code == 200 and "ntu.edu.tw" in page.text
    tok = re.search(r'name="csrf" value="([^"]+)"', page.text)[1]
    add = lambda **kw: c.post("/admin/domain-add", data=dict(csrf=tok, inst="0003", audience="staff", source="https://www.ntu.edu.tw/mail", **kw))
    for r in (add(domain="gmail.com"), add(domain="nthu.edu.tw"), c.post("/admin/domain-add", data=dict(csrf=tok, inst="0003", domain="mail.ntu.edu.tw", audience="staff", source="http://x"))):
        assert r.status_code == 200 and 'class="err"' in r.text   # refused with a message, not a crash
    with Session(engine) as s:
        assert not s.exec(select(InstitutionDomain).where(InstitutionDomain.domain.in_(["gmail.com", "mail.ntu.edu.tw"]))).all()
        assert s.exec(select(InstitutionDomain).where(InstitutionDomain.domain == "nthu.edu.tw")).first().institution_id == w["nthu"]
    assert add(domain="https://www.csie.ntu.edu.tw/").status_code == 200
    with Session(engine) as s:
        d = s.exec(select(InstitutionDomain).where(InstitutionDomain.domain == "csie.ntu.edu.tw")).first()
        assert d and d.institution_id == w["ntu"] and d.added_by == w["admin"] and d.audience == "staff"
        assert s.exec(select(DomainEvent).where(DomainEvent.domain == "csie.ntu.edu.tw", DomainEvent.action == "added")).first()
        main = s.exec(select(InstitutionDomain).where(InstitutionDomain.domain == "ntu.edu.tw")).first(); mid = main.id
    c.post(f"/admin/domains/{mid}/disable", data=dict(csrf=tok))
    with Session(engine) as s:
        assert F.institution_of_email(s, "x@psy.ntu.edu.tw")[0] is None
        assert F.institution_of_email(s, "x@csie.ntu.edu.tw")[0].id == w["ntu"]
        assert s.exec(select(DomainEvent).where(DomainEvent.domain == "ntu.edu.tw", DomainEvent.action == "disabled")).first()
        assert s.get(InstitutionDomain, mid) is not None                   # switched off, never deleted


def test_verification_page_names_the_university_and_its_domains(w):
    c, _ = login("mllin@ntu.edu.tw")
    html = c.get("/verification").text
    assert ("National Taiwan University" in html or "國立臺灣大學" in html) and "ntu.edu.tw" in html and "nthu.edu.tw/" not in html
