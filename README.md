# phm-evalqc-action — deterministic eval-dataset quality check

GitHub Action wrapping [EvalQC](https://github.com/PHM-Audit) — five mechanical checks for evaluation datasets (csv/jsonl), zero network, zero LLM calls, fully deterministic:

| Check | Catches |
|---|---|
| C1 answer validity | labels outside the legal letter domain |
| C2 duplicate options | two identical options in one question |
| C3 ambiguous answer | duplicate options AND the answer hits the duplicate pair (letter-scored eval may misjudge) |
| C4 conflicting duplicates | identical question+options with different answers (one must be wrong) |
| C5 format consistency | multi-answer separator conventions mixed within one file |

## Usage

```yaml
- uses: PHM-Audit/phm-evalqc-action@v1
  with:
    files: 'data/*.jsonl eval/*.csv'
    fail-on: findings   # or 'never' for report-only
```

Findings appear as step warnings; set `fail-on: findings` (default) to fail CI on FLAG/VETO.

## Numeric options, denominator policy and option space (v1.4)

Design worked out with reviewers on [lm-evaluation-harness#4926](https://github.com/EleutherAI/lm-evaluation-harness/issues/4926):

- **Exact equality only.** Options are compared as exact rationals (`fractions.Fraction`, no rounding): `1/2`, `0.5`, `50%` and `50 percent` are the same value; `1/3` vs `0.333` — or vs `0.3333333333` — are not, and two distinct large integers never collapse. Pairs that are exactly equal are reported as **C2n** (or **C3** when the gold letter sits inside the pair).
- **Near-duplicates are a separate warning, never merged.** **W1** flags pairs that look like duplicates but are not equal: non-integer values numerically within 0.1 % (`1/3` vs `0.333`), a value against zero within 0.001 absolute (`0` vs `0.0001`, a judgment call), or the same numeral in a different unit form (`50` vs `50 percent`). Two integral values never warn, judged by value and not by notation: `1000000` vs `1000500` differs by 500, and relative distance makes large integers look close when the absolute gap is the fact that matters; `1000.0` vs `1001.0` is the same case, while `1000.0` vs `1000.5` still warns because one side is not integral. The zero rule counts equality as near: `0` vs `0.001` warns. W1 is a warning only: it never enters C2/C3 and never changes whether an item is scorable.
- **Both kinds of equality are checked before a verdict.** Exact duplicates and numerically equal pairs are collected in one pass and each row gets one verdict; with `[1/2, 0.5, 2, 2]` and key `A`, the repeated distractors `C=D` no longer hide the equivalent answer pair `A=B` (fixed by moganakumaran in #1, with an AQuA-RAT item 118 regression test).
- **Wrong pairs are never promoted to unscorable.** A duplicated *wrong* option pair keeps the item scorable (C2/C2n); a pair that contains the *gold* letter makes it unscorable (C3, leaves the denominator, exclusion count reported).
- **Effective option count next to every flag.** Each C2/C2n/C3 flag carries `n_options`, `n_effective`, `shift` and `guess_odds` (4 → 3 options = 25 % → 33 % random-guess accuracy), and the summary reports `option_space_shifts` — the number tells a reader more than a severity bump would.

Regression (`tests/test_evalqc.py`, 27 tests): exact-equality cases, both rounding regressions fixed in v1.2, the W1 rules of v1.3 and v1.4 (integer carve-out by value, zero boundary pinned), mixed duplicates, never-promote cases, purity. On real data (v1.1 → v1.2, same files) every existing finding was identical row for row — AGIEval 21 files / 7272 rows (C2 5, C3 5, C4 2, duplicate rows 47, format mix 1) and AQuA-RAT 254 rows (C3 4, C2 3). From v1.2 to v1.3 (same files) only W1 changes, 1 → 0: the former AQuA-RAT line 251 (index 250) pair `1095961` vs `1096061` is two integers. (Earlier notes called that line "row 250", its 0-based index.) From v1.3 to v1.4 (same files) the reports are identical apart from the tool version string: no AGIEval or AQuA-RAT option pair is two decimal-typed integers, which is the only case the v1.4 change affects (`1000.0` vs `1001.0` no longer warns; `1000.0` vs `1000.5` still does).

Scope & honesty: these are structural checks on dataset files only. A clean report does not certify a benchmark's overall validity; a finding deserves human review, not automatic rejection. Assists, never replaces, dataset review.

Part of the [PHM judgement-kernel](https://github.com/PHM-Audit) family (PASS / FLAG / VETO verdicts).
