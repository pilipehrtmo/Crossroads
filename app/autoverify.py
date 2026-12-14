"""Autonomous verification: one decision engine for student documents and professors, per-university profiles,
post-approval audits, kill switches, continuous monitoring and measurement. Admins handle exceptions only.

DECISIONS (students). Deterministic rules and probabilistic risk are kept apart:
  REJECT  only on deterministic evidence: this exact file (same SHA-256) already belongs to ANOTHER account whose
          verification was approved or withdrawn. The student is told why and can appeal (an admin decides the appeal).
  PASS    every mandatory rule holds AND the risk score is below RISK_PASS AND automatic approval is on (globally:
          VERIFY_AUTO, and for this university: VerifyProfile.auto_student). Mandatory rules:
            email confirmed · a confirmed UNIVERSITY email on this university's reviewed student domains (the account
            email or a second school address confirmed by code; registry domains only, never free mail) · document type wording · the chosen university (and no other fits better) · the student
            number typed at sign-up · the account name · not every date in the past · not a reused file ·
            enough text read · the student number fits the university's documented format (when one is on file) ·
            the university's template words (when configured)
  FLAG    everything else, with every reason listed for the admin. Low OCR confidence, a missing source or an
          integration that is down is never a rejection.

RISK (0-100, only ever FLAGs, never rejects): editing software in the file's metadata (images: EXIF Software; PDFs:
producer/creator), a PDF saved again after it was made (incremental updates), photo metadata changed after capture,
and a near-duplicate image (perceptual hash) on another account. OCR proves what a document SAYS, never that it is genuine or current: that is why
risk signals, duplicates and random post-approval audits exist, and why stronger evidence (university email, official
QR verification, SSO) is recorded per university in VerifyProfile and used where a university offers it.

AUDITS. A random share of automatic approvals (VerifyProfile.audit_rate; every automatic approval now has a
university email, AUDIT_UNCORROBORATED % stays as a floor should that rule ever be relaxed) goes to the admin audit queue. Audit outcomes measure auto-approval precision.
Two overturned automatic approvals for one university within 30 days pause automatic approval for THAT university
only (VerifyProfile.auto_student = False), and admins are told; the other universities keep working.

PROFESSORS. Sources are the professor's own official page AND the university's reviewed faculty directories
(VerifyProfile.faculty_dirs, Institution.directory_url): never only a user-supplied link. Which source matched is
recorded (provenance). Verified professors are re-checked every RECHECK_DAYS days; when an official source that
answers no longer lists them twice in a row, an admin case opens (a page that is down never counts against anyone).
Nothing is suspended automatically without authoritative evidence (no university here offers such a feed yet).
"""
import io, json, os, re, secrets, zlib
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from sqlmodel import Session, select
from .models import (User, StudentVerification as SV, VerificationEvent as VE, VerifyProfile, VerifyCase, Institution,
                     InstitutionDomain, Affiliation, StudentIdRule, FacultyAudit)

RISK_PASS = 30                  # a risk score at or above this always goes to a person
AUDIT_UNCORROBORATED = 25       # minimum audit rate (%) for approvals with no independent corroboration
PAUSE_AFTER = 2                 # overturned automatic approvals in PAUSE_WINDOW that pause a university
PAUSE_WINDOW = timedelta(days=30)
RECHECK_DAYS = 30
EDITORS = ("photoshop", "gimp", "lightroom", "snapseed", "picsart", "canva", "pixlr", "affinity", "paint.net", "illustrator",
           "meitu", "facetune", "photopea", "fotor", "inkscape", "coreldraw", "pixelmator")
WORD_PROCESSORS = ("microsoft word", "word for", "libreoffice", "openoffice", "pages", "google docs", "wps")
METHODS = {"document": "Official document (OCR + checks)", "email": "University email", "qr": "Official QR verification", "sso": "University sign-in (SSO)"}


# ---------- file forensics (signals only; never proof either way) ----------
NEAR_BITS = 8                   # of 1024: re-encoded or resized copies of one image differ in a few bits; two people's cards
                                # printed on the same university template differ in more (their names and numbers differ)


