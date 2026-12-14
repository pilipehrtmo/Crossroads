"""Autonomous verification (app/autoverify.py, app/verifyadmin.py, app/mfa.py): the PASS / FLAG / REJECT engine,
forensic signals, audits and per-university pausing, appeals, professor sources and re-checks, integration health,
measurement and two-step codes for admins. The OCR step is replaced by a fixed result here so every rule is exact."""
import io, json, re, tempfile, time
from datetime import datetime, timedelta
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlmodel import Session, select
from app.main import app
from app.db import engine, init_db
from app.models import (User, StudentVerification as SV, VerificationEvent as VE, Institution, Affiliation, Notification, VerifyProfile,
                        VerifyCase, StudentIdRule, FacultyAudit, InstitutionDomain, DataVersion, AcademicUnit, DomainEvent, AuthToken)
from app.security import hash_password
from app import storage, idocr, idcheck, autoverify as AV, mfa, academics as AC, profverify as PV

PW = "Tr0ub4dor&3xyz"
pytestmark = pytest.mark.skipif(not str(engine.url).startswith("sqlite"), reason="needs the test SQLite database")
ALL_OK = ["readable", "kind", "university", "student_no", "name", "not_expired", "unique"]


def result(fail=(), text="國立臺灣大學 學生證 STUDENT ID"):
    return {"verdict": "approve" if not fail else "review", "hash": "",
            "checks": [{"id": c, "ok": c not in fail, "note": f"{c} {'ok' if c not in fail else 'failed'}"} for c in ALL_OK], "text": text}


def resized(data, size=(330, 205)):
    b = io.BytesIO(); Image.open(io.BytesIO(data)).resize(size).save(b, "JPEG", quality=80); return b.getvalue()


def img(seed=0, size=(320, 200)):
    im = Image.new("RGB", size, (240, 240, 235))
    for x in range(0, size[0], 16):
        for y in range(0, size[1], 16):
            if (x * 7 + y * 3 + seed * 13) % 5 == 0: im.paste((20 + seed % 50, 40, 90), (x, y, x + 12, y + 12))
    b = io.BytesIO(); im.save(b, "PNG"); return b.getvalue()


@pytest.fixture()
def w(monkeypatch):
    init_db()
    from app.main import HITS; HITS.clear()
    storage.set_verify_backend(storage.LocalStorage(tempfile.mkdtemp()))
    monkeypatch.setattr(idocr, "read_image", lambda data: [("text", 0.99)])
    monkeypatch.setattr(idocr, "read_pdf", lambda data: [("text", 0.99)])
    state = {"res": result()}
    monkeypatch.setattr(idcheck, "check", lambda *a, **k: json.loads(json.dumps(state["res"])))
    with Session(engine) as s:
        for t in (VerifyCase, VerifyProfile, Notification, VE, SV, FacultyAudit, Affiliation, AuthToken, StudentIdRule, DomainEvent, InstitutionDomain, AcademicUnit, Institution, User):
            for row in s.exec(select(t)).all(): s.delete(row)
        dv = s.get(DataVersion, AC.DOMAINS_KEY)
        if dv: s.delete(dv)
        s.commit()
        AC.do_import(s, apply=True); AC.seed_domains(s)
        ntu = s.exec(select(Institution).where(Institution.moe_code == "0003")).first()
        ids = {"ntu": ntu.id, "state": state}
        for h, email in (("ann", "ann@ntu.edu.tw"), ("bob", "bob@gmail.com"), ("cat", "cat@ntu.edu.tw")):
            u = User(email=email, handle=h, name=h.title(), password_hash=hash_password(PW), email_verified=True, student_id="")
            s.add(u); s.commit(); s.refresh(u)
            s.add(Affiliation(user_id=u.id, institution_id=ntu.id, student_id=f"B1100000{len(ids)}", sid_norm=f"B1100000{len(ids)}", kind="student")); ids[h] = u.id
        a = User(email="adm@x.tw", handle="adm", name="Adm", password_hash=hash_password(PW), email_verified=True, is_admin=True)
        s.add(a); s.commit(); ids["adm"] = a.id
        s.add(VerifyProfile(institution_id=ntu.id, audit_rate=0)); s.commit()
        return ids


