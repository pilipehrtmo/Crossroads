"""Meaning-aware matching with MiniLM (encoder.py), layered on the skill-coverage rule in matching.py.

What the model is allowed to do (and nothing else):
  1. Count a seat's skill as covered when the person has a VERY close synonym or translation of it
     ("資料科學" for "data science"). Strict: cosine >= SYN_T (0.90) for a translation, SYN_SAME_T (0.95) for two skills
     in the same script, and never for two skills the hand-made list in skills.py
     already knows as different (ui design / ux design, frontend / backend), never for RELATED pairs, never a broader
     word for a narrower one ("design" for "ui design"), never for short abbreviations (that is the alias list's job).
  2. Break ties: among people with the same must-have coverage, and to order "For you", the profile that reads
     closest to the seat (skills + interests + roles wanted + bio vs seat name + skills + about) comes first.
It never lets anyone missing a must-have skill outrank someone who has it.

Nothing is encoded while a page is shown. Vectors are computed when a profile or seat is saved (SQLAlchemy events ->
one background worker), stored in the additive `embedding` table, and kept in memory. A vector is used only while the
text it was made from is unchanged (text_hash). The model loads in the background (warm()) and must pass a self-check
against a stored fp32 vector; then whatever has no up-to-date vector is backfilled automatically and gently by the same
worker (auto_backfill). Until the model is ready, or when MATCH_MODE=tags, onnxruntime or the model file is missing, or
the self-check fails, everything is plain skill coverage, exactly as before. Status: /admin/matching (status()).

CLI for local or manual use (dry run unless --apply, like python -m app.academics):
  python -m app.semantic status              what is stored, what is missing or stale
  python -m app.semantic backfill [--apply]  encode every profile, seat and skill that has no up-to-date vector
"""
import functools, hashlib, os, queue, re, sys, threading, time
from . import config, encoder as E, skills as SK

# Decision rule of the active model (encoder.VARIANTS, chosen on data/eval/dev.tsv at precision >= 0.995):
#   base:  0.90 for a translation (one side Chinese, the other not), 0.95 for two skills in the same script
#          (作曲/編曲 composition/arrangement score 0.91 there); all guards (allowed())
#   tuned: thresholds and guards calibrated for the fine-tuned model
_RULE = E.VARIANTS[E.VARIANT]
SYN_T = _RULE["t_cross"] if _RULE["t_cross"] is not None else 0.90
SYN_SAME_T = _RULE["t_same"] if _RULE["t_same"] is not None else 0.95
GUARDS = _RULE["guards"] or "all"
FIT_T = _RULE.get("fit_t") or 0.60   # profile-to-seat similarity that counts as one piece of "For you" evidence, per model:
# the lowest value that at most 2 of the 530 bad person-seat pairs of data/match_eval.csv reach (python -m app.train compare)

state = {"status": "off", "reason": "", "vectors": 0}   # off -> loading -> ready | failed | tags
last_backfill = {"status": "none"}   # the automatic backfill: none | running | done | failed (shown at /admin/matching)
BACKFILL_PAUSE = 0.05    # seconds between two encodes of the automatic backfill: pages stay fast on a shared CPU
BACKFILL_TRIES = 3       # an item that keeps failing is skipped after this many tries (waits 1 s, 2 s, ... between)
_vec = {}                 # (kind, ref) -> (text_hash, vector)
_lock = threading.Lock()
_q = queue.Queue()
_worker = None
_installed = False


def log(msg): print(">>> matching:", msg, flush=True)
def mode(): return (config.MATCH_MODE or "tags").strip().lower()
def on(): return state["status"] == "ready"
@functools.lru_cache(maxsize=16384)   # every page checks that each profile's and seat's vector is still current
def th(text): return hashlib.sha1((text or "").encode("utf-8")).hexdigest()[:16]


