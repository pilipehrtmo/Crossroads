"""Automatic check of an uploaded student document. It reads the document (idocr.py) and compares what it reads with
what the student gave at sign-up. It approves on its own ONLY when every check passes; anything missing, unclear or
different sends the document to an admin with the reasons listed. It never rejects anyone by itself.

Checks (all must pass for automatic approval):
  kind        the document says what it is: 學生證 / STUDENT ID (card) or 在學證明 / CERTIFICATE OF ENROLLMENT
  university  the chosen university's Chinese or English name is on it, and no other Taiwanese university fits better
  student_no  the student number typed at sign-up appears on it exactly (letters/digits OCR confuses, like O/0, count as equal)
  name        the account name appears on it (English name words, or the Chinese name with at most one misread character)
  not_expired every date on it is not entirely in the past (a validity date that already passed sends it to review)
  unique      the same file was not already sent by another account
  readable    enough text could be read (a blurry or dark photo goes to review)
"""
import hashlib, json, os, re
from datetime import date
from difflib import SequenceMatcher

_S2T = None


def _s2t():
    global _S2T
    if _S2T is None:
        try:
            with open(os.path.join(os.path.dirname(__file__), "s2t.json"), encoding="utf-8") as f: _S2T = json.load(f)["chars"]
        except Exception: _S2T = {}
        _S2T.update({"台": "臺", "爲": "為", "䇳": "箋"})
    return _S2T


def zh(t: str) -> str:
    """Chinese characters only, folded to one form (Simplified -> Traditional, 台 -> 臺)."""
    m = _s2t()
    return "".join(m.get(c, c) for c in t if "㐀" <= c <= "鿿" or c in "臺台")


CONFUSE = str.maketrans({"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1", "|": "1", "S": "5", "Z": "2", "B": "8", "G": "6"})


def alnum(t: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", t.upper())


def latin_words(t: str):
    return re.findall(r"[A-Z]{2,}", t.upper())


def best_sub_ratio(needle: str, hay: str) -> float:
    """How well `needle` appears somewhere in `hay` (1.0 = exactly), tolerant of one or two misread characters."""
    if not needle or not hay: return 0.0
    if needle in hay: return 1.0
    n, best = len(needle), 0.0
    for i in range(0, max(1, len(hay) - n + 1)):
        for w in (n - 1, n, n + 1):
            seg = hay[i:i + w]
            if seg: best = max(best, SequenceMatcher(None, needle, seg).ratio())
    return best


DATE = re.compile(r"(?<!\d)(\d{3,4})\s*[./\-年]\s*(\d{1,2})\s*[./\-月]\s*(\d{1,2})")


def dates_in(text: str):
    out = []
    for y, m, d in DATE.findall(text):
        y = int(y); y = y + 1911 if y < 1000 else y          # 民國 (ROC) years such as 116/08/31
        try: out.append(date(y, int(m), int(d)))
        except ValueError: pass
    return [d for d in out if 2000 <= d.year <= 2100]


def check(lines, *, doc_type, user_name, sid, inst, all_insts, file_hash, dup_hash=False, today=None):
    """lines: [(text, confidence)] or None. inst/all_insts: objects with name_zh / name_en.
    Returns {"verdict": "approve"|"review", "checks": [{"id", "ok", "note"}], "text": first 400 characters read}."""
    today = today or date.today()
    C = []
    def add(i, ok, note): C.append({"id": i, "ok": bool(ok), "note": note})
    if lines is None:
        from . import idocr
        add("readable", False, "The document could not be read automatically" + (f" ({idocr.last_error})" if idocr.last_error else f" (text reader {idocr.status()})") + ".")
        return {"verdict": "review", "checks": C, "text": "", "hash": file_hash}
    text = "\n".join(t for t, _ in lines)
    flat_zh, flat_lat, flat_an = zh(text), " ".join(latin_words(text)), alnum(text)
    n_chars = len(re.sub(r"\s", "", text))
    add("readable", n_chars >= 25, f"{n_chars} characters read" + ("" if n_chars >= 25 else ": too little, the photo may be blurry, dark or cut off"))

    # kind of document
    if doc_type == "student_card":
        ok = any(k in flat_zh for k in ("學生證",)) or "STUDENT" in flat_lat or "學生" in flat_zh
        add("kind", ok, "Says it is a student ID card" if ok else "No 學生證 / STUDENT ID wording found")
    elif doc_type == "enrollment_certificate":
        ok = "在學證明" in flat_zh or "ENROLLMENT" in flat_lat or "在學" in flat_zh
        add("kind", ok, "Says it is an enrollment certificate" if ok else "No 在學證明 / CERTIFICATE OF ENROLLMENT wording found")
    else:
        add("kind", False, "This document type is always checked by an admin")

    # university: the chosen one is on it, and no other one fits better
    def score(i):
        z = best_sub_ratio(zh(i.name_zh), flat_zh) if i.name_zh else 0.0
        e = best_sub_ratio(alnum(i.name_en), alnum(text)) if i.name_en else 0.0
        return max(z, e)
    mine = score(inst) if inst else 0.0
    rival = max(((score(i), i) for i in all_insts if not inst or i.id != inst.id), key=lambda x: x[0], default=(0.0, None))
    ok = mine >= 0.85 and mine >= rival[0]
    note = f"{inst.name_zh if inst else '(no university on the account)'} matched {mine:.0%}"
    if rival[1] is not None and rival[0] > mine: note += f"; looks more like {rival[1].name_zh} ({rival[0]:.0%})"
    add("university", ok, note)

    # student number typed at sign-up
    s = alnum(sid or "")
    ok = bool(s) and (s in flat_an or s.translate(CONFUSE) in flat_an.translate(CONFUSE))
    add("student_no", ok, ("Student number on the account found on the document" if ok else "The student number on the account was not found on the document") if s else "No student number on the account")

    # name
    words = [w for w in latin_words(user_name or "") if len(w) >= 2]
    zname = zh(user_name or "")
    lat_ok = bool(words) and sum(1 for w in words if w in flat_lat.split() or best_sub_ratio(w, flat_lat.replace(" ", "")) >= 0.9) >= min(2, len(words))
    # Chinese names of 2-3 characters must appear exactly: one wrong character is another person (王小明 vs 王小華).
    # Longer names may have one character misread. A miss only sends the document to a person.
    zh_ok = len(zname) >= 2 and (zname in flat_zh if len(zname) <= 3 else best_sub_ratio(zname, flat_zh) >= (len(zname) - 1) / len(zname) - 1e-9)
    add("name", lat_ok or zh_ok, "Account name found on the document" if (lat_ok or zh_ok) else "The account name was not found on the document (it may be written differently)")

    # validity
    ds = dates_in(text)
    ok = not ds or max(ds) >= today
    add("not_expired", ok, (f"Latest date on it: {max(ds).isoformat()}" if ds else "No date found (not required)") + ("" if ok else ": every date is in the past, the card may have expired"))

    add("unique", not dup_hash, "First time this exact file was sent" if not dup_hash else "Another account already sent this exact file")
    verdict = "approve" if all(c["ok"] for c in C) else "review"
    return {"verdict": verdict, "checks": C, "text": text[:400], "full_text": text, "hash": file_hash}   # callers drop both texts before storing


def file_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
