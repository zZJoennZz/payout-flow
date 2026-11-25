"""Explicit offline recovery; never replay a financial operation."""
from pathlib import Path
from uuid import uuid4
from database import get_db
from filelock import FileLock

ROOT = Path(__file__).resolve().parents[1] / 'storage'


def recover_interrupted():
    """Run only after all application and child processes have stopped."""
    db = get_db()
    with FileLock(str(ROOT / 'quickbooks.lock'), timeout=0):
        with db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("UPDATE batches SET status='interrupted', updated_at=CURRENT_TIMESTAMP WHERE status='processing'")
            db.execute("UPDATE batches SET status='review_interrupted', updated_at=CURRENT_TIMESTAMP WHERE status='reviewing'")
            db.execute("""UPDATE batches SET status='posting_attention', updated_at=CURRENT_TIMESTAMP
                WHERE status='posting' OR id IN (SELECT batch_id FROM posting_runs WHERE status='posting')""")
            db.execute("UPDATE posting_runs SET status='posting_attention', completed_at=CURRENT_TIMESTAMP WHERE status='posting'")


def recovery_items():
    return get_db().execute("""SELECT * FROM batches WHERE status IN
        ('interrupted','failed','review_interrupted','posting_attention') ORDER BY updated_at DESC""").fetchall()


def reset_processing(batch_id):
    db = get_db()
    with db:
        db.execute('BEGIN IMMEDIATE')
        batch = db.execute('SELECT * FROM batches WHERE id=?', (batch_id,)).fetchone()
        if not batch or batch['status'] not in ('failed','interrupted'):
            raise ValueError('Batch is not eligible for processing recovery.')
        if db.execute('SELECT 1 FROM posting_runs WHERE batch_id=?', (batch_id,)).fetchone():
            raise ValueError('Posting history exists. Processing reset is blocked.')
        folder = ROOT / 'batches' / batch_id
        archive = folder / 'recovery_archive' / uuid4().hex
        archive.mkdir(parents=True)
        for name in ('workspace','logs'):
            source = folder / name
            if source.exists():
                source.rename(archive / name)
        (folder / 'logs').mkdir(exist_ok=True)
        db.execute("UPDATE batches SET status='uploaded', updated_at=CURRENT_TIMESTAMP WHERE id=?", (batch_id,))