# ---------- texts ----------
def user_text(u):
    """What a profile says about the person: skills, interests, roles they want, bio."""
    parts = [getattr(u, "skills", ""), getattr(u, "interests", ""), getattr(u, "roles_wanted", ""), getattr(u, "bio", "")]
    return ". ".join(" ".join(p.replace(",", ", ").split()) for p in parts if p and p.strip())


def role_text(r):
    """What a seat asks for: its name, skills and what the person will do."""
    parts = [getattr(r, "name", ""), getattr(r, "skills", ""), getattr(r, "nice_skills", "") or "", getattr(r, "about", "") or ""]
    return ". ".join(" ".join(p.replace(",", ", ").split()) for p in parts if p and p.strip())


def _skills_of(kind, o):
    if kind == "user": return SK.tags(o.skills)
    return SK.tags(o.skills) + [t for t in SK.tags(getattr(o, "nice_skills", "") or "") if t not in SK.tags(o.skills)]


# ---------- lookups (memory only; never encode, never touch the database) ----------
def _get(kind, ref, text):
    e = _vec.get((kind, str(ref)))
    return e[1] if e is not None and e[0] == th(text) else None


def skill_vec(t): return _get("skill", t, SK.key(t))   # the vector of the skill's matching key (skills.key)
def user_vec(u): return None if u is None or getattr(u, "id", None) is None else _get("user", u.id, user_text(u))
def role_vec(r): return None if r is None or getattr(r, "id", None) is None else _get("role", r.id, role_text(r))


def fit(user, role):
    """Cosine similarity of a profile and a seat (about -0.2..1), or None when either vector is not available."""
    if not on() or user is None or role is None: return None
    a, b = user_vec(user), role_vec(role)
    return None if a is None or b is None else round(float(a @ b), 4)


_WORDS = re.compile(r"[a-z0-9+#.]+")
_CJK = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")


def cross_script(a, b):
    """One side written in Chinese, the other not (a translation)."""
    return bool(_CJK.search(a)) != bool(_CJK.search(b))


def threshold(a, b):
    """SYN_T for a translation (one side Chinese, the other not), SYN_SAME_T for two skills in the same script."""
    return SYN_T if cross_script(a, b) else SYN_SAME_T


def allowed(need, have):
    """Whether `have` may ever stand in for `need` (before looking at the similarity)."""
    if need == have: return False
    if need in SK.KNOWN and have in SK.KNOWN: return False      # both reviewed (skills.ALIASES, skill_words.json): different skills
    if SK.related(need, have): return False                     # related but different, by definition (skills.RELATED)
    if GUARDS == "min": return True                              # the tuned model learned the rest (chosen on dev)
    for x in (need, have):
        if x.isascii() and len(x.replace(" ", "")) < 4: return False   # "c", "go", "sql": aliases only
    if GUARDS == "nosubset": return True
    wn, wh = set(_WORDS.findall(need)), set(_WORDS.findall(have))
    if wn and wh and (wn < wh or wh < wn): return False         # "design" is broader than "ui design": never covers it
    if not need.isascii() and not have.isascii() and (need in have or have in need): return False   # 設計 vs 介面設計
    return True


class Skills(set):
    """A set of written skills where `x in skills` is also true for a known other spelling of x (skills.key)."""
    def __init__(self, items=()):
        super().__init__(items); self.keys = {SK.key(x) for x in self} if mode() != "tags" else set()
    def __contains__(self, x): return super().__contains__(x) or (bool(self.keys) and SK.key(x) in self.keys)


