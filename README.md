# Crossroads (Team 22)

Students find teammates across faculties for competitions, startups, research and side projects.
Python (FastAPI, Jinja2, SQLModel) with Postgres on Supabase, hosted on Render.

## Run locally
    python -m venv venv
    venv\Scripts\activate
    pip install -r requirements.txt
    python scripts/fetch_model.py      # optional: the MiniLM matching model (~123 MB, see below)
    set ADMIN_EMAILS=you@example.com
    uvicorn app.main:app --reload

Without `DB_URL` it uses a local SQLite file. Secrets (DB_URL, SECRET_KEY, SMTP_PASS) are set in Render, never in this repo.

## Universities and research rules

- Every person is shown with their **university and role** (Student, Professor, Researcher). Both come from the
  person's affiliation (set at sign-up or by an admin), never from their email or department, and can't be changed
  with an ordinary profile edit. No affiliation is shown as "University not set".
- **Professor-led research** (a research position, or a Research project marked "A professor") is for students of
  the professor's chosen university only. This is checked on the server when applying, inviting, accepting an
  application and accepting an invitation.
- **Student-led research** is open to students of every university in Taiwan.
- Older Research projects that nobody classified are marked `review`. They stay open, and admins classify them
  under Admin → Research to classify.
- Multi-university sign-up is switched by `MULTI_SCHOOL=1`.

Data migration (each step is a dry run unless `--apply`):

```
python -m app.academics import     # 139 institutions from the MOE directory (data/institutions_moe.csv)
python -m app.academics migrate    # give every existing account an NTHU affiliation, keeping department and student ID
python -m app.academics research   # mark unclassified Research projects "review"; give research positions their professor's university
python -m app.academics check      # counts that must match
```

## Bilingual university and department directory

`data/institutions_directory.csv` (139 schools, Chinese + English names with source and status, search abbreviations) and
`data/academic_units.csv` (3,585 official units from the MOE 114 department list, English only where a source pairs it)
are built by `scripts/build_directory.py` from the saved official sources in `data/sources/`. Coverage and the lists
of names still to check are in `data/research/`. Load them with the dry-run-first commands:

```
python -m app.academics names            # report; add --apply to fill EMPTY English names / abbreviations only
python -m app.academics units            # report; add --apply to add missing units (never deletes or renames)
```

## Matching: skill coverage, optionally helped by MiniLM

The match badge ("67% match") is the share of a seat's **must-have skills** a person has (`app/matching.py`,
`coverage()`). Nice-to-have skills only break ties. That rule is the backbone and never changes.

With `MATCH_MODE=hybrid` (or `embeddings`, same behaviour) the multilingual MiniLM model helps in two ways only
(`app/semantic.py`):

1. **Very close synonyms and translations count as the skill.** "資料科學" covers "data science", "公眾演說" covers
   "public speaking". The threshold is strict (cosine ≥ 0.90) and the hand-made list in `app/skills.py` always wins:
   two skills it already knows as different (UI design / UX design, frontend / backend), RELATED pairs (figma / UI
   design), a broader word for a narrower one ("design" for "UI design") and short abbreviations are never merged.
   The "For you" tooltip then says so: "Your skill 公眾演說 is close to public speaking" / 「你的技能「公眾演說」與「public speaking」相近」.
2. **Ties are broken by meaning.** Among people or seats with the same must-have coverage, the profile (skills,
   interests, roles wanted, bio) that reads closest to the seat (name, skills, about) comes first. In "For you", a
   close profile counts as one piece of evidence (half of what a pick needs), and the tooltip mentions it only when it
   made the difference.

Someone missing a must-have skill never outranks someone who has it because of the model.

**How it runs on Render's free plan (512 MB).** No torch: ONNX Runtime + SentencePiece on one CPU thread. The model is
the int8 ONNX file published in the model's own Hugging Face repository
(`sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`, pinned revision `e8f8c211`, SHA-256 checked).
Measured with the whole app in a 512 MB cgroup on one CPU: peak RSS 264 MB with the model (144 MB without), model
ready ~1 s after start, 7 ms to encode a skill name, 24 ms a typical profile, 57 ms the 128-token maximum.

**Where the model file lives.** It is *not* in git. `scripts/fetch_model.py` downloads it at build time into
`data/model/` (git-ignored; `MODEL_DIR` to change), checks every file's SHA-256, and stores the weights as ONNX
external data so ONNX Runtime memory-maps them (44 MB of RAM instead of ~155 MB). If the download fails the build goes
on (add `--strict` to fail instead) and the site runs on skill coverage alone.

**Nothing is encoded while a page is shown.** Vectors for profiles, seats and skill names are computed when they are
saved (one background thread) and stored in the `embedding` table, created automatically and additively by
`init_db()`. A vector is used only while the text it came from is unchanged. The model loads in the background at
start-up; until it is ready, pages use plain skill coverage.

```
python -m app.semantic status              # what is stored, missing or stale
python -m app.semantic backfill            # dry run: what would be encoded
python -m app.semantic backfill --apply    # encode it (also creates the embedding table if missing)
python -m app.train compare                # tags-only vs MiniLM on data/match_eval.csv (EN + 繁中, 18 people x 31 seats)
```

**Turning it off.** `MATCH_MODE=tags` (what production runs today): the model is never loaded and matching is exactly
the old rule. The same happens automatically, with a log line, when onnxruntime or the model file is missing or fails
to load. The `embedding` table is derived data: it can be ignored, emptied or dropped at any time.