def login(email):
    c = TestClient(app)
    t = re.search(r'name="csrf" value="([^"]+)"', c.get("/login").text)[1]
    c.post("/login", data=dict(csrf=t, email=email, password=PW)); return c


def tok(c, path="/verify-student"): return re.search(r'name="csrf" value="([^"]+)"', c.get(path).text)[1]


def send(c, data, name="card.png", mime="image/png"):
    return c.post("/verify-student/upload", data=dict(csrf=tok(c), doc_type="student_card", consent="1"), files={"file": (name, data, mime)})


def req_of(uid):
    with Session(engine) as s: return s.exec(select(SV).where(SV.user_id == uid).order_by(SV.id.desc())).first()


def user(uid):
    with Session(engine) as s: return s.get(User, uid)


def setup_code(uid):
    """A one-time setup code for this admin, as another admin or the console would issue it."""
    with Session(engine) as s: return mfa.make_setup_code(s, s.get(User, uid), 0, "issued in a test")


# ---------- forensics ----------
def test_editing_software_and_resaved_pdf_are_signals():
    im = Image.new("RGB", (40, 30)); ex = im.getexif(); ex[305] = "Adobe Photoshop 25.0"
    b = io.BytesIO(); im.save(b, "JPEG", exif=ex.tobytes())
    assert [x[0] for x in AV.meta_signals(b.getvalue())] == ["img_editor"]
    pdf = b"%PDF-1.7\n1 0 obj<</Producer (Canva)>>endobj\n%%EOF\nmore\n%%EOF\n"
    assert {x[0] for x in AV.meta_signals(pdf)} == {"pdf_editor", "pdf_resaved"}
    assert AV.meta_signals(img()) == []


def test_perceptual_hash_finds_near_copies():
    a = AV.dhash(img(1)); b = AV.dhash(resized(img(1))); c = AV.dhash(img(4))
    assert len(a) == 256 and AV.hamming(a, b) <= AV.NEAR_BITS and AV.hamming(a, c) > AV.NEAR_BITS


# ---------- PASS / FLAG / REJECT ----------
def test_pass_is_automatic_and_needs_no_admin(w):
    send(login("ann@ntu.edu.tw"), img(1))
    r = req_of(w["ann"])
    assert r.outcome == "pass" and r.state == "verified" and r.reviewer_id is None and user(w["ann"]).verified
    with Session(engine) as s:
        assert not s.exec(select(Notification).where(Notification.kind == "verify_queue")).all()   # no admin was asked


def test_failed_check_is_flagged_with_reasons_never_rejected(w):
    w["state"]["res"] = result(fail=("readable", "name"))
    send(login("ann@ntu.edu.tw"), img(1))
    r = req_of(w["ann"])
    why, _ = AV.explain(r.signals)
    assert r.outcome == "flag" and r.state == "needs_review" and any("readable" in x for x in why) and any("name" in x for x in why)


def test_risk_signal_flags_even_when_every_check_passes(w):
    im = Image.new("RGB", (60, 40)); ex = im.getexif(); ex[305] = "GIMP 2.10"
    b = io.BytesIO(); im.save(b, "JPEG", exif=ex.tobytes())
    send(login("ann@ntu.edu.tw"), b.getvalue(), "card.jpg", "image/jpeg")
    r = req_of(w["ann"])
    assert r.outcome == "flag" and r.risk >= AV.RISK_PASS and r.state == "needs_review"


def test_unconfirmed_email_is_flagged(w):
    with Session(engine) as s: u = s.get(User, w["ann"]); u.email_verified = False; s.add(u); s.commit()
    send(login("ann@ntu.edu.tw"), img(1))
    assert req_of(w["ann"]).outcome == "flag"