def close(needs, have):
    """[(needed skill, the person's skill, similarity)] for needs the person lacks by name but has as a very close
    synonym or translation. A known other spelling (skills.key) counts at once, also while the model is not ready;
    the model decides the rest. Empty with MATCH_MODE=tags."""
    if mode() == "tags" or not needs or not have: return []
    hk = [(x, SK.key(x)) for x in have]
    ready = on()
    hv = [(x, k, skill_vec(x)) for x, k in hk] if ready else []
    hv = [(x, k, v) for x, k, v in hv if v is not None]
    out = []
    for n in needs:
        kn = SK.key(n)
        same = next((x for x, k in hk if k == kn), None)   # same key: 机器学习 / 機器學習能力 / machine-learning skills
        if same is not None: out.append((n, same, 1.0)); continue
        nv = skill_vec(n) if ready else None
        if nv is None: continue
        best = max(((float(nv @ v), x) for x, k, v in hv if allowed(kn, k) and float(nv @ v) >= threshold(kn, k)), default=None)
        if best: out.append((n, best[1], round(best[0], 3)))
    return out


# ---------- loading (background) ----------
def _load_vectors():
    from sqlalchemy import inspect
    from sqlmodel import Session, select
    from .db import engine
    from .models import Embedding
    import numpy as np
    if not inspect(engine).has_table("embedding"): return 0
    with Session(engine) as s:
        for e in s.exec(select(Embedding).where(Embedding.model == E.MODEL_ID)):
            _vec[(e.kind, e.ref)] = (e.text_hash, np.frombuffer(e.vec, dtype=np.float32))
    return len(_vec)


def load_now():
    """Load the model and the stored vectors. Returns True when the semantic layer is on. Never raises."""
    with _lock:
        if state["status"] not in ("off",): return on()
        if mode() == "tags":
            state.update(status="tags", reason="MATCH_MODE=tags")
            log("MATCH_MODE=tags: skill coverage only (MiniLM not loaded)"); return False
        state["status"] = "loading"
    t0 = time.perf_counter()
    if not E.load():
        state.update(status="failed", reason=E.stats.get("error", "unknown"))
        log(f"MiniLM unavailable, using skill coverage only: {state['reason']}"); return False
    ok, why, cos = E.selfcheck()   # this CPU computes what the fp32 model computes (data/minilm_reference.json)
    if not ok:
        E.unload(); state.update(status="failed", reason=why)
        log(f"MiniLM unavailable, using skill coverage only: {why}"); return False
    try: n = _load_vectors()
    except Exception as e:
        n = 0; log(f"stored vectors not loaded ({type(e).__name__}); new saves will add them")
    state.update(status="ready", vectors=n, load_s=round(time.perf_counter() - t0, 2), selfcheck=round(cos, 4))
    log(f"MiniLM ready in {state['load_s']}s ({E.MODEL_ID}, self-check {cos:.4f}), {n} stored vectors")
    return True


def warm():
    """Called at startup: hook saves to the worker, then (in the background, so no page ever waits) load the model
    and queue the automatic backfill of whatever has no up-to-date vector yet."""
    if mode() == "tags":
        load_now(); return
    install()
    def start():
        if load_now(): auto_backfill()
    threading.Thread(target=start, daemon=True, name="minilm-load").start()


def auto_backfill():
    """Queue every profile, seat and skill that plan() finds without an up-to-date vector (and vectors of deleted rows)
    to the worker, marked gentle: one text at a time, BACKFILL_PAUSE between encodes, one database session at a time,
    backing off on errors. Runs inside the web service, so production needs no manual backfill."""
    from sqlmodel import Session
    from .db import engine
    try:
        with Session(engine) as s: p = plan(s)
    except Exception as e:
        last_backfill.update(status="failed", error=f"{type(e).__name__}: {str(e)[:160]}", finished=time.time())
        log(f"backfill not started: {last_backfill['error']}"); return 0
    owners = [(k, int(r)) for k, r, _ in p["todo"] if k in ("user", "role")] + [(k, int(r)) for k, r in p["stale"]]
    items = owners + [("skill", r) for k, r, _ in p["todo"] if k == "skill"]   # a skill its owner already encoded is skipped
    by = {k: sum(1 for x in p["todo"] if x[0] == k) for k in ("user", "role", "skill")}
    last_backfill.clear()
    last_backfill.update(status="running" if items else "done", texts=len(p["todo"]), items=len(items), done=0, written=0,
                         errors=0, removed=len(p["stale"]), started=time.time(), finished=None if items else time.time())
    log(f"backfill {len(p['todo'])} texts queued ({by['user']} profiles, {by['role']} seats, {by['skill']} skills; "
        f"{len(p['stale'])} deleted rows to forget)")
    if not items: log("backfill done in 0.0s: nothing to do"); return 0
    for kind, ref in items: enqueue(kind, ref, gentle=True)
    return len(items)


