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

## Training data (built after the freeze, from train families only)

`scripts/build_train.py` writes `train.tsv` (**65,860 labelled pairs**: 25,331 same, 40,529 different)
and `train_triplets.tsv` (18,223 anchor / positive / hard negative), from 505 groups in 54 families.

| Pair category | Count |
|---|---|
| mined_negative | 18,210 |
| variant | 12,358 |
| hard_negative | 12,187 |
| translation | 12,052 |
| easy_negative | 10,132 |
| synonym | 465 |
| abbreviation | 456 |

What was added, and how it was checked:

1. **The 27 train families of `skill_groups.txt`** (frozen assignment), unchanged.
2. **`train_groups_extra.txt`: 277 new groups and 897 written forms.** They sit in train families (more AI/data, tools,
   databases, marketing, finance, chemistry, mechanics, social science, office, research methods, soft skills) and in two
   new train-only families (campus activities, NTHU courses: I2P, 工數, 初會, 經原, …).
   - Drafted by Claude under the rules at the top of `skill_groups.txt`, then reviewed line by line.
   - The review removed 31 forms and 1 group that were not fully equivalent: semantic segmentation, QlikView, web crawling,
     危機處理, 策展, net zero, 田野調查, study abroad, Excel financial modeling as a separate skill, …
   - Not spot-checked by a person; these are training labels only.
3. **Leak guard.** A training form is dropped if it equals a dev or test form, or if the base model puts it at cosine
   ≥ 0.92 from any dev or test form. 27 forms were dropped (listed in `train_build.json`).
   Most are false alarms of the base model on short strings ("git" ~ 健行 0.93, "hvac" ~ "objc" 0.95). They were dropped
   anyway; dropping is the safe direction.
4. **Generated forms**, which inherit the label of the form they come from:
   - Simplified Chinese (OpenCC t2s) and bilingual "中文 (English)"
   - upper / title case, full-width, hyphen / underscore / no-space joins
   - a "skills" / "能力" / "技能" suffix, and one typo per long English form
5. **Mined hard negatives.** For every form, the base model's 6 most similar forms from *other* groups. The 40 most
   similar were read by hand: none was a grouping error, all are genuinely different skills (經濟學 / 經濟學原理, 口譯 /
   同步口譯, 數據挖掘 / 資料登打, 網路行銷 / 網紅行銷). These are what the fine-tuning has to separate.

Dev (2,700 pairs) and test (4,026 pairs) are unchanged and frozen.

## Results on the frozen test set (scored once, 2026-11-30)

The test set is 4,026 pairs (1,342 same, 2,684 different, 60% of the different ones hard), sha256 `6eada40f…`.
Intervals are 95% bootstraps over skill groups.

| Method (each step adds to the one above) | Dev P / R | **Test precision** | **Test recall** | Test F1 | Test accuracy |
|---|---|---|---|---|---|
| baseline: the live rule at 75fdf48 | 1.000 / 0.286 | 0.997 [0.992–1.000] | 0.290 [0.248–0.330] | 0.449 [0.397–0.496] | 0.763 [0.745–0.780] |
| 1. normalization (matching key) | 1.000 / 0.389 | **0.992** [0.982–1.000] | **0.382** [0.340–0.425] | 0.551 [0.507–0.595] | 0.793 [0.775–0.810] |
| 2. aliases | (none added, see below) | – | – | – | – |
| 3. thresholds calibrated on dev | 0.996 / 0.496 | 0.973 [0.956–0.987] | 0.531 [0.481–0.578] | 0.687 [0.644–0.727] | 0.839 [0.821–0.857] |
| 4. fine-tuned model (dev-chosen rule) | 0.995 / 0.691 | 0.956 [0.939–0.974] | 0.686 [0.643–0.733] | 0.799 [0.767–0.830] | 0.885 [0.868–0.901] |

**Per category on test.** The first four columns are recall (higher is better); the last two are the false-match
rate (lower is better).

| Method | Translation (674) | Abbreviation (45) | Variant (470) | Synonym (153) | Hard neg. (1,610) | Easy neg. (1,074) |
|---|---|---|---|---|---|---|
| baseline | 0.295 | 0.000 | 0.355 | 0.150 | 0.001 | 0.000 |
| 1. normalization | 0.309 | 0.000 | 0.598 | 0.150 | 0.003 | 0.000 |
| 3. dev thresholds | 0.461 | 0.000 | 0.706 | 0.451 | 0.012 | 0.000 |
| 4. fine-tuned | 0.648 | 0.000 | 0.817 | 0.654 | 0.026 | 0.000 |