def dhash(data: bytes) -> str:
    """1024-bit difference hash (32x32) of an image ('' for PDFs or unreadable files). A coarse 64-bit hash was not
    used: cards of the same university share their layout, so it cannot tell two different students apart."""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data)).convert("L").resize((33, 32))
        px = list(im.get_flattened_data()) if hasattr(im, "get_flattened_data") else list(im.getdata())
        bits = "".join("1" if px[r * 33 + c] > px[r * 33 + c + 1] else "0" for r in range(32) for c in range(32))
        return f"{int(bits, 2):0256x}"
    except Exception:
        return ""


def hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1") if a and b and len(a) == len(b) else 1024


def meta_signals(raw: bytes):
    """Signals read from the ORIGINAL upload before it is cleaned: [(id, weight, plain reason)]."""
    out = []
    if raw[:5] == b"%PDF-":
        low = raw[:400_000].lower() + raw[-200_000:].lower()
        prod = " ".join(m.decode("latin-1", "ignore") for m in re.findall(rb"/(?:producer|creator)\s*\(([^)]{0,120})\)", low))
        if any(e in prod for e in EDITORS): out.append(("pdf_editor", 40, f"The PDF was made or saved with image-editing software ({prod.strip()[:60]})."))
        elif any(w in prod for w in WORD_PROCESSORS): out.append(("pdf_wordproc", 20, f"The PDF was made in a word processor ({prod.strip()[:60]}), not an official system."))
        if raw.count(b"%%EOF") > 1: out.append(("pdf_resaved", 25, "The PDF was changed and saved again after it was first made."))
        return out
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(raw)); ex = im.getexif()
        soft = str(ex.get(305, "") or "").lower()          # Software
        if any(e in soft for e in EDITORS): out.append(("img_editor", 40, f"The photo was saved by image-editing software ({soft[:40]})."))
        dt, orig = str(ex.get(306, "") or ""), str(ex.get_ifd(0x8769).get(36867, "") or "") if ex else ""
        if dt and orig and dt[:16] != orig[:16]: out.append(("img_modified", 15, "The photo's file was changed after it was taken."))
    except Exception:
        pass
    return out


# ---------- registry ----------
def profile(s, inst_id) -> VerifyProfile:
    """This university's profile (a default one, not stored, when none was set up yet)."""
    p = s.get(VerifyProfile, inst_id) if inst_id else None
    return p or VerifyProfile(institution_id=inst_id or 0)


def methods(p) -> list:
    return [m for m in (p.student_methods or "document").split(",") if m in METHODS]


def keywords(p, doc_type) -> list:
    try: return [k for k in json.loads(p.doc_keywords or "{}").get(doc_type, []) if k.strip()]
    except Exception: return []


def lines_of(p, field) -> list:
    return [x.strip() for x in (getattr(p, field) or "").splitlines() if x.strip()]


def global_auto() -> bool:
    return os.getenv("VERIFY_AUTO", "1") != "0"


def university_email(s, u, inst) -> str:
    """The confirmed address of this person that is on a reviewed STUDENT domain of THIS university, or "".
    Domains come only from the registry (InstitutionDomain, reviewed by admins), never from what the person typed:
    the account email counts once it is confirmed, a second school address once its emailed code was entered."""
    if not inst: return ""
    from .faculty import institution_of_email
    for addr, ok in ((u.email, u.email_verified), (getattr(u, "school_email", ""), getattr(u, "school_email_ok", False))):
        if not (addr and ok): continue
        ei, _, aud = institution_of_email(s, addr)
        if not (ei and ei.id == inst.id and aud in ("student", "both")): continue
        a = addr.strip().lower()
        shared = s.exec(select(User).where(User.id != u.id, (User.email == a) | ((User.school_email == a) & (User.school_email_ok == True)))).first()
        if not shared: return addr     # one inbox vouches for one account only
    return ""


def corroborated(s, u, inst) -> bool:
    """Independent evidence beside the document: a confirmed address on this university's reviewed student domains."""
    return bool(university_email(s, u, inst))