def test_student_number_format_and_template_words(w):
    with Session(engine) as s:
        s.add(StudentIdRule(institution_id=w["ntu"], pattern=r"[A-Z]\d{8}")); s.commit()
        p = s.get(VerifyProfile, w["ntu"]); p.doc_keywords = json.dumps({"student_card": ["國立臺灣大學", "學生證"]}); s.add(p); s.commit()
    send(login("ann@ntu.edu.tw"), img(1))
    assert req_of(w["ann"]).outcome == "pass"                         # B11000001 fits, both words are printed
    w["state"]["res"] = result(text="某某大學 學生證")
    send(login("cat@ntu.edu.tw"), img(2))
    why, _ = AV.explain(req_of(w["cat"]).signals)
    assert req_of(w["cat"]).outcome == "flag" and any("國立臺灣大學" in x for x in why)
    with Session(engine) as s:
        a = s.exec(select(Affiliation).where(Affiliation.user_id == w["bob"])).first(); a.student_id = "12345"; s.add(a); s.commit()
    w["state"]["res"] = result()
    send(login("bob@gmail.com"), img(3))
    why, _ = AV.explain(req_of(w["bob"]).signals)
    assert req_of(w["bob"]).outcome == "flag" and any("format" in x for x in why)


def test_exact_copy_of_a_verified_document_is_rejected_and_can_be_appealed(w):
    data = img(1)
    send(login("ann@ntu.edu.tw"), data)
    assert req_of(w["ann"]).state == "verified"
    bob = login("bob@gmail.com"); send(bob, data)
    r = req_of(w["bob"])
    assert r.outcome == "reject" and r.state == "rejected" and r.reviewer_id is None and "appeal" in r.reason
    assert "Appeal" in bob.get("/verify-student").text
    bob.post(f"/verify-student/{r.id}/appeal", data=dict(csrf=tok(bob), text="This is my own card, my sister uploaded it by mistake."))
    with Session(engine) as s:
        c = s.exec(select(VerifyCase).where(VerifyCase.kind == "appeal")).one(); cid = c.id
    adm = login("adm@x.tw")
    adm.post(f"/admin/vcase/{cid}/overturn", data=dict(csrf=tok(adm, "/admin/verification/exceptions"), note="Checked with the student by phone."))
    assert req_of(w["bob"]).state == "verified" and user(w["bob"]).verified


def test_near_duplicate_on_another_account_is_flagged(w):
    send(login("ann@ntu.edu.tw"), img(1))
    w["state"]["res"] = result(fail=("student_no",))                # a resized copy of Ann's card shows Ann's number, not Cat's
    send(login("cat@ntu.edu.tw"), resized(img(1)), "card.jpg", "image/jpeg")
    r = req_of(w["cat"])
    assert r.outcome == "flag" and "near_duplicate" in r.signals


def test_same_template_cards_of_two_students_both_pass(w):
    send(login("ann@ntu.edu.tw"), img(1))
    send(login("cat@ntu.edu.tw"), resized(img(1)), "card.jpg", "image/jpeg")   # looks alike, but shows Cat's own number (check passed)
    assert req_of(w["cat"]).outcome == "pass" and "near_duplicate" not in req_of(w["cat"]).signals


def test_personal_email_alone_is_flagged_never_passed_or_rejected(w):
    send(login("bob@gmail.com"), img(5))                              # gmail: OCR matches, but no university email
    r = req_of(w["bob"]); reasons, _ = AV.explain(r.signals)
    assert r.outcome == "flag" and r.state == "needs_review" and AV.NO_UNI_EMAIL in reasons and not user(w["bob"]).verified


# ---------- audits, kill switches ----------
def test_audits_sample_and_two_overturns_pause_only_that_university(w):
    with Session(engine) as s: p = s.get(VerifyProfile, w["ntu"]); p.audit_rate = 100; s.add(p); s.commit()
    send(login("ann@ntu.edu.tw"), img(1)); send(login("cat@ntu.edu.tw"), img(9))
    with Session(engine) as s: cases = s.exec(select(VerifyCase).where(VerifyCase.kind == "audit")).all(); ids = [c.id for c in cases]
    assert len(ids) == 2
    adm = login("adm@x.tw")
    for cid in ids:
        adm.post(f"/admin/vcase/{cid}/overturn", data=dict(csrf=tok(adm, "/admin/verification/exceptions"), note="Card number belongs to someone else."))
    assert not user(w["ann"]).verified and user(w["ann"]).student_status == "revoked"
    with Session(engine) as s:
        p = s.get(VerifyProfile, w["ntu"]); assert not p.auto_student and "overturned" in p.paused_reason
        assert s.exec(select(VerifyCase).where(VerifyCase.kind == "paused", VerifyCase.status == "open")).first()
        assert AV.profile(s, s.exec(select(Institution).where(Institution.moe_code == "0002")).first().id).auto_student   # other universities untouched
    send(login("bob@gmail.com"), img(5))
    why, _ = AV.explain(req_of(w["bob"]).signals)
    assert req_of(w["bob"]).outcome == "flag" and any("paused" in x for x in why)