# ---------- keeping vectors up to date when profiles and seats are saved ----------
USER_FIELDS, ROLE_FIELDS = ("skills", "interests", "roles_wanted", "bio"), ("name", "skills", "nice_skills", "about")


def install():
    """SQLAlchemy session events: every commit that adds, edits or deletes a profile or seat queues it for the worker.
    Covers every save path (profile form, CV import, seat edits, seeds) without touching them."""
    global _installed
    if _installed: return
    from sqlalchemy import event, inspect as sa_inspect
    from sqlalchemy.orm import Session as OrmSession
    from .models import User, Role

    def changed(o, fields):
        st = sa_inspect(o)
        return any(st.attrs[f].history.has_changes() for f in fields if f in st.attrs)

    @event.listens_for(OrmSession, "after_flush")
    def _collect(session, ctx):
        todo = session.info.setdefault("semantic", set())
        for o in list(session.new) + list(session.dirty):
            if isinstance(o, User) and (o in session.new or changed(o, USER_FIELDS)): todo.add(("user", o.id))
            elif isinstance(o, Role) and (o in session.new or changed(o, ROLE_FIELDS)): todo.add(("role", o.id))
        for o in session.deleted:
            if isinstance(o, User): todo.add(("user", o.id))
            elif isinstance(o, Role): todo.add(("role", o.id))

    @event.listens_for(OrmSession, "after_commit")
    def _send(session):
        for item in session.info.pop("semantic", ()): enqueue(*item)

    @event.listens_for(OrmSession, "after_rollback")
    def _drop(session): session.info.pop("semantic", None)
    _installed = True


def enqueue(kind, ref, gentle=False):
    global _worker
    if mode() == "tags" or ref is None: return
    _q.put((kind, ref, gentle))
    with _lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_run, daemon=True, name="minilm-worker"); _worker.start()


def _run():
    while True:
        kind, ref, gentle = _q.get()
        while state["status"] in ("off", "loading"): time.sleep(0.2)   # saves made while loading are encoded right after
        if on():
            for attempt in range(1, (BACKFILL_TRIES if gentle else 1) + 1):
                try:
                    n = refresh(kind, ref, pause=BACKFILL_PAUSE if gentle else 0.0)
                    if gentle:
                        last_backfill["written"] = last_backfill.get("written", 0) + n
                        if n: time.sleep(BACKFILL_PAUSE)   # and between two items
                    break
                except Exception as e:
                    log(f"could not update the vector of {kind} {ref} (try {attempt}): {type(e).__name__}: {str(e)[:120]}")
                    if gentle and attempt == BACKFILL_TRIES: last_backfill["errors"] = last_backfill.get("errors", 0) + 1
                    elif gentle: time.sleep(min(30.0, 2.0 ** (attempt - 1)))   # back off: 1 s, 2 s, ...
        if gentle and last_backfill.get("status") == "running":
            last_backfill["done"] += 1
            if last_backfill["done"] >= last_backfill["items"]:
                last_backfill.update(status="done", finished=time.time(), old_removed=forget_other_models())
                log(f"backfill done in {last_backfill['finished'] - last_backfill['started']:.1f}s: "
                    f"{last_backfill['written']} vectors written, {last_backfill['errors']} errors")
        _q.task_done()


def queued(): return _q.unfinished_tasks


