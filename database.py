
import sqlite3
from pathlib import Path

from flask import g

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "storage" / "app.db"


def get_db():
    if "db" not in g:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)

        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")

    return g.db


def close_db(error=None):
    db = g.pop("db", None)

    if db is not None:
        db.close()


def init_db():
    db = get_db()

    db.executescript("""
        CREATE TABLE IF NOT EXISTS batches (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            profile TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'uploaded',
            sales_file TEXT NOT NULL,
            payout_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS batch_files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id TEXT NOT NULL,
            filename TEXT NOT NULL,
            file_type TEXT NOT NULL,
            file_path TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (batch_id) REFERENCES batches(id)
                ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_batch_files_batch_id
            ON batch_files(batch_id);

        CREATE TABLE IF NOT EXISTS shopify_batch_imports (
            store TEXT NOT NULL,
            payout_id TEXT NOT NULL,
            batch_id TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (store, payout_id),
            FOREIGN KEY (batch_id) REFERENCES batches(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS posting_runs (
            id TEXT PRIMARY KEY,
            batch_id TEXT NOT NULL,
            environment TEXT NOT NULL,
            realm_id TEXT NOT NULL,
            deposit_limit INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'posting',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            completed_at TEXT,
            FOREIGN KEY (batch_id) REFERENCES batches(id)
        );

        CREATE TABLE IF NOT EXISTS posting_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL,
            filename TEXT NOT NULL,
            status TEXT NOT NULL,
            deposit_id TEXT,
            message TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (run_id) REFERENCES posting_runs(id),
            UNIQUE (run_id, filename)
        );

        CREATE INDEX IF NOT EXISTS idx_posting_runs_batch
            ON posting_runs(batch_id);

        CREATE INDEX IF NOT EXISTS idx_posting_results_run
            ON posting_results(run_id);

        CREATE TABLE IF NOT EXISTS review_resolutions (
            id TEXT PRIMARY KEY,
            batch_id TEXT NOT NULL,
            filename TEXT NOT NULL,
            corrected_file TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            notes TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            resolved_at TEXT,
            FOREIGN KEY (batch_id) REFERENCES batches(id)
        );

        CREATE INDEX IF NOT EXISTS idx_review_resolutions_batch
            ON review_resolutions(batch_id, filename);
    """)

    db.commit()


def init_app(app):
    app.teardown_appcontext(close_db)

    with app.app_context():
        init_db()
