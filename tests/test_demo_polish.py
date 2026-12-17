"""Demo polish: must-have counts instead of percentages, badges that say what they prove, "Other university" tags and
filters, missing team skills that lead to Find teammates, and admin powers outside /admin that need the two-step code."""
import re
from datetime import datetime
from sqlmodel import Session, select
from app.db import engine
from app.main import vbadge
from app.models import User, Post, Project, Role, Affiliation, Institution
from app import mfa
from app.matching import coverage, label, count
from tests.test_autoverify import w, login, tok, PW   # noqa: F401  (w is the fixture)
from tests.test_email_mfa import enroll, next_code
from app.security import hash_password
from types import SimpleNamespace as NS


def other_inst(s, not_id):
    return s.exec(select(Institution).where(Institution.id != not_id)).first()


def person(s, h, inst_id, **kw):
    d = dict(email=f"{h}@x.tw", handle=h, name=h.title(), password_hash=hash_password(PW), email_verified=True, verified=True)
    d.update(kw); u = User(**d); s.add(u); s.commit(); s.refresh(u)
    s.add(Affiliation(user_id=u.id, institution_id=inst_id, student_id="", sid_norm="", kind="student", current=True)); s.commit()
    return u


# ---------- percentage with the exact count behind it ----------
def test_percentage_and_count_come_from_the_same_coverage():
    for have, need, p, n, m in (("figma", "figma, ui design", 50, 1, 2), ("a, b", "a, b, c", 67, 2, 3), ("a", "a, b, c", 33, 1, 3),
                                ("a, b, c", "a, b, c", 100, 3, 3)):
        c = coverage(have, NS(skills=need, nice_skills=""))
        assert label(c) == f"{p}% match" and count(c) == f"{n} of {m} must-have skills"
        assert round(100 * len(c["must_have"]) / len(c["must"])) == p      # one calculation, rounded only for display
    none = coverage("figma", NS(skills="", nice_skills=""))
    assert label(none) is None and count(none) is None                    # no must-have skills: no claim at all


# ---------- what a badge proves ----------
def test_badge_says_what_it_proves_and_tells_old_badges_apart():
    doc = NS(id=1, verified=True, student_status="verified", verify_expires_at=datetime(2027, 8, 31, 15, 59, 59))
    old = NS(id=2, verified=True, student_status="", verify_expires_at=None)
    a, b = str(vbadge(doc)), str(vbadge(old))
    assert "official university document" in a and "Valid until 2027-08-31" in a and "does not prove" in a
    assert "before document checks" in b and "official university document" not in b
    assert "有效期限至 2027-08-31" in str(vbadge(doc, "zh"))
    assert vbadge(NS(id=3, verified=False, student_status="", verify_expires_at=None)) == ""
    assert 'role="tooltip"' in a and 'tabindex="0"' in a


# ---------- other university ----------
def test_board_marks_and_filters_projects_from_other_universities(w):
    with Session(engine) as s:
        far = other_inst(s, w["ntu"])
        lead = person(s, "lead", far.id)
        pr = Project(owner_id=lead.id, title="Far team", description="x", kind="Side project"); s.add(pr); s.commit(); s.refresh(pr)
        s.add(Role(project_id=pr.id, name="Designer", skills="figma")); s.commit()
        person(s, "near", w["ntu"], skills="figma")
    html = login("near@x.tw").get("/").text
    assert "Far team" in html and 'data-xu="1"' in html and ">Other university<" in html and 'value="xu"' in html
    assert "100% match" in html and "1 of 1 must-have skills" in html and 'class="mcount"' in html


