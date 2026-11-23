---
name: ipssm-local-scoring
description: Review and normalize NTUH MDS or API-standard Excel cohorts, ask the user to resolve ambiguous IPSS-M source fields, and calculate Best/Mean/Worst with the local official R engine.
---

# Local IPSS-M scoring

Use `scripts/normalize_ntuh_ipssm.py` and an explicit checkout of the user's [IPSSM-Pipeline](https://github.com/erichuang777777/IPSSM-Pipeline). This bundle was verified with checkout `6bd31da`, Python 3.11, and official R `ipssm` 1.0.0. The checkout supplies its Python requirements. Scoring requires a working local `Rscript` with the official R package and its dependencies installed. Use the author API schema for interchange and keep cohort files, values and computations local.

## 1. Preflight and user confirmation

Choose the requested worksheet explicitly. If the workbook has multiple plausible cohorts and the user has not chosen one, ask which sheet to use. For the NTUH workflow, use `MDS_649_0430` when the user requests the 649 cohort. Use profile `ntuh` for the NTUH schema and `api-standard` for a filled copy of [the blank API template](assets/IPSSM_API_blank_template.xlsx), using sheet `IPSSM_Input`.

```powershell
python scripts/normalize_ntuh_ipssm.py --pipeline "<checkout>" preflight "<input.xlsx>" "<new-run-folder>" --sheet MDS_649_0430 --profile ntuh
```

Read `preflight.json`, `field_mapping.csv`, and `source_issues.csv`. Preflight performs no R scoring. In NTUH, the previously confirmed key is `UPN` and the authoritative source for `CYTO_IPSSR` is `karyotype_IPSSR_new_score`, with 0 through 4 mapping to Very Good through Very Poor. A different cohort may use a different field or codebook. Duplicate headers, competing aliases, units, binary versus mutation counts, unexplained values, missing required clinical or cytogenetic inputs, and excluded records can all change results.

When an issue needs a decision, **ask the user before scoring**. Group the questions by decision. Give the sheet, source column(s), target field, affected count, and a proposed disposition. Use existing explicit user decisions when they cover the exact issue. Keep detailed row values in local review files. For confirmed changes, prepare a working copy or fill the API template, then rerun preflight in a fresh folder. For accepted exceptions, record the user's decision and proceed with that run's review token. A token by itself does not establish user confirmation.

## 2. Score locally

For a clear preflight, run `score` with the same checkout and run folder. When issues are flagged, include the token from `preflight.json` and a concise record of the user's actual decision.

```powershell
python scripts/normalize_ntuh_ipssm.py --pipeline "<checkout>" score "<run-folder>" --confirm "<review_token>" --decision "<user-confirmed disposition>"
```

Use `--rscript` on the score command if the executable is outside the known installation locations. The tool scores eligible rows in impute mode, so unresolved model inputs accepted as missing stay `NA` and Best, Mean and Worst remain available, including for `UNCERTAIN` cases. Review `run.json` and `standardized_results.xlsx`. If the NTUH source contains historical classes, use `historical_comparison.csv` to compare against R Mean class. State exclusions, missing-input assumptions, and whether historical comparison was possible.

## API template

The first row uses the header order of the [author API Excel/CSV example](https://github.com/papaemmelab/ipssm-api/blob/4973a5e/test/data/IPSSMexample.csv). Enter one individual per row from row 2. `ID` is the batch join key. `ANC` and `AGE` apply to IPSS-R and age-adjusted IPSS-R and are optional for this local IPSS-M workflow. For a JSON API request, construct its payload from the model fields rather than sending workbook metadata.

`HB` is in g/dL, `PLT` in ×10⁹/L, and `BM_BLAST` in percentage points (enter 5 for five percent). `TP53maxvaf` is a fraction (enter 0.25 for 25%). `TP53mut` accepts 0, 1 and `2 or more`. `CYTO_IPSSR` accepts Very Good, Good, Intermediate, Poor and Very Poor. For binary fields, 1 indicates presence, 0 indicates assessed absence, and `NA` indicates missing or unassessed. API acceptance and defaults vary by field; check the author API definition before any API use.
