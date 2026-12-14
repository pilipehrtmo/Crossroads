"""University email for automatic student approval, and mandatory two-step sign-in for every admin (app/mfa.py).
Every admin route is tried directly (GET and POST) without a code, as an attacker with a stolen password would."""
import json, re, time
from datetime import datetime, timedelta
import pytest
from sqlmodel import Session, select
from app.main import app
from app.db import engine
from app.models import User, StudentVerification as SV, VerificationEvent as VE, Institution, InstitutionDomain, VerifyProfile, AuthToken
from app.security import hash_password
from app import autoverify as AV, mfa, studentverify as SVmod
from tests.test_autoverify import w, login, tok, send, img, req_of, user, result, PW, setup_code   # noqa: F401  (w is the fixture)


@pytest.fixture()
def mail(monkeypatch):
    box = []
    import app.main as M
    monkeypatch.setattr(M, "send_mail", lambda to, subj, text: box.append((to, subj, text)))
    import app.mail
    monkeypatch.setattr(app.mail, "send_mail", lambda to, subj, text: box.append((to, subj, text)))
    return box


def code_in(box): return re.search(r"\b(\d{6})\b", box[-1][2])[1]


def events(uid, action):
    with Session(engine) as s: return s.exec(select(VE).where(VE.user_id == uid, VE.action == action)).all()


# ---------- university email ----------
def test_gmail_student_confirms_a_school_address_and_is_then_approved_automatically(w, mail):
    bob = login("bob@gmail.com"); send(bob, img(5))
    assert req_of(w["bob"]).outcome == "flag" and not user(w["bob"]).verified
    page = bob.get("/verify-student").text
    assert "Automatic approval needs an email address from your university" in page and "never rejected" in page
    bob.post("/verify-student/school-email/send", data=dict(csrf=tok(bob), email="B110@NTU.edu.tw "))
    assert mail[-1][0] == "b110@ntu.edu.tw" and user(w["bob"]).school_email == "b110@ntu.edu.tw" and not user(w["bob"]).school_email_ok
    with Session(engine) as s:                                         # only a hash bound to the address is stored, never the code
        t = s.exec(select(AuthToken).where(AuthToken.user_id == w["bob"], AuthToken.kind == "schoolcode")).first()
        assert code_in(mail) not in t.token_hash
    bob.post("/verify-student/school-email/check", data=dict(csrf=tok(bob), code=code_in(mail)))
    u = user(w["bob"])
    assert u.school_email_ok and u.email == "bob@gmail.com"             # the login email is not changed
    r = req_of(w["bob"])
    assert r.outcome == "pass" and r.state == "verified" and u.verified and events(w["bob"], "school_email")


def test_school_address_must_be_a_reviewed_student_domain_of_their_own_university(w, mail):
    with Session(engine) as s:
        s.add(InstitutionDomain(institution_id=w["ntu"], domain="staffonly.ntu.edu.tw", audience="staff", source_url="https://www.ntu.edu.tw/x")); s.commit()
    bob = login("bob@gmail.com")
    from app.main import HITS
    for addr in ("me@gmail.com", "me@nthu.edu.tw", "me@ntu-edu.tw", "me@fake-ntu.edu.tw.evil.com", "me@staffonly.ntu.edu.tw", "not an email"):
        HITS.clear(); r = bob.post("/verify-student/school-email/send", data=dict(csrf=tok(bob), email=addr))
        assert "e=mail" in str(r.url), addr
    assert not mail and not user(w["bob"]).school_email                  # nothing sent, nothing stored
    r = bob.post("/verify-student/school-email/send", data=dict(csrf=tok(bob), email="ann@ntu.edu.tw"))   # another account's address
    assert "e=mail" in str(r.url) and "another account" in r.text and not mail


def test_school_email_codes_are_bound_to_the_address_limited_and_expire(w, mail):
    bob = login("bob@gmail.com")
    bob.post("/verify-student/school-email/send", data=dict(csrf=tok(bob), email="b1@ntu.edu.tw")); first = code_in(mail)
    with Session(engine) as s:                                          # the address is swapped behind the code's back
        u = s.get(User, w["bob"]); u.school_email = "b2@ntu.edu.tw"; s.add(u); s.commit()
    bob.post("/verify-student/school-email/check", data=dict(csrf=tok(bob), code=first))
    assert not user(w["bob"]).school_email_ok
    bob.post("/verify-student/school-email/send", data=dict(csrf=tok(bob), email="b1@ntu.edu.tw")); good = code_in(mail)
    with Session(engine) as s:
        for t in s.exec(select(AuthToken).where(AuthToken.user_id == w["bob"], AuthToken.kind == "schoolcode", AuthToken.used == False)).all():
            t.expires = datetime.utcnow() - timedelta(minutes=1); s.add(t)
        s.commit()
    bob.post("/verify-student/school-email/check", data=dict(csrf=tok(bob), code=good))
    assert not user(w["bob"]).school_email_ok                          # expired
    bob.post("/verify-student/school-email/send", data=dict(csrf=tok(bob), email="b1@ntu.edu.tw"))   # the third code this hour
    r = bob.post("/verify-student/school-email/send", data=dict(csrf=tok(bob), email="b1@ntu.edu.tw"))
    assert "3 codes this hour" in r.text and len(mail) == 3                                # at most 3 codes an hour
    from app.main import HITS; HITS.clear()
    bob.post("/verify-student/school-email/send", data=dict(csrf=tok(bob), email="b1@ntu.edu.tw")); good = code_in(mail)
    for _ in range(5): bob.post("/verify-student/school-email/check", data=dict(csrf=tok(bob), code="000000" if good != "000000" else "111111"))
    r = bob.post("/verify-student/school-email/check", data=dict(csrf=tok(bob), code=good))
    assert "Too many wrong codes" in r.text and not user(w["bob"]).school_email_ok


