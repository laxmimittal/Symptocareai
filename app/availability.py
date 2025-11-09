# app/availability.py
from __future__ import annotations
from datetime import datetime
from typing import Any, Dict, List

from flask import Blueprint, render_template, jsonify, request, abort
from flask_login import login_required, current_user
from sqlalchemy import text

from .extensions import db
from .models import Doctor

bp = Blueprint("availability", __name__, url_prefix="/availability")


# ---------------------- Helpers ----------------------

def _ensure_tables_exist() -> None:
    """
    Create the singular tables used by this blueprint if they don't exist.
    Safe to run repeatedly.
    """
    ddl = [
        """
        CREATE TABLE IF NOT EXISTS doctor_availability (
            id INT AUTO_INCREMENT PRIMARY KEY,
            doctor_id INT NOT NULL,
            day VARCHAR(9) NOT NULL,
            start_time TIME NOT NULL,
            end_time TIME NOT NULL,
            INDEX idx_doc_day (doctor_id, day)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS doctor_break (
            id INT AUTO_INCREMENT PRIMARY KEY,
            doctor_id INT NOT NULL,
            day VARCHAR(9) NOT NULL,
            start_time TIME NOT NULL,
            end_time TIME NOT NULL,
            INDEX idx_break_doc_day (doctor_id, day)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS doctor_exception (
            id INT AUTO_INCREMENT PRIMARY KEY,
            doctor_id INT NOT NULL,
            date DATE NOT NULL,
            reason VARCHAR(255) NULL,
            UNIQUE KEY uq_doc_date (doctor_id, date)
        )
        """,
    ]
    with db.engine.begin() as conn:
        for stmt in ddl:
            conn.execute(text(stmt))


def _day_label_list() -> List[str]:
    return ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _parse_time(s: str):
    return datetime.strptime(s, "%H:%M").time()


def _require_doctor_or_admin(doctor_id: int):
    role = getattr(current_user, "role", None)
    if role == "admin":
        return
    if role != "doctor":
        abort(403)
    doc = db.session.query(Doctor).filter_by(user_id=current_user.id).first()
    if not doc or doc.id != doctor_id:
        abort(403)


def _rows_to_dicts(rows) -> List[Dict[str, Any]]:
    """Convert SQLAlchemy RowMapping list to plain dicts for JSON."""
    return [dict(r) for r in rows]


# ---------------------- Pages -----------------------

@bp.route("/doctor/<int:doctor_id>")
@login_required
def manage(doctor_id: int):
    _ensure_tables_exist()

    doctor = db.session.get(Doctor, doctor_id)
    if not doctor:
        abort(404)

    _require_doctor_or_admin(doctor_id)

    return render_template(
        "availability_manage.html",
        doctor=doctor,
        day_labels=_day_label_list(),
    )


# ---------------------- JSON API --------------------

@bp.route("/doctor/<int:doctor_id>/api", methods=["GET", "POST", "DELETE"])
@login_required
def api(doctor_id: int):
    _ensure_tables_exist()
    _require_doctor_or_admin(doctor_id)

    if request.method == "GET":
        return _list_all(doctor_id)

    data = request.get_json(silent=True) or {}
    action = (data.get("action") or "").strip().lower()

    if request.method == "POST":
        if action == "add_slot":
            return _add_slot(doctor_id, data)
        if action == "clear_all":
            return _clear_all(doctor_id)
        if action == "add_break":
            return _add_break(doctor_id, data)
        if action == "add_exception":
            return _add_exception(doctor_id, data)
        return jsonify({"ok": False, "error": "Unknown action"}), 400

    if request.method == "DELETE":
        row_type = (data.get("type") or "").strip().lower()
        row_id = int(data.get("id") or 0)
        if row_type not in {"slot", "break", "exception"} or row_id <= 0:
            return jsonify({"ok": False, "error": "Invalid delete payload"}), 400
        return _delete_row(doctor_id, row_type, row_id)

    return jsonify({"ok": False, "error": "Unsupported method"}), 405


