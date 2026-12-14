"""Student verification: a "Verified student" badge needs an uploaded proof of enrollment that was checked.

Flow: the student uploads ONE document (student ID card, enrollment certificate, student status document or another
official university document) -> the automatic check (idcheck.py: our own server reads the document and compares the
university, student number and name with the account) approves it when EVERY check passes; otherwise an admin reviews
it, with the failed checks listed -> approve / ask for a clearer document / reject (with a reason the student sees) ->
the original file is deleted 14 days after approval or 30 days after a rejection; only the decision, the checks,
dates and document type are kept (never the document's text). The automatic check never rejects anyone, and admins
can withdraw an automatic approval like any other. VERIFY_AUTO=0 turns automatic approval off (checks still run).

Statuses of a person (User.student_status):
  ""/pending      no document yet                    needs_review     a document waits for an admin
  action_required the admin asked for a clearer one  verified         approved (User.verified = True)
  rejected        not accepted (may upload again)    expired          the yearly renewal date passed
  revoked         an admin withdrew the badge (fraud, mistake), with a reason
Accounts verified by an admin before document checks existed keep their badge and show as "verified (before document
checks)" to admins, who can ask them for a document; nothing about them is changed automatically.

Security: documents live in a separate PRIVATE bucket (storage.verify_backend), are fetched only through
/admin/verification/{id}/file by an admin, every view is logged (VerificationEvent), responses are not cached, and no
page, email or URL ever contains the storage key. Images are re-encoded (removes location and camera data); PDFs with
scripts, attachments or launch actions are refused.
"""
import hmac, io, json, os, re, secrets
from datetime import datetime, timedelta, timezone
from fastapi import Request, Depends, Form, HTTPException, UploadFile, File
from fastapi.responses import Response
from sqlmodel import Session, select
from .db import get_session, engine
from .models import User, StudentVerification as SV, VerificationEvent as VE
from .main import app, render, me, go, limited
from . import storage

MAX_BYTES = 5 * 1024 * 1024
KEEP_APPROVED = timedelta(days=int(os.getenv("VERIFY_KEEP_APPROVED_DAYS", "14")))
KEEP_REJECTED = timedelta(days=int(os.getenv("VERIFY_KEEP_REJECTED_DAYS", "30")))
DEFAULT_RENEWAL = os.getenv("VERIFY_RENEWAL_MMDD", "08-31")   # used when the student's institution has no rule of its own
MIN_VALID = timedelta(days=60)   # approved shortly before the renewal date: valid until the following year's date
DOC_TYPES = {"student_card": "Student ID card", "enrollment_certificate": "Enrollment certificate (在學證明)",
             "status_document": "Student status document", "other": "Other official university document"}
OPEN_STATES = ("", "pending", "action_required", "rejected", "expired")   # states in which a new upload is accepted


class DocError(Exception): pass


def state(u) -> str:
    """The person's verification state, reading old accounts honestly: an admin badge from before document checks
    counts as verified (legacy) without inventing any document."""
    if not u: return ""
    st = getattr(u, "student_status", "") or ""
    if not st and u.verified: return "verified"
    return st or "pending"


def legacy(u) -> bool:
    return bool(u) and u.verified and not (getattr(u, "student_status", "") or "")


def renewal_for(u):
    """MM-DD of the yearly renewal for this person: their institution's rule (when set) or the default."""
    try:
        from .academics import renewal_mmdd
        return renewal_mmdd(u) or DEFAULT_RENEWAL
    except Exception:
        return DEFAULT_RENEWAL


# Badges are valid through the WHOLE renewal day in Taiwan: until MM-DD 23:59:59 Asia/Taipei.
# Taiwan is UTC+8 all year (no daylight saving since 1979), so a fixed offset is exact and needs no tz database.
# The database stores naive UTC, like every other time here: Aug 31 23:59:59 Taipei is stored as Aug 31 15:59:59.
TAIPEI = timezone(timedelta(hours=8), "Asia/Taipei")


def renewal_end(year: int, m: int, d: int) -> datetime:
    """MM-DD 23:59:59 in Taipei, as naive UTC (how the database stores times)."""
    return datetime(year, m, d, 23, 59, 59, tzinfo=TAIPEI).astimezone(timezone.utc).replace(tzinfo=None)


def taipei_day(dt) -> str:
    """The Taiwan calendar date of a stored (naive UTC) time, e.g. for "valid until 2027-08-31"."""
    return dt.replace(tzinfo=timezone.utc).astimezone(TAIPEI).strftime("%Y-%m-%d") if dt else ""