def test_university_account_email_needs_no_extra_step_and_unconfirmed_never_counts(w):
    with Session(engine) as s:
        ntu = s.get(Institution, w["ntu"]); ann, bob = s.get(User, w["ann"]), s.get(User, w["bob"])
        assert AV.university_email(s, ann, ntu) == "ann@ntu.edu.tw"
        bob.school_email, bob.school_email_ok = "b9@ntu.edu.tw", False
        assert AV.university_email(s, bob, ntu) == ""                  # typed but not confirmed by code
        bob.school_email, bob.school_email_ok = "cat@ntu.edu.tw", True          # an inbox that is another account's login
        assert AV.university_email(s, bob, ntu) == ""
        ann.email_verified = False
        assert AV.university_email(s, ann, ntu) == ""


def test_existing_verified_gmail_students_keep_their_badge(w):
    with Session(engine) as s:
        u = s.get(User, w["bob"]); u.verified, u.student_status, u.verified_at = True, "verified", datetime.utcnow(); s.add(u); s.commit()
    SVmod.daily()
    assert user(w["bob"]).verified and login("bob@gmail.com").get("/verify-student").status_code == 200


# ---------- two-step sign-in for admins ----------
def enroll(c, uid):
    page = c.get("/mfa/setup").text
    sec = re.search(r"<code>([A-Z2-7]+)</code>", page)[1]
    r = c.post("/mfa/setup", data=dict(csrf=tok(c, "/mfa/setup"), password=PW, setup_code=setup_code(uid), code=mfa.totp(sec)))
    codes = re.findall(r"\b([A-Z2-9]{5}-[A-Z2-9]{5})\b", r.text)
    return sec, codes


def next_code(sec, uid):
    """A code that has not been used yet (codes are single-use within their 30-second step)."""
    with Session(engine) as s: u = s.get(User, uid); u.mfa_last_step = 0; s.add(u); s.commit()
    return mfa.totp(sec)


def admin_paths():
    out = []
    for r in app.routes:
        p = getattr(r, "path", "")
        if p == "/admin" or p.startswith("/admin/"):
            out.append((re.sub(r"\{[^}]+\}", "1", p), sorted(getattr(r, "methods", []) or [])))
    return out


def test_every_admin_route_refuses_an_admin_without_two_step(w, monkeypatch):
    monkeypatch.setenv("MFA_REQUIRED", "1")
    w["state"]["res"] = result(fail=("name",)); send(login("ann@ntu.edu.tw"), img(1)); r = req_of(w["ann"])
    adm = login("adm@x.tw"); t = tok(adm, "/mfa/setup")
    paths = admin_paths(); assert len(paths) > 30
    for path, methods in paths:
        for m in methods:
            if m not in ("GET", "POST"): continue
            resp = adm.request(m, path, data=dict(csrf=t) if m == "POST" else None, follow_redirects=False)
            assert resp.status_code == 303 and resp.headers["location"].startswith("/mfa/setup"), (m, path, resp.status_code)
    for path in (f"/admin/verification/{r.id}/file", f"/admin/verification/{r.id}/approve", f"/admin/verification/{r.id}/reject"):
        resp = adm.post(path, data=dict(csrf=t, reason="direct request"), follow_redirects=False) if not path.endswith("file") else adm.get(path, follow_redirects=False)
        assert resp.status_code == 303 and resp.headers["location"].startswith("/mfa/setup")
    assert req_of(w["ann"]).state == "needs_review" and not user(w["ann"]).verified
    with Session(engine) as s: assert not s.exec(select(VE).where(VE.action == "viewed")).all()   # the document was never opened
    student = login("ann@ntu.edu.tw")                                   # a non-admin is refused by the route, not sent to setup
    for path in ("/admin", "/admin/verification", f"/admin/verification/{r.id}/file"):
        assert student.get(path, follow_redirects=False).status_code in (303, 403, 404)
        assert "/mfa/" not in student.get(path, follow_redirects=False).headers.get("location", "")


