# app/admin.py
from __future__ import annotations

from datetime import datetime
import json

from flask import Blueprint, render_template, request, abort
from flask_login import login_required, current_user
from sqlalchemy.orm import joinedload
from sqlalchemy import func

from app import db
from app.models import (
    # core
    User,
    Patient,
    Doctor,
    Appointment,
    # schedules
    DoctorAvailability,
    DoctorBreak,
    DoctorException,
    # hospital ops (Bed is kept because other parts of the app may still use it)
    Bed,
    BedRequest,
    # audit
    AuditLog,
)

admin = Blueprint("admin", __name__, url_prefix="/admin")

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


# ======================
# helpers / permissions
# ======================

def _require_admin():
    if not current_user.is_authenticated or getattr(current_user, "role", None) != "admin":
        abort(403)


def _audit(action: str, entity: str, entity_id: int, meta: dict | None = None):
    """Write to AuditLog (best effort)."""
    try:
        db.session.add(
            AuditLog(
                actor_id=current_user.id if current_user.is_authenticated else None,
                actor_role=getattr(current_user, "role", None),
                action=action,
                entity=entity,
                entity_id=entity_id,
                ip=request.remote_addr,
                meta=json.dumps(meta or {}),
                created_at=datetime.utcnow(),
            )
        )
        db.session.commit()
    except Exception:
        db.session.rollback()


# ==========================================
# Bed Requests page  (kept; relationship fix)
# ==========================================
@admin.get("/bed/requests")
@login_required
def admin_bed_requests():
    """
    View all bed requests with doctor + patient usernames eager-loaded.
    """
    _require_admin()
    requests = (
        db.session.query(BedRequest)
        .options(
            joinedload(BedRequest.doctor).joinedload(Doctor.user),
            joinedload(BedRequest.patient).joinedload(Patient.user),
        )
        .order_by(BedRequest.created_at.desc())
        .all()
    )
    return render_template("admin_bed_requests.html", requests=requests)


# ==================================================
# Doctor Schedules (list + detail)  — still enabled
# ==================================================
@admin.get("/doctor-schedule")
@login_required
def admin_doctor_schedule_list():
    """
    Filter doctors by specialization and/or weekday.
    Safe DISTINCT behavior and client-side sorting by username.
    """
    _require_admin()

    selected_spec = (request.args.get("spec") or "").strip()
    weekday = request.args.get("weekday", type=int)

    # Specialization dropdown options (from DB, with a fallback list)
    spec_rows = (
        db.session.query(Doctor.specialization)
        .filter(Doctor.specialization.isnot(None), Doctor.specialization != "")
        .distinct()
        .order_by(Doctor.specialization.asc())
        .all()
    )
    spec_options = [r[0] for r in spec_rows if r[0]]
    if not spec_options:
        spec_options = [
            "Cardiology", "Dermatology", "Endocrinology", "ENT", "Gastroenterology", "General Medicine",
            "Hematology", "Nephrology", "Neurology", "Obstetrics & Gynecology", "Oncology", "Ophthalmology",
            "Orthopedics", "Pediatrics", "Psychiatry", "Pulmonology", "Rheumatology", "Urology"
        ]

    q = (
        db.session.query(Doctor)
        .options(joinedload(Doctor.user))
        .join(User, Doctor.user_id == User.id)
    )

    if selected_spec:
        # exact match is usually cleaner for admin filtering; change to ilike if needed
        q = q.filter(Doctor.specialization.ilike(selected_spec))

    if weekday is not None and 0 <= weekday <= 6:
        q = (
            q.join(DoctorAvailability, DoctorAvailability.doctor_id == Doctor.id)
             .filter(DoctorAvailability.weekday == weekday)
             .distinct()
        )

    doctors = q.all()
    # Sort in Python to avoid MySQL DISTINCT+ORDER BY restrictions
    doctors.sort(key=lambda d: (d.user.username or "").lower() if d.user else "")

    # Map doctor_id -> [weekdays]
    ids = [d.id for d in doctors]
    avl_map: dict[int, list[int]] = {}
    if ids:
        rows = (
            db.session.query(
                DoctorAvailability.doctor_id,
                DoctorAvailability.weekday
            )
            .filter(DoctorAvailability.doctor_id.in_(ids))
            .all()
        )
        tmp = {}
        for did, wd in rows:
            tmp.setdefault(did, set()).add(wd)
        avl_map = {did: sorted(list(days)) for did, days in tmp.items()}

    return render_template(
        "admin_doctor_schedule_list.html",
        doctors=doctors,
        avl_map=avl_map,
        spec=selected_spec,
        weekday=weekday,
        WEEKDAYS=WEEKDAYS,
        spec_options=spec_options,
    )


@admin.get("/doctor-schedule/<int:doctor_id>")
@login_required
def admin_doctor_schedule_detail(doctor_id: int):
    """
    Show a doctor's weekly availability, breaks, and dated exceptions.
    """
    _require_admin()

    doc = (
        db.session.query(Doctor)
        .options(joinedload(Doctor.user))
        .filter(Doctor.id == doctor_id)
        .first()
    )
    if not doc:
        abort(404)

    avails = (
        db.session.query(DoctorAvailability)
        .filter_by(doctor_id=doctor_id)
        .order_by(DoctorAvailability.weekday.asc(), DoctorAvailability.start_time.asc())
        .all()
    )
    breaks = (
        db.session.query(DoctorBreak)
        .filter_by(doctor_id=doctor_id)
        .order_by(DoctorBreak.weekday.asc(), DoctorBreak.break_start.asc())
        .all()
    )
    exceptions = (
        db.session.query(DoctorException)
        .filter_by(doctor_id=doctor_id)
        .order_by(DoctorException.date.asc())
        .limit(60)
        .all()
    )

    by_day_av = {i: [] for i in range(7)}
    for a in avails:
        by_day_av[a.weekday].append(a)

    by_day_br = {i: [] for i in range(7)}
    for b in breaks:
        by_day_br[b.weekday].append(b)

    return render_template(
        "admin_doctor_schedule_detail.html",
        doc=doc,
        WEEKDAYS=WEEKDAYS,
        by_day_av=by_day_av,
        by_day_br=by_day_br,
        exceptions=exceptions,
    )