def expiry(now: datetime, mmdd: str) -> datetime:
    """The next renewal day at least MIN_VALID away, ending 23:59:59 Taipei. now and the result are naive UTC.
    A badge is valid while now <= this value; daily() expires it once now is past it."""
    m, d = (int(x) for x in mmdd.split("-"))
    e = renewal_end(now.replace(tzinfo=timezone.utc).astimezone(TAIPEI).year, m, d)
    while e - now < MIN_VALID: e = renewal_end(e.replace(tzinfo=timezone.utc).astimezone(TAIPEI).year + 1, m, d)
    return e



def fix_old_boundary(s) -> int:
    """Badges stored before this change end at MM-DD 23:59:00 UTC (07:59 the next morning in Taiwan). Move them to the
    intended MM-DD 23:59:59 Taipei. Only that exact old time is touched, the date never changes; safe to run again."""
    n = 0
    for u in s.exec(select(User).where(User.verify_expires_at != None)).all():
        e = u.verify_expires_at
        if (e.hour, e.minute, e.second, e.microsecond) == (23, 59, 0, 0):
            u.verify_expires_at = renewal_end(e.year, e.month, e.day); s.add(u)
            log(s, u.id, "renewal_boundary", None, None, f"expiry moved from {e:%Y-%m-%d %H:%M} UTC to {taipei_day(u.verify_expires_at)} 23:59:59 Taipei")
            n += 1
    return n


def check_doc(data: bytes):
    """(ext, mime, clean bytes) for an acceptable proof document, else DocError. Checked by content, not by name."""
    if not data: raise DocError("The file is empty.")
    if len(data) > MAX_BYTES: raise DocError("The file is larger than 5 MB. Take a smaller photo or export a smaller PDF.")
    if data[:5] == b"%PDF-":
        low = data.lower()
        for bad in (b"/javascript", b"/js ", b"/js(", b"/js<", b"/launch", b"/embeddedfile", b"/richmedia", b"/xfa"):
            if bad in low: raise DocError("This PDF contains scripts or attachments. Print it to a new PDF or upload a photo instead.")
        try:
            from pypdf import PdfReader
            n = len(PdfReader(io.BytesIO(data)).pages)
        except Exception:
            raise DocError("This PDF could not be read. Upload another copy or a photo.")
        if n > 10: raise DocError("The PDF has more than 10 pages. Upload only the page that proves your enrollment.")
        return "pdf", "application/pdf", data
    if data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n":
        from PIL import Image
        try:
            im = Image.open(io.BytesIO(data))
            if im.width * im.height > 40_000_000: raise DocError("The image is too large. Take a smaller photo.")
            im.load()
        except DocError: raise
        except Exception:
            raise DocError("The image could not be read. Upload a JPEG or PNG photo, or a PDF.")
        png = im.format == "PNG"
        im = im.convert("RGBA" if png and im.mode in ("RGBA", "LA", "P") else "RGB")
        out = io.BytesIO()
        im.save(out, "PNG" if png else "JPEG", **({} if png else {"quality": 90}))   # a fresh file: no EXIF, GPS or other metadata
        return ("png", "image/png", out.getvalue()) if png else ("jpg", "image/jpeg", out.getvalue())
    raise DocError("Upload a JPEG or PNG photo, or a PDF.")


def log(s, uid, action, actor=None, request_id=None, note=""):
    s.add(VE(user_id=uid, request_id=request_id, actor_id=actor, action=action, note=note[:300]))


def is_student(u) -> bool:
    return bool(u) and getattr(u, "role", "student") != "faculty" and not u.is_admin

from .main import templates as _tpl
_tpl.env.globals["is_student"] = is_student
_tpl.env.globals["vstate"] = state
_tpl.env.filters["taipei_day"] = taipei_day


# ---------- student side ----------
@app.get("/verify-student")
def page(req: Request, user=Depends(me), s: Session = Depends(get_session)):
    if not user: return go("/login?next=/verify-student")
    reqs = s.exec(select(SV).where(SV.user_id == user.id).order_by(SV.submitted_at.desc()).limit(10)).all()
    from .autoverify import university_email
    home = _home(s, user)
    return render(req, "verify_student.html", user, st=state(user), legacy=legacy(user), reqs=reqs, types=DOC_TYPES,
                  uni_email=university_email(s, user, home), home=home,
                  can_upload=is_student(user) and state(user) in OPEN_STATES and storage.verify_backend() is not None,
                  stored=storage.verify_backend() is not None, notice=req.query_params.get("n", ""), err=req.query_params.get("e", ""))