def test_global_switch_still_works(w, monkeypatch):
    monkeypatch.setenv("VERIFY_AUTO", "0")
    send(login("ann@ntu.edu.tw"), img(1))
    assert req_of(w["ann"]).state == "needs_review"


# ---------- professors ----------
DIR = "<html><p>Lin, Mei-Ling 林美玲 Associate Professor, Department of Psychology mllin@ntu.edu.tw</p></html>"


def prof(s, ntu, url=""):
    u = User(email="mllin@ntu.edu.tw", handle="mllin", name="Mei-Ling Lin", role="faculty", faculty_status="pending", title="Associate Professor",
             faculty="Department of Psychology", faculty_url=url, password_hash=hash_password(PW), email_verified=True)
    s.add(u); s.commit(); s.refresh(u)
    AC.attach(s, u, s.get(Institution, ntu), kind="professor"); s.commit(); return u


def test_professor_found_in_the_reviewed_directory_without_a_user_link(w, monkeypatch):
    calls = []
    monkeypatch.setattr(PV, "fetch_page", lambda url, timeout=8.0, allowed=None: (calls.append(url) or (DIR, url, "")))
    with Session(engine) as s:
        p = s.get(VerifyProfile, w["ntu"]); p.faculty_dirs = "https://psy.ntu.edu.tw/faculty"; s.add(p); s.commit()
        u = prof(s, w["ntu"]); PV.run_check(s, u); s.refresh(u)
        assert u.faculty_status == "verified" and calls == ["https://psy.ntu.edu.tw/faculty"]
        a = s.exec(select(FacultyAudit).where(FacultyAudit.user_id == u.id, FacultyAudit.action == "auto_check")).first()
        assert "faculty directory" in a.reason                            # provenance is recorded


def test_professor_kill_switch(w, monkeypatch):
    monkeypatch.setattr(PV, "fetch_page", lambda url, timeout=8.0, allowed=None: (DIR, url, ""))
    with Session(engine) as s:
        p = s.get(VerifyProfile, w["ntu"]); p.auto_prof = False; s.add(p); s.commit()
        u = prof(s, w["ntu"], "https://psy.ntu.edu.tw/faculty"); PV.run_check(s, u); s.refresh(u)
        assert u.faculty_status == "pending"


def test_recheck_opens_a_case_after_two_misses_and_ignores_outages(w):
    with Session(engine) as s:
        u = prof(s, w["ntu"], "https://psy.ntu.edu.tw/faculty"); u.faculty_status, u.is_faculty = "verified", True; s.add(u); s.commit(); uid = u.id
    down = lambda url, allowed=None: ("", url, "Could not open the page (ConnectError).")
    gone = lambda url, allowed=None: ("<p>Someone else entirely</p>", url, "")
    t0 = datetime.utcnow()
    assert AV.recheck_professors(t0, fetch=down) == {"unreachable": 1}
    assert AV.recheck_professors(t0 + timedelta(days=31), fetch=gone) == {"missing": 1}
    assert AV.recheck_professors(t0 + timedelta(days=62), fetch=gone) == {"missing": 1, "cases": 1}
    with Session(engine) as s:
        assert s.exec(select(VerifyCase).where(VerifyCase.kind == "prof_recheck", VerifyCase.user_id == uid)).one()
        assert s.get(User, uid).faculty_status == "verified"            # nothing changed automatically
    assert AV.recheck_professors(t0 + timedelta(days=93), fetch=lambda url, allowed=None: (DIR, url, "")) == {"listed": 1}