NO_UNI_EMAIL = ("No confirmed university email on this university's reviewed domains. Automatic approval needs one: "
                "the student can confirm their school address on the verification page, otherwise a person reviews the document.")


# ---------- the student decision ----------
def decide_student(s, r, u, inst, res, meta=()):
    """res = idcheck.check() output. Returns (outcome, reasons, risk, signals) and does not change anything."""
    reasons, signals = [], list(meta or [])
    p = profile(s, inst.id if inst else None)
    for c in res.get("checks", []):
        if not c.get("ok"): reasons.append(c.get("note") or c.get("id"))
    if not u.email_verified: reasons.append("The account's email address is not confirmed yet.")
    aff = s.exec(select(Affiliation).where(Affiliation.user_id == u.id, Affiliation.current == True)).first()
    sid = ((aff.student_id if aff else "") or u.student_id or "").strip()
    if inst and sid:
        rules = [x for x in s.exec(select(StudentIdRule).where(StudentIdRule.institution_id == inst.id)).all()
                 if x.degree in ("", (aff.degree if aff else "") or "")]
        def fits(x):
            try: return bool(re.fullmatch(x.pattern, sid, re.I))
            except re.error: reasons.append(f"The student-number rule {x.pattern!r} on file is broken; an admin should fix it."); return True
        if rules and not any([fits(x) for x in rules]):
            reasons.append("The student number does not fit this university's documented format.")
    if inst:
        kw = keywords(p, r.doc_type)
        if kw:
            from .idcheck import zh, alnum
            text = res.get("full_text") or res.get("text", "") or ""
            miss = [k for k in kw if not (zh(k) and zh(k) in zh(text)) and not (alnum(k) and alnum(k) in alnum(text))]
            if miss: reasons.append("Words this university's official template always prints were not found: " + ", ".join(miss[:4]) + ".")
    # duplicates: exact (deterministic) and near (risk)
    reject = ""
    if r.sha256:
        for o in s.exec(select(SV).where(SV.sha256 == r.sha256, SV.user_id != u.id)).all():
            other = s.get(User, o.user_id)
            if o.state in ("verified", "revoked") and other is not None and other.handle != "former-member":   # a deleted account's file: a person decides
                reject = "This exact document already verified another account. If this is a mistake, send an appeal."
            else:
                reasons.append("Another account (or a deleted one) sent this exact file.")
    if r.phash:
        # A near-identical image only matters when it can be the SAME document: if this one shows this account's own
        # student number and the other account has a different number, they are two cards printed on one template.
        sid_ok = any(c.get("id") == "student_no" and c.get("ok") for c in res.get("checks", []))
        for o in s.exec(select(SV).where(SV.user_id != u.id, SV.phash != "").order_by(SV.id.desc()).limit(5000)).all():   # the most recent 5,000
            if hamming(r.phash, o.phash) > NEAR_BITS: continue
            oa = s.exec(select(Affiliation).where(Affiliation.user_id == o.user_id, Affiliation.current == True)).first()
            osid = ((oa.student_id if oa else "") or (s.get(User, o.user_id).student_id if s.get(User, o.user_id) else "") or "").strip().upper()
            if sid_ok and sid and osid and osid != sid.upper(): continue
            signals.append(("near_duplicate", 40, "A nearly identical image (a re-saved or resized copy) was sent by another account.")); break
    if inst and not corroborated(s, u, inst): reasons.append(NO_UNI_EMAIL)   # a mandatory rule, not a risk point: OCR alone never passes
    risk = min(100, sum(w for _, w, _ in signals))
    auto_on = global_auto() and (not inst or p.auto_student)
    if reject and auto_on: return "reject", [reject], risk, signals
    if reject: reasons.append(reject.replace(" If this is a mistake, send an appeal.", ""))   # switches off: a person decides even this
    if risk >= RISK_PASS: reasons.append(f"Risk score {risk} (needs a person at {RISK_PASS} or more).")
    if not global_auto(): reasons.append("Automatic approval is switched off for everyone (VERIFY_AUTO=0).")
    elif inst and not p.auto_student: reasons.append(f"Automatic approval is paused for this university: {p.paused_reason or 'switched off by an admin'}.")
    if not inst: reasons.append("No university on the account.")
    return ("pass" if not reasons else "flag"), reasons, risk, signals


