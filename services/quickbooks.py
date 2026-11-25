
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from filelock import FileLock

from database import get_db
from services.batches import get_profiles
from services.results import get_workspace

BASE_DIR = Path(__file__).resolve().parents[1]
DB_PATH = BASE_DIR / "storage" / "app.db"
SCRIPTS_DIR = BASE_DIR / "scripts"

LOCK_PATH = BASE_DIR / "storage" / "quickbooks.lock"

POSTED_PATTERN = re.compile(
    r"^POSTED (.+?): QuickBooks Deposit ID (.+)$"
)

SKIPPED_PATTERN = re.compile(
    r"^SKIP existing deposit: (.+?) \("
)


def get_qbo_settings(profile):
    environment = os.getenv(
        "QBO_ENVIRONMENT", "sandbox"
    ).strip().lower()

    if environment not in ("sandbox", "production"):
        raise ValueError("Invalid QuickBooks environment.")

    realm_id = os.getenv("QBO_REALM_ID", "").strip()

    production_allowed = os.getenv(
        "ALLOW_PRODUCTION_POSTING", "false"
    ).lower() == "true"

    if profile == "dragonfly":
        entity_type = "Customer"
        entity_id = "1988"
    elif profile == "standard":
        entity_type = "Vendor"
        entity_id = os.getenv(
            "QBO_DEPOSIT_VENDOR_ID", ""
        ).strip()
    else:
        raise ValueError("Invalid processing profile.")

    return {
        "environment": environment,
        "realm_id": realm_id,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "production_allowed": production_allowed,
        "posting_allowed": bool(
            realm_id
            and entity_id
            and entity_id != "0"
            and (
                environment == "sandbox"
                or production_allowed
            )
        ),
    }


def get_ready_files(batch_id):
    workspace = get_workspace(batch_id)

    return sorted(
        path
        for path in (
            workspace / "categorized_payouts"
        ).glob("categorized_*.csv")
        if path.is_file()
        and not path.stem.endswith("_issues")
    )


def get_posting_runs(batch_id):
    return get_db().execute(
        """
        SELECT *
        FROM posting_runs
        WHERE batch_id = ?
        ORDER BY created_at DESC
        """,
        (batch_id,),
    ).fetchall()


def get_posting_results(run_id):
    return get_db().execute(
        """
        SELECT *
        FROM posting_results
        WHERE run_id = ?
        ORDER BY filename
        """,
        (run_id,),
    ).fetchall()


def get_posting_log(batch_id, run_id):
    path = (
        get_workspace(batch_id).parent
        / "logs"
        / f"posting_{run_id}.log"
    )

    if not path.is_file():
        return "Waiting for QuickBooks..."

    with path.open("rb") as file:
        file.seek(0, 2)
        size = file.tell()
        file.seek(max(0, size - 131072))

        return file.read().decode(
            "utf-8", errors="replace"
        )


