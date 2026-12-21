"""Automatic student-document check: reads a (synthetic) student ID card on our own server and approves only when the
university, student number and name all match the account; anything else waits for an admin with the reasons."""
import io, json, os, re, tempfile
from datetime import date
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont
from sqlmodel import Session, select
from app.main import app
from app.db import engine, init_db
from app.models import User, StudentVerification as SV, VerificationEvent as VE, Institution, Affiliation, Notification, InstitutionDomain
from app.security import hash_password
from app import storage, idocr, idcheck

PW = "Tr0ub4dor&3xyz"
FONT = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
needs_ocr = pytest.mark.skipif(not (idocr.available() and os.path.exists(FONT)), reason="OCR models or a CJK font not installed")


def card(uni_zh="國立清華大學", uni_en="National Tsing Hua University", name="王小明  WANG, XIAO-MING", sid="112062512", valid="2030/08/31"):
    f = lambda n: ImageFont.truetype(FONT, n, index=2)
    im = Image.new("RGB", (1000, 630), (245, 243, 236)); d = ImageDraw.Draw(im)
    d.rectangle([0, 0, 1000, 110], fill=(110, 30, 60)); d.text((40, 18), uni_zh, font=f(44), fill="white"); d.text((40, 70), uni_en, font=f(24), fill="white")
    d.text((40, 140), "學生證  STUDENT ID CARD", font=f(36), fill=(110, 30, 60))
    y = 220
    for k, v in (("姓名 Name", name), ("學號 Student No.", sid), ("有效期限 Valid Thru", valid)):
        d.text((40, y), k, font=f(22), fill=(90, 90, 90)); d.text((40, y + 28), v, font=f(32), fill=(20, 20, 20)); y += 80
    b = io.BytesIO(); im.save(b, "JPEG", quality=80); return b.getvalue()


@pytest.fixture()
def env():
    init_db()
    from app.main import HITS; HITS.clear()
    storage.set_verify_backend(storage.LocalStorage(tempfile.mkdtemp()))
    with Session(engine) as s:
        for t in (Notification, VE, SV, Affiliation, User, InstitutionDomain, Institution):
            for row in s.exec(select(t)).all(): s.delete(row)
        s.commit()
        nthu = Institution(moe_code="0002", name_zh="國立清華大學", name_en="National Tsing Hua University")
        ntu = Institution(moe_code="0001", name_zh="國立臺灣大學", name_en="National Taiwan University")
        s.add(nthu); s.add(ntu); s.commit(); s.refresh(nthu); s.refresh(ntu)
        s.add(InstitutionDomain(institution_id=nthu.id, domain="gapp.nthu.edu.tw", audience="student")); s.commit()   # automatic approval needs a university email
        ids = {}
        for h, name, sid in (("ming", "Wang Xiao-Ming", "112062512"), ("mei", "Chen Mei-Ling", "112062513")):
            u = User(email=f"{h}@gapp.nthu.edu.tw", handle=h, name=name, password_hash=hash_password(PW), email_verified=True, student_id=sid)
            s.add(u); s.commit(); s.refresh(u)
            s.add(Affiliation(user_id=u.id, institution_id=nthu.id, student_id=sid, sid_norm=sid, kind="student")); ids[h] = u.id
        a = User(email="adm@x.tw", handle="adm", name="Adm", password_hash=hash_password(PW), email_verified=True, is_admin=True)
        s.add(a); s.commit(); ids["adm"] = a.id
        return ids


def login(email):
    c = TestClient(app)
    t = re.search(r'name="csrf" value="([^"]+)"', c.get("/login").text)[1]
    c.post("/login", data=dict(csrf=t, email=email, password=PW)); return c


def send(c, data):
    t = re.search(r'name="csrf" value="([^"]+)"', c.get("/verify-student").text)[1]
    return c.post("/verify-student/upload", data=dict(csrf=t, doc_type="student_card", consent="1"), files={"file": ("id.jpg", data, "image/jpeg")})


@needs_ocr
def test_matching_card_is_approved_automatically_and_no_text_is_kept(env):
    send(login("ming@gapp.nthu.edu.tw"), card())
    with Session(engine) as s:
        u = s.get(User, env["ming"]); r = s.exec(select(SV).where(SV.user_id == u.id)).one()
        assert u.verified and u.student_status == "verified" and r.state == "verified" and r.reviewer_id is None
        d = json.loads(r.auto_check)
        assert d["verdict"] == "approve" and all(c["ok"] for c in d["checks"])
        assert "112062512" not in r.auto_check and "王小明" not in r.auto_check   # the document's text is never stored