@app.post("/verify-student/upload", dependencies=[limited("verifyup", 6, 86400)])
async def upload(doc_type: str = Form(""), consent: str = Form(""), file: UploadFile = File(None),
                 user=Depends(me), s: Session = Depends(get_session)):
    if not user: return go("/login")
    if not is_student(user) or state(user) not in OPEN_STATES: return go("/verify-student")
    if doc_type not in DOC_TYPES: return go("/verify-student?e=type")
    if consent != "1": return go("/verify-student?e=consent")
    st = storage.verify_backend()
    if st is None: return go("/verify-student?e=off")
    data = await file.read(MAX_BYTES + 1) if file else b""
    try: ext, mime, clean = check_doc(data)
    except DocError as e:
        from urllib.parse import quote
        return go("/verify-student?e=file&m=" + quote(str(e)))
    from .autoverify import meta_signals
    if not submit_clean(s, user, doc_type, (ext, mime, clean), meta=meta_signals(data)): return go("/verify-student?e=store")
    return go("/verify-student?n=sent")


def submit_clean(s, user, doc_type, checked, note="", meta=()) -> bool:
    """Store one already-checked document (check_doc output) privately and put the person in the review queue.
    The one way in for both the verification page and sign-up: an upload only ever means "needs_review", never verified.
    False when storage is unavailable or refused the file (nothing is recorded then)."""
    ext, mime, clean = checked
    st = storage.verify_backend()
    if st is None or doc_type not in DOC_TYPES: return False
    u = s.get(User, user.id)
    if not is_student(u) or state(u) not in OPEN_STATES: return False
    key = f"verify/{u.id}/{secrets.token_hex(16)}.{ext}"
    try: st.put(key, clean, mime)
    except storage.StorageError: return False
    from .autoverify import dhash
    import hashlib
    r = SV(user_id=u.id, doc_type=doc_type, storage_key=key, mime=mime, size=len(clean), sha256=hashlib.sha256(clean).hexdigest(),
           phash="" if mime == "application/pdf" else dhash(clean),
           signals=json.dumps({"meta": [list(m) for m in (meta or [])]}, ensure_ascii=False))   # read from the original file before it was cleaned
    s.add(r); again = state(u) in ("action_required", "rejected", "expired")
    u.student_status = "needs_review"; s.commit(); s.refresh(r)
    log(s, u.id, "submitted", u.id, r.id, "resubmitted" if again else note); s.commit()
    start_check(r.id)       # the automatic check runs first; admins are only told when it can't confirm the document
    return True


def auto_reject(s, r, u, reason):
    """Only for deterministic evidence (autoverify.decide_student). The student is told why and how to appeal."""
    from .notify import notify
    now = datetime.utcnow()
    r.state, r.reason, r.decided_at, r.reviewer_id, r.delete_after = "rejected", reason, now, None, now + KEEP_REJECTED
    u.student_status, u.verified = "rejected", False
    log(s, u.id, "rejected", None, r.id, "automatic: " + reason); s.commit()
    notify(s, [u.id], "verification", "Your student verification was not approved automatically. Open the page to see why, upload another document or appeal.", "/verify-student")


def ask_admins(s, r, u, res, reasons=None):
    """Bell notification to every admin: this document needs a person, and why."""
    from .notify import notify
    why = ("; ".join(reasons[:2]) if reasons else "") or (vfails(json.dumps(res)) if res else "it could not be read automatically")
    admins = [a.id for a in s.exec(select(User).where(User.is_admin == True)).all()]
    notify(s, admins, "verify_queue", f"Check {u.name or u.handle}'s student document by hand: {why}", "/admin/verification", None, u.id)


def approve(s, r, u, reviewer_id, note=""):
    """Give the badge for this document (an admin, or reviewer_id None = the automatic check)."""
    from .notify import notify
    now = datetime.utcnow()
    r.state, r.reason, r.decided_at, r.reviewer_id, r.delete_after = "verified", "", now, reviewer_id, now + KEEP_APPROVED
    u.student_status, u.verified, u.verify_expires_at, u.verified_at = "verified", True, expiry(now, renewal_for(u)), now
    log(s, u.id, "approved", reviewer_id, r.id, note); s.commit()
    notify(s, [u.id], "verification", "Your student verification was approved. You now have the Verified student badge.", "/verify-student", None, reviewer_id)


# ---------- automatic check (idocr.py reads the document, idcheck.py compares it with the account) ----------
CHECK_ASYNC = os.getenv("VERIFY_CHECK_ASYNC", "1") != "0"


