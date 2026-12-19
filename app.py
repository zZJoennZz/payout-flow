import os
import secrets
from pathlib import Path
from flask import (
    Flask,
    abort,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from dotenv import load_dotenv
import database
from services.batches import (
    create_batch,
    get_batch,
    get_batches,
    get_batch_files,
    get_profiles,
    get_stats,
)
from threading import Thread
from flask import jsonify, send_file
from database import get_db
from services.pipeline import run_pipeline
from services.results import (
    get_logs,
    get_results,
    get_result_file,
    preview_csv,
)
import uuid
from services.quickbooks import (
    get_qbo_settings,
    get_ready_files,
    get_posting_runs,
    get_posting_results,
    get_posting_log,
    run_posting,
)
from filelock import Timeout
from services.review import (
    get_review_items,
    get_review_stats,
    get_review_detail,
    get_review_attempts,
    get_review_file,
    resolve_review,
)
from services.settings import connection, load_mapping, mapping_path, save_mapping, validate_mapping
import hashlib
from services.recovery import recover_interrupted, recovery_items, reset_processing
import click

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")
app = Flask(__name__)
app.config["SECRET_KEY"] = os.getenv("FLASK_SECRET_KEY")
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024
if not app.config["SECRET_KEY"]:
    raise RuntimeError("FLASK_SECRET_KEY is missing from .env")
POSTABLE_STATUSES = ("processed", "partially_posted", "posting_attention")
RESULT_STATUSES = (
    "processed", "manual_review", "posting", "posted",
    "partially_posted", "posting_attention",
)

database.init_app(app)

# Shopify is isolated from the existing payout processing and posting routes.
from modules.shopify.routes import bp as shopify_bp
app.register_blueprint(shopify_bp)
@app.context_processor
def inject_globals():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(32)
    return {
        "profiles": get_profiles(),
        "csrf_token": session["csrf_token"],
    }
@app.before_request
def validate_csrf():
    if request.method == "POST":
        expected = session.get("csrf_token", "")
        submitted = request.form.get("csrf_token", "")
        if not expected or not secrets.compare_digest(
            expected, submitted
        ):
            abort(400, "Invalid CSRF token.")
@app.route("/")
def dashboard():
    return render_template(
        "dashboard.html",
        active_page="dashboard",
        stats=get_stats(),
        batches=get_batches(limit=5),
        activity=get_db().execute("SELECT status, COUNT(*) AS count FROM batches GROUP BY status ORDER BY count DESC").fetchall(),
    )
@app.route("/batches/new", methods=["GET", "POST"])
def new_batch():
    if request.method == "POST":
        try:
            batch_id = create_batch(
                name=request.form.get("name", ""),
                profile=request.form.get("profile", ""),
                sales_file=request.files.get("sales_file"),
                payout_files=request.files.getlist("payout_files"),
            )
            flash("Batch created successfully.", "success")
            return redirect(
                url_for("batch_detail", batch_id=batch_id)
            )
        except ValueError as error:
            flash(str(error), "error")
        except Exception:
            app.logger.exception("Batch creation failed")
            flash("Unable to create the batch.", "error")
    return render_template(
        "new_batch.html",
        active_page="new_batch",
    )
@app.route("/batches/<batch_id>")
def batch_detail(batch_id):
    batch = get_batch(batch_id)
    if batch is None:
        abort(404)
    return render_template(
        "batch_detail.html",
        active_page="history",
        batch=batch,
        files=get_batch_files(batch_id),
        results=get_results(batch_id),
        posting_runs=get_posting_runs(batch_id),
    )
@app.route("/batches")
def history():
    q = request.args.get("q", "").strip()[:150]
    status = request.args.get("status", "")
    profile = request.args.get("profile", "")
    sort = request.args.get("sort", "newest")
    db = get_db()
    statuses = [r[0] for r in db.execute("SELECT DISTINCT status FROM batches ORDER BY status")]
    clauses, params = [], []
    if q:
        clauses.append("instr(lower(name), lower(?)) > 0")
        params.append(q)
    if status:
        clauses.append("status = ?")
        params.append(status)
    if profile:
        clauses.append("profile = ?")
        params.append(profile)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    total = db.execute("SELECT COUNT(*) FROM batches" + where, params).fetchone()[0]
    pages = max(1, (total + 24) // 25)
    page = min(pages, max(1, request.args.get("page", 1, type=int)))
    order = "ASC" if sort == "oldest" else "DESC"
    batches = db.execute("SELECT * FROM batches" + where + f" ORDER BY created_at {order}, id {order} LIMIT 25 OFFSET ?", [*params, (page-1)*25]).fetchall()
    return render_template("history.html", active_page="history", batches=batches,
        q=q, status=status, profile=profile, sort=sort, statuses=statuses, page=page, pages=pages, total=total)

@app.errorhandler(404)
@app.errorhandler(409)
@app.errorhandler(413)
@app.errorhandler(500)
def friendly_error(error):
    code = error.code
    messages = {404: "This page or batch could not be found.", 409: "The batch state has changed. Return to the batch and check its status before retrying.", 413: "Total upload size cannot exceed 100 MB.", 500: "An unexpected error occurred. Check server logs before retrying any posting."}
    return render_template("error.html", code=code, message=messages[code], active_page=""), code

@app.route("/batches/<batch_id>/process", methods=["POST"])
def process_batch(batch_id):
    batch = get_batch(batch_id)
    if batch is None:
        abort(404)
    db = get_db()
    # Atomic status update prevents duplicate processing.
    result = db.execute(
        """
        UPDATE batches
        SET status = 'processing',
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
          AND status = 'uploaded'
        """,
        (batch_id,),
    )
    db.commit()
    if result.rowcount != 1:
        flash(
            "This batch cannot be processed again.",
            "error",
        )
        return redirect(
            url_for("batch_detail", batch_id=batch_id)
        )
    worker = Thread(
        target=run_pipeline,
        args=(batch_id, batch["profile"]),
        daemon=True,
    )
    try:
        worker.start()
    except RuntimeError:
        db.execute(
            """
            UPDATE batches
            SET status = 'failed',
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (batch_id,),
        )
        db.commit()
        flash("Unable to start processing.", "error")
    return redirect(
        url_for("batch_detail", batch_id=batch_id)
    )
@app.route("/api/batches/<batch_id>/status")
def batch_status(batch_id):
    batch = get_batch(batch_id)
    if batch is None:
        abort(404)
    response = jsonify({
        "status": batch["status"],
        "logs": get_logs(batch_id),
    })
    response.headers["Cache-Control"] = "no-store"
    return response
@app.route("/batches/<batch_id>/download/<path:filename>")
def download_result(batch_id, filename):
    batch = get_batch(batch_id)
    if batch is None:
        abort(404)
    if batch["status"] not in RESULT_STATUSES:
        abort(409)
    path = get_result_file(batch_id, filename)
    if path is None:
        abort(404)
    return send_file(
        path,
        as_attachment=True,
        download_name=path.name,
    )
@app.route("/batches/<batch_id>/preview/<path:filename>")
def preview_result(batch_id, filename):
    batch = get_batch(batch_id)
    if batch is None:
        abort(404)
    if batch["status"] not in RESULT_STATUSES:
        abort(409)
    path = get_result_file(batch_id, filename)
    if path is None or path.suffix.lower() != ".csv":
        abort(404)
    return render_template(
        "csv_preview.html",
        active_page="history",
        batch=batch,
        filename=path.name,
        file_path=filename,
        preview=preview_csv(path),
    )
@app.route("/batches/<batch_id>/post")
def confirm_posting(batch_id):
    batch = get_batch(batch_id)
    if batch is None:
        abort(404)
    if batch["status"] not in POSTABLE_STATUSES:
        flash(f"Cannot post batch with status: {batch['status']}", "error")
        return redirect(url_for("batch_detail", batch_id=batch_id))
    settings = get_qbo_settings(batch["profile"])
    session["posting_approval"] = {
        "batch_id": batch_id,
        "settings": settings,
    }
    return render_template(
        "confirm_posting.html",
        active_page="history",
        batch=batch,
        settings=settings,
        ready_count=len(get_ready_files(batch_id)),
    )
@app.route(
    "/batches/<batch_id>/post",
    methods=["POST"],
)
def post_batch(batch_id):
    batch = get_batch(batch_id)
    if batch is None:
        abort(404)
    def reject(message):
        flash(message, "error")
        return redirect(url_for("batch_detail", batch_id=batch_id))

    if batch["status"] not in POSTABLE_STATUSES:
        return reject(f"Cannot post batch with status: {batch['status']}")

    if batch["status"] == "posting_attention":
        if request.form.get("retry_confirmation") != "yes":
            return reject(
                "Verify previous posting results in QuickBooks before retrying."
            )

    settings = get_qbo_settings(batch["profile"])
    approval = session.get("posting_approval")
    if approval != {
        "batch_id": batch_id,
        "settings": settings,
    }:
        return reject(
            "QuickBooks settings changed. Review again."
        )
    if not settings["posting_allowed"]:
        return reject("QuickBooks posting is disabled.")
    if request.form.get("confirm_posting") != "yes":
        return reject("Posting confirmation is required.")
    if settings["environment"] == "production":
        if request.form.get(
            "production_confirmation", ""
        ).strip() != "POST PRODUCTION":
            return reject(
                "Invalid production confirmation."
            )
    if batch["profile"] == "dragonfly":
        if request.form.get(
            "customer_confirmation", ""
        ).strip() != "CONFIRM CUSTOMER":
            return reject(
                "Invalid customer confirmation."
            )
    try:
        deposit_limit = int(
            request.form.get("deposit_limit", "")
        )
    except ValueError:
        return reject("Invalid deposit limit.")
    ready_count = len(get_ready_files(batch_id))
    if get_results(batch_id)["manual_review"] > 0:
        return reject(
            "Resolve all offline validation issues "
            "before posting."
        )
    if not 1 <= deposit_limit <= ready_count:
        return reject("Deposit limit is out of range.")
    run_id = uuid.uuid4().hex
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        active_run = db.execute(
            """
            SELECT id FROM posting_runs
            WHERE status = 'posting'
            LIMIT 1
            """
        ).fetchone()
        if active_run:
            db.rollback()
            return reject(
                "Another QuickBooks operation is running."
            )
        previous_target = db.execute(
            """
            SELECT 1 FROM posting_runs
            WHERE batch_id = ? AND (environment != ? OR realm_id != ?)
            LIMIT 1
            """,
            (batch_id, settings["environment"], settings["realm_id"]),
        ).fetchone()
        if previous_target:
            db.rollback()
            return reject("Previous posting used a different QuickBooks company or environment.")

        result = db.execute(
            """
            UPDATE batches
            SET status = 'posting',
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
              AND status IN (
                    'processed',
                    'partially_posted',
                    'posting_attention'
                )
              AND status = ?
            """,
            (batch_id, batch["status"]),
        )
        if result.rowcount != 1:
            db.rollback()
            return reject(
                "This batch is not eligible for posting."
            )
        db.execute(
            """
            INSERT INTO posting_runs
                (
                    id,
                    batch_id,
                    environment,
                    realm_id,
                    deposit_limit,
                    status
                )
            VALUES (?, ?, ?, ?, ?, 'posting')
            """,
            (
                run_id,
                batch_id,
                settings["environment"],
                settings["realm_id"],
                deposit_limit,
            ),
        )
        db.commit()
    except Exception:
        db.rollback()
        app.logger.exception("Unable to queue posting")
        return reject("Unable to start posting.")
    session.pop("posting_approval", None)
    worker = Thread(
        target=run_posting,
        args=(
            batch_id,
            run_id,
            batch["profile"],
            deposit_limit,
            settings,
        ),
        daemon=True,
    )
    try:
        worker.start()
    except RuntimeError:
        db.execute(
            """
            UPDATE posting_runs
            SET status = 'posting_attention',
                completed_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (run_id,),
        )
        db.execute(
            """
            UPDATE batches
            SET status = 'posting_attention'
            WHERE id = ?
            """,
            (batch_id,),
        )
        db.commit()
    return redirect(
        url_for(
            "posting_detail",
            batch_id=batch_id,
            run_id=run_id,
        )
    )
@app.route(
    "/batches/<batch_id>/posting/<run_id>"
)
def posting_detail(batch_id, run_id):
    batch = get_batch(batch_id)
    if batch is None:
        abort(404)
    run = get_db().execute(
        """
        SELECT *
        FROM posting_runs
        WHERE id = ? AND batch_id = ?
        """,
        (run_id, batch_id),
    ).fetchone()
    if run is None:
        abort(404)
    return render_template(
        "posting_detail.html",
        active_page="history",
        batch=batch,
        run=run,
        posting_results=get_posting_results(run_id),
    )
@app.route(
    "/api/batches/<batch_id>/posting/<run_id>"
)
def posting_status(batch_id, run_id):
    run = get_db().execute(
        """
        SELECT *
        FROM posting_runs
        WHERE id = ? AND batch_id = ?
        """,
        (run_id, batch_id),
    ).fetchone()
    if run is None:
        abort(404)
    response = jsonify({
        "status": run["status"],
        "logs": get_posting_log(batch_id, run_id),
    })
    response.headers["Cache-Control"] = "no-store"
    return response
@app.route("/review")
def review():
    items = get_review_items()
    stats = get_review_stats(items)
    status_filter = request.args.get(
        "status", "active"
    )
    profile_filter = request.args.get(
        "profile", "all"
    )
    batch_filter = request.args.get(
        "batch", "all"
    )
    filtered = [
        item for item in items
        if (
            status_filter == "all"
            or (status_filter == "active" and item["status"] in ("pending", "attention"))
            or item["status"] == status_filter
        )
        and (
            profile_filter == "all"
            or item["profile"] == profile_filter
        )
        and (
            batch_filter == "all"
            or item["batch_id"] == batch_filter
        )
    ]
    return render_template(
        "review.html",
        active_page="review",
        items=filtered,
        stats=stats,
        batches=get_batches(),
        status_filter=status_filter,
        profile_filter=profile_filter,
        batch_filter=batch_filter,
    )
@app.route("/review/<batch_id>/<filename>")
def review_detail(batch_id, filename):
    batch = get_batch(batch_id)
    if batch is None:
        abort(404)
    detail = get_review_detail(
        batch_id, filename
    )
    if detail is None:
        abort(404)
    return render_template(
        "review_detail.html",
        active_page="review",
        batch=batch,
        detail=detail,
        attempts=get_review_attempts(
            batch_id, filename
        ),
        can_correct=(
            batch["status"] == "manual_review"
            and not get_posting_runs(batch_id)
            and not detail["resolution"]
        ),
    )
@app.route(
    "/review/<batch_id>/<filename>/resolve",
    methods=["POST"],
)
def resolve_review_item(batch_id, filename):
    if get_batch(batch_id) is None:
        abort(404)
    if get_review_file(batch_id, filename) is None:
        abort(404)
    try:
        resolve_review(
            batch_id=batch_id,
            filename=filename,
            upload=request.files.get("corrected_file"),
            notes=request.form.get("notes", "")[:2000],
        )
        flash(
            "Payout corrected and validated successfully.",
            "success",
        )
    except Timeout:
        flash(
            "Another financial operation is running.",
            "error",
        )
    except ValueError as error:
        flash(str(error), "error")
    except Exception:
        app.logger.exception(
            "Review correction failed"
        )
        flash(
            "Unable to validate the corrected payout.",
            "error",
        )
    return redirect(
        url_for(
            "review_detail",
            batch_id=batch_id,
            filename=filename,
        )
    )
@app.route(
    "/review/<batch_id>/<filename>/download/<kind>"
)
def download_review_file(batch_id, filename, kind):
    if get_batch(batch_id) is None:
        abort(404)
    original = get_review_file(
        batch_id, filename
    )
    if original is None:
        abort(404)
    paths = {
        "original": original,
        "issues": original.with_name(
            f"{original.stem}_issues.csv"
        ),
        "workbook": (
            original.parent
            / "combined"
            / f"{original.stem}.xlsx"
        ),
    }
    path = paths.get(kind)
    if path is None or not path.is_file():
        abort(404)
    return send_file(
        path,
        as_attachment=True,
        download_name=path.name,
    )

@app.route('/settings', methods=['GET', 'POST'])
def settings():
    profile = request.args.get('profile', 'standard')
    if profile not in ('standard', 'dragonfly'):
        abort(404)
    live = None
    if request.method == 'POST':
        try:
            if request.form.get('action') == 'save':
                save_mapping(profile, request.form, request.form.get('revision', ''))
                flash('Mapping saved for future batches.', 'success')
                return redirect(url_for('settings', profile=profile))
            if request.form.get('action') != 'test':
                abort(400)
            live = connection(profile)
            flash('QuickBooks connection verified.', 'success')
        except Timeout:
            flash('QuickBooks or mapping editor is busy. Try again later.', 'error')
        except ValueError as exc:
            flash(str(exc), 'error')
        except Exception as exc:
            message = 'QuickBooks connection or configuration failed. Check credentials and company settings.'
            if 'invalid_grant' in str(exc):
                message = 'Refresh token rejected. Reauthorize QuickBooks and replace the stale token file.'
            flash(message, 'error')
    mapping = load_mapping(profile)
    revision = hashlib.sha256(mapping_path(profile).read_text(encoding='utf-8').encode()).hexdigest()
    return render_template('settings.html', active_page='settings', profile=profile,
        mapping=mapping, revision=revision, qbo=get_qbo_settings(profile), live=live,
        issues=validate_mapping(profile, mapping, live['accounts']) if live else [])

@app.cli.command("recover-interrupted")
@click.option("--confirm-stopped", is_flag=True, help="Confirm all other Flask and script processes are stopped.")
def recover_command(confirm_stopped):
    if not confirm_stopped:
        raise click.ClickException("Stop all application and child processes first.")
    recover_interrupted()
    click.echo("Interrupted jobs flagged. No deposits were submitted.")

@app.get("/recovery")
def recovery():
    return render_template("recovery.html", active_page="recovery", items=recovery_items())

@app.post("/recovery/<batch_id>/reset")
def reset_interrupted(batch_id):
    if request.form.get("confirm_reset") != "yes":
        abort(400)
    try:
        reset_processing(batch_id)
        flash("Previous workspace archived. Start processing again from Batch Details.", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    except Exception:
        app.logger.exception("Recovery reset failed")
        flash("Recovery failed. Check archived files before retrying.", "error")
    return redirect(url_for("batch_detail", batch_id=batch_id))

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000)