def forget_other_models():
    """After a model change (MATCH_MODEL, or a new model version) and once the new vectors are written: delete the
    vectors of every other model in one statement. Returns how many rows went."""
    from sqlalchemy import delete, inspect
    from sqlmodel import Session
    from .db import engine
    from .models import Embedding
    try:
        if not inspect(engine).has_table("embedding"): return 0
        with Session(engine) as s:
            n = s.exec(delete(Embedding).where(Embedding.model != E.MODEL_ID)).rowcount; s.commit()
        if n: log(f"backfill: {n} vectors of other models removed")
        return n or 0
    except Exception as e:
        log(f"old vectors not removed ({type(e).__name__}); they are ignored anyway"); return 0


def status():
    """What /admin/matching shows. Counts and model facts only: no names, no profile text, no skill names."""
    from datetime import datetime
    kinds = {}
    for k, _ in list(_vec): kinds[k] = kinds.get(k, 0) + 1
    b = dict(last_backfill)
    for key in ("started", "finished"):
        b[key] = datetime.utcfromtimestamp(b[key]) if b.get(key) else None
    if b.get("started"): b["seconds"] = round(((b["finished"] or datetime.utcnow()) - b["started"]).total_seconds(), 1)
    return dict(mode=mode(), status=state.get("status"), reason=state.get("reason", ""), model=E.MODEL_ID,
                load_s=state.get("load_s"), selfcheck=state.get("selfcheck"), check_t=E.CHECK_T,
                vectors=sum(kinds.values()), by_kind=kinds, queued=queued(), backfill=b)


def drain(timeout=10.0):
    """Wait until queued saves are encoded (tests, CLI)."""
    t = time.time() + timeout
    while _q.unfinished_tasks and time.time() < t: time.sleep(0.02)
    return not _q.unfinished_tasks


def refresh(kind, ref, s=None, pause=0.0):
    """Bring one profile's or seat's vectors (and its skills') up to date, or one skill name's (kind "skill").
    Encodes only what changed. pause: seconds between two encodes (the automatic backfill)."""
    from sqlmodel import Session, select
    from .db import engine
    from .models import User, Role, Embedding
    own = s is None
    s = s or Session(engine)
    try:
        if kind == "skill":
            return _store(s, [("skill", ref, SK.key(ref))] if skill_vec(ref) is None else [], pause)
        o = s.get(User if kind == "user" else Role, int(ref))
        if o is None:   # deleted: forget its vector (skill vectors are shared and kept)
            for e in s.exec(select(Embedding).where(Embedding.kind == kind, Embedding.ref == str(ref))).all(): s.delete(e)
            s.commit(); _vec.pop((kind, str(ref)), None); return 0
        text = user_text(o) if kind == "user" else role_text(o)
        todo = [(t2, t2, t2) for t2 in _skills_of(kind, o) if skill_vec(t2) is None]
        todo = [("skill", r, SK.key(r)) for _, r, t in todo]
        if text.strip() and _get(kind, ref, text) is None: todo.append((kind, str(ref), text))
        return _store(s, todo, pause)
    finally:
        if own: s.close()


def _store(s, todo, pause=0.0):
    """Encode and upsert [(kind, ref, text)], one text at a time (pause seconds between). Returns how many were written."""
    from sqlmodel import select
    from datetime import datetime
    from .models import Embedding
    import numpy as np
    if not todo: return 0
    seen, uniq = set(), []
    for k, r, t in todo:
        if (k, r) not in seen: seen.add((k, r)); uniq.append((k, r, t))
    vecs = []
    for i, (_, _, t) in enumerate(uniq):
        if i and pause: time.sleep(pause)
        vecs.append(E.encode([t])[0])
    for (k, r, t), v in zip(uniq, vecs):
        v = np.ascontiguousarray(v, dtype=np.float32)
        e = s.exec(select(Embedding).where(Embedding.kind == k, Embedding.ref == r, Embedding.model == E.MODEL_ID)).first()
        if e is None: e = Embedding(kind=k, ref=r, model=E.MODEL_ID, text_hash=th(t), vec=v.tobytes())
        else: e.text_hash, e.vec, e.updated = th(t), v.tobytes(), datetime.utcnow()
        s.add(e)
    s.commit()
    for (k, r, t), v in zip(uniq, vecs): _vec[(k, r)] = (th(t), np.ascontiguousarray(v, dtype=np.float32))
    return len(uniq)


