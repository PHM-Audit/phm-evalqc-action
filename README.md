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

Scope & honesty: these are structural checks on dataset files only. A clean report does not certify a benchmark's overall validity; a finding deserves human review, not automatic rejection. Assists, never replaces, dataset review.

Part of the [PHM judgement-kernel](https://github.com/PHM-Audit) family (PASS / FLAG / VETO verdicts).