def test_no_switch_turns_it_off_on_the_public_site(w, monkeypatch):
    monkeypatch.setenv("MFA_REQUIRED", "0")
    assert not mfa.required()
    monkeypatch.setattr(mfa, "PUBLIC", True)
    assert mfa.required()
    adm = login("adm@x.tw")
    assert adm.get("/admin/verification", follow_redirects=False).headers["location"].startswith("/mfa/setup")


def test_existing_admin_is_sent_to_setup_and_setup_itself_is_always_reachable(w, monkeypatch):
    monkeypatch.setenv("MFA_REQUIRED", "1")
    adm = login("adm@x.tw")
    assert adm.get("/admin", follow_redirects=False).headers["location"] == "/mfa/setup?next=/admin"
    assert adm.get("/mfa/setup").status_code == 200                    # never behind the gate: no lock-out at first setup
    assert login("ann@ntu.edu.tw").get("/mfa/setup").status_code == 404   # only admins
    sec, codes = enroll(adm, w["adm"])
    assert adm.get("/admin").status_code == 200


def test_enrollment_needs_the_password_and_a_working_code_and_stores_no_plain_secrets(w, monkeypatch):
    monkeypatch.setenv("MFA_REQUIRED", "1")
    adm = login("adm@x.tw")
    sec = re.search(r"<code>([A-Z2-7]+)</code>", adm.get("/mfa/setup").text)[1]
    sc = setup_code(w["adm"])
    adm.post("/mfa/setup", data=dict(csrf=tok(adm, "/mfa/setup"), password="wrong-password", setup_code=sc, code=mfa.totp(sec)))
    assert not user(w["adm"]).mfa_on and events(w["adm"], "mfa_failed")
    assert sec not in adm.cookies.get("session", "")                   # the pending secret is sealed in the cookie
    r = adm.post("/mfa/setup", data=dict(csrf=tok(adm, "/mfa/setup"), password=PW, setup_code=sc, code=mfa.totp(sec)))
    codes = re.findall(r"\b([A-Z2-9]{5}-[A-Z2-9]{5})\b", r.text)
    u = user(w["adm"])
    assert u.mfa_on and len(codes) == 10 and len(set(codes)) == 10 and events(w["adm"], "mfa_enrolled")
    blob = u.mfa_secret + u.mfa_recovery
    assert sec not in blob and not any(c.replace("-", "") in blob or c in blob for c in codes)
    assert len(json.loads(u.mfa_recovery)) == 10


def test_wrong_codes_lock_entry_and_the_lock_survives_a_new_session(w, monkeypatch):
    monkeypatch.setenv("MFA_REQUIRED", "1")
    sec, _ = enroll(login("adm@x.tw"), w["adm"])
    att = login("adm@x.tw"); bad = "000000" if mfa.totp(sec) != "000000" else "111111"
    for _ in range(mfa.LOCK_AFTER): att.post("/mfa/verify", data=dict(csrf=tok(att, "/mfa/verify"), code=bad))
    u = user(w["adm"]); assert u.mfa_locked_until and u.mfa_locked_until > datetime.utcnow()
    assert len(events(w["adm"], "mfa_failed")) >= mfa.LOCK_AFTER and events(w["adm"], "mfa_locked")
    again = login("adm@x.tw")                                           # a new browser does not reset it (stored in the database)
    r = again.post("/mfa/verify", data=dict(csrf=tok(again, "/mfa/verify"), code=next_code(sec, w["adm"])))
    assert "Too many wrong codes" in r.text
    assert again.get("/admin/verification", follow_redirects=False).headers["location"].startswith("/mfa/verify")
    with Session(engine) as s: x = s.get(User, w["adm"]); x.mfa_locked_until = datetime.utcnow() - timedelta(seconds=1); s.add(x); s.commit()
    again.post("/mfa/verify", data=dict(csrf=tok(again, "/mfa/verify"), code=next_code(sec, w["adm"])))
    assert again.get("/admin/verification").status_code == 200 and user(w["adm"]).mfa_fails == 0