def record(r, outcome, reasons, risk, signals):
    r.outcome, r.risk = outcome, risk
    r.signals = json.dumps({"reasons": reasons, "signals": [{"id": i, "weight": w, "note": n} for i, w, n in signals]}, ensure_ascii=False)


def explain(raw: str):
    try: d = json.loads(raw or "{}")
    except Exception: d = {}
    return d.get("reasons", []), d.get("signals", [])


def maybe_audit(s, r, u, inst, roll=None):
    """After an automatic approval: sample it for a post-approval audit. Returns the case or None."""
    p = profile(s, inst.id if inst else None)
    rate = p.audit_rate if corroborated(s, u, inst) else max(p.audit_rate, AUDIT_UNCORROBORATED)
    roll = secrets.randbelow(100) if roll is None else roll
    if roll >= rate: return None
    c = VerifyCase(kind="audit", user_id=u.id, institution_id=inst.id if inst else None, ref_id=r.id,
                   reasons=json.dumps([f"Random post-approval audit ({rate}% of automatic approvals at this university are checked by a person)."]))
    s.add(c); s.commit(); return c


def overturned(s, inst_id, why, actor=None):
    """An automatic approval turned out wrong. Pauses automatic approval for this university after PAUSE_AFTER in 30 days."""
    if not inst_id: return False
    since = datetime.utcnow() - PAUSE_WINDOW
    n = len(s.exec(select(VerifyCase).where(VerifyCase.institution_id == inst_id, VerifyCase.kind.in_(["audit", "fraud"]),
                                            VerifyCase.outcome == "overturned", VerifyCase.closed_at > since)).all())
    p = s.get(VerifyProfile, inst_id) or VerifyProfile(institution_id=inst_id)
    if not p.auto_student: return False
    if p.paused_at and p.paused_at > since:   # switched (back) on recently: count only what happened after that
        n = len(s.exec(select(VerifyCase).where(VerifyCase.institution_id == inst_id, VerifyCase.kind.in_(["audit", "fraud"]),
                                                VerifyCase.outcome == "overturned", VerifyCase.closed_at > p.paused_at)).all())
    if n < PAUSE_AFTER: return False
    p.auto_student, p.paused_reason, p.paused_at = False, f"{n} automatic approvals were overturned in 30 days ({why})", datetime.utcnow()
    s.add(p)
    s.add(VerifyCase(kind="paused", institution_id=inst_id, reasons=json.dumps([p.paused_reason, "Automatic approval stays off for this university until an admin switches it back on."])))
    s.commit()
    from .notify import notify
    admins = [a.id for a in s.exec(select(User).where(User.is_admin == True)).all()]
    inst = s.get(Institution, inst_id)
    notify(s, admins, "verify_queue", f"Automatic student approval paused for {inst.name_zh if inst else 'a university'}: {p.paused_reason}", "/admin/verification/exceptions")
    return True


# ---------- professors: sources with provenance, periodic re-check ----------
def prof_sources(s, u, inst):
    """[(url, where it came from)]: the professor's own official page, then the university's reviewed directories."""
    from .faculty import official_url
    out = []
    if u.faculty_url and inst and official_url(s, u.faculty_url, inst.id): out.append((u.faculty_url, "the professor's official page"))
    if inst:
        p = profile(s, inst.id)
        for d in lines_of(p, "faculty_dirs") + ([inst.directory_url] if getattr(inst, "directory_url", "") else []):
            if official_url(s, d, inst.id) and d not in [x for x, _ in out]: out.append((d, "the university's faculty directory"))
    return out


