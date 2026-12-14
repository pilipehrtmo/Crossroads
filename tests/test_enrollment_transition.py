"""Final review: secure first enrollment of admin two-step sign-in (one-time setup codes), second-admin and lost-phone
flows, existing verified students during the policy change, and the review fixes (Chinese names, job catch-up,
account deletion). Each attack is tried directly, as someone holding only a stolen admin password would."""
import json, re, time
from datetime import datetime, timedelta
import pytest
from sqlmodel import Session, select
from app.db import engine
from app.models import User, StudentVerification as SV, VerificationEvent as VE, Notification, VerifyProfile, AuthToken, VerifyCase
from app.security import hash_password
from app import mfa, studentverify as SVmod, autoverify as AV, idcheck
from tests.test_autoverify import w, login, tok, send, img, req_of, user, result, PW, setup_code   # noqa: F401
from tests.test_email_mfa import mail, events, next_code   # noqa: F401

BOOT = "first-admin-setup-code-7Q2M-K9XW"


def qr_secret(c): return re.search(r"<code>([A-Z2-7]+)</code>", c.get("/mfa/setup").text)[1]


def try_setup(c, sec, setup="", pw=PW):
    return c.post("/mfa/setup", data=dict(csrf=tok(c, "/mfa/setup"), password=pw, setup_code=setup, code=mfa.totp(sec)))


def second_admin():
    with Session(engine) as s:
        b = User(email="adm2@x.tw", handle="adm2", name="Adm Two", password_hash=hash_password(PW), email_verified=True, is_admin=True)
        s.add(b); s.commit(); return b.id


@pytest.fixture()
def on(monkeypatch):
    monkeypatch.setenv("MFA_REQUIRED", "1")


# ---------- 1. first enrollment ----------
def test_a_password_alone_cannot_claim_two_step_sign_in(w, on, monkeypatch):
    monkeypatch.setenv("MFA_SETUP_CODE", BOOT)
    thief = login("adm@x.tw")                                            # knows the password, nothing else
    sec = qr_secret(thief)
    for guess in ("", "123456789012", "first-admin-setup-code", BOOT.lower()):
        try_setup(thief, sec, guess)
    u = user(w["adm"])
    assert not u.mfa_on and len(events(w["adm"], "mfa_failed")) == 4
    assert thief.get("/admin/verification", follow_redirects=False).headers["location"].startswith("/mfa/setup")


def test_first_admin_uses_the_server_settings_code_once(w, on, monkeypatch, mail):
    monkeypatch.setenv("MFA_SETUP_CODE", BOOT)
    adm = login("adm@x.tw")
    r = try_setup(adm, qr_secret(adm), BOOT)
    assert user(w["adm"]).mfa_on and "Save your recovery codes" in r.text and events(w["adm"], "mfa_bootstrap_used")
    assert any("adm@x.tw" in m[2] for m in mail)                           # every admin is told
    bid = second_admin(); b = login("adm2@x.tw")                         # the same code never works again
    try_setup(b, qr_secret(b), BOOT)
    assert not user(bid).mfa_on
    with Session(engine) as s:                                           # not even if every authenticator is later removed
        for x in s.exec(select(User).where(User.is_admin == True)).all(): x.mfa_on = False; s.add(x)
        s.commit()
    try_setup(b, qr_secret(b), BOOT)
    assert not user(bid).mfa_on


def test_server_settings_code_must_be_long_and_is_optional(w, on, monkeypatch):
    monkeypatch.setenv("MFA_SETUP_CODE", "short")
    adm = login("adm@x.tw"); try_setup(adm, qr_secret(adm), "short")
    assert not user(w["adm"]).mfa_on
    monkeypatch.delenv("MFA_SETUP_CODE")
    code = mfa.console_setup_code("adm@x.tw")                            # without the setting, the console still works
    try_setup(adm, qr_secret(adm), code)
    assert user(w["adm"]).mfa_on


