# app/patient_files.py
from __future__ import annotations

import os
import uuid
from typing import Optional, List, Dict, Any

from flask import (
    Blueprint,
    current_app,
    render_template,
    request,
    redirect,
    url_for,
    flash,
    abort,
    send_from_directory,
)
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename

from . import db
from .models import Patient

bp = Blueprint("patient_files", __name__, url_prefix="")  # keep root-level path /patient/files


def _cur_patient() -> Optional[Patient]:
    try:
        return db.session.query(Patient).filter_by(user_id=current_user.id).first()
    except Exception:
        return None


UPLOAD_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static", "uploads", "patient_files")
os.makedirs(UPLOAD_DIR, exist_ok=True)


def _allowed_file(filename: str) -> bool:
    # Accept most common safe file types; allow anything if you prefer
    ALLOWED = {"png", "jpg", "jpeg", "pdf", "txt", "doc", "docx", "zip"}
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return ext in ALLOWED or ext == ""


@bp.route("/patient/files", methods=["GET", "POST"])
@login_required
def patient_files():
    """
    GET: list patient files for the logged-in patient (if any).
    POST: upload a file for the logged-in patient. Form fields:
       - file (file upload)
       - name (optional) user-visible file name
       - description (optional)
    This handler is defensive: if the DB/table for patient_files doesn't exist it will still allow uploads
    in the filesystem and return a minimal list.
    """
    pat = _cur_patient()
    if not pat:
        abort(404)

    # POST -> handle file upload
    if request.method == "POST":
        f = request.files.get("file")
        if not f or f.filename == "":
            flash("No file selected.", "warning")
            return redirect(url_for("patient_files.patient_files"))

        filename = secure_filename(f.filename)
        if not _allowed_file(filename):
            flash("File type not allowed.", "warning")
            return redirect(url_for("patient_files.patient_files"))

        # create a unique server filename to prevent collisions
        uid = uuid.uuid4().hex
        server_name = f"{uid}_{filename}"
        save_path = os.path.join(UPLOAD_DIR, server_name)
        try:
            f.save(save_path)
        except Exception as e:
            current_app.logger.exception("Failed to save uploaded file")
            flash(f"Failed to save file: {e}", "danger")
            return redirect(url_for("patient_files.patient_files"))

        # optional metadata
        name = (request.form.get("name") or filename).strip()
        description = (request.form.get("description") or "").strip()

        # try to persist to DB if table exists
        try:
            # prefer named columns if patient_files table exists
            sql = (
                "INSERT INTO patient_files (patient_id, file_name, file_url, uploaded_at, description) "
                "VALUES (:p, :fname, :furl, NOW(), :desc)"
            )
            db.session.execute(sql, {"p": pat.id, "fname": name, "furl": f"/static/uploads/patient_files/{server_name}", "desc": description})
            db.session.commit()
        except Exception:
            # swallow DB errors and keep file on disk (we already saved it)
            db.session.rollback()
            current_app.logger.debug("patient_files table not available or insert failed; file saved to disk.")

        flash("File uploaded.", "success")
        return redirect(url_for("patient_files.patient_files"))

    # GET -> list files for this patient
    files: List[Dict[str, Any]] = []
    try:
        # Try to fetch from DB if table exists
        rows = db.session.execute(
            "SELECT id, file_name, file_url, uploaded_at, description FROM patient_files WHERE patient_id = :p ORDER BY uploaded_at DESC LIMIT 200",
            {"p": pat.id},
        ).fetchall()
        for r in rows:
            files.append({"id": r[0], "file_name": r[1], "file_url": r[2], "uploaded_at": r[3], "description": r[4]})
    except Exception:
        # fallback: list files saved in disk matching prefix (best-effort)
        try:
            for fn in sorted(os.listdir(UPLOAD_DIR), reverse=True)[:200]:
                if "_" in fn:
                    # attempt to infer patient files saved for someone else -> we only show patient-owned ones
                    # we saved files as <uuid>_<origname>, and DB insert was attempted above.
                    # If no DB available we can't reliably know owner, so list nothing to avoid leakage.
                    # safer: show no files when DB missing.
                    continue
        except Exception:
            pass

    # Render template 'patient_files.html' if exists; else return a minimal HTML fallback
    try:
        return current_app.render_template("patient_files.html", files=files, patient=pat)
    except Exception:
        # minimal fallback page
        html_lines = ["<h1>Patient Files</h1>"]
        if not files:
            html_lines.append("<p>No files.</p>")
        else:
            html_lines.append("<ul>")
            for fi in files:
                html_lines.append(f"<li><a href='{fi.get('file_url')}' target='_blank'>{fi.get('file_name')}</a> - {fi.get('uploaded_at')}</li>")
            html_lines.append("</ul>")
        return "\n".join(html_lines)
