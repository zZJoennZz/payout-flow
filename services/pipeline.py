
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

from services.batches import get_profiles

BASE_DIR = Path(__file__).resolve().parents[1]

SCRIPTS_DIR = BASE_DIR / "scripts"
CONFIG_DIR = BASE_DIR / "config"
BATCHES_DIR = BASE_DIR / "storage" / "batches"
DB_PATH = BASE_DIR / "storage" / "app.db"

ALLOWED_SCRIPTS = {
    "01step1.py",
    "02step2.py",
    "02Step2DF.py",
    "03QB.py",
    "03QBDF.py",
    "04step4.py",
}


def update_status(batch_id, status):
    with sqlite3.connect(DB_PATH, timeout=30) as db:
        db.execute(
            """
            UPDATE batches
            SET status = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (status, batch_id),
        )


def write_log(log_path, message):
    with log_path.open("a", encoding="utf-8") as file:
        file.write(f"{message}\n")


def prepare_workspace(batch_id, profile_key):
    batch_dir = BATCHES_DIR / batch_id
    work_dir = batch_dir / "workspace"

    profile = get_profiles()[profile_key]

    sales_files = list(
        (batch_dir / "input" / "sales").iterdir()
    )

    payout_files = list(
        (batch_dir / "input" / "payouts").iterdir()
    )

    if len(sales_files) != 1:
        raise RuntimeError("Exactly one sales file is required.")

    if not payout_files:
        raise RuntimeError("No payout files found.")

    mapping_path = CONFIG_DIR / profile["mapping"]

    if not mapping_path.is_file():
        raise FileNotFoundError("Account mapping not found.")

    # Never overwrite a previous processing workspace.
    work_dir.mkdir(parents=True, exist_ok=False)

    directories = [
        "input",
        "payouts_csv",
        "categorized_payouts",
        "categorized_snapshot",
        "manual_review",
    ]

    for directory in directories:
        (work_dir / directory).mkdir()

    # Step 2 expects this exact filename.
    shutil.copy2(
        sales_files[0],
        work_dir / "sales.csv",
    )

    # Step 1 scans CSVs directly inside ./input.
    for file in payout_files:
        shutil.copy2(
            file,
            work_dir / "input" / file.name,
        )

    # Preserve the mapping used for this batch.
    shutil.copy2(
        mapping_path,
        work_dir / "account_mapping.json",
    )

    return work_dir, profile


def run_script(script_name, work_dir, log_path, args=None):
    if script_name not in ALLOWED_SCRIPTS:
        raise ValueError("Script is not allowed.")

    script_path = SCRIPTS_DIR / script_name

    if not script_path.is_file():
        raise FileNotFoundError(
            f"Script not found: {script_name}"
        )

    command = [
        sys.executable,
        "-u",
        str(script_path),
        *(args or []),
    ]

    # Prevent offline categorization workers from inheriting API credentials.
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("QBO_", "SHOPIFY_"))
    }

    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHON_DOTENV_DISABLED"] = "1"

    write_log(log_path, "")
    write_log(log_path, f"Running {script_name}")
    write_log(log_path, "-" * 50)

    with log_path.open("a", encoding="utf-8") as log:
        result = subprocess.run(
            command,
            cwd=work_dir,
            stdout=log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=env,
            timeout=1800,
            check=False,
        )

    if result.returncode != 0:
        raise RuntimeError(
            f"{script_name} exited with code "
            f"{result.returncode}"
        )

    write_log(log_path, f"Completed: {script_name}")


def run_pipeline(batch_id, profile_key):
    batch_dir = BATCHES_DIR / batch_id
    log_path = batch_dir / "logs" / "processing.log"

    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)

        write_log(log_path, "Starting payout processing.")

        work_dir, profile = prepare_workspace(
            batch_id,
            profile_key,
        )

        # STEP 1: Rename payout files.
        run_script(
            "01step1.py",
            work_dir,
            log_path,
        )

        original_files = list(
            (work_dir / "input").glob("*")
        )

        renamed_files = list(
            (work_dir / "payouts_csv").glob("*.csv")
        )

        if not renamed_files:
            raise RuntimeError("No renamed payouts generated.")

        if len(renamed_files) != len(original_files):
            raise RuntimeError(
                "Some payout files were skipped during Step 1. "
                "Check the payout dates and processing log."
            )

        # STEP 2: Categorize payouts.
        run_script(
            profile["categorize_script"],
            work_dir,
            log_path,
        )

        categorized_files = list(
            (work_dir / "categorized_payouts")
            .glob("categorized_*.csv")
        )

        if len(categorized_files) != len(renamed_files):
            raise RuntimeError(
                "Categorized output count does not match "
                "the number of payout files."
            )

        # Preserve categorized results before validation.
        for file in categorized_files:
            shutil.copy2(
                file,
                work_dir / "categorized_snapshot" / file.name,
            )

        # STEP 3: Offline QuickBooks preview.
        # Never pass --post here.
        run_script(
            profile["quickbooks_script"],
            work_dir,
            log_path,
            args=[
                "--input", "categorized_payouts",
                "--review", "manual_review",
                "--config", "account_mapping.json",
            ],
        )

        review_files = [
            file
            for file in (work_dir / "manual_review")
            .glob("categorized_*.csv")
            if not file.stem.endswith("_issues")
        ]

        ready_files = list(
            (work_dir / "categorized_payouts")
            .glob("categorized_*.csv")
        )

        if (
            len(ready_files) + len(review_files)
            != len(categorized_files)
        ):
            raise RuntimeError(
                "Validation output count mismatch."
            )

        # STEP 4: Export manual review workbooks.
        if review_files:
            run_script(
                "04step4.py",
                work_dir,
                log_path,
                args=[
                    "--review", "manual_review",
                    "--output", "manual_review/combined",
                ],
            )

            for file in review_files:
                workbook = (
                    work_dir
                    / "manual_review"
                    / "combined"
                    / f"{file.stem}.xlsx"
                )

                if not workbook.is_file():
                    raise RuntimeError(
                        f"Review export missing: {file.name}"
                    )

        write_log(log_path, "")
        write_log(log_path, "=" * 50)
        write_log(log_path, "Processing completed.")
        write_log(log_path, f"Ready: {len(ready_files)}")
        write_log(log_path, f"Manual review: {len(review_files)}")
        write_log(log_path, "No QuickBooks deposits created.")

        final_status = (
            "manual_review"
            if review_files
            else "processed"
        )

        update_status(batch_id, final_status)

    except Exception as error:
        try:
            write_log(log_path, f"ERROR: {error}")
        finally:
            update_status(batch_id, "failed")
