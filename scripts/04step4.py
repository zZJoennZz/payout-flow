#!/usr/bin/env python3
"""Create one Excel review workbook per payout CSV in manual_review/.

Install: pip install openpyxl
Run:     python combine_review_files.py

Original CSV files are never changed. Editing the Excel files does not update
categorized_payouts/ or post anything to QuickBooks.
"""
import argparse
import csv
from decimal import Decimal, InvalidOperation
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

COLUMNS = ("Payout_Date", "Category", "Ref_Number", "Amount", "Fee", "Net", "Notes")
MONEY_COLUMNS = {"Amount", "Fee", "Net"}


def read_csv(path):
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError(f"No CSV headers: {path.name}")
        return list(reader.fieldnames), list(reader)


def as_number(value):
    raw = str(value or "").strip().replace(",", "").replace("$", "")
    if not raw:
        return None
    if raw.startswith("(") and raw.endswith(")"):
        raw = "-" + raw[1:-1]
    try:
        return float(Decimal(raw))
    except InvalidOperation:
        return value


def add_sheet(wb, name, headers, records):
    ws = wb.create_sheet(name)
    ws.append(headers)
    for record in records:
        ws.append([as_number(record.get(h, "")) if h in MONEY_COLUMNS
                   else record.get(h, "") for h in headers])
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for cell in ws[1]:
        cell.fill = PatternFill("solid", fgColor="17365D")
        cell.font = Font(color="FFFFFF", bold=True)
        cell.alignment = Alignment(wrap_text=True)
    for i, header in enumerate(headers, 1):
        longest = max([len(str(header))] + [len(str(row.get(header, "") or "")) for row in records])
        ws.column_dimensions[get_column_letter(i)].width = min(max(longest + 3, 14), 65)
        if header in MONEY_COLUMNS:
            for row in ws.iter_rows(min_row=2, min_col=i, max_col=i):
                row[0].number_format = '#,##0.00;[Red](#,##0.00)'
    return ws


def create_workbook(payout_path, issues_path, output_dir):
    headers, rows = read_csv(payout_path)
    if not set(COLUMNS).issubset(headers):
        raise ValueError(f"Missing payout columns: {sorted(set(COLUMNS) - set(headers))}")
    issue_headers, issues = read_csv(issues_path) if issues_path.exists() else (["File", "Issue"], [])

    wb = Workbook()
    summary = wb.active
    summary.title = "Summary"
    summary.append(["Payout review", payout_path.name])
    summary.append(["Issue count", len(issues)])
    summary.append(["Original gross", None])
    summary.append(["Category gross", None])
    summary.append(["Difference (category - original)", "=B4-B3"])
    summary.append(["Original fee", None])
    summary.append(["Original net", None])
    summary.append(["Gross - fee - net", "=B3-B6-B7"])
    summary.append(["Status", "Review issues and confirm figures before approving"])
    summary.append(["Note", "Editing this workbook does not update the source CSV or QuickBooks."])

    data = add_sheet(wb, "Payout Data", headers, rows)
    add_sheet(wb, "Issues", issue_headers, issues)
    cat_col = get_column_letter(headers.index("Category") + 1)
    amt_col = get_column_letter(headers.index("Amount") + 1)
    fee_col = get_column_letter(headers.index("Fee") + 1)
    net_col = get_column_letter(headers.index("Net") + 1)
    end = max(2, len(rows) + 1)
    category_range = f"'Payout Data'!{cat_col}2:{cat_col}{end}"
    amount_range = f"'Payout Data'!{amt_col}2:{amt_col}{end}"
    fee_range = f"'Payout Data'!{fee_col}2:{fee_col}{end}"
    net_range = f"'Payout Data'!{net_col}2:{net_col}{end}"
    summary["B3"] = f'=SUMIF({category_range},"Original Payout Total",{amount_range})'
    summary["B4"] = f'=SUM({amount_range})-SUMIF({category_range},"Original Payout Total",{amount_range})'
    summary["B6"] = f'=SUMIF({category_range},"Original Payout Total",{fee_range})'
    summary["B7"] = f'=SUMIF({category_range},"Original Payout Total",{net_range})'
    # Ignore rows labelled TOTAL (and blanks) in the category sum.
    summary["B4"] = (f'=SUMIFS({amount_range},{category_range},"<>Original Payout Total",'
                     f'{category_range},"<>TOTAL",{category_range},"<>")')
    summary.column_dimensions["A"].width = 38
    summary.column_dimensions["B"].width = 82
    for cell in summary[1]:
        cell.fill = PatternFill("solid", fgColor="17365D")
        cell.font = Font(color="FFFFFF", bold=True)
    for row in (3, 4, 5, 6, 7, 8):
        summary[f"B{row}"].number_format = '#,##0.00;[Red](#,##0.00)'
    summary.freeze_panes = "A2"

    output_dir.mkdir(parents=True, exist_ok=True)
    destination = output_dir / (payout_path.stem + ".xlsx")
    wb.save(destination)
    return destination, len(issues)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review", type=Path, default=Path("manual_review"))
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    output = args.output or args.review / "combined"
    if not args.review.is_dir():
        parser.error(f"Review directory does not exist: {args.review}")
    files = sorted(p for p in args.review.glob("categorized_*.csv")
                   if not p.stem.endswith("_issues"))
    if not files:
        print(f"No categorized payout CSVs found in {args.review}")
        return
    for path in files:
        issues_path = path.with_name(path.stem + "_issues.csv")
        try:
            destination, count = create_workbook(path, issues_path, output)
            print(f"Created: {destination} ({count} issues)")
            if not issues_path.exists():
                print(f"  Warning: No matching issues CSV for {path.name}")
        except Exception as exc:
            print(f"ERROR {path.name}: {exc}")


if __name__ == "__main__":
    main()