def test_console_setup_code_enrolls_and_is_logged(w, on, mail):
    code = mfa.console_setup_code("ADM@x.tw ")
    assert code and re.fullmatch(r"[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}", code)
    assert mfa.console_setup_code("ann@ntu.edu.tw") is None              # students never
    with Session(engine) as s: assert code.replace("-", "") not in json.dumps([t.token_hash for t in s.exec(select(AuthToken)).all()])
    adm = login("adm@x.tw"); try_setup(adm, qr_secret(adm), code.lower())   # typed in lower case, dashes optional
    assert user(w["adm"]).mfa_on and events(w["adm"], "mfa_setup_code_issued")[-1].actor_id == 0
    assert mfa.console_setup_code("adm@x.tw") is None                    # already enrolled: reset first


# ---------- 2. second admin, lost phone, no silent reset ----------
def test_second_admin_needs_a_code_from_the_first_bound_to_their_account(w, on, mail):
    a = login("adm@x.tw"); try_setup(a, qr_secret(a), setup_code(w["adm"]))
    bid = second_admin(); b = login("adm2@x.tw")
    assert b.get("/admin", follow_redirects=False).headers["location"].startswith("/mfa/setup")
    r = a.post(f"/admin/users/{bid}/mfa/setup-code", data=dict(csrf=tok(a, "/admin")))
    code = re.search(r"([A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4})", r.text)[1]
    assert sum("adm2@x.tw" in m[2] for m in mail) >= 2                   # both admins emailed
    assert a.post(f"/admin/users/{w['ann']}/mfa/setup-code", data=dict(csrf=tok(a, "/admin")), follow_redirects=False).status_code == 404
    assert a.post(f"/admin/users/{w['adm']}/mfa/setup-code", data=dict(csrf=tok(a, "/admin")), follow_redirects=False).status_code == 404
    with Session(engine) as s:                                           # A's own reset must not let A reuse B's code
        x = s.get(User, w["adm"]); x.mfa_on = False; s.add(x); s.commit()
    a2 = login("adm@x.tw"); try_setup(a2, qr_secret(a2), code)
    assert not user(w["adm"]).mfa_on
    try_setup(b, qr_secret(b), code)
    assert user(bid).mfa_on
    b2 = login("adm2@x.tw")
    with Session(engine) as s: x = s.get(User, bid); x.mfa_on = False; s.add(x); s.commit()
    try_setup(b2, qr_secret(b2), code)                                   # single use
    assert not user(bid).mfa_on


def test_setup_codes_expire_and_issuing_needs_a_recent_code(w, on, monkeypatch):
    a = login("adm@x.tw"); try_setup(a, qr_secret(a), setup_code(w["adm"]))
    bid = second_admin()
    monkeypatch.setattr(mfa, "STEP_UP", 0)
    r = a.post(f"/admin/users/{bid}/mfa/setup-code", data=dict(csrf=tok(a, "/admin")), follow_redirects=False)
    assert r.headers["location"].startswith("/mfa/verify")
    with Session(engine) as s: assert not s.exec(select(AuthToken).where(AuthToken.user_id == bid, AuthToken.kind == "mfasetup")).first()
    code = setup_code(bid)
    with Session(engine) as s:
        for t in s.exec(select(AuthToken).where(AuthToken.user_id == bid)).all(): t.expires = datetime.utcnow() - timedelta(seconds=1); s.add(t)
        s.commit()
    b = login("adm2@x.tw"); try_setup(b, qr_secret(b), code)
    assert not user(bid).mfa_on


def test_wrong_setup_codes_lock_entry(w, on):
    thief = login("adm@x.tw"); sec = qr_secret(thief)
    for _ in range(mfa.LOCK_AFTER): try_setup(thief, sec, "AAAA-BBBB-CCCC")
    assert user(w["adm"]).mfa_locked_until and events(w["adm"], "mfa_locked")
    r = try_setup(thief, sec, setup_code(w["adm"]))                     # even a right code waits out the lock
    assert "Too many wrong codes" in r.text and not user(w["adm"]).mfa_on


