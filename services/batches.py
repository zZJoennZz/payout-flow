
import json
import sqlite3
import shutil
import uuid
from pathlib import Path

from werkzeug.utils import secure_filename

from database import get_db

BASE_DIR = Path(__file__).resolve().parents[1]
BATCHES_DIR = BASE_DIR / "storage" / "batches"
PROFILES_PATH = BASE_DIR / "config" / "profiles.json"


def get_profiles():
    with PROFILES_PATH.open(encoding="utf-8") as file:
        return json.load(file)


def get_batch(batch_id):
    return get_db().execute(
        "SELECT * FROM batches WHERE id = ?",
        (batch_id,),
    ).fetchone()


def get_batches(limit=None):
    query = """
        SELECT * FROM batches
        ORDER BY created_at DESC, id DESC
    """

    if limit is not None:
        return get_db().execute(
            query + " LIMIT ?", (limit,)
        ).fetchall()

    return get_db().execute(query).fetchall()


def get_batch_files(batch_id):
    return get_db().execute(
        """
        SELECT * FROM batch_files
        WHERE batch_id = ?
        ORDER BY file_type, filename
        """,
        (batch_id,),
    ).fetchall()


def validate_csv(file):
    if not file or not file.filename:
        raise ValueError("Please select a CSV file.")

    filename = secure_filename(file.filename)

    if not filename or Path(filename).suffix.lower() != ".csv":
        raise ValueError("Only CSV files are allowed.")

    return filename


def create_batch(name, profile, sales_file, payout_files, source=None, source_ref=None):
    name = name.strip()

    if not name or len(name) > 150:
        raise ValueError("Enter a valid batch name.")

    if profile not in get_profiles():
        raise ValueError("Invalid processing profile.")

    sales_filename = validate_csv(sales_file)

    payout_files = [
        file for file in payout_files if file.filename
    ]

    if not payout_files:
        raise ValueError("Upload at least one payout CSV.")

    payout_names = [
        validate_csv(file) for file in payout_files
    ]

    if len({name.casefold() for name in payout_names}) != len(payout_names):
        raise ValueError("Duplicate payout filenames are not allowed.")

    if bool(source) != bool(source_ref):
        raise ValueError("Source and source reference are both required.")
    if source and source != "shopify:dragonfly":
        raise ValueError("Unsupported batch source.")

    batch_id = uuid.uuid4().hex
    batch_dir = BATCHES_DIR / batch_id

    directories = [
        "input/sales",
        "input/payouts",
        "payouts_csv",
        "categorized_payouts",
        "manual_review",
        "logs",
    ]

    db = get_db()

    try:
        for directory in directories:
            (batch_dir / directory).mkdir(
                parents=True, exist_ok=True
            )

        sales_path = batch_dir / "input" / "sales" / sales_filename
        sales_file.save(sales_path)

        db.execute(
            """
            INSERT INTO batches
                (id, name, profile, status, sales_file, payout_count)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                batch_id,
                name,
                profile,
                "uploaded",
                sales_filename,
                len(payout_files),
            ),
        )

        db.execute(
            """
            INSERT INTO batch_files
                (batch_id, filename, file_type, file_path)
            VALUES (?, ?, ?, ?)
            """,
            (
                batch_id,
                sales_filename,
                "sales",
                sales_path.relative_to(batch_dir).as_posix(),
            ),
        )

        for file, filename in zip(payout_files, payout_names):
            path = batch_dir / "input" / "payouts" / filename
            file.save(path)

            db.execute(
                """
                INSERT INTO batch_files
                    (batch_id, filename, file_type, file_path)
                VALUES (?, ?, ?, ?)
                """,
                (
                    batch_id,
                    filename,
                    "payout",
                    path.relative_to(batch_dir).as_posix(),
                ),
            )

        if source:
            # Same transaction as the batch: a duplicate rolls everything back.
            db.execute(
                "INSERT INTO shopify_batch_imports (store, payout_id, batch_id) "
                "VALUES (?, ?, ?)",
                (source, source_ref, batch_id),
            )
        db.commit()

    except sqlite3.IntegrityError as exc:
        db.rollback()
        shutil.rmtree(batch_dir, ignore_errors=True)
        if source:
            raise ValueError(
                "This Shopify payout already has a PayoutFlow batch."
            ) from exc
        raise
    except Exception:
        db.rollback()
        shutil.rmtree(batch_dir, ignore_errors=True)
        raise

    return batch_id





def get_stats():
    row = get_db().execute("""
        SELECT
            COUNT(*) AS total_batches,

            COUNT(
                CASE WHEN status IN (
                    'processed',
                    'manual_review',
                    'reviewing',
                    'posting',
                    'posted',
                    'partially_posted',
                    'posting_attention'
                ) THEN 1 END
            ) AS processed,

            COUNT(
                CASE WHEN status = 'posted'
                THEN 1 END
            ) AS posted

        FROM batches
    """).fetchone()

    # Use the same reconciliation rules as the Manual Review Center.
    from services.review import get_review_items

    active_batches = {
        item["batch_id"] for item in get_review_items()
        if item["status"] in ("pending", "attention")
    }
    active_batches.update(
        batch["id"] for batch in get_db().execute(
            "SELECT id FROM batches WHERE status IN "
            "('manual_review', 'reviewing', 'posting_attention')"
        )
    )
    return {**dict(row), "manual_review": len(active_batches)}