**Ranking check** (240 person–seat cases built from the test families):

| Method | Target seat first | Lower must-have coverage above higher |
|---|---|---|
| baseline | 25.8% | 0 |
| 3. dev thresholds | 41.2% | 0 |
| 4. fine-tuned | 59.2% | 0 |

A decoy seat with more profile fit but less coverage never outranked a seat with more coverage. It came first only
when the system did not recognize the person's other spellings of the target skills.

**Goal not reached.** The target was recall ≥ 0.97 at precision ≥ 0.99. The best method that keeps the 0.99 floor on
test is step 1 (normalization): precision 0.992, recall 0.382. Its interval's lower bound (0.982) is below 0.99.
The fine-tuned model raises recall to 0.686, but with its dev-chosen thresholds test precision fell to 0.956. Its
false matches are near-twins the dev set had few of: 3D動畫 / 2D動畫, 電路設計 / 電路板設計 and 積體電路設計,
擴增實境 / 虛擬實境, 電路學 / 電子學, cell biology / cell culture, reactjs / react native. So it is **not the default**
(MATCH_MODEL=base). Nothing was re-tuned after the test score.

**Trade-off curve on test** (one threshold for every pair, descriptive only: a threshold read off the test set cannot be
used). Best recall at a given precision:

| Method | Precision ≥ 0.99 | ≥ 0.98 | ≥ 0.95 |
|---|---|---|---|
| base model + normalization | 0.385 | 0.440 | 0.589 |
| fine-tuned | 0.486 | 0.586 | 0.692 |

The fine-tuned model is better at every precision level; the problem is choosing its threshold on dev. Full curves are
in `metrics.json`.

**Learning curve.** Dev recall at dev precision ≥ 0.995, best checkpoint of each run (`scripts/train.py --pairs N`):

| Training pairs | 2k | 5k | 10k | 20k | 65,860 (1 epoch) |
|---|---|---|---|---|---|
| fp32, nosubset guards | 0.683 | 0.676 | 0.681 | 0.663 | 0.667 |
| int8 (shipped format), min guards | **0.691** | 0.662 | 0.683 | 0.640 | 0.640 |

The curve is flat: more pairs of this kind do not help, and longer training over-fits to the training concepts (the 20k
run peaked at half an epoch, then fell). A same-size off-the-shelf model (multilingual-e5-small, zero-shot) did worse
on dev: 0.464.

**What blocks 0.97.**
- **Abbreviations score 0 recall in every method.** On a split by skill group the model never saw SCM, CTF, RWD or BD,
  and it cannot infer what they stand for. The same goes for former brand names (FL Studio = Fruity Loops) and regional
  words (路演). In production, aliases fix exactly these; on a held-out set nothing can.
- **No aliases were added (step 2).** On a set split by skill group, aliases built from train/dev skills cannot change
  test results, by construction. Bulk-adding the ~1,900 LLM-drafted forms as live aliases would put the measured ~2%
  label-error rate straight into production, which breaks the 0.99 floor.
- **Dev under-represents the test set's near-twins.** Dev precision 0.995 became test precision 0.956.

**What more data would be needed.** Not more pairs like these:
1. **A production-like set.** An export of real skill strings (Pilipe; skills only, no names, emails or ids). Then a
   person-reviewed alias table for the frequent skills, and a new test set drawn from that distribution, to measure
   what users would actually see.
2. **A larger and more varied dev set** (more families with near-twins), and a stricter calibration rule (the lower
   bound of dev precision's interval ≥ 0.99, with all guards). Validated on a **new** test set: this one has now been
   used.


## Since 2026-12-24: the groups are also used by the live matching

`scripts/build_skill_words.py` turns `skill_groups.txt`, `train_groups_extra.txt` and `data/skill_words_extra.txt` into `app/skill_words.json`, which
`skills.key()` reads. **All scores above were measured before that.** Running `scripts/evaluate.py` with the list in place
says nothing about quality, because the test pairs come from the same groups. MiniLM's thresholds did not change.