def run_check(rid: int, auto: bool = True, tell_admins: bool = True) -> dict | None:
    """Read and check one waiting document; approve it when every check passes (and VERIFY_AUTO is not 0).
    Stores the result on the request. Safe to call again (an admin can re-run it)."""
    from . import idocr, idcheck
    from .models import Affiliation, Institution
    with Session(engine) as s:
        r = s.get(SV, rid)
        if not r or not r.storage_key: return None
        u = s.get(User, r.user_id)
        try: data = storage.verify_backend().get(r.storage_key)
        except Exception:
            if tell_admins: ask_admins(s, r, u, None)
            return None
        lines = idocr.read_pdf(data) if r.mime == "application/pdf" else idocr.read_image(data)
        aff = s.exec(select(Affiliation).where(Affiliation.user_id == u.id, Affiliation.current == True)).first()
        inst = s.get(Institution, aff.institution_id) if aff else None
        h = idcheck.file_hash(data)
        dup = any(h in (o.auto_check or "") for o in s.exec(select(SV).where(SV.user_id != u.id, SV.auto_check.contains(h))).all())
        res = idcheck.check(lines, doc_type=r.doc_type, user_name=u.name or "", sid=(aff.student_id if aff else "") or u.student_id,
                            inst=inst, all_insts=s.exec(select(Institution).where(Institution.active == True)).all(), file_hash=h, dup_hash=dup)
        from . import autoverify as AV
        if not r.sha256: r.sha256 = h
        try: meta = [tuple(m) for m in json.loads(r.signals or "{}").get("meta", [])]
        except Exception: meta = []
        outcome, reasons, risk, sig = AV.decide_student(s, r, u, inst, res, meta)   # reads the text once, here; it is never stored
        res.pop("text", None); res.pop("full_text", None)       # never keep what the document says
        r.auto_check = json.dumps(res, ensure_ascii=False)
        AV.record(r, outcome, reasons, risk, sig)
        r.signals = json.dumps(dict(json.loads(r.signals), meta=[list(m) for m in meta]), ensure_ascii=False)
        s.add(r); s.commit()
        log(s, u.id, "checked", None, r.id, f"{outcome} (risk {risk})"); s.commit()
        open_ = r.state == "needs_review" and state(u) == "needs_review"
        if auto and outcome == "pass" and open_:
            approve(s, r, u, None, "automatic decision: every mandatory check passed, low risk")
            AV.maybe_audit(s, r, u, inst)
        elif auto and outcome == "reject" and open_:
            auto_reject(s, r, u, reasons[0])
        elif tell_admins and r.state == "needs_review":
            ask_admins(s, r, u, res, reasons)
        return dict(res, outcome=outcome, reasons=reasons, risk=risk)


def start_check(rid: int):
    if not CHECK_ASYNC: return run_check(rid)
    import threading
    threading.Thread(target=run_check, args=(rid,), daemon=True, name=f"idcheck-{rid}").start()


CHECK_NAMES = {"readable": "Readable", "kind": "Document type", "university": "University", "student_no": "Student number",
               "name": "Name", "not_expired": "Not expired", "unique": "Not reused"}


def vfails(raw: str) -> str:
    """Short admin summary of an automatic check: which checks failed."""
    import json
    try: d = json.loads(raw)
    except Exception: return ""
    bad = [CHECK_NAMES.get(c["id"], c["id"]) for c in d.get("checks", []) if not c.get("ok")]
    return ("check failed: " + ", ".join(bad).lower()) if bad else "all checks passed"


def vchecks(raw: str):
    import json
    try: return [dict(c, label=CHECK_NAMES.get(c["id"], c["id"])) for c in json.loads(raw).get("checks", [])]
    except Exception: return []


from .main import templates as _t
_t.env.filters["vfails"] = vfails; _t.env.filters["vchecks"] = vchecks


# ---------- admin side ----------
def admin_only(user):
    if not user or not user.is_admin: raise HTTPException(403)


@app.get("/admin/verification")
def queue(req: Request, user=Depends(me), s: Session = Depends(get_session)):
    admin_only(user)
    waiting = s.exec(select(SV).where(SV.state == "needs_review").order_by(SV.submitted_at)).all()
    recent = s.exec(select(SV).where(SV.state != "needs_review").order_by(SV.decided_at.desc()).limit(30)).all()
    ids = {r.user_id for r in waiting + recent}
    people = {u.id: u for u in s.exec(select(User).where(User.id.in_(ids or [-1]))).all()}
    legacy_n = len([u for u in s.exec(select(User).where(User.verified == True, User.is_admin == False, User.is_faculty == False)).all() if legacy(u)])
    from .models import Affiliation
    sids = {a.user_id: a.student_id for a in s.exec(select(Affiliation).where(Affiliation.user_id.in_(ids or [-1]), Affiliation.current == True)).all() if a.student_id}
    return render(req, "admin_verify.html", user, waiting=waiting, recent=recent, people=people, types=DOC_TYPES, legacy_n=legacy_n, sids=sids,
                  notice=req.query_params.get("n", ""))