def test_recovery_code_replaces_a_lost_authenticator_once(w, monkeypatch, mail):
    monkeypatch.setenv("MFA_REQUIRED", "1")
    sec, codes = enroll(login("adm@x.tw"), w["adm"])
    lost = login("adm@x.tw")
    lost.post("/mfa/recover", data=dict(csrf=tok(lost, "/mfa/verify"), password=PW, code="AAAAA-BBBBB"))
    lost.post("/mfa/recover", data=dict(csrf=tok(lost, "/mfa/verify"), password="nope", code=codes[0]))
    assert user(w["adm"]).mfa_on                                        # wrong code / wrong password: nothing changes
    r = lost.post("/mfa/recover", data=dict(csrf=tok(lost, "/mfa/verify"), password=PW, code=codes[0].lower()))
    u = user(w["adm"])
    assert not u.mfa_on and not u.mfa_secret and mfa.codes_left(u) == 9 and "/mfa/setup" in str(r.url)
    assert events(w["adm"], "mfa_recovery_used") and "recovery code was used" in mail[-1][1]
    assert lost.get("/admin/verification", follow_redirects=False).headers["location"].startswith("/mfa/setup")   # not signed in by it
    sec2, codes2 = enroll(lost, w["adm"])
    assert user(w["adm"]).mfa_on and len(codes2) == 10
    again = login("adm@x.tw")
    again.post("/mfa/recover", data=dict(csrf=tok(again, "/mfa/verify"), password=PW, code=codes[1]))   # old set replaced at re-enrolment
    assert user(w["adm"]).mfa_on


def test_rule_changes_need_a_recent_code(w, monkeypatch):
    monkeypatch.setenv("MFA_REQUIRED", "1")
    adm = login("adm@x.tw"); enroll(adm, w["adm"])
    t = tok(adm, "/admin/verification/profiles?q=0003")
    monkeypatch.setattr(mfa, "STEP_UP", 0)                              # the code is now "older than 10 minutes"
    r = adm.post(f"/admin/vreg/{w['ntu']}/save", data=dict(csrf=t, audit_rate="55", sources="https://www.ntu.edu.tw/x"), follow_redirects=False)
    assert r.headers["location"].startswith("/mfa/verify") and "again=1" in r.headers["location"]
    with Session(engine) as s: assert s.get(VerifyProfile, w["ntu"]).audit_rate != 55
    assert adm.get("/admin/verification/exceptions").status_code == 200   # ordinary work still runs on the 12-hour code
    r = adm.post("/admin/domain-add", data=dict(csrf=t, inst=str(w["ntu"]), domain="x.ntu.edu.tw", audience="student", source="https://www.ntu.edu.tw/x"), follow_redirects=False)
    assert r.headers["location"].startswith("/mfa/verify")
    with Session(engine) as s: assert not s.exec(select(InstitutionDomain).where(InstitutionDomain.domain == "x.ntu.edu.tw")).first()


def test_another_admin_can_reset_and_new_codes_replace_old_ones(w, monkeypatch, mail):
    monkeypatch.setenv("MFA_REQUIRED", "1")
    with Session(engine) as s:
        b = User(email="adm2@x.tw", handle="adm2", name="Adm Two", password_hash=hash_password(PW), email_verified=True, is_admin=True)
        s.add(b); s.commit(); bid = b.id
    a = login("adm@x.tw"); sec, codes = enroll(a, w["adm"])
    b = login("adm2@x.tw"); enroll(b, bid)
    assert a.post(f"/admin/users/{w['ann']}/mfa/reset", data=dict(csrf=tok(a, "/admin")), follow_redirects=False).status_code == 404   # not an admin
    assert a.post(f"/admin/users/{w['adm']}/mfa/reset", data=dict(csrf=tok(a, "/admin")), follow_redirects=False).status_code == 404   # not yourself
    a.post(f"/admin/users/{bid}/mfa/reset", data=dict(csrf=tok(a, "/admin")))
    u = user(bid)
    assert not u.mfa_on and not u.mfa_recovery
    ev = events(bid, "mfa_reset"); assert ev and ev[-1].actor_id == w["adm"]
    a.post("/mfa/codes", data=dict(csrf=tok(a, "/admin"), password="wrong"))
    assert mfa.codes_left(user(w["adm"])) == 10 and json.loads(user(w["adm"]).mfa_recovery)
    old = user(w["adm"]).mfa_recovery
    r = a.post("/mfa/codes", data=dict(csrf=tok(a, "/admin"), password=PW))
    new = re.findall(r"\b([A-Z2-9]{5}-[A-Z2-9]{5})\b", r.text)
    assert len(new) == 10 and user(w["adm"]).mfa_recovery != old and events(w["adm"], "mfa_codes_regenerated")
    with Session(engine) as s:
        x = s.get(User, w["adm"]); assert not mfa.use_recovery(x, codes[0]) and mfa.use_recovery(x, new[0])


def test_break_glass_console_reset_is_logged(w):
    with Session(engine) as s:
        u = s.get(User, w["adm"]); u.mfa_on, u.mfa_secret = True, mfa.seal("ABCDEFGH"); s.add(u); s.commit()
    assert not mfa.console_reset("ann@ntu.edu.tw")                      # students are never touched
    assert mfa.console_reset("ADM@x.tw ")
    assert not user(w["adm"]).mfa_on and events(w["adm"], "mfa_reset")[-1].actor_id == 0
