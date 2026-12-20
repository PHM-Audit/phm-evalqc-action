# AGIEval full-suite structural scan (EvalQC, 2026-12-20)

21 files, 7272 rows, deterministic structural checks only. Findings:

| file | rows | findings |
|---|---|---|
| aqua-rat | 254 | {'C3_ambiguous': 4, 'C2_dup_options': 3} |
| gaokao-chemistry | 204 | {'C5_dup_rows': 8} |
| gaokao-chinese | 246 | {'C5_dup_rows': 17} |
| gaokao-english | 306 | {'C5_dup_rows': 11} |
| gaokao-geography | 199 | {'C5_dup_rows': 1} |
| gaokao-mathcloze | 118 | {'C5_dup_rows': 2} |
| gaokao-mathqa | 351 | {'C2_dup_options': 1, 'C5_dup_rows': 3, 'C5_mixed_multi_formats': 1} |
| gaokao-physics | 174 | {'C5_dup_rows': 5} |
| jec-qa-kd | 479 | {'C3_ambiguous': 1} |
| lsat-rc | 269 | {'C2_dup_options': 1} |
| sat-en | 206 | {'C4_conflict': 1} |
| sat-en-without-passage | 206 | {'C4_conflict': 1} |

## Highlights (verified by direct file inspection)

- **sat-en lines 101–102**: identical question + options + passage, labels B vs A — conflicting duplicate, one must be wrong.
- **jec-qa-kd line 188**: options A=D textually identical, label=D — letter-scoring ambiguity.
- **gaokao-chinese**: 17 exact duplicate row pairs (largest cluster).

SHA-256 of JSON report: `bee4783a022d399d0da6f8e509f01fcd5a299fc1bfd14795afdc1747194c2e88`

Scope: structural checks only; a clean file says nothing about content validity. Duplicate rows may be intentional — maintainer judgment.