@app.get("/admin/verification/{rid}/file")
def view_file(req: Request, rid: int, user=Depends(me), s: Session = Depends(get_session)):
    admin_only(user)
    from .mfa import gate
    g = gate(req, user)
    if g: return g
    r = s.get(SV, rid)
    if not r or not r.storage_key: raise HTTPException(404)
    try: data = storage.verify_backend().get(r.storage_key)
    except (storage.StorageError, AttributeError): raise HTTPException(404)
    log(s, r.user_id, "viewed", user.id, r.id); s.commit()
    return Response(data, media_type=r.mime, headers={"Cache-Control": "no-store, private", "X-Content-Type-Options": "nosniff",
                                                       "Content-Disposition": f'inline; filename="verification-{r.id}.{r.storage_key.rsplit(".", 1)[-1]}"',
                                                       "Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; sandbox"})


@app.post("/admin/verification/{rid}/check", dependencies=[limited("verifycheck", 60, 3600)])
def admin_check(req: Request, rid: int, user=Depends(me), s: Session = Depends(get_session)):
    """Run (or re-run) the automatic check now, e.g. for documents sent before it existed."""
    admin_only(user)
    from .mfa import gate
    g = gate(req, user)
    if g: return g
    r = s.get(SV, rid)
    if not r or r.state != "needs_review": return go("/admin/verification")
    res = run_check(rid, tell_admins=False)      # an admin is already looking: no extra bell
    return go("/admin/verification?n=" + ("auto" if res and res["verdict"] == "approve" else "checked" if res else "nocheck"))


@app.post("/admin/verification/{rid}/{action}", dependencies=[limited("verifydecide", 300, 3600)])
def decide(req: Request, rid: int, action: str, reason: str = Form(""), wrong: str = Form(""), user=Depends(me), s: Session = Depends(get_session)):
    admin_only(user)
    from .mfa import gate
    g = gate(req, user)
    if g: return g
    r = s.get(SV, rid)
    if not r: raise HTTPException(404)
    u = s.get(User, r.user_id); now = datetime.utcnow(); reason = " ".join(reason.split())[:300]
    if action in ("reject", "action_required", "revoke") and len(reason) < 5: return go("/admin/verification?n=reason")
    from .notify import notify
    if action == "approve" and r.state in ("needs_review", "action_required"):
        approve(s, r, u, user.id)
    elif action == "action_required" and r.state == "needs_review":
        r.state, r.reason, r.decided_at, r.reviewer_id, r.delete_after = "action_required", reason, now, user.id, now + KEEP_REJECTED
        u.student_status = "action_required"; log(s, u.id, "action_required", user.id, r.id, reason); s.commit()
        notify(s, [u.id], "verification", "Your verification document needs to be clearer. Open the page to see what to send.", "/verify-student", None, user.id)
    elif action == "reject" and r.state in ("needs_review", "action_required"):
        r.state, r.reason, r.decided_at, r.reviewer_id, r.delete_after = "rejected", reason, now, user.id, now + KEEP_REJECTED
        u.student_status, u.verified = "rejected", False
        log(s, u.id, "rejected", user.id, r.id, reason); s.commit()
        notify(s, [u.id], "verification", "Your student verification was not approved. Open the page to see why and what to do.", "/verify-student", None, user.id)
    elif action == "revoke" and state(u) == "verified":
        if r.state == "verified" and r.reviewer_id is None and wrong == "1":   # an automatic approval that was wrong: counts towards pausing this university
            from .models import VerifyCase, Affiliation
            from .autoverify import overturned
            aff = s.exec(select(Affiliation).where(Affiliation.user_id == u.id, Affiliation.current == True)).first()
            s.add(VerifyCase(kind="fraud", user_id=u.id, institution_id=aff.institution_id if aff else None, ref_id=r.id, status="closed",
                             outcome="overturned", closed_at=now, closed_by=user.id, reasons=json.dumps(["Automatic approval withdrawn: " + reason]))); s.commit()
            overturned(s, aff.institution_id if aff else None, "badge withdrawn by an admin", user.id)
        if r.state == "verified": r.state, r.reason = "revoked", reason
        u.student_status, u.verified, u.open_to_join = "revoked", False, False
        log(s, u.id, "revoked", user.id, r.id, reason); s.commit()
        notify(s, [u.id], "verification", "Your Verified student badge was withdrawn by an admin. Open the page to see why.", "/verify-student", None, user.id)
    return go("/admin/verification?n=done")