def recheck_professors(now=None, engine=None, limit=25, fetch=None):
    """Re-check verified professors whose last check is older than RECHECK_DAYS (a few per run)."""
    if engine is None:
        from .db import engine
    from .faculty import fetch_page, email_on_page, official_url
    from .profverify import home_inst, audit
    fetch = fetch or fetch_page
    now = now or datetime.utcnow(); out = Counter()
    with Session(engine) as s:
        due = [u for u in s.exec(select(User).where(User.is_faculty == True, User.faculty_status == "verified")).all()
               if not u.faculty_checked_at or u.faculty_checked_at < now - timedelta(days=RECHECK_DAYS)][:limit]
        for u in due:
            inst = home_inst(s, u); srcs = prof_sources(s, u, inst)
            listed, answered, own_down = None, False, False
            for url, where in srcs:
                text, _, err = fetch(url, allowed=lambda x, i=inst.id: official_url(s, x, i))
                if err:
                    own_down = own_down or where == "the professor's official page"; continue
                answered = True
                if email_on_page(u.email, text): listed = where; break
            if own_down and not listed: answered = False   # their own page is down: a directory alone never counts against them
            u.faculty_checked_at = now
            if listed:
                u.faculty_recheck_misses = 0; out["listed"] += 1
                audit(s, u, "recheck", None, u.faculty_status, u.faculty_status, f"Still listed on {listed}.")
            elif answered:
                u.faculty_recheck_misses = (u.faculty_recheck_misses or 0) + 1; out["missing"] += 1
                audit(s, u, "recheck", None, u.faculty_status, u.faculty_status, "Not found on the official sources checked.")
                if u.faculty_recheck_misses >= 2 and not s.exec(select(VerifyCase).where(VerifyCase.kind == "prof_recheck", VerifyCase.user_id == u.id, VerifyCase.status == "open")).first():
                    s.add(VerifyCase(kind="prof_recheck", user_id=u.id, institution_id=inst.id if inst else None,
                                     reasons=json.dumps([f"Not listed on the university's official sources in {u.faculty_recheck_misses} checks in a row.",
                                                         "They may have left, moved or the page changed. Nothing was changed automatically."])))
                    out["cases"] += 1
            else:
                out["unreachable"] += 1   # nothing answered: never counts against the professor
            s.add(u); s.commit()
    return dict(out)


# ---------- integration health ----------
def health_check(now=None, engine=None, fetch=None):
    """Open each university's reviewed faculty directories. Three failed days in a row opens one admin case."""
    if engine is None:
        from .db import engine
    from .faculty import fetch_page, official_url
    fetch = fetch or fetch_page
    now = now or datetime.utcnow(); out = Counter()
    with Session(engine) as s:
        for p in s.exec(select(VerifyProfile)).all():
            dirs = lines_of(p, "faculty_dirs")
            if not dirs: continue
            try: h = json.loads(p.health or "{}")
            except Exception: h = {}
            for d in dirs:
                _, _, err = fetch(d, allowed=lambda x, i=p.institution_id: official_url(s, x, i))
                e = h.get(d, {"fails": 0}); today = now.date().isoformat()
                same_day = (e.get("at") or "")[:10] == today and not e.get("ok", True)   # a second run on one day is not a second failed day
                e = {"ok": not err, "error": err, "fails": 0 if not err else e.get("fails", 0) + (0 if same_day else 1), "at": now.isoformat(timespec="minutes")}
                h[d] = e; out["ok" if not err else "failed"] += 1
                if e["fails"] >= 3 and not s.exec(select(VerifyCase).where(VerifyCase.kind == "integration", VerifyCase.institution_id == p.institution_id,
                                                                            VerifyCase.status == "open", VerifyCase.note == d)).first():
                    s.add(VerifyCase(kind="integration", institution_id=p.institution_id, note=d,
                                     reasons=json.dumps([f"The faculty directory {d} failed {e['fails']} days in a row: {err}",
                                                         "Professor checks at this university fall back to the professor's own page and to admins."])))
            p.health, p.health_at = json.dumps(h), now; s.add(p); s.commit()
    return dict(out)