def test_find_teammates_can_show_only_other_universities(w):
    with Session(engine) as s:
        far = other_inst(s, w["ntu"])
        lead = person(s, "lead2", w["ntu"])
        pr = Project(owner_id=lead.id, title="Mixed", description="x", kind="Side project"); s.add(pr); s.commit(); s.refresh(pr)
        r = Role(project_id=pr.id, name="Designer", skills="figma"); s.add(r); s.commit(); s.refresh(r)
        person(s, "same", w["ntu"], skills="figma", open_to_join=True); person(s, "away", far.id, skills="figma", open_to_join=True)
        rid = r.id
    c = login("lead2@x.tw")
    both, only = c.get(f"/roles/{rid}/candidates").text, c.get(f"/roles/{rid}/candidates?uni=1").text
    assert "Same" in both and "Away" in both
    assert "Away" in only and ">Same<" not in only and "Other university" in only
    assert "100% match" in only and "1 of 1 must-have skills" in only


# ---------- missing team skills lead somewhere ----------
def test_missing_skill_links_to_find_teammates_for_the_lead_only(w):
    with Session(engine) as s:
        lead = person(s, "lead3", w["ntu"], skills="python")
        pr = Project(owner_id=lead.id, title="Gap", description="x", kind="Side project"); s.add(pr); s.commit(); s.refresh(pr)
        r = Role(project_id=pr.id, name="Designer", skills="figma"); s.add(r); s.commit(); s.refresh(r)
        person(s, "visitor", w["ntu"]); pid, rid = pr.id, r.id
    assert f'href="/roles/{rid}/candidates" title="Find teammates who have this skill"' in login("lead3@x.tw").get(f"/projects/{pid}").text
    assert f"/roles/{rid}/candidates" not in login("visitor@x.tw").get(f"/projects/{pid}").text


# ---------- admin powers outside /admin need the code ----------
def test_admin_without_a_fresh_code_cannot_delete_other_peoples_posts(w, monkeypatch):
    monkeypatch.setenv("MFA_REQUIRED", "1")
    with Session(engine) as s:
        p = Post(author_id=w["ann"], title="Keep me", body="x"); s.add(p); s.commit(); s.refresh(p); pid = p.id
    adm = login("adm@x.tw")
    adm.post(f"/delete/post/{pid}", data=dict(csrf=tok(adm, "/discuss")))
    with Session(engine) as s:
        assert s.get(Post, pid) is not None                         # nothing deleted with a password alone
        assert s.get(User, w["adm"]).is_admin                       # and the admin flag was never written down
    assert 'href="/admin"' in adm.get("/discuss").text              # the way to the code stays visible
    sec, _ = enroll(adm, w["adm"])                                  # enrolling confirms a code in this browser
    adm.post("/mfa/verify", data=dict(csrf=tok(adm, "/mfa/verify"), code=next_code(sec, w["adm"]), next="/admin"))
    adm.post(f"/delete/post/{pid}", data=dict(csrf=tok(adm, "/discuss")))
    with Session(engine) as s: assert s.get(Post, pid) is None


def test_ordinary_people_are_untouched_by_the_admin_lock(w, monkeypatch):
    monkeypatch.setenv("MFA_REQUIRED", "1")
    with Session(engine) as s:
        p = Post(author_id=w["ann"], title="Mine", body="x"); s.add(p); s.commit(); s.refresh(p); pid = p.id
    ann = login("ann@ntu.edu.tw")
    ann.post(f"/delete/post/{pid}", data=dict(csrf=tok(ann, "/discuss")))
    with Session(engine) as s: assert s.get(Post, pid) is None


def test_admin_lock_survives_a_commit_in_the_same_request(w, monkeypatch):
    """A commit expires every attribute; reloading them must not quietly give admin powers back."""
    monkeypatch.setenv("MFA_REQUIRED", "1")
    from starlette.requests import Request
    from app.main import admin_lock
    req = Request({"type": "http", "path": "/discuss", "session": {}, "headers": [], "state": {}})
    with Session(engine) as s:
        u = s.get(User, w["adm"]); admin_lock(req, u)
        assert u.is_admin is False
        u.name = "Adm 2"; s.add(u); s.commit()                     # expires everything
        assert u.is_admin is False                                 # reloaded, still locked
    with Session(engine) as s:
        u = s.get(User, w["adm"]); assert u.is_admin and u.name == "Adm 2"   # the database never changed