@app.post("/admin/users/{uid}/verification/revoke")
def revoke_user(req: Request, uid: int, reason: str = Form(""), user=Depends(me), s: Session = Depends(get_session)):
    """Withdraw a badge from the users list (works for legacy badges too, which have no document)."""
    admin_only(user)
    from .mfa import gate
    g = gate(req, user)
    if g: return g
    u = s.get(User, uid); reason = " ".join(reason.split())[:300]
    if not u or len(reason) < 5 or state(u) != "verified" or u.is_admin: return go("/admin/verification?n=reason")
    u.student_status, u.verified, u.open_to_join = "revoked", False, False
    log(s, u.id, "revoked", user.id, None, reason); s.commit()
    from .notify import notify
    notify(s, [u.id], "verification", "Your Verified student badge was withdrawn by an admin. Open the page to see why.", "/verify-student", None, user.id)
    return go("/admin/verification?n=done")


@app.post("/admin/users/{uid}/name/change", dependencies=[limited("adminrename", 60, 3600)])
def admin_rename(req: Request, uid: int, name: str = Form(""), reason: str = Form(""), user=Depends(me), s: Session = Depends(get_session)):
    """Verified people cannot change their own name (it was checked against their document or page): an admin does it,
    with a reason, and it is logged with the old and new name."""
    admin_only(user)
    from .mfa import gate
    g = gate(req, user)
    if g: return g
    from . import validate as V
    u = s.get(User, uid); name = " ".join((name or "").split()); reason = " ".join((reason or "").split())[:300]
    if not u or u.is_admin: raise HTTPException(404)
    if V.name_problem(name) or len(reason) < 5: return go("/admin?un=namebad#users")
    log(s, u.id, "name_changed", user.id, None, f"{u.name!r} -> {name!r}: {reason}")
    u.name = name; s.add(u); s.commit()
    return go("/admin?un=named#users")


def give_badge(s, u, admin_id, note="Verified by an admin without a document"):
    """An admin gives the badge directly (they know the student). Logged as 'manual' with who did it."""
    from .notify import notify
    now = datetime.utcnow()
    u.student_status, u.verified, u.verify_expires_at, u.verified_at = "verified", True, expiry(now, renewal_for(u)), now
    log(s, u.id, "manual", admin_id, None, note)
    notify(s, [u.id], "verification", "An admin verified your account. You now have the Verified student badge.", "/verify-student", None, admin_id)


def _can_badge(u):
    return u and not (u.verified or u.is_admin or u.is_faculty or u.banned or u.role == "faculty")


@app.post("/admin/users/{uid}/verification/give")
def give_user(req: Request, uid: int, user=Depends(me), s: Session = Depends(get_session)):
    admin_only(user)
    from .mfa import gate
    g = gate(req, user)
    if g: return g
    u = s.get(User, uid)
    if _can_badge(u): give_badge(s, u, user.id); s.commit()
    return go("/admin?un=verified#users")


@app.post("/admin/users-verify-all")
def give_all(req: Request, user=Depends(me), s: Session = Depends(get_session)):
    """Removed: a bulk badge for everyone would skip every mandatory check. Badges without a document are given one
    person at a time (give_user), each logged with the admin who gave it."""
    admin_only(user)
    return go("/admin?un=bulkoff#users")


# ---------- badges given before document checks: keep them, add the normal renewal date (once) ----------
def set_legacy_renewal(s=None, now=None) -> int:
    """Real verified students without a renewal date get the usual next one (e.g. 2027-08-31). The badge itself is
    untouched. Each is told once, in the app, what renewal needs. Safe to run again: only rows with no date change."""
    now = now or datetime.utcnow(); own = s is None; s = s or Session(engine); n = 0
    try:
        from .notify import notify
        for u in s.exec(select(User).where(User.verified == True, User.verify_expires_at == None, User.is_admin == False)).all():
            if (u.origin or "real") != "real" or u.role == "faculty" or u.is_faculty: continue
            u.verify_expires_at = expiry(now, renewal_for(u)); s.add(u)
            day = taipei_day(u.verify_expires_at)
            log(s, u.id, "renewal_set", None, None, f"badge from before document checks kept; renews on {day}")
            notify(s, [u.id], "verification", f"Your Verified student badge stays. It renews on {day}: to renew it automatically then, "
                   "confirm your university email on the verification page (otherwise a person reviews your document).", "/verify-student")
            n += 1
        s.commit(); return n
    finally:
        if own: s.close()


RENEW_NOTICE = timedelta(days=30)