def test_reset_by_another_admin_is_announced_and_gives_no_access_to_the_account(w, on, mail):
    a = login("adm@x.tw"); try_setup(a, qr_secret(a), setup_code(w["adm"]))
    bid = second_admin(); b = login("adm2@x.tw"); try_setup(b, qr_secret(b), setup_code(bid))
    mail.clear()
    r = a.post(f"/admin/users/{bid}/mfa/reset", data=dict(csrf=tok(a, "/admin")))
    code = re.search(r"([A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4})", r.text)[1]
    assert not user(bid).mfa_on and {m[0] for m in mail} >= {"adm@x.tw", "adm2@x.tw"}   # not silent
    ev = events(bid, "mfa_reset"); assert ev and ev[-1].actor_id == w["adm"]
    imp = login("adm2@x.tw")                                             # the code alone does nothing without B's password
    try_setup(imp, qr_secret(imp), code, pw="not-bs-password")
    assert not user(bid).mfa_on
    try_setup(b, qr_secret(b), code)
    assert user(bid).mfa_on


def test_recovery_code_allows_setting_up_the_new_phone_without_a_setup_code_briefly(w, on, monkeypatch):
    a = login("adm@x.tw"); sec, codes = None, None
    r = try_setup(a, qr_secret(a), setup_code(w["adm"]))
    codes = re.findall(r"\b([A-Z2-9]{5}-[A-Z2-9]{5})\b", r.text)
    lost = login("adm@x.tw")
    lost.post("/mfa/recover", data=dict(csrf=tok(lost, "/mfa/verify"), password=PW, code=codes[0]))
    assert not user(w["adm"]).mfa_on and "no setup code is needed" in lost.get("/mfa/setup").text
    r = try_setup(lost, qr_secret(lost), "")
    assert user(w["adm"]).mfa_on
    codes = re.findall(r"\b([A-Z2-9]{5}-[A-Z2-9]{5})\b", r.text)          # the new set
    other = login("adm@x.tw")
    other.post("/mfa/recover", data=dict(csrf=tok(other, "/mfa/verify"), password=PW, code=codes[0]))
    assert not user(w["adm"]).mfa_on
    monkeypatch.setattr(mfa, "REENROLL", 0)
    try_setup(other, qr_secret(other), "")
    assert not user(w["adm"]).mfa_on


# ---------- 3. existing verified students ----------
def legacy(uid, origin="real"):
    with Session(engine) as s:
        u = s.get(User, uid); u.verified, u.student_status, u.verify_expires_at, u.origin = True, "", None, origin; s.add(u); s.commit()


def test_older_badges_are_kept_and_get_the_normal_renewal_date_once(w):
    legacy(w["bob"]); legacy(w["cat"], origin="seed")
    now = datetime(2026, 12, 13, 12, 0)
    assert SVmod.set_legacy_renewal(now=now) == 1
    bob = user(w["bob"])
    assert bob.verified and SVmod.state(bob) == "verified" and bob.verify_expires_at == datetime(2027, 8, 31, 15, 59, 59)   # 23:59:59 Taipei
    assert user(w["cat"]).verify_expires_at is None                     # example accounts untouched
    with Session(engine) as s:
        n = s.exec(select(Notification).where(Notification.user_id == w["bob"])).all()
        assert len(n) == 1 and "2027-08-31" in n[0].text and "university email" in n[0].text
    assert SVmod.set_legacy_renewal(now=now) == 0                       # once
    SVmod.daily(now=now)
    assert user(w["bob"]).verified                                      # nothing is revoked before the date


def test_renewal_reminder_then_expiry_then_the_new_rules(w):
    legacy(w["bob"]); SVmod.set_legacy_renewal(now=datetime(2026, 12, 13))
    SVmod.daily(now=datetime(2027, 8, 10)); SVmod.daily(now=datetime(2027, 8, 12))
    assert len(events(w["bob"], "renew_reminder")) == 1                 # one reminder, 30 days before
    SVmod.daily(now=datetime(2027, 9, 2))
    assert not user(w["bob"]).verified and SVmod.state(user(w["bob"])) == "expired"
    send(login("bob@gmail.com"), img(5))                                # renewing under the new policy: Gmail goes to a person
    r = req_of(w["bob"]); reasons, _ = AV.explain(r.signals)
    assert r.outcome == "flag" and AV.NO_UNI_EMAIL in reasons and not user(w["bob"]).verified


