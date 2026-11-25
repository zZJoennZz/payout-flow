
import csv
import shutil
import uuid
from pathlib import Path

from filelock import FileLock

from database import get_db
from services.batches import get_profiles
from services.pipeline import run_script
from services.results import get_workspace

BASE_DIR = Path(__file__).resolve().parents[1]


def read_issues(path):
    if not path.is_file():
        return []

    with path.open(
        encoding="utf-8-sig",
        newline="",
    ) as file:
        return [
            row.get("Issue", "")
            for row in csv.DictReader(file)
        ]


def get_resolution(batch_id, filename):
    return get_db().execute(
        """
        SELECT *
        FROM review_resolutions
        WHERE batch_id = ?
          AND filename = ?
          AND status = 'resolved'
        ORDER BY created_at DESC
        LIMIT 1
        """,
        (batch_id, filename),
    ).fetchone()


def get_review_items():
    db = get_db()

    batches = db.execute(
        """
        SELECT *
        FROM batches
        ORDER BY created_at DESC
        """
    ).fetchall()

    items = []

    for batch in batches:
        workspace = get_workspace(batch["id"])
        review_dir = workspace / "manual_review"

        for path in sorted(
            review_dir.glob("categorized_*.csv")
        ):
            if path.stem.endswith("_issues"):
                continue

            issues_path = path.with_name(
                f"{path.stem}_issues.csv"
            )

            resolution = get_resolution(
                batch["id"], path.name
            )

            items.append({
                "batch_id": batch["id"],
                "batch_name": batch["name"],
                "profile": batch["profile"],
                "filename": path.name,
                "source": "processing",
                "status": (
                    "resolved"
                    if resolution else "pending"
                ),
                "issues": read_issues(issues_path),
                "run_id": None,
            })

        posting_results = db.execute(
            """
            SELECT
                r.*,
                p.id AS posting_run_id,
                (
                    SELECT later.run_id
                    FROM posting_results later
                    JOIN posting_runs next_run
                        ON next_run.id = later.run_id
                    WHERE next_run.batch_id = p.batch_id
                      AND next_run.environment = p.environment
                      AND next_run.realm_id = p.realm_id
                      AND later.filename = r.filename
                      AND later.id > r.id
                      AND next_run.rowid > p.rowid
                      AND next_run.completed_at IS NOT NULL
                      AND later.status IN ('posted', 'duplicate')
                    ORDER BY later.id DESC
                    LIMIT 1
                ) AS resolved_by_run_id
            FROM posting_results r
            JOIN posting_runs p ON p.id = r.run_id
            WHERE p.batch_id = ?
              AND r.status IN (
                  'manual_review',
                  'unverified'
              )
            """,
            (batch["id"],),
        ).fetchall()

        for result in posting_results:
            items.append({
                "batch_id": batch["id"],
                "batch_name": batch["name"],
                "profile": batch["profile"],
                "filename": result["filename"],
                "source": "posting",
                "status": (
                    "resolved" if result["resolved_by_run_id"]
                    else "attention"
                ),
                "resolved_by_run_id": result["resolved_by_run_id"],
                "issues": [
                    result["message"]
                    or "Verify the deposit in QuickBooks."
                ],
                "run_id": result["posting_run_id"],
            })

        # Also surface interrupted runs without saved results.
        runs = db.execute(
            """
            SELECT id
            FROM posting_runs
            WHERE batch_id = ?
              AND status = 'posting_attention'
              AND NOT EXISTS (
                  SELECT 1 FROM posting_results
                  WHERE run_id = posting_runs.id
              )
            """,
            (batch["id"],),
        ).fetchall()

        for run in runs:
            items.append({
                "batch_id": batch["id"],
                "batch_name": batch["name"],
                "profile": batch["profile"],
                "filename": "Posting run",
                "source": "posting",
                "status": "attention",
                "issues": [
                    "Posting outcome requires verification."
                ],
                "run_id": run["id"],
            })

    return items


def get_review_stats(items):
    return {
        status: sum(
            item["status"] == status
            for item in items
        )
        for status in (
            "pending",
            "resolved",
            "attention",
        )
    }


def get_review_file(batch_id, filename):
    if Path(filename).name != filename:
        return None

    if not filename.startswith("categorized_"):
        return None

    if not filename.endswith(".csv"):
        return None

    if filename.endswith("_issues.csv"):
        return None

    path = (
        get_workspace(batch_id)
        / "manual_review"
        / filename
    )

    return path if path.is_file() else None


def get_review_detail(batch_id, filename):
    path = get_review_file(batch_id, filename)

    if path is None:
        return None

    issues_path = path.with_name(
        f"{path.stem}_issues.csv"
    )

    workbook = (
        path.parent
        / "combined"
        / f"{path.stem}.xlsx"
    )

    return {
        "filename": filename,
        "issues": read_issues(issues_path),
        "has_workbook": workbook.is_file(),
        "resolution": get_resolution(
            batch_id, filename
        ),
    }


def get_review_attempts(batch_id, filename):
    return get_db().execute(
        """
        SELECT *
        FROM review_resolutions
        WHERE batch_id = ?
          AND filename = ?
        ORDER BY created_at DESC
        """,
        (batch_id, filename),
    ).fetchall()


def get_payout_references(path):
    with path.open(
        encoding="utf-8-sig",
        newline="",
    ) as file:
        reader = csv.DictReader(file)

        if not reader.fieldnames:
            raise ValueError("The CSV has no headers.")

        # Require the existing reference column.
        if "Payout Reference" not in reader.fieldnames:
            raise ValueError(
                "Payout Reference column is missing."
            )

        return {
            row["Payout Reference"].strip()
            for row in reader
            if row.get("Payout Reference", "").strip()
        }