def renewal_reminders(s, now):
    """30 days before a badge expires: one reminder, saying what renewal needs."""
    from .notify import notify
    from .autoverify import university_email
    n = 0
    for u in s.exec(select(User).where(User.student_status.in_(["verified", ""]), User.verified == True, User.verify_expires_at != None,
                                       User.verify_expires_at < now + RENEW_NOTICE, User.verify_expires_at > now)).all():
        day = taipei_day(u.verify_expires_at)
        if s.exec(select(VE).where(VE.user_id == u.id, VE.action == "renew_reminder", VE.note == day)).first(): continue   # once per renewal date
        has = bool(university_email(s, u, _home(s, u)))
        notify(s, [u.id], "verification", f"Your Verified student badge renews on {day}: on that day you will be asked for a current document. "
               + ("It is checked automatically, because your university email is confirmed." if has
                  else "Confirm your university email on the verification page now, so it can be checked automatically; otherwise a person reviews it."),
               "/verify-student")
        log(s, u.id, "renew_reminder", None, None, day); n += 1
    return n


# ---------- daily job: delete documents past their retention date, expire badges past their renewal date ----------
def daily(now=None, s=None):
    now = now or datetime.utcnow(); own = s is None
    s = s or Session(engine); st = storage.verify_backend(); deleted = expired = 0
    try:
        for r in s.exec(select(SV).where(SV.delete_after != None, SV.delete_after < now, SV.deleted_at == None)).all():
            if r.storage_key and st is not None:
                try: st.delete(r.storage_key)
                except storage.StorageError: continue   # try again tomorrow; never mark a file deleted that is still there
            r.storage_key, r.deleted_at = "", now; log(s, r.user_id, "deleted", None, r.id); deleted += 1
        renewal_reminders(s, now); s.commit()
        gone = []
        for u in s.exec(select(User).where(User.student_status.in_(["verified", ""]), User.verified == True, User.verify_expires_at != None, User.verify_expires_at < now)).all():
            u.student_status, u.verified, u.open_to_join = "expired", False, False
            log(s, u.id, "expired"); gone.append(u.id); expired += 1
        s.commit()
        if gone:
            from .notify import notify
            for uid in gone:
                notify(s, [uid], "verification", "Your student verification expired for the new academic year. Upload a current document to renew it.", "/verify-student")
        return dict(deleted=deleted, expired=expired)
    finally:
        if own: s.close()


@app.post("/verify-student/{rid}/appeal", dependencies=[limited("verifyappeal", 3, 86400)])
def appeal(rid: int, text: str = Form(""), user=Depends(me), s: Session = Depends(get_session)):
    """An appeal against an AUTOMATIC rejection goes to the admin exception queue (autoverify.VerifyCase)."""
    if not user: return go("/login")
    r = s.get(SV, rid); text = " ".join(text.split())[:800]
    if not r or r.user_id != user.id or r.outcome != "reject" or r.reviewer_id is not None or r.appeal or len(text) < 10:
        return go("/verify-student")
    from .models import VerifyCase, Affiliation
    aff = s.exec(select(Affiliation).where(Affiliation.user_id == user.id, Affiliation.current == True)).first()
    r.appeal = text; s.add(r)
    s.add(VerifyCase(kind="appeal", user_id=user.id, institution_id=aff.institution_id if aff else None, ref_id=r.id,
                     reasons=json.dumps(["Appeal against an automatic rejection: " + (r.reason or ""), "The student wrote: " + text], ensure_ascii=False)))
    log(s, user.id, "appealed", user.id, r.id); s.commit()
    from .notify import notify
    notify(s, [a.id for a in s.exec(select(User).where(User.is_admin == True)).all()], "verify_queue",
           f"{user.name or user.handle} appealed an automatic verification rejection", "/admin/verification/exceptions", None, user.id)
    return go("/verify-student?n=appeal")


# ---------- a university email for students who signed up with a personal address ----------
# Automatic approval needs a confirmed address on a reviewed student domain of the student's own university
# (autoverify.university_email). Students who signed up with Gmail or similar keep their account email and confirm
# their school address here with a 6-digit code. Without one, their document goes to a person; it is never rejected.
SCHOOL_CODE_MIN = 15


def _sv_back(n="", e=""):
    from urllib.parse import quote
    return go("/verify-student" + ("?n=" + n if n else "?e=mail&m=" + quote(e) if e else "") + "#school-email")


def _home(s, u):
    from .models import Affiliation, Institution
    aff = s.exec(select(Affiliation).where(Affiliation.user_id == u.id, Affiliation.current == True)).first()
    return s.get(Institution, aff.institution_id) if aff else None


