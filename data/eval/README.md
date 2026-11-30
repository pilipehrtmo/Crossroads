# Skill-pair evaluation set

**Status: FROZEN on 2026-11-30.** `data/eval/FROZEN.json` records the hashes:

| File | sha256 |
|---|---|
| `test.tsv` (4,026 pairs: 1,342 same, 2,684 different) | `6eada40ff346dcba1133849dd6d18635edefa410b8747a008197068a7ccecc0f` |
| `dev.tsv` (2,700 pairs) | `541963fc951f8ad2bbf5c16109d4bfa326d486c487bf7808f86ec6905b329307` |

The freeze also covers `skill_groups.txt` and the split assignment. `scripts/build_dataset.py` refuses to rebuild them.
`scripts/evaluate.py` scores the test split only with `--final`, once, after everything is fixed on dev. Training data
grows only from train families (`scripts/build_train.py`).

## Sources

- `app/skills.py`: the repo's alias list (ALIASES), RELATED pairs and skill suggestions.
- Common NTHU / Taiwan university course names (微積分, 訊號與系統, 計量經濟學, …), tools (Figma, Premiere Pro, SPSS, …)
  and student skills, in Traditional Chinese and English, plus Simplified Chinese forms for normalization.
- **No production data.** No user's skills, names, emails or ids were used.

## How labels are made

`skill_groups.txt` is the only hand-written file. One line is a **group**: surface forms of one skill. A `## family`
header collects groups that are related but different. `scripts/build_dataset.py` derives every pair from it:

| Pair | Label | Category |
|---|---|---|
| two forms of one group | 1 (same) | abbreviation (one side is one); translation (Chinese vs. Latin script); variant (same language, differs only in format or Chinese script); synonym (different words, same language) |
| forms of two groups in one family | 0 | hard_negative (related but different: 作曲/編曲, frontend/backend, statistics/data science, Python/Java) |
| forms of two groups in different families, or in a family marked `(loose)` | 0 | easy_negative |

Generated variants (full-width, upper case, odd spacing, a "skills" / "能力" suffix) are made by rule from a written form
and inherit its label.

Rule for "same": a seat asking for one form is **fully** satisfied by a person listing the other. Broader or narrower
terms (design / UI design, parallel computing / parallel programming), a tool vs. the skill (Git / version control),
a part vs. the whole (statistics / data science) and ambiguous abbreviations (PM, CV, PR, tf) never share a group.

## Verification (recorded per pair in the `verified` column)

1. **Drafted by Claude** (an LLM), in `skill_groups.txt`.
2. **Automatic checks** (`build_dataset.py --check`, run on every build):
   - no form in two groups
   - no repo alias set split across groups
   - no repo RELATED pair inside one group
   - no form in two splits
3. **Claude second-pass review**, line by line. It removed 68 forms that were not fully equivalent:
   - a first pass removed 37 (AngularJS / Angular, color grading / color correction, type design / typography, …)
   - a second pass over every synonym-type form removed 31 more (bash / shell scripting, process design / process engineering, …)
   - plus 機器人 / robotics, found in the spot-check sample.

   Every pair is currently marked `claude-review`.
4. **Pilipe spot-check (2026-11-30):** 100 random test pairs (`spotcheck_100.csv`, seeded). Pilipe's Claude did a
   first pass, and Pilipe confirmed the flagged rows himself. **98 correct, 2 wrong:**
   - "reporting" = 新聞學: "reporting" was removed from the journalism group.
   - 產品設計 = "physical product design": the latter moved to a new group with 工業設計 / industrial design. In startup
     seats, 產品設計 usually means digital product / UX design.

   Also from his review: `LR` was removed from lightroom (it can mean logistic regression), and 社群經營 now sits with
   social media / community management, not social media marketing. The set was rebuilt before the freeze; the
   test split had never been scored.

**What a spot-check can and cannot show.** With 0 errors in 100 random pairs, the label-error rate is below ~3% (95% upper
bound). The precision target is 0.99, so label noise of that size would be as large as what is being measured.
Reviewing more test pairs (for example all 174 synonym and 63 abbreviation positives, the judgment calls) narrows it.

**Live alias list, fixed (Pilipe's decision).** The live ALIASES at 75fdf48 merged skills this set treats as different
(`html/css` ← html, css; `social media` ← 社群經營, social media marketing). On this branch:
- HTML and CSS no longer match each other; the input "html/css" counts as both.
- 社群經營 and community management map to social media management; social media marketing is a separate skill.

The "baseline" method in `scripts/evaluate.py` scores the alias list as it was at 75fdf48.

## Splits

Whole families go to one split (seeded):

| Split | Share of groups | Used for |
|---|---|---|
| train | 45% | fine-tuning |
| dev | 20% | every choice: normalization, aliases, thresholds, training settings |
| test | 35% | scored once at the end |

No skill, alias or near neighbour is in two splits. Negatives are 2× positives, and 60% of negatives are hard (the brief
asks for ≥ 30%). Counts and file hashes: `splits.json`. Results: `metrics.json`.

## Rules after the freeze

- Aliases may only be added from train/dev skills. `scripts/evaluate.py` checks that no alias touches a test form.
- Thresholds and training settings are chosen on dev only.
- The test set is scored with `--final` after everything is fixed, and reported as is.
