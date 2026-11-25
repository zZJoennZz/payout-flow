
import csv
from itertools import islice
from pathlib import Path
from database import get_db

BASE_DIR = Path(__file__).resolve().parents[1]
BATCHES_DIR = BASE_DIR / "storage" / "batches"


def get_workspace(batch_id):
    return BATCHES_DIR / batch_id / "workspace"


def get_logs(batch_id):
    path = (
        BATCHES_DIR
        / batch_id
        / "logs"
        / "processing.log"
    )

    if not path.is_file():
        return "Waiting for processing..."

    # Limit the browser log to the latest 128 KB.
    with path.open("rb") as file:
        file.seek(0, 2)
        size = file.tell()
        file.seek(max(0, size - 131072))

        return file.read().decode(
            "utf-8",
            errors="replace",
        )


def get_results(batch_id):
    workspace = get_workspace(batch_id)

    ready_files = sorted(
        (workspace / "categorized_payouts")
        .glob("categorized_*.csv")
    )

    review_files = sorted(
        file
        for file in (workspace / "manual_review")
        .glob("categorized_*.csv")
        if not file.stem.endswith("_issues")
    )


    resolved_files = {
        row["filename"]
        for row in get_db().execute(
            """
            SELECT filename
            FROM review_resolutions
            WHERE batch_id = ?
            AND status = 'resolved'
            """,
            (batch_id,),
        ).fetchall()
    }

    resolved_review_files = [
        path for path in review_files
        if path.name in resolved_files
    ]

    review_files = [
        path for path in review_files
        if path.name not in resolved_files
    ]


    issue_files = sorted(
        (workspace / "manual_review")
        .glob("*_issues.csv")
    )

    workbooks = sorted(
        (workspace / "manual_review" / "combined")
        .glob("*.xlsx")
    )

    combined_file = workspace / "Sep28combined.xlsx"

    groups = {
        "Ready for review": ready_files,
        "Manual review": review_files,
        "Validation issues": issue_files,
        "Review workbooks": workbooks,
        "Combined workbook": (
            [combined_file]
            if combined_file.is_file()
            else []
        ),
        "Resolved review archive": resolved_review_files,
    }

    files = []

    for category, paths in groups.items():
        for path in paths:
            files.append({
                "name": path.name,
                "category": category,
                "path": path.relative_to(workspace).as_posix(),
                "size": path.stat().st_size,
                "is_csv": path.suffix.lower() == ".csv",
            })

    return {
        "ready": len(ready_files),
        "manual_review": len(review_files),
        "files": files,
    }


def get_result_file(batch_id, filename):
    workspace = get_workspace(batch_id).resolve()

    allowed_files = {
        file["path"]
        for file in get_results(batch_id)["files"]
    }

    if filename not in allowed_files:
        return None

    path = (workspace / filename).resolve()

    if not path.is_relative_to(workspace):
        return None

    if not path.is_file():
        return None

    return path


def preview_csv(path, limit=100):
    with path.open(
        encoding="utf-8-sig",
        newline="",
    ) as file:
        reader = csv.reader(file)

        headers = next(reader, [])
        rows = list(islice(reader, limit + 1))

    return {
        "headers": headers,
        "rows": rows[:limit],
        "truncated": len(rows) > limit,
    }