def school_email_problem(s, u, addr: str) -> str:
    """"" when this address can be confirmed for this student, else why not (in words the student sees)."""
    from .faculty import institution_of_email, email_domain, FREEMAIL
    if not re.fullmatch(r"[^@\s]{1,64}@[a-z0-9.-]{3,190}", addr or ""): return "That does not look like an email address."
    if email_domain(addr) in FREEMAIL: return "That is a personal address. Use the address your university gave you."
    inst = _home(s, u)
    if not inst: return "Add your university to your profile first."
    ei, _, aud = institution_of_email(s, addr)
    if not ei or ei.id != inst.id or aud not in ("student", "both"):
        return ("That address is not on a student email domain we have on file for your university. If it is your real school "
                "address, upload your document anyway: a person will review it.")
    taken = s.exec(select(User).where(User.id != u.id, (User.email == addr) | ((User.school_email == addr) & (User.school_email_ok == True)))).first()
    if taken: return "That address already belongs to another account."
    return ""


@app.post("/verify-student/school-email/send", dependencies=[limited("schoolmail", 10, 3600)])
def school_email_send(email: str = Form(""), user=Depends(me), s: Session = Depends(get_session)):
    from .main import wait_left, note, wait_text, send_mail
    from .models import AuthToken
    from .security import token_hash
    if not user: return go("/login")
    if not is_student(user): return go("/verify-student")
    addr = (email or "").strip().lower()
    why = school_email_problem(s, user, addr)
    if why: return _sv_back(e=why)
    w = wait_left(f"schoolcode:{user.id}", 3, 3600)
    if w: return _sv_back(e=f"We already sent 3 codes this hour. Please wait {wait_text(w)}, and check your spam folder.")
    note(f"schoolcode:{user.id}")
    for x in s.exec(select(AuthToken).where(AuthToken.user_id == user.id, AuthToken.kind == "schoolcode", AuthToken.used == False)).all(): x.used = True
    code = f"{secrets.randbelow(10**6):06d}"
    tok = AuthToken(user_id=user.id, kind="schoolcode", token_hash=secrets.token_hex(24), expires=datetime.utcnow() + timedelta(minutes=SCHOOL_CODE_MIN))
    s.add(tok); s.flush()
    tok.token_hash = token_hash(f"schoolcode:{tok.id}:{addr}:{code}")   # bound to this address; the code itself is never stored
    user.school_email, user.school_email_ok = addr, False
    s.add(user); s.commit()
    try: send_mail(addr, "Your Crossroads university email code",
                   f"Hi {user.name or ''},\n\nYour code is {code}\n\nEnter it on the verification page within {SCHOOL_CODE_MIN} minutes. "
                   "If you did not ask for it, ignore this email.")
    except Exception as e:
        print(">>> SCHOOL CODE EMAIL FAILED", type(e).__name__, e)
        return _sv_back(e="We could not send the email just now. Try again in a minute.")
    return _sv_back(n="mailsent")


@app.post("/verify-student/school-email/check", dependencies=[limited("schoolcheck", 20, 3600)])
def school_email_check(code: str = Form(""), user=Depends(me), s: Session = Depends(get_session)):
    from .main import wait_left, note, wait_text
    from .models import AuthToken
    from .security import token_hash
    if not user: return go("/login")
    if not is_student(user) or not user.school_email or user.school_email_ok: return go("/verify-student")
    w = wait_left(f"schoolbad:{user.id}", 5, 900)
    if w: return _sv_back(e=f"Too many wrong codes. Please wait {wait_text(w)} and ask for a new one.")
    code = re.sub(r"\D", "", code or "")[:6]
    tok = s.exec(select(AuthToken).where(AuthToken.user_id == user.id, AuthToken.kind == "schoolcode", AuthToken.used == False)).first()
    if not tok or tok.expires < datetime.utcnow() or not hmac.compare_digest(tok.token_hash, token_hash(f"schoolcode:{tok.id}:{user.school_email}:{code}")):
        note(f"schoolbad:{user.id}")
        return _sv_back(e="That code is wrong or has expired. Check the latest email, or ask for a new code.")
    why = school_email_problem(s, user, user.school_email)   # still on a reviewed domain and not taken meanwhile
    tok.used = True
    if why: s.commit(); return _sv_back(e=why)
    user.school_email_ok, user.school_email_at = True, datetime.utcnow()
    s.add(user); log(s, user.id, "school_email", user.id, None, "university email confirmed with a code"); s.commit()
    r = s.exec(select(SV).where(SV.user_id == user.id, SV.state == "needs_review").order_by(SV.id.desc())).first()
    if r and state(user) == "needs_review": start_check(r.id)   # a document waiting for a person is decided again, automatically
    return _sv_back(n="mailok")