@needs_ocr
@pytest.mark.parametrize("kw,failed", [
    (dict(uni_zh="國立臺灣大學", uni_en="National Taiwan University"), "university"),
    (dict(sid="112062599"), "student_no"),
    (dict(name="林怡君  LIN, YI-CHUN"), "name"),
    (dict(valid="2021/08/31"), "not_expired"),
])
def test_any_mismatch_waits_for_an_admin(env, kw, failed):
    send(login("ming@gapp.nthu.edu.tw"), card(**kw))
    with Session(engine) as s:
        u = s.get(User, env["ming"]); r = s.exec(select(SV).where(SV.user_id == u.id)).one()
        assert not u.verified and u.student_status == "needs_review" and r.state == "needs_review"
        bad = [c["id"] for c in json.loads(r.auto_check)["checks"] if not c["ok"]]
        assert failed in bad


@needs_ocr
def test_same_file_from_another_account_waits(env):
    data = card()
    send(login("ming@gapp.nthu.edu.tw"), data)
    send(login("mei@gapp.nthu.edu.tw"), data)          # Mei sends Ming's card: number and name differ, and the file is reused
    with Session(engine) as s:
        r = s.exec(select(SV).where(SV.user_id == env["mei"])).one()
        bad = [c["id"] for c in json.loads(r.auto_check)["checks"] if not c["ok"]]
        assert {"unique", "student_no", "name"} <= set(bad)
        ming = s.exec(select(SV).where(SV.user_id == env["ming"])).one()
        if ming.state == "verified":   # Ming's card was approved, so the same file on another account is a deterministic rejection (autoverify.py)
            assert r.state == "rejected" and r.outcome == "reject" and r.reviewer_id is None and "already verified another account" in r.reason
        else:
            assert r.state == "needs_review" and r.outcome == "flag"


def test_auto_approval_can_be_switched_off(env, monkeypatch):
    monkeypatch.setenv("VERIFY_AUTO", "0")
    if not (idocr.available() and os.path.exists(FONT)): pytest.skip("needs OCR")
    send(login("ming@gapp.nthu.edu.tw"), card())
    with Session(engine) as s:
        r = s.exec(select(SV).where(SV.user_id == env["ming"])).one()
        assert r.state == "needs_review" and json.loads(r.auto_check)["verdict"] == "approve"


def test_admin_panel_shows_waiting_documents_and_can_rerun_the_check(env, monkeypatch):
    if not os.path.exists(FONT): pytest.skip("needs a CJK font to draw the test card")
    monkeypatch.setenv("VERIFY_OCR", "0")      # unreadable: stays waiting
    send(login("ming@gapp.nthu.edu.tw"), card())
    a = login("adm@x.tw")
    page = a.get("/admin").text
    assert "1 student document waiting for you" in page and "Wang Xiao-Ming" in page and "ID sent · waiting review" in page
    q = a.get("/admin/verification").text
    assert "Readable" in q and "Run the check again" in q
    monkeypatch.setenv("VERIFY_OCR", "1")
    with Session(engine) as s: rid = s.exec(select(SV.id)).one()
    t = re.search(r'name="csrf" value="([^"]+)"', q)[1]
    r = a.post(f"/admin/verification/{rid}/check", data=dict(csrf=t), follow_redirects=False)
    assert r.status_code in (302, 303)
    if idocr.available() and os.path.exists(FONT):
        with Session(engine) as s: assert s.get(SV, rid).state == "verified"


def test_dates_and_roc_years():
    assert idcheck.dates_in("有效期限 116/08/31") == [date(2027, 8, 31)]
    assert idcheck.dates_in("Valid 2027-09-30, issued 2023.09.01") == [date(2027, 9, 30), date(2023, 9, 1)]


@needs_ocr
def test_admins_get_a_bell_only_when_the_check_needs_a_person(env):
    bells = lambda: [n.text for n in Session(engine).exec(select(Notification).where(Notification.user_id == env["adm"], Notification.kind == "verify_queue")).all()]
    send(login("ming@gapp.nthu.edu.tw"), card())                       # passes: approved, nobody is bothered
    assert bells() == []
    send(login("mei@gapp.nthu.edu.tw"), card(name="陳美玲  CHEN, MEI-LING", sid="112062599"))   # number differs: a person must look
    b = bells()
    assert len(b) == 1 and "Mei-Ling" in b[0] and "student number" in b[0]
