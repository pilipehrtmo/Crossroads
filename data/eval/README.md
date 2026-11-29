# Skill-pair evaluation set

**Status: CANDIDATE. The test set is not frozen yet.** It is frozen after Pilipe's spot-check (below): then
`data/eval/FROZEN.json` records the test file's sha256, and `scripts/build_dataset.py` refuses to rebuild it.
`scripts/evaluate.py` refuses to score the test split before the freeze, and afterwards only with `--final`.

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
4. **Pilipe spot-check:** 100 random test pairs in `spotcheck_100.csv` (seeded). Pairs he confirms become
   `pilipe-spotcheck`. Any error he finds is fixed in `skill_groups.txt`, and the whole set is rebuilt before the freeze.

**What a spot-check can and cannot show.** With 0 errors in 100 random pairs, the label-error rate is below ~3% (95% upper
bound). The precision target is 0.99, so label noise of that size would be as large as what is being measured.
Reviewing more test pairs (for example all 174 synonym and 63 abbreviation positives, the judgment calls) narrows it.

**Disagreement with the live alias list.** The repo's current ALIASES merge skills that this set treats as different:
- `html/css` ← html, css
- `social media` ← 社群經營 (community management), social media marketing

The live rule is therefore charged with those false matches. Whether to change the live list is the team's decision.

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