def save_results(run_id, batch_id, status, results):
    with closing(
        sqlite3.connect(DB_PATH, timeout=30)
    ) as db:
        with db:
            for filename, result in results.items():
                db.execute(
                    """
                    INSERT INTO posting_results
                        (
                            run_id,
                            filename,
                            status,
                            deposit_id,
                            message
                        )
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        filename,
                        result["status"],
                        result.get("deposit_id"),
                        result.get("message"),
                    ),
                )

            db.execute(
                """
                UPDATE posting_runs
                SET status = ?,
                    completed_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (status, run_id),
            )

            db.execute(
                """
                UPDATE batches
                SET status = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (status, batch_id),
            )


def run_posting(
    batch_id,
    run_id,
    profile_key,
    deposit_limit,
    settings,
):
    workspace = get_workspace(batch_id)

    log_path = (
        workspace.parent
        / "logs"
        / f"posting_{run_id}.log"
    )

    log_path.parent.mkdir(
        parents=True, exist_ok=True
    )

    results = {}

    final_status = "posting_attention"

    try:
        with FileLock(str(LOCK_PATH), timeout=0):

            current_settings = get_qbo_settings(
                profile_key
            )

            if current_settings != settings:
                raise RuntimeError(
                    "QuickBooks settings changed after approval."
                )

            if not settings["posting_allowed"]:
                raise RuntimeError(
                    "QuickBooks posting is disabled."
                )

            ready_files = get_ready_files(batch_id)

            if not ready_files:
                raise RuntimeError(
                    "No categorized payouts available."
                )

            results = {
                path.name: {
                    "status": "not_attempted"
                }
                for path in ready_files
            }

            # Preserve the original categorized results.
            run_dir = (
                workspace / "posting_runs" / run_id
            )

            input_dir = run_dir / "input"
            review_dir = run_dir / "manual_review"

            input_dir.mkdir(
                parents=True, exist_ok=False
            )

            review_dir.mkdir()

            for path in ready_files:
                shutil.copy2(
                    path, input_dir / path.name
                )

            profile = get_profiles()[profile_key]
            script_name = profile["quickbooks_script"]

            if script_name not in {
                "03QB.py", "03QBDF.py"
            }:
                raise RuntimeError(
                    "Invalid QuickBooks script."
                )

            script = SCRIPTS_DIR / script_name

            if not script.is_file():
                raise FileNotFoundError(script_name)

            token_path = Path(
                os.getenv(
                    "QBO_TOKEN_FILE",
                    ".qbo_tokens.json",
                )
            )

            if not token_path.is_absolute():
                token_path = BASE_DIR / token_path

            env = os.environ.copy()

            env["QBO_TOKEN_FILE"] = str(
                token_path.resolve()
            )

            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHON_DOTENV_DISABLED"] = "1"

            if token_path.is_file():
                env.pop("QBO_REFRESH_TOKEN", None)
                env.pop("QBO_ACCESS_TOKEN", None)

            command = [
                sys.executable,
                "-u",
                str(script),
                "--input", str(input_dir),
                "--review", str(review_dir),
                "--config",
                str(workspace / "account_mapping.json"),
                "--limit", str(deposit_limit),
                "--post",
            ]

            confirmations = []

            if settings["environment"] == "production":
                confirmations.append(
                    "POST PRODUCTION"
                )

            if profile_key == "dragonfly":
                confirmations.append(
                    "CONFIRM CUSTOMER"
                )

            stdin_data = "\n".join(confirmations)

            if stdin_data:
                stdin_data += "\n"

            with log_path.open(
                "w", encoding="utf-8"
            ) as log:

                log.write(
                    "Starting QuickBooks posting\n"
                )
                log.write(
                    f"Environment: "
                    f"{settings['environment']}\n"
                )
                log.write(
                    f"Deposit limit: {deposit_limit}\n"
                )
                log.flush()

                process = subprocess.run(
                    command,
                    cwd=run_dir,
                    input=stdin_data,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    text=True,
                    env=env,
                    timeout=1800,
                    check=False,
                )

            output = log_path.read_text(
                encoding="utf-8",
                errors="replace",
            )

            for line in output.splitlines():
                posted = POSTED_PATTERN.match(line)

                if posted:
                    filename, deposit_id = posted.groups()

                    if filename in results:
                        results[filename] = {
                            "status": "posted",
                            "deposit_id": deposit_id.strip(),
                        }

                    continue

                skipped = SKIPPED_PATTERN.match(line)

                if skipped:
                    filename = skipped.group(1)

                    if filename in results:
                        results[filename] = {
                            "status": "duplicate",
                            "message": (
                                "Deposit already exists."
                            ),
                        }

            for path in review_dir.glob("*_issues.csv"):
                filename = (
                    path.stem.removesuffix("_issues")
                    + ".csv"
                )

                if filename in results:
                    results[filename] = {
                        "status": "manual_review",
                        "message": path.read_text(
                            encoding="utf-8-sig",
                            errors="replace",
                        )[:4000],
                    }

            if process.returncode != 0:
                raise RuntimeError(
                    f"QuickBooks script exited with "
                    f"code {process.returncode}."
                )

            statuses = {
                item["status"]
                for item in results.values()
            }

            if statuses <= {"posted", "duplicate"}:
                final_status = "posted"

            elif "manual_review" in statuses:
                final_status = "posting_attention"

            else:
                final_status = "partially_posted"

    except Exception as error:
        with log_path.open(
            "a", encoding="utf-8"
        ) as log:
            log.write(f"\nERROR: {error}\n")
            log.write(
                "Verify QuickBooks before retrying.\n"
            )

        for result in results.values():
            if result["status"] == "not_attempted":
                result["status"] = "unverified"

        final_status = "posting_attention"

    finally:
        save_results(
            run_id,
            batch_id,
            final_status,
            results,
        )