def _list_all(doctor_id: int):
    with db.engine.connect() as conn:
        slots = conn.execute(
            text("""
                SELECT id, day,
                    DATE_FORMAT(start_time,'%H:%i') AS start_time,
                    DATE_FORMAT(end_time,'%H:%i')   AS end_time
                FROM doctor_availability
                WHERE doctor_id=:doc
                ORDER BY FIELD(day,'Mon','Tue','Wed','Thu','Fri','Sat','Sun'), start_time
            """),
            {"doc": doctor_id},
        ).mappings().all()

        breaks = conn.execute(
            text("""
                SELECT id, day,
                    DATE_FORMAT(start_time,'%H:%i') AS start_time,
                    DATE_FORMAT(end_time,'%H:%i')   AS end_time
                FROM doctor_break
                WHERE doctor_id=:doc
                ORDER BY FIELD(day,'Mon','Tue','Wed','Thu','Fri','Sat','Sun'), start_time
            """),
            {"doc": doctor_id},
        ).mappings().all()

        exceptions = conn.execute(
            text("""
                SELECT id,
                    DATE_FORMAT(date,'%Y-%m-%d') AS date,
                    COALESCE(reason,'') AS reason
                FROM doctor_exception
                WHERE doctor_id=:doc
                ORDER BY date ASC
            """),
            {"doc": doctor_id},
        ).mappings().all()

    return jsonify({
        "ok": True,
        "slots": _rows_to_dicts(slots),
        "breaks": _rows_to_dicts(breaks),
        "exceptions": _rows_to_dicts(exceptions),
    })


def _add_slot(doctor_id: int, data: Dict[str, Any]):
    day = (data.get("day") or "").strip()
    start = (data.get("start") or "").strip()
    end = (data.get("end") or "").strip()

    if day not in _day_label_list():
        return jsonify({"ok": False, "error": "Invalid day"}), 400
    try:
        if _parse_time(start) >= _parse_time(end):
            return jsonify({"ok": False, "error": "Start must be before end"}), 400
    except Exception:
        return jsonify({"ok": False, "error": "Invalid time format"}), 400

    with db.engine.begin() as conn:
        conn.execute(
            text("""
                INSERT INTO doctor_availability (doctor_id, day, start_time, end_time)
                VALUES (:doc,:day,:start,:end)
            """),
            {"doc": doctor_id, "day": day, "start": start, "end": end},
        )
    # return fresh list so UI updates immediately
    return _list_all(doctor_id)


def _add_break(doctor_id: int, data: Dict[str, Any]):
    day = (data.get("day") or "").strip()
    start = (data.get("start") or "").strip()
    end = (data.get("end") or "").strip()

    if day not in _day_label_list():
        return jsonify({"ok": False, "error": "Invalid day"}), 400
    try:
        if _parse_time(start) >= _parse_time(end):
            return jsonify({"ok": False, "error": "Start must be before end"}), 400
    except Exception:
        return jsonify({"ok": False, "error": "Invalid time format"}), 400

    with db.engine.begin() as conn:
        conn.execute(
            text("""
                INSERT INTO doctor_break (doctor_id, day, start_time, end_time)
                VALUES (:doc,:day,:start,:end)
            """),
            {"doc": doctor_id, "day": day, "start": start, "end": end},
        )
    return _list_all(doctor_id)


def _add_exception(doctor_id: int, data: Dict[str, Any]):
    d = (data.get("date") or "").strip()
    reason = (data.get("reason") or "").strip() or None
    try:
        datetime.strptime(d, "%Y-%m-%d")
    except Exception:
        return jsonify({"ok": False, "error": "Invalid date format"}), 400

    with db.engine.begin() as conn:
        conn.execute(
            text("""
                INSERT INTO doctor_exception (doctor_id, date, reason)
                VALUES (:doc,:date,:reason)
                ON DUPLICATE KEY UPDATE reason=VALUES(reason)
            """),
            {"doc": doctor_id, "date": d, "reason": reason},
        )
    return _list_all(doctor_id)


def _clear_all(doctor_id: int):
    with db.engine.begin() as conn:
        conn.execute(text("DELETE FROM doctor_availability WHERE doctor_id=:doc"), {"doc": doctor_id})
    return _list_all(doctor_id)


def _delete_row(doctor_id: int, row_type: str, row_id: int):
    table = {"slot": "doctor_availability", "break": "doctor_break", "exception": "doctor_exception"}[row_type]
    with db.engine.begin() as conn:
        conn.execute(text(f"DELETE FROM {table} WHERE id=:id AND doctor_id=:doc"),
                     {"id": row_id, "doc": doctor_id})
    return _list_all(doctor_id)