# ---------- backfill (dry run first) ----------
def plan(s):
    """What a backfill would do: profiles, seats and skills without an up-to-date vector, and vectors of deleted rows."""
    from sqlalchemy import inspect
    from sqlmodel import select
    from .db import engine
    from .models import User, Role, Embedding
    stored = {}
    if inspect(engine).has_table("embedding"):
        stored = {(e.kind, e.ref): e.text_hash for e in s.exec(select(Embedding).where(Embedding.model == E.MODEL_ID))}
    users, roles = s.exec(select(User)).all(), s.exec(select(Role)).all()
    todo, skills = [], []
    for kind, rows, text_of in (("user", users, user_text), ("role", roles, role_text)):
        for o in rows:
            t = text_of(o)
            if t.strip() and stored.get((kind, str(o.id))) != th(t): todo.append((kind, str(o.id), t))
            for sk in _skills_of(kind, o):
                if sk not in skills: skills.append(sk)
    todo += [("skill", sk, SK.key(sk)) for sk in skills if stored.get(("skill", sk)) != th(SK.key(sk))]
    alive = {("user", str(u.id)) for u in users} | {("role", str(r.id)) for r in roles}
    stale = [k for k in stored if k[0] in ("user", "role") and k not in alive]
    return dict(profiles=len(users), seats=len(roles), skills=len(skills), stored=len(stored), todo=todo, stale=stale)


def backfill(s, apply=False, batch=32, out=print):
    p = plan(s)
    by = {k: sum(1 for x in p["todo"] if x[0] == k) for k in ("user", "role", "skill")}
    out(f"model {E.MODEL_ID}; {p['profiles']} profiles, {p['seats']} seats, {p['skills']} distinct skills; {p['stored']} vectors stored")
    out(f"to encode: {by['user']} profiles, {by['role']} seats, {by['skill']} skills ({len(p['todo'])} texts); "
        f"to delete (rows gone): {len(p['stale'])}")
    for k, r, t in p["todo"][:8]: out(f"  {k:5s} {r:>6s}  {t[:70]!r}")
    if not apply:
        out("dry run: nothing written (add --apply)"); return dict(p, written=0)
    if not E.load(verify=True): raise SystemExit(f"model not available: {E.stats.get('error')}")
    ok, why, _ = E.selfcheck()
    if not ok: raise SystemExit(f"model not used on this computer: {why}")
    from sqlmodel import select
    from .models import Embedding
    state["status"] = "ready"
    n, t0 = 0, time.perf_counter()
    for i in range(0, len(p["todo"]), batch):
        n += _store(s, p["todo"][i:i + batch])
        out(f"  {n}/{len(p['todo'])} encoded ({time.perf_counter() - t0:.1f}s)")
    for k, r in p["stale"]:
        for e in s.exec(select(Embedding).where(Embedding.kind == k, Embedding.ref == r)).all(): s.delete(e)
    s.commit()
    out(f"done: {n} vectors written, {len(p['stale'])} removed in {time.perf_counter() - t0:.1f}s")
    return dict(p, written=n)


if __name__ == "__main__":
    from sqlmodel import Session
    from .db import engine, init_db
    cmd, apply = (sys.argv[1] if len(sys.argv) > 1 else "status"), "--apply" in sys.argv
    if cmd == "backfill" and apply: init_db()   # creates the embedding table if missing (additive); the dry run writes nothing
    with Session(engine) as s:
        if cmd == "backfill": backfill(s, apply)
        else: backfill(s, False, out=print)