def test_verified_people_cannot_change_their_own_name_but_an_admin_can(w, on):
    legacy(w["bob"])
    bob = login("bob@gmail.com"); page = bob.get("/profile").text
    assert "only an admin can change it" in page
    t = re.search(r'name="csrf" value="([^"]+)"', page)[1]
    bob.post("/profile", data=dict(csrf=t, name="Someone Else", hours="4"))
    assert user(w["bob"]).name == "Bob"
    ann = login("cat@ntu.edu.tw"); t = re.search(r'name="csrf" value="([^"]+)"', ann.get("/profile").text)[1]
    ann.post("/profile", data=dict(csrf=t, name="Cat Lin", hours="4")) # not verified: free to change
    a = login("adm@x.tw"); try_setup(a, qr_secret(a), setup_code(w["adm"]))
    a.post(f"/admin/users/{w['bob']}/name/change", data=dict(csrf=tok(a, "/admin"), name="Bob Chen", reason="x"))
    assert user(w["bob"]).name == "Bob"                                 # a reason is required
    a.post(f"/admin/users/{w['bob']}/name/change", data=dict(csrf=tok(a, "/admin"), name="Bob Chen", reason="Matches the card on file"))
    assert user(w["bob"]).name == "Bob Chen" and "'Bob' -> 'Bob Chen'" in events(w["bob"], "name_changed")[-1].note


# ---------- 4. review fixes ----------
class Inst:
    def __init__(self, i, zh, en): self.id, self.name_zh, self.name_en = i, zh, en


def test_short_chinese_names_must_match_exactly():
    nthu = Inst(1, "國立清華大學", "National Tsing Hua University")
    def name_ok(account, printed):
        lines = [(f"國立清華大學 學生證 STUDENT ID 姓名 {printed} 學號 112062512 有效期限 2030/08/31", 0.99)]
        res = idcheck.check(lines, doc_type="student_card", user_name=account, sid="112062512", inst=nthu, all_insts=[nthu], file_hash="h")
        return next(c["ok"] for c in res["checks"] if c["id"] == "name")
    assert name_ok("王小明", "王小明") and name_ok("王明", "王明")
    assert not name_ok("王小明", "王小華") and not name_ok("王明", "王華")
    assert name_ok("歐陽小明華", "歐陽小朋華")                              # 5 characters: one misread character still fits


def test_health_check_counts_days_not_runs(w):
    with Session(engine) as s:
        p = s.get(VerifyProfile, w["ntu"]); p.faculty_dirs = "https://psy.ntu.edu.tw/faculty"; s.add(p); s.commit()
    bad = lambda url, allowed=None: ("", url, "The page answered with error 503.")
    day = datetime(2027, 1, 5, 4, 41)
    for k in range(5): AV.health_check(day + timedelta(minutes=k), fetch=bad)   # restarts and catch-up runs on ONE day
    with Session(engine) as s:
        assert not s.exec(select(VerifyCase).where(VerifyCase.kind == "integration")).all()
        assert json.loads(s.get(VerifyProfile, w["ntu"]).health)["https://psy.ntu.edu.tw/faculty"]["fails"] == 1


def test_deleting_an_account_schedules_its_documents_for_deletion(w):
    w["state"]["res"] = result(fail=("name",)); bob = login("bob@gmail.com"); send(bob, img(5)); rid = req_of(w["bob"]).id
    t = re.search(r'name="csrf" value="([^"]+)"', bob.get("/profile").text)[1]
    bob.post("/profile/delete", data=dict(csrf=t, confirm="DELETE"))
    assert user(w["bob"]) is None
    SVmod.daily(now=datetime.utcnow() + timedelta(seconds=5))
    with Session(engine) as s:
        r = s.get(SV, rid); assert r.deleted_at and not r.storage_key and r.sha256   # file gone, fingerprint kept