def test_health_check_opens_one_case_after_three_failed_days(w):
    with Session(engine) as s:
        p = s.get(VerifyProfile, w["ntu"]); p.faculty_dirs = "https://psy.ntu.edu.tw/faculty"; s.add(p); s.commit()
    bad = lambda url, allowed=None: ("", url, "The page answered with error 503.")
    for d in range(4): AV.health_check(datetime.utcnow() + timedelta(days=d), fetch=bad)
    with Session(engine) as s:
        assert len(s.exec(select(VerifyCase).where(VerifyCase.kind == "integration")).all()) == 1


# ---------- admin pages, registry, measurement ----------
def test_admin_pages_and_registry_validation(w):
    assert login("ann@ntu.edu.tw").get("/admin/verification/exceptions").status_code == 404
    adm = login("adm@x.tw")
    for path in ("/admin/verification/exceptions", "/admin/verification/profiles", "/admin/verification/profiles?q=0003", "/admin/verification/metrics"):
        assert adm.get(path).status_code == 200, path
    t = tok(adm, "/admin/verification/profiles?q=0003")
    r = adm.post(f"/admin/vreg/{w['ntu']}/save", data=dict(csrf=t, faculty_dirs="https://evil.example.com/list", sources="https://www.ntu.edu.tw/x", audit_rate="10"))
    assert "e=dirs" in str(r.url)
    r = adm.post(f"/admin/vreg/{w['ntu']}/save", data=dict(csrf=t, faculty_dirs="https://psy.ntu.edu.tw/faculty", sources="", audit_rate="10"))
    assert "e=sources" in str(r.url)
    adm.post(f"/admin/vreg/{w['ntu']}/save", data=dict(csrf=t, faculty_dirs="https://psy.ntu.edu.tw/faculty", sources="https://psy.ntu.edu.tw/faculty",
                                                     audit_rate="15", methods=["document", "sso"], auto_prof="1"))
    with Session(engine) as s:
        p = s.get(VerifyProfile, w["ntu"])
        assert p.faculty_dirs == "https://psy.ntu.edu.tw/faculty" and p.audit_rate == 15 and p.student_methods == "document"   # sso refused until tested
        assert not p.auto_student and p.auto_prof and p.validated_at


def test_metrics_count_automatic_and_manual(w):
    send(login("ann@ntu.edu.tw"), img(1))
    w["state"]["res"] = result(fail=("name",)); send(login("cat@ntu.edu.tw"), img(7))
    adm = login("adm@x.tw"); r = req_of(w["cat"])
    adm.post(f"/admin/verification/{r.id}/approve", data=dict(csrf=tok(adm, "/admin/verification")))
    with Session(engine) as s: m = AV.metrics(s)
    assert m["decided"] == 2 and m["auto"] == 1 and m["manual"] == 1 and m["automated_rate"] == 50.0 and m["precision"] is None


# ---------- two-step codes ----------
def test_totp_matches_rfc_6238_and_seal_roundtrip():
    sec = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"           # "12345678901234567890"
    assert mfa.totp(sec, 59) == "287082" and mfa.totp(sec, 1111111109) == "081804"
    blob = mfa.seal(sec); assert sec not in blob and mfa.unseal(blob) == sec
    with pytest.raises(ValueError): mfa.unseal(blob[:-4] + ("AAAA" if not blob.endswith("AAAA") else "BBBB"))


def test_admin_needs_a_two_step_code_for_documents_and_decisions(w, monkeypatch):
    monkeypatch.setenv("MFA_REQUIRED", "1")
    w["state"]["res"] = result(fail=("name",)); send(login("ann@ntu.edu.tw"), img(1)); r = req_of(w["ann"])
    adm = login("adm@x.tw")
    g = adm.get(f"/admin/verification/{r.id}/file", follow_redirects=False)
    assert g.status_code == 303 and g.headers["location"].startswith("/mfa/setup")
    adm.post(f"/admin/verification/{r.id}/approve", data=dict(csrf=tok(adm, "/admin/verification")))
    assert req_of(w["ann"]).state == "needs_review"                   # no decision without the code
    page = adm.get("/mfa/setup").text
    sec = re.search(r"<code>([A-Z2-7]+)</code>", page)[1]
    sc = setup_code(w["adm"])
    adm.post("/mfa/setup", data=dict(csrf=tok(adm, "/mfa/setup"), password=PW, setup_code=sc, code="000000" if mfa.totp(sec) != "000000" else "111111"))
    assert not user(w["adm"]).mfa_on
    adm.post("/mfa/setup", data=dict(csrf=tok(adm, "/mfa/setup"), password=PW, setup_code=sc, code=mfa.totp(sec)))
    assert user(w["adm"]).mfa_on and sec not in user(w["adm"]).mfa_secret
    assert adm.get(f"/admin/verification/{r.id}/file", follow_redirects=False).status_code == 200
    fresh = login("adm@x.tw")                                         # a new browser session needs the code again
    assert fresh.get(f"/admin/verification/{r.id}/file", follow_redirects=False).headers["location"].startswith("/mfa/verify")


