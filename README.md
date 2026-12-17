# Crossroads (Team 22)

Students find teammates across faculties for competitions, startups, research and side projects.
Python (FastAPI, Jinja2, SQLModel) with Postgres on Supabase, hosted on Render.

Live site: https://nthu-matchmaker.onrender.com

## Team
| Member | Main areas |
| --- | --- |
| Pilipe Hartomo Yee | Backend, database, matching, verification and security, deployment |
| Samuel Maryanto | UI/UX and visual design, front-end pages, design audits |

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
`data/academic_units.csv` (3,585 official units from the MOE 114 department list) are built by
`scripts/build_directory.py` from the saved official sources in `data/sources/`. Coverage and the lists of names still to
check are in `data/research/`. Load them with the dry-run-first commands:

```
python -m app.academics names            # report; add --apply to fill EMPTY English names / abbreviations only
python -m app.academics units            # report; add --apply to add missing units (never deletes or renames)
```

Every unit has an English name, and `en_status` says where it came from: `verified` (the school's own English page,
NTHU's catalog or the MOE English-taught programme list; `en_source` is the link), `team` (the team's spreadsheet) or
`translated` (our translation from `data/sources/units_en/glossary.tsv`, one English rendering per Chinese field name).
`scripts/build_unit_names.py` fills them (never replacing a name that is set) and writes `data/units_en_report.md`
(counts per source and school, checks, a 60-name spot-check sample); `--team <file>` takes the team's spreadsheet.

Production gets new names without a shell: at start-up `academics.refresh_units` runs `units` in fill-empty-only mode
once per `UNITS_EN_VERSION` (stored in the `dataversion` table). It never adds, renames, deletes or moves a unit,
never replaces a set English name and never touches affiliations. To see what the next start would do:

```
python -m app.academics unit-names       # dry run of the start-up step (it writes nothing)
python -m app.academics units --fill-only   # the same fill, as a report; add --apply to run it by hand
```

## Matching: skill coverage, optionally helped by MiniLM

The match badge ("67% match") is the share of a seat's **must-have skills** a person has (`app/matching.py`,
`coverage()`). Nice-to-have skills only break ties. That rule is the backbone and never changes.

With `MATCH_MODE=hybrid` (or `embeddings`, same behaviour) the multilingual MiniLM model helps in two ways only
(`app/semantic.py`):

1. **Very close synonyms and translations count as the skill.** "資料科學" covers "data science", "公眾演說" covers
   "public speaking". The threshold is strict: cosine ≥ 0.90 for a translation, ≥ 0.95 for two skills written in the
   same script (作曲 / 編曲 score 0.91 and are different skills). Translations the model misses (雲端運算, 區塊鏈, ...)
   are curated aliases in `app/skills.py`. The hand-made list always wins:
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
Measured with the whole app in a 512 MB cgroup on one CPU: peak RSS 272 MB with the model, including the automatic
backfill of a fresh database (285 MB with 500 extra profiles and 300 seats; 144 MB without the model), model ready
~1 s after start, 7 ms to encode a skill name, 24 ms a typical profile, 57 ms the 128-token maximum.

**Where the model file lives.** It is *not* in git. `scripts/fetch_model.py` downloads it at build time into
`data/model/` (git-ignored; `MODEL_DIR` to change), checks every file's SHA-256, and stores the weights as ONNX
external data so ONNX Runtime memory-maps them (44 MB of RAM instead of ~155 MB). If the download fails the build goes
on (add `--strict` to fail instead) and the site runs on skill coverage alone.

**CPU self-check.** The model file is the AVX2 build. On a CPU without AVX2 it is never loaded. After loading, it
encodes a reference text and compares the result with the vector the full fp32 model gives
(`data/minilm_reference.json`). Below cosine 0.98, or on any error, the model is dropped and the site uses skill
coverage only.

**Nothing is encoded while a page is shown.** Vectors for profiles, seats and skill names are computed when they are
saved (one background thread) and stored in the `embedding` table, created automatically and additively by
`init_db()`. A vector is used only while the text it came from is unchanged. The model loads in the background at
start-up; until it is ready, pages use plain skill coverage.

**Automatic backfill.** Once the model is ready, the service itself queues every profile, seat and skill that has no
up-to-date vector and encodes them gently: one text at a time, 50 ms apart, one database connection, backing off on
errors. It logs `>>> matching: backfill N texts queued` and `... backfill done in Xs`. Nobody has to run anything
against the production database. Admins see the state at **/admin/matching**: mode, model status and reason, load
time, self-check, stored and queued vectors, and the last backfill (counts only, no personal data).

For local or manual use:

```
python -m app.semantic status              # what is stored, missing or stale
python -m app.semantic backfill            # dry run: what would be encoded
python -m app.semantic backfill --apply    # encode it (also creates the embedding table if missing)
python -m app.train compare                # tags-only vs MiniLM on data/match_eval.csv (EN + 繁中, 18 people x 31 seats)
```

**Turning it off.** `MATCH_MODE=tags`: the model is never loaded and matching is exactly
the old rule. The same happens automatically, with a log line, when onnxruntime or the model file is missing or fails
to load. The `embedding` table is derived data: it can be ignored, emptied or dropped at any time.

### Skill-matching accuracy (2026-11, branch `minilm-tuning`)

**Normalization.** Before the model compares two skills, both go through a matching key (`app/skills.key`):
- full-width text, case, `-` and `_` are normalized
- Simplified Chinese becomes Traditional with Taiwan words (软件工程 → 軟體工程), and only text with a Simplified-only
  character is converted, so 干涉, 皇后 and 程序正義 stay as they are
- a trailing "skills" / "能力" / "技能" / "技巧" is dropped, except in names such as "soft skills"

Two skills with the same key match. Plain coverage and `MATCH_MODE=tags` do not use the key.

**Models.** `MATCH_MODEL` picks the model:
- `base` (default): the published model.
- `tuned`: fine-tuned on Crossroads skill pairs. **Not the default:** on the frozen test set its dev-chosen thresholds
  gave precision 0.956, below the 0.99 floor.

Each model has its own pinned files, self-check vector, id and thresholds (`app/encoder.py`, VARIANTS). Changing the
model re-encodes everything automatically and gently, then removes the old vectors.

**Measured on a frozen held-out test set** (4,026 pairs, EN / 繁中): precision 0.992, recall 0.382 with this branch's
default; precision 0.997, recall 0.290 before. Everything is in `data/eval/README.md`.

| Script | What it does |
|---|---|
| `scripts/build_dataset.py` | test, dev and spot-check sample; frozen |
| `scripts/build_train.py` | training pairs from train families, with a leak guard and mined hard negatives |
| `scripts/train.py` | fine-tuning (CPU, fixed seeds) |
| `scripts/export_onnx.py` | int8 export plus fp32-vs-int8 check |
| `scripts/evaluate.py` | metrics with confidence intervals; `--ranking` for the ranking check; `--split test --final` only once |