# ---------- Taiwan-time expiry boundary: valid through the whole renewal day in Asia/Taipei ----------
def test_expiry_is_the_end_of_the_renewal_day_in_taipei():
    from zoneinfo import ZoneInfo
    from datetime import timezone as tz
    e = SVmod.expiry(datetime(2026, 12, 13, 12, 0), "08-31")
    assert e == datetime(2027, 8, 31, 15, 59, 59)                       # stored as naive UTC
    local = e.replace(tzinfo=tz.utc).astimezone(ZoneInfo("Asia/Taipei"))
    assert (local.year, local.month, local.day, local.hour, local.minute, local.second) == (2027, 8, 31, 23, 59, 59)
    assert SVmod.taipei_day(e) == "2027-08-31"
    # approved on the evening of Aug 31 in Taiwan: less than 60 days left, so the next year's Aug 31
    assert SVmod.expiry(datetime(2027, 8, 31, 14, 0), "08-31") == datetime(2028, 8, 31, 15, 59, 59)
    # 01:00 on Jan 1 in Taiwan is still Dec 31 in UTC: the Taiwan year decides
    assert SVmod.expiry(datetime(2026, 12, 31, 17, 0), "03-31") == datetime(2027, 3, 31, 15, 59, 59)


def test_badge_holds_until_23_59_59_taipei_and_ends_one_second_later(w):
    with Session(engine) as s:
        u = s.get(User, w["bob"]); u.verified, u.student_status = True, "verified"
        u.verify_expires_at = SVmod.expiry(datetime(2026, 12, 13), "08-31"); s.add(u); s.commit()
    SVmod.daily(now=datetime(2027, 8, 31, 15, 59, 59))                  # 23:59:59 on Aug 31 in Taiwan
    assert user(w["bob"]).verified
    SVmod.daily(now=datetime(2027, 8, 31, 16, 0, 0))                    # 00:00:00 on Sep 1 in Taiwan
    assert not user(w["bob"]).verified and SVmod.state(user(w["bob"])) == "expired"


def test_reminder_and_page_show_the_taipei_date(w):
    with Session(engine) as s:
        u = s.get(User, w["bob"]); u.verified, u.student_status = True, "verified"
        u.verify_expires_at = datetime(2027, 8, 31, 15, 59, 59); s.add(u); s.commit()
    assert "until the end of 2027-08-31 (Taiwan time)" in login("bob@gmail.com").get("/verify-student").text
    SVmod.daily(now=datetime(2027, 8, 10))
    with Session(engine) as s:
        n = s.exec(select(Notification).where(Notification.user_id == w["bob"])).all()
        assert n and "renews on 2027-08-31" in n[-1].text


def test_old_boundary_is_moved_once_and_nothing_else_changes(w):
    with Session(engine) as s:
        a, b, c = s.get(User, w["ann"]), s.get(User, w["bob"]), s.get(User, w["cat"])
        a.verify_expires_at = datetime(2027, 8, 31, 23, 59)              # stored by the old code
        b.verify_expires_at = datetime(2027, 1, 31, 15, 59, 59)          # already on the new boundary
        c.verify_expires_at = datetime(2027, 5, 2, 10, 30)               # some other time: not ours to change
        for x in (a, b, c): s.add(x)
        s.commit()
        assert SVmod.fix_old_boundary(s) == 1; s.commit()
        assert SVmod.fix_old_boundary(s) == 0
    assert user(w["ann"]).verify_expires_at == datetime(2027, 8, 31, 15, 59, 59)
    assert user(w["bob"]).verify_expires_at == datetime(2027, 1, 31, 15, 59, 59)
    assert user(w["cat"]).verify_expires_at == datetime(2027, 5, 2, 10, 30)
    assert events(w["ann"], "renewal_boundary")


def test_the_midnight_job_fires_right_after_midnight_in_taipei():
    from datetime import timezone as tz
    from apscheduler.triggers.cron import CronTrigger
    t = CronTrigger(hour=0, minute=0, second=30, timezone=SVmod.TAIPEI)
    nxt = t.get_next_fire_time(None, datetime(2027, 8, 31, 15, 0, tzinfo=tz.utc))
    assert nxt.astimezone(tz.utc).replace(tzinfo=None) == datetime(2027, 8, 31, 16, 0, 30)
