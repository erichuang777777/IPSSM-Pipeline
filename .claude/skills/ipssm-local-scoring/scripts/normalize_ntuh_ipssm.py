"""Preflight and score an NTUH or API-standard worksheet locally."""

import argparse
import csv
import hashlib
import json
import re
import sys
import tempfile
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

SHEETS = ("MDS_715_0430", "MDS_698_0907", "MDS_663_0430", "MDS_649_0430")
CYTO = ("Very Good", "Good", "Intermediate", "Poor", "Very Poor")
HISTORICAL = ("IPSSM", "IPSSM_group", "IPSSM-auto")
RISK = ("Very Low", "Low", "Moderate Low", "Moderate High", "High", "Very High")
RISK_KEYS = dict(zip(("VL", "L", "ML", "MH", "H", "VH"), RISK))
RISK_KEYS.update({str(i): category for i, category in enumerate(RISK, 1)})
RISK_KEYS.update({category.replace(" ", "").upper(): category for category in RISK})
MISSING = {"", "NA", "N/A", "#N/A", "#VALUE!", "#REF!", "#DIV/0!", "#NUM!", "NULL", "NAN"}
ISSUE_COLUMNS = ("Sheet", "Excel_Row", "UPN", "Model_Field", "Source", "Raw_Value", "Action", "Detail")