# ---------- fixes from the independent review ----------
def test_codes_are_single_use_and_setup_cannot_replace_an_authenticator(w, monkeypatch):
    monkeypatch.setenv("MFA_REQUIRED", "1")
    adm = login("adm@x.tw")
    sec = re.search(r"<code>([A-Z2-7]+)</code>", adm.get("/mfa/setup").text)[1]
    code = mfa.totp(sec)
    adm.post("/mfa/setup", data=dict(csrf=tok(adm, "/mfa/setup"), password=PW, setup_code=setup_code(w["adm"]), code=code))
    assert user(w["adm"]).mfa_on
    other = login("adm@x.tw")
    other.post("/mfa/verify", data=dict(csrf=tok(other, "/mfa/verify"), code=code))      # the same code again: refused
    assert other.get("/admin/verification/exceptions").status_code == 200
    assert other.post("/admin/vcases/bulk/resolve", data=dict(csrf=tok(other, "/admin/verification/exceptions")), follow_redirects=False).headers["location"].startswith("/mfa/verify")
    other.post("/mfa/setup", data=dict(csrf=tok(other, "/mfa/verify"), password=PW, setup_code=setup_code(w["adm"]), code="123456"))   # cannot swap in a new authenticator
    assert mfa.unseal(user(w["adm"]).mfa_secret) == sec


def test_duplicate_rejection_respects_switches_and_deleted_accounts(w, monkeypatch):
    data = img(1)
    send(login("ann@ntu.edu.tw"), data)
    with Session(engine) as s: p = s.get(VerifyProfile, w["ntu"]); p.auto_student = False; s.add(p); s.commit()
    send(login("bob@gmail.com"), data)
    assert req_of(w["bob"]).outcome == "flag"                          # switched off: a person decides, even a duplicate
    with Session(engine) as s:
        p = s.get(VerifyProfile, w["ntu"]); p.auto_student = True; s.add(p)
        s.delete(s.get(User, w["ann"])); s.commit()                     # the first account no longer exists
    send(login("cat@ntu.edu.tw"), data)
    assert req_of(w["cat"]).outcome == "flag"


def test_metrics_count_each_document_once(w):
    data = img(1)
    send(login("ann@ntu.edu.tw"), data); send(login("bob@gmail.com"), data)   # pass, then an automatic rejection
    bob = login("bob@gmail.com"); r = req_of(w["bob"])
    bob.post(f"/verify-student/{r.id}/appeal", data=dict(csrf=tok(bob), text="It really is mine, please check again."))
    with Session(engine) as s: cid = s.exec(select(VerifyCase).where(VerifyCase.kind == "appeal")).one().id
    adm = login("adm@x.tw"); adm.post(f"/admin/vcase/{cid}/overturn", data=dict(csrf=tok(adm, "/admin/verification/exceptions"), note="Confirmed by phone."))
    with Session(engine) as s: m = AV.metrics(s)
    assert m["decided"] == 2 and m["auto"] == 2 and m["automated_rate"] == 100.0 and m["frr"] == 100.0 and m["far"] == 0.0


def test_signup_document_is_decided_once_the_email_is_confirmed(w):
    with Session(engine) as s: u = s.get(User, w["ann"]); u.email_verified = False; s.add(u); s.commit()
    send(login("ann@ntu.edu.tw"), img(1))
    assert req_of(w["ann"]).outcome == "flag"
    with Session(engine) as s:
        u = s.get(User, w["ann"]); u.email_verified = True; s.add(u); s.commit()
        PV.on_email_verified(s, u, "test")
    assert req_of(w["ann"]).state == "verified"