def resolve_review(batch_id, filename, upload, notes):
    db = get_db()

    batch = db.execute(
        "SELECT * FROM batches WHERE id = ?",
        (batch_id,),
    ).fetchone()

    if batch is None:
        raise ValueError("Batch not found.")

    workspace = get_workspace(batch_id)

    lock_path = BASE_DIR / "storage" / "quickbooks.lock"

    with FileLock(str(lock_path), timeout=0):

        # Reserve the batch before modifying its files.
        db.execute("BEGIN IMMEDIATE")

        try:
            updated = db.execute(
                """
                UPDATE batches
                SET status = 'reviewing',
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                  AND status = 'manual_review'
                  AND NOT EXISTS (
                      SELECT 1 FROM posting_runs
                      WHERE batch_id = ?
                  )
                """,
                (batch_id, batch_id),
            )

            if updated.rowcount != 1:
                raise ValueError(
                    "Corrections are only allowed before "
                    "the first QuickBooks posting attempt."
                )

            db.commit()

        except Exception:
            db.rollback()
            raise

        resolution_id = uuid.uuid4().hex
        attempt_dir = (
            workspace
            / "review_attempts"
            / resolution_id
        )

        final_status = "manual_review"
        promoted = False
        destination = None

        try:
            original = get_review_file(
                batch_id, filename
            )

            if original is None:
                raise ValueError(
                    "Review file not found."
                )

            if get_resolution(batch_id, filename):
                raise ValueError(
                    "This payout has already been resolved."
                )

            if (
                not upload
                or not upload.filename
                or Path(upload.filename).suffix.lower()
                != ".csv"
            ):
                raise ValueError(
                    "Upload a corrected CSV file."
                )

            input_dir = attempt_dir / "input"
            review_dir = attempt_dir / "manual_review"

            input_dir.mkdir(
                parents=True, exist_ok=False
            )

            review_dir.mkdir()

            corrected_path = (
                attempt_dir / "corrected.csv"
            )

            upload.save(corrected_path)

            original_refs = get_payout_references(
                original
            )

            corrected_refs = get_payout_references(
                corrected_path
            )

            if (
                len(original_refs) != 1
                or original_refs != corrected_refs
            ):
                raise ValueError(
                    "The corrected file must preserve "
                    "the original payout reference."
                )

            ready_dir = (
                workspace / "categorized_payouts"
            )

            destination = ready_dir / filename

            if destination.exists():
                raise ValueError(
                    "A ready file with this name already exists."
                )

            # Include existing eligible files when validating
            # to preserve cross-file duplicate detection.
            for path in ready_dir.glob(
                "categorized_*.csv"
            ):
                shutil.copy2(
                    path, input_dir / path.name
                )

            shutil.copy2(
                corrected_path,
                input_dir / filename,
            )

            profile = get_profiles()[batch["profile"]]

            run_script(
                profile["quickbooks_script"],
                attempt_dir,
                attempt_dir / "validation.log",
                args=[
                    "--input", str(input_dir),
                    "--review", str(review_dir),
                    "--config",
                    str(workspace / "account_mapping.json"),
                ],
            )

            rejected = list(
                review_dir.glob("*_issues.csv")
            )

            if rejected:
                messages = []

                for path in rejected:
                    messages.extend(read_issues(path))

                raise ValueError(
                    "; ".join(messages)
                    or "Validation failed."
                )

            validated = input_dir / filename

            if not validated.is_file():
                raise ValueError(
                    "Validated payout file is missing."
                )

            expected = {
                path.name
                for path in ready_dir.glob(
                    "categorized_*.csv"
                )
            } | {filename}

            actual = {
                path.name
                for path in input_dir.glob(
                    "categorized_*.csv"
                )
            }

            if actual != expected:
                raise ValueError(
                    "Validation output count mismatch."
                )

            # Only promote the file after successful validation.
            shutil.copy2(validated, destination)
            promoted = True

            db.execute(
                """
                INSERT INTO review_resolutions (
                    id,
                    batch_id,
                    filename,
                    corrected_file,
                    status,
                    notes,
                    resolved_at
                )
                VALUES (
                    ?, ?, ?, ?, 'resolved', ?,
                    CURRENT_TIMESTAMP
                )
                """,
                (
                    resolution_id,
                    batch_id,
                    filename,
                    corrected_path.relative_to(
                        workspace
                    ).as_posix(),
                    notes,
                ),
            )

            pending = [
                path
                for path in (
                    workspace / "manual_review"
                ).glob("categorized_*.csv")
                if not path.stem.endswith("_issues")
                and not get_resolution(
                    batch_id, path.name
                )
            ]

            final_status = (
                "manual_review"
                if pending else "processed"
            )

            db.execute(
                """
                UPDATE batches
                SET status = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (final_status, batch_id),
            )

            db.commit()

            return resolution_id

        except Exception as error:
            db.rollback()

            if promoted and destination:
                destination.unlink(missing_ok=True)

            db.execute(
                """
                INSERT INTO review_resolutions (
                    id,
                    batch_id,
                    filename,
                    corrected_file,
                    status,
                    notes
                )
                VALUES (?, ?, ?, ?, 'failed', ?)
                """,
                (
                    resolution_id,
                    batch_id,
                    filename,
                    f"review_attempts/{resolution_id}/corrected.csv",
                    str(error)[:4000],
                ),
            )

            db.execute(
                """
                UPDATE batches
                SET status = 'manual_review',
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (batch_id,),
            )

            db.commit()
            raise