def daily_job():
    for name, fn in (("professor re-check", recheck_professors), ("integration health", health_check)):
        try: print(f">>> verification {name}:", fn(), flush=True)
        except Exception as e: print(f">>> verification {name} failed:", type(e).__name__, str(e)[:200], flush=True)


# ---------- measurement ----------
def metrics(s, since=None):
    """Each document is counted ONCE, by its first decision (VerificationEvent): automatic = the first approval or
    rejection had no person (actor None). Precision = confirmed / closed audits. False acceptance = automatic approvals
    later overturned (by an audit or an admin who marked it wrong). False rejection = automatic rejections overturned on
    appeal. Only real accounts, documents sent in the period, and audits/appeals about those documents."""
    real = {u.id for u in s.exec(select(User)).all() if (u.origin or "real") == "real"}
    rows = [r for r in s.exec(select(SV)).all() if r.user_id in real and (not since or r.submitted_at >= since)]
    ids = {r.id for r in rows}
    first = {}
    for e in s.exec(select(VE).where(VE.action.in_(["approved", "rejected", "action_required"])).order_by(VE.at, VE.id)).all():
        if e.request_id in ids and e.request_id not in first: first[e.request_id] = e
    auto_ok = {i for i, e in first.items() if e.actor_id is None and e.action == "approved"}
    auto_rej = {i for i, e in first.items() if e.actor_id is None and e.action == "rejected"}
    manual = {i for i, e in first.items() if e.actor_id is not None}
    cases = [c for c in s.exec(select(VerifyCase)).all() if c.ref_id in ids]
    audits = [c for c in cases if c.kind == "audit" and c.status == "closed"]
    confirmed = sum(1 for c in audits if c.outcome == "confirmed")
    wrong = {c.ref_id for c in cases if c.kind in ("audit", "fraud") and c.outcome == "overturned"} & auto_ok
    appeals = [c for c in cases if c.kind == "appeal" and c.status == "closed"]
    frr_n = len({c.ref_id for c in appeals if c.outcome == "overturned"} & auto_rej)
    by_id = {r.id: r for r in rows}
    lat = sorted((first[i].at - by_id[i].submitted_at).total_seconds() for i in first if first[i].at >= by_id[i].submitted_at)
    rate = lambda a, b: None if not b else round(100 * a / b, 1)
    by_inst = defaultdict(Counter); by_doc = defaultdict(Counter)
    aff = {a.user_id: a.institution_id for a in s.exec(select(Affiliation).where(Affiliation.current == True)).all()}
    for i, e in first.items():
        k = "auto" if e.actor_id is None else "manual"; r = by_id[i]
        by_inst[aff.get(r.user_id)][k] += 1; by_doc[r.doc_type][k] += 1
    names = {i.id: i.name_zh for i in s.exec(select(Institution)).all()}
    decided = len(first); auto = len(auto_ok) + len(auto_rej)
    return dict(
        submitted=len(rows), decided=decided, auto=auto, manual=len(manual),
        automated_rate=rate(auto, decided), manual_rate=rate(len(manual), decided),
        waiting=sum(1 for r in rows if r.state == "needs_review"),
        audits_done=len(audits), audits_confirmed=confirmed, precision=rate(confirmed, len(audits)),
        far=rate(len(wrong), len(auto_ok)), auto_approvals=len(auto_ok),
        auto_rejects=len(auto_rej), appeals_done=len(appeals), frr=rate(frr_n, len(auto_rej)),
        latency_median_min=None if not lat else round(lat[len(lat) // 2] / 60, 1),
        integrations_failing=sum(1 for c in s.exec(select(VerifyCase).where(VerifyCase.kind == "integration", VerifyCase.status == "open")).all()),
        by_inst=sorted(((names.get(i, "University not set"), c["auto"], c["manual"]) for i, c in by_inst.items()), key=lambda x: -(x[1] + x[2])),
        by_doc=sorted(((d, c["auto"], c["manual"]) for d, c in by_doc.items()), key=lambda x: -(x[1] + x[2])),
        open_cases=Counter(c.kind for c in s.exec(select(VerifyCase).where(VerifyCase.status == "open")).all()))