def csv_write(path, fields, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def source_map(pipe, headers, rows):
    by_header = {}
    for index, header in enumerate(headers):
        by_header.setdefault(pipe._normalize_header(header), []).append(index)

    def indices(*aliases):
        return sorted({i for alias in aliases for i in by_header.get(pipe._normalize_header(alias), [])})

    mapping = {}
    for field in pipe.STANDARD_COLUMNS:
        aliases = pipe.COLUMN_ALIASES.get(field, [field])
        if field == "ID":
            aliases = ["UPN"]
        elif field == "TP53mut" and indices("TP53_s1_m2"):
            aliases = ["TP53mut"]
        mapping[field] = indices(*aliases)
    for field in ("FLT3_ITD", "FLT3_TKD", "TP53_AF", "TP53", "TP53_s1_m2", "TP53_22",
                  "Karyotype (new 2)", "karyotype_IPSSR_new_score", *HISTORICAL):
        mapping[field] = indices(field)

    chosen = {}
    binary_fields = set(pipe.BINARY_FIELDS) | {"FLT3_ITD", "FLT3_TKD"}
    for field, candidates in mapping.items():
        chosen[field] = candidates
        if field not in binary_fields or len(candidates) < 2:
            continue
        binary = []
        for i in candidates:
            values = {row[i].upper() for _, row in rows} - MISSING
            if values and values <= {"0", "1"}:
                binary.append(i)
        if len(binary) == 1:
            chosen[field] = binary
    return mapping, chosen


def prepare(pipe, cell_to_str, sheet, issues, mapping_rows):
    iterator = sheet.iter_rows()
    headers = [str(cell.value or "").strip() for cell in next(iterator)]
    rows = []
    for index, cells in enumerate(iterator, 2):
        values = [cell_to_str(cell.value, cell.number_format) for cell in cells]
        if any(value.strip() for value in values):
            rows.append((index, values))
    mapping, chosen = source_map(pipe, headers, rows)
    known_ids = set()
    candidates = []
    history = {}
    unkeyed = 0

    def label(i):
        return f"{get_column_letter(i + 1)} {headers[i]}"

    for field, cols in mapping.items():
        mapping_rows.append({
            "Sheet": sheet.title, "Field": field, "Candidates": " | ".join(map(label, cols)),
            "Selected": " | ".join(map(label, chosen[field])),
            "Coverage": "multiple candidates" if len(cols) > 1 else ("mapped" if cols else "no direct column"),
        })

    for number, raw in rows:
        pid = ""

        def issue(field, columns, value, action, detail):
            issues.append(dict(zip(ISSUE_COLUMNS, (sheet.title, number, pid, field, " | ".join(columns),
                                                  value, action, detail))))

        def value(field):
            positions = chosen[field]
            found = {raw[i] for i in positions if raw[i].upper() not in MISSING}
            if len(found) > 1:
                issue(field, list(map(label, positions)), " | ".join(sorted(found)), "Set NA",
                      "Conflicting source values")
                return "NA"
            if not found:
                errors = {raw[i] for i in positions if raw[i].startswith("#")}
                if errors:
                    issue(field, list(map(label, positions)), " | ".join(sorted(errors)), "Set NA", "Excel error")
            return next(iter(found), "NA")

        pid = value("ID")
        if pid in known_ids:
            raise ValueError(f"{sheet.title}!{number}: duplicate UPN")
        if pid == "NA":
            unkeyed += 1
            issue("ID", list(map(label, chosen["ID"])), "", "Excluded", "Missing UPN")
            continue
        known_ids.add(pid)
        row = {field: value(field) for field in pipe.STANDARD_COLUMNS if field != "FLT3"}
        cyto_code = value("karyotype_IPSSR_new_score")
        karyotype = value("Karyotype (new 2)")
        parsed = pipe.parse_karyotype(karyotype)
        if cyto_code in tuple(map(str, range(len(CYTO)))):
            category = CYTO[int(cyto_code)]
            if parsed["cyto_ipssr"] not in ("NA", category):
                issue("CYTO_IPSSR", list(map(label, chosen["karyotype_IPSSR_new_score"])), cyto_code,
                      "Used coded category", f"Coded {category}; text parser gives {parsed['cyto_ipssr']}")
            row["CYTO_IPSSR"] = category
        else:
            row["CYTO_IPSSR"] = "NA"
            issue("CYTO_IPSSR", list(map(label, chosen["karyotype_IPSSR_new_score"])), cyto_code,
                  "Set NA", "Missing or invalid source code")
        for field, parsed_key in (("del5q", "del5q"), ("del7_7q", "del7_7q"), ("del17_17p", "del17p"),
                                  ("complex", "complex")):
            if row[field] == "NA" and (parsed[parsed_key] == 1 or parsed["cyto_ipssr"] != "NA"):
                row[field] = str(parsed[parsed_key])
            if field == "complex" and parsed["cyto_ipssr"] != "NA" and row[field] != str(parsed[parsed_key]):
                issue(field, list(map(label, chosen[field])), row[field], "Retained source",
                      f"Text parser gives {parsed[parsed_key]}")

        itd, tkd = value("FLT3_ITD"), value("FLT3_TKD")
        if itd == "1" or tkd == "1":
            row["FLT3"] = "1"
        elif itd == tkd == "0":
            row["FLT3"] = "0"
        else:
            row["FLT3"] = "NA"
            issue("FLT3", ["FLT3_ITD", "FLT3_TKD"], f"ITD={itd}; TKD={tkd}", "Set NA",
                  "Both tests must be negative to assign 0")

        af = value("TP53_AF")
        if row["TP53mut"] == "1":
            match = re.fullmatch(r"1\s*\((.+)\)", af)
            variants = re.split(r"\s*;\s*", match.group(1)) if match else []
            percentages = [re.findall(r"(\d+(?:\.\d+)?)\s*%", part) for part in variants]
            if variants and all(len(found) == 1 for found in percentages):
                values = [float(found[0]) for found in percentages]
                if all(0 <= number <= 100 for number in values):
                    row["TP53mut"] = "2 or more" if len(set(variants)) > 1 else "1"
                    row["TP53maxvaf"] = f"{max(values) / 100:.12g}"
                else:
                    issue("TP53maxvaf", ["TP53_AF"], af, "Set NA", "Percentage outside 0–100")
            else:
                issue("TP53mut / TP53maxvaf", ["TP53", "TP53_AF"], af, "Set NA",
                      "Binary positivity does not establish variant count")
                row["TP53mut"] = "NA"
        elif chosen["TP53_s1_m2"]:
            code = value("TP53_s1_m2")
            if code == "0" and value("TP53") == value("TP53_22") == "NA":
                row["TP53mut"] = "0"
            else:
                issue("TP53mut / TP53maxvaf", ["TP53_s1_m2", "TP53", "TP53_22"],
                      f"code={code}; TP53={value('TP53')}; TP53_22={value('TP53_22')}",
                      "Set NA", "Positive 698 worksheet codes need a data dictionary")

        for field, raw_value in row.items():
            if raw_value == "NA":
                continue
            normalized = pipe._normalize_cell(field, raw_value)
            if normalized["status"] == "unresolved" and field not in pipe.CLINICAL_FIELDS:
                issue(field, list(map(label, chosen[field])), raw_value, "Set NA", "Unrecognized model input")
                row[field] = "NA"

        history[pid] = {"Excel_Row": number, **{field: value(field) for field in HISTORICAL}}
        candidates.append(row)
    return candidates, history, unkeyed



def files_token(folder):
    digest = hashlib.sha256()
    for name in ("standardized.csv", "source_issues.csv", "field_mapping.csv", "historical_source.csv"):
        digest.update(name.encode())
        digest.update(bytes.fromhex(hashlib.sha256((folder / name).read_bytes()).hexdigest()))
    return digest.hexdigest()


def preflight(pipe, args):
    from ipssm_source import _cell_to_str

    issues, mappings = [], []
    with args.workbook.open("rb") as source:
        workbook = load_workbook(source, read_only=True, data_only=True)
        try:
            sheet = workbook[args.sheet]
            if args.profile == "ntuh":
                candidates, history, unkeyed = prepare(pipe, _cell_to_str, sheet, issues, mappings)
            else:
                candidates, history, unkeyed = standard_rows(pipe, _cell_to_str, sheet)
        finally:
            workbook.close()

    args.output.mkdir(parents=True, exist_ok=False)
    candidate_path = args.output / "candidate.csv"
    csv_write(candidate_path, pipe.STANDARD_COLUMNS, candidates)
    rows, report = pipe.screen_input(candidate_path, missing_mode="impute")
    validation = {entry["ID"]: entry["Reason"] for entry in report.excluded}
    for pid, reason in validation.items():
        issues.append(dict(zip(ISSUE_COLUMNS, (
            args.sheet, history[pid]["Excel_Row"], pid, "", "", "", "Excluded", reason
        ))))
    for entry in report.cell_audit:
        if entry["Status"] in {"unresolved", "needs_review"}:
            pid = entry["ID"]
            issues.append(dict(zip(ISSUE_COLUMNS, (
                args.sheet, history[pid]["Excel_Row"], pid, entry["Column"], "", entry["Original"],
                "Review normalization", entry["Note"] or entry["Rule"]
            ))))
    pipe._write_audit_csv(args.output / "normalization_audit.csv", report.cell_audit)
    fully_missing = [field for field in pipe.STANDARD_COLUMNS[1:]
                     if rows and all(row[field] == "NA" for row in rows)]
    for field in fully_missing:
        issues.append(dict(zip(ISSUE_COLUMNS, (
            args.sheet, "", "", field, "", "", "Confirm NA", "All eligible rows lack a value"
        ))))
    for field in (*pipe.CLINICAL_FIELDS, "CYTO_IPSSR"):
        if field in fully_missing:
            continue
        for row in rows:
            if row[field] == "NA":
                pid = row["ID"]
                issues.append(dict(zip(ISSUE_COLUMNS, (
                    args.sheet, history[pid]["Excel_Row"], pid, field, "", "",
                    "Confirm NA", "Missing core clinical or cytogenetic input"
                ))))
    for check in report.consistency:
        if check["Severity"] == "conflict":
            pid = check["ID"]
            issues.append(dict(zip(ISSUE_COLUMNS, (
                args.sheet, history[pid]["Excel_Row"], pid, check["Fields"], "", "",
                "Review conflict", check["Rule"]
            ))))
    for mapping in mappings:
        if mapping["Coverage"] == "multiple candidates":
            issues.append(dict(zip(ISSUE_COLUMNS, (
                args.sheet, "", "", mapping["Field"], mapping["Candidates"], "",
                "Confirm source columns", mapping["Selected"]
            ))))
    pipe._write_standardized_csv(args.output / "standardized.csv", rows)
    csv_write(args.output / "source_issues.csv", ISSUE_COLUMNS, issues)
    csv_write(args.output / "field_mapping.csv",
              ("Sheet", "Field", "Candidates", "Selected", "Coverage"), mappings)
    csv_write(args.output / "historical_source.csv", ("ID", "Excel_Row", *HISTORICAL),
              [{"ID": pid, **record} for pid, record in history.items()])
    status = {
        "sheet": args.sheet, "profile": args.profile, "source": args.workbook.name,
        "keyed_rows": len(history), "missing_key": unkeyed, "eligible": len(rows),
        "excluded_keyed_rows": len(history) - len(rows), "issues": len(issues),
        "review_required": bool(issues), "fully_missing_fields": fully_missing,
        "review_token": files_token(args.output),
    }
    (args.output / "preflight.json").write_text(json.dumps(status, indent=2), encoding="utf-8")
    print(json.dumps(status, indent=2))


def standard_rows(pipe, cell_to_str, sheet):
    iterator = iter(sheet.iter_rows())
    headers = [str(cell.value or "").strip() for cell in next(iterator, [])]
    bool_headers = [name for name in headers if name]
    if len(set(bool_headers)) != len(bool_headers):
        raise ValueError("Duplicate column headers; confirm the correct source before continuing")
    missing = set(pipe.STANDARD_COLUMNS) - set(headers)
    if missing:
        raise ValueError("Missing standard headers: " + ", ".join(sorted(missing)))
    positions = {field: headers.index(field) for field in pipe.STANDARD_COLUMNS}
    rows, history = [], {}
    for number, cells in enumerate(iterator, 2):
        values = [cell_to_str(cells[index].value, cells[index].number_format)
                  for index in positions.values()]
        if not any(values):
            continue
        row = dict(zip(positions, values))
        pid = row["ID"]
        if pid.upper() in MISSING or pid in history:
            raise ValueError(f"Missing or duplicate ID at Excel row {number}; confirm the intended key")
        history[pid] = {"Excel_Row": number, **{field: "" for field in HISTORICAL}}
        rows.append(row)
    return rows, history, 0


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def local_results(pipe, rows, folder, rscript):
    executable = rscript or pipe._find_rscript()
    if not executable:
        raise ValueError("Local Rscript was not found; pass --rscript")
    # R read.csv can coerce numeric-looking identifiers, including IDs with leading zeros.
    keyed = [{**row, "ID": f"batch_{index}"} for index, row in enumerate(rows, 1)]
    with tempfile.TemporaryDirectory(prefix=".score-", dir=folder) as staging:
        location = Path(staging)
        engine_input = location / "engine_input.csv"
        pipe._write_standardized_csv(engine_input, keyed)
        results = pipe._run_r_scoring(engine_input, executable, location / "scores.csv", folder)
        if results is None or [row["ID"] for row in keyed] != [row.get("ID") for row in results]:
            raise RuntimeError("Local R scoring failed or returned a different row order")
        for source, result in zip(rows, results):
            result["ID"] = source["ID"]
        pipe._annotate_missing_info(results, folder / "standardized.csv")
        xlsx = location / "standardized_results.xlsx"
        pipe._save_excel(results, xlsx)
        csv_path = location / "standardized_r_output.csv"
        csv_write(csv_path, results[0].keys(), results)
        csv_path.replace(folder / csv_path.name)
        xlsx.replace(folder / xlsx.name)
    return results


def score(pipe, args):
    folder = args.output
    status = json.loads((folder / "preflight.json").read_text(encoding="utf-8"))
    token = files_token(folder)
    if token != status["review_token"]:
        raise ValueError("Preflight files changed; rerun preflight in a fresh folder")
    if read_csv(folder / "source_issues.csv") and (args.confirm != token or not args.decision.strip()):
        raise ValueError("Resolve or confirm the flagged issues with the user, then provide --confirm and --decision")
    if status["eligible"] == 0:
        raise ValueError("No eligible rows; resolve the input issues and rerun preflight")
    if (folder / "standardized_results.xlsx").exists():
        raise ValueError("Results already exist; use a fresh preflight folder for a new run")
    path = folder / "standardized.csv"
    rows = read_csv(path)
    if len(rows) != status["eligible"] or len({row["ID"] for row in rows}) != len(rows):
        raise ValueError("Unexpected row count or duplicate IDs in preflight")
    results = local_results(pipe, rows, folder, args.rscript)
    scores = {row["ID"]: row for row in results}
    comparisons = []
    for existing in read_csv(folder / "historical_source.csv"):
        result = scores.get(existing["ID"], {})
        category = result.get("IPSSMcat_mean", "")
        record = {**existing, "R_Mean_Score": result.get("IPSSMscore_mean", ""), "R_Mean_Category": category}
        for field in HISTORICAL:
            reference = RISK_KEYS.get(re.sub(r"[^A-Z0-9]", "", existing[field].upper()))
            record[f"{field}_vs_R"] = "NO_REFERENCE" if not reference else (
                "NOT_SCORED" if not category else ("MATCH" if reference == category else "DIFFERENT"))
        comparisons.append(record)
    if any(record[field] for record in comparisons for field in HISTORICAL):
        csv_write(folder / "historical_comparison.csv", comparisons[0].keys(), comparisons)
    run = {**status, "decision": args.decision, "scored": len(results),
           "uncertain": sum(row["Confidence_Level"] == "UNCERTAIN" for row in results)}
    (folder / "run.json").write_text(json.dumps(run, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(run, indent=2, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pipeline", required=True, type=Path, help="Path to IPSSM-Pipeline checkout")
    commands = parser.add_subparsers(dest="command", required=True)
    prepare_cmd = commands.add_parser("preflight")
    prepare_cmd.add_argument("workbook", type=Path)
    prepare_cmd.add_argument("output", type=Path, help="Fresh local output directory")
    prepare_cmd.add_argument("--sheet", required=True)
    prepare_cmd.add_argument("--profile", required=True, choices=("ntuh", "api-standard"))
    score_cmd = commands.add_parser("score")
    score_cmd.add_argument("output", type=Path)
    score_cmd.add_argument("--confirm", default="", help="Review token from confirmed preflight")
    score_cmd.add_argument("--decision", default="", help="User-confirmed disposition of the issues")
    score_cmd.add_argument("--rscript")
    args = parser.parse_args()
    sys.path.insert(0, str(args.pipeline.resolve()))
    import ipssm_pipeline as pipe

    if args.command == "preflight":
        preflight(pipe, args)
    else:
        score(pipe, args)


if __name__ == "__main__":
    main()
