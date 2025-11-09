# app/hospital.py
from __future__ import annotations

import csv
import io
import json
import re
from datetime import date, datetime, timedelta
from functools import lru_cache

from flask import (
    Blueprint,
    Response,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy import func, text

from .extensions import db
from .models import (
    Appointment,
    Bill,
    Doctor,
    DoctorRating,
    Notification,
    Patient,
    Prescription,
    User,
)
from .utils import log_action, roles_required

bp = Blueprint("hospital", __name__)


# -----------------------------------------------------------------------------
# Small wrapper: always inject `int` into templates (avoids Jinja UndefinedError)
# -----------------------------------------------------------------------------
def rt(template_name: str, **context):
    if "int" not in context:
        context["int"] = int
    return render_template(template_name, **context)


# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------
def _cur_patient():
    try:
        return db.session.query(Patient).filter_by(user_id=current_user.id).first()
    except Exception:
        return None


def _cur_doctor():
    try:
        return db.session.query(Doctor).filter_by(user_id=current_user.id).first()
    except Exception:
        return None


def _notify(user_id: int, message: str, link: str | None = None):
    try:
        n = Notification(user_id=user_id, message=message, link=link)
        db.session.add(n)
        db.session.commit()
    except Exception:
        db.session.rollback()


def _apply_medicine_usage_from_json(items_json: str):
    """
    Deducts medicine stock quantities using the provided JSON list of items:
    [{"name": "...", "qty": 3}, ...]
    Soft-fails if table/columns differ; uses raw SQL for compatibility.
    """
    try:
        items = json.loads(items_json or "[]")
    except Exception:
        items = []

    if not isinstance(items, list):
        return

    for it in items:
        try:
            name = (it.get("name") or "").strip()
            qty = int(it.get("qty") or 0)
            if not name or qty <= 0:
                continue

            med = db.session.execute(
                text("SELECT id, quantity FROM medicines WHERE LOWER(name)=LOWER(:n) LIMIT 1"),
                {"n": name},
            ).fetchone()
            if not med:
                continue

            current_q = med.quantity if hasattr(med, "quantity") else med[1]
            new_q = max(0, int(current_q) - qty)
            db.session.execute(
                text("UPDATE medicines SET quantity=:q WHERE id=:id"),
                {"q": new_q, "id": med.id if hasattr(med, "id") else med[0]},
            )
        except Exception:
            db.session.rollback()
            continue


# -----------------------------------------------------------------------------
# Dashboards
# -----------------------------------------------------------------------------
@bp.route("/dashboard/patient")
@login_required
@roles_required("patient")
def patient_dashboard():
    pat = _cur_patient()
    upcoming = []
    if pat:
        upcoming = (
            db.session.query(Appointment)
            .filter(
                Appointment.patient_id == pat.id,
                Appointment.status.in_(["approved", "pending"]),
                Appointment.scheduled_at
                >= datetime.combine(date.today(), datetime.min.time()),
            )
            .order_by(Appointment.scheduled_at.asc())
            .limit(5)
            .all()
        )

    labels, values = [], []
    for i in range(6, -1, -1):
        d = date.today() - timedelta(days=i)
        labels.append(d.strftime("%a"))
        count = (
            db.session.query(Appointment)
            .filter(
                Appointment.patient_id == (pat.id if pat else -1),
                func.date(Appointment.scheduled_at) == d,
            )
            .count()
        )
        values.append(count)

    return rt(
        "patient_dashboard.html",
        patient=pat,
        appointments_upcoming=upcoming,
        trend_labels=labels,
        trend_values=values,
    )


@bp.route("/dashboard/doctor")
@login_required
@roles_required("doctor")
def doctor_dashboard():
    """
    Show today's schedule, pending approvals, and upcoming approved visits.
    """
    doc = _cur_doctor()
    if not doc:
        return rt(
            "doctor_dashboard.html",
            doc=None,
            today_appointments=[],
            pending_appointments=[],
            upcoming_appointments=[],
        )

    today = date.today()

    today_appointments = (
        db.session.query(Appointment)
        .filter(
            Appointment.doctor_id == doc.id,
            func.date(Appointment.scheduled_at) == today,
            Appointment.status.in_(["approved", "pending"]),
        )
        .order_by(Appointment.scheduled_at.asc())
        .all()
    )

    pending_appointments = (
        db.session.query(Appointment)
        .filter(Appointment.doctor_id == doc.id, Appointment.status == "pending")
        .order_by(Appointment.scheduled_at.asc())
        .all()
    )

    upcoming_appointments = (
        db.session.query(Appointment)
        .filter(
            Appointment.doctor_id == doc.id,
            Appointment.status == "approved",
            Appointment.scheduled_at > datetime.combine(today, datetime.min.time()),
        )
        .order_by(Appointment.scheduled_at.asc())
        .limit(10)
        .all()
    )

    # simple demo mix; replace with your analytics if needed
    mix_labels, mix_values = ["Children", "Adults", "Seniors"], [12, 28, 9]

    return rt(
        "doctor_dashboard.html",
        doc=doc,
        today_appointments=today_appointments,
        pending_appointments=pending_appointments,
        upcoming_appointments=upcoming_appointments,
        mix_labels=mix_labels,
        mix_values=mix_values,
    )


@bp.route("/dashboard/admin")
@login_required
@roles_required("admin")
def admin_dashboard():
    stats = type("S", (), {})()
    stats.patients = db.session.query(Patient).count()
    stats.doctors = db.session.query(Doctor).count()
    stats.appointments = db.session.query(Appointment).count()
    stats.medicines = 0
    stats.bills_paid = db.session.query(Bill).filter_by(status="paid").count()
    stats.bills_pending = (
        db.session.query(Bill).filter(Bill.status.in_(["unpaid", "pending"])).count()
    )

    labels, data = [], []
    for i in range(6, -1, -1):
        d = date.today() - timedelta(days=i)
        labels.append(d.strftime("%a"))
        cnt = (
            db.session.query(Appointment)
            .filter(func.date(Appointment.scheduled_at) == d)
            .count()
        )
        data.append(cnt)

    return rt(
        "admin_dashboard.html",
        stats=stats,
        appt_chart={"labels": labels, "data": data},
        pending_requests=[],
        admin_appt_url=url_for("hospital.admin_appointments"),
    )


# -----------------------------------------------------------------------------
# Patient: Book appointments
# -----------------------------------------------------------------------------
@bp.route("/patient/book", methods=["GET", "POST"])
@login_required
@roles_required("patient")
def book_appointment():
    pat = _cur_patient()
    if request.method == "GET":
        doctors = db.session.query(Doctor).order_by(Doctor.id.asc()).all()
        return rt("book_appointment.html", doctors=doctors)

    doctor_id = int(request.form.get("doctor_id") or 0)
    reason = (request.form.get("reason") or "").strip()

    scheduled_at = None
    sched_str = (request.form.get("scheduled_at") or "").strip()
    dt_str = (request.form.get("date") or "").strip()
    tm_str = (request.form.get("time") or "").strip()
    try:
        if sched_str:
            scheduled_at = datetime.fromisoformat(sched_str)
        else:
            d = datetime.strptime(dt_str, "%Y-%m-%d").date()
            t = datetime.strptime(tm_str, "%H:%M").time()
            scheduled_at = datetime.combine(d, t)
    except Exception:
        flash("Invalid date/time value.", "danger")
        return redirect(url_for("hospital.book_appointment"))

    if not doctor_id or not scheduled_at:
        flash("Please choose a doctor and a valid date/time.", "warning")
        return redirect(url_for("hospital.book_appointment"))

    appt = Appointment(
        patient_id=pat.id,
        doctor_id=doctor_id,
        scheduled_at=scheduled_at,
        status="pending",
        reason=reason,
    )
    db.session.add(appt)
    db.session.commit()

    doc_user_id = db.session.get(Doctor, doctor_id).user_id
    _notify(doc_user_id, "New appointment request.", url_for("hospital.doctor_appointments"))
    log_action(current_user.id, "patient", "create", "Appointment", appt.id)

    flash("Appointment request sent to the doctor.", "success")
    return redirect(url_for("hospital.patient_appointments"))


@bp.route("/patient/appointments")
@login_required
@roles_required("patient")
def patient_appointments():
    pat = _cur_patient()
    appts = (
        db.session.query(Appointment)
        .filter_by(patient_id=pat.id)
        .order_by(Appointment.scheduled_at.desc())
        .all()
    )
    return rt("my_appointments.html", appointments=appts)


# -----------------------------------------------------------------------------
# Doctor: View/decide appointments
# -----------------------------------------------------------------------------
@bp.route("/doctor/appointments")
@login_required
@roles_required("doctor")
def doctor_appointments():
    doc = _cur_doctor()
    appts = (
        db.session.query(Appointment)
        .filter_by(doctor_id=doc.id)
        .order_by(Appointment.scheduled_at.desc())
        .all()
    )
    return rt("appointments_list.html", appointments=appts)


@bp.route("/doctor/appointments/<int:appt_id>/<action>", methods=["POST"])
@login_required
@roles_required("doctor")
def doctor_set_appointment_status(appt_id, action):
    valid = {
        "approve": "approved",
        "reject": "rejected",
        "complete": "completed",
        "cancel": "cancelled",
    }
    if action not in valid:
        abort(400)

    doc = _cur_doctor()
    appt = db.session.get(Appointment, appt_id)
    if not appt or appt.doctor_id != doc.id:
        abort(404)

    appt.status = valid[action]
    db.session.commit()

    pat = db.session.get(Patient, appt.patient_id)
    _notify(
        pat.user_id,
        f"Your appointment was {appt.status}.",
        url_for("hospital.patient_appointments"),
    )
    log_action(current_user.id, "doctor", f"appointment_{action}", "Appointment", appt.id)
    flash(f"Appointment {appt.status}.", "success")

    ref = (request.referrer or "").lower()
    if "/dashboard/doctor" in ref:
        return redirect(url_for("hospital.doctor_dashboard"))
    return redirect(url_for("hospital.doctor_appointments"))


# -----------------------------------------------------------------------------
# Admin: All appointments (+ CSV)
# -----------------------------------------------------------------------------
@bp.route("/admin/appointments")
@login_required
@roles_required("admin")
def admin_appointments():
    status = (request.args.get("status") or "").strip()
    doctor_id = request.args.get("doctor_id")
    patient_id = request.args.get("patient_id")
    q = (request.args.get("q") or "").strip()
    out_format = (request.args.get("format") or "").lower()

    query = db.session.query(Appointment)
    if status in {"pending", "scheduled", "approved", "rejected", "completed", "cancelled"}:
        query = query.filter(Appointment.status == status)
    if doctor_id and doctor_id.isdigit():
        query = query.filter(Appointment.doctor_id == int(doctor_id))
    if patient_id and patient_id.isdigit():
        query = query.filter(Appointment.patient_id == int(patient_id))
    if q:
        like = f"%{q}%"
        query = query.filter(Appointment.reason.ilike(like))

    appts = query.order_by(Appointment.scheduled_at.desc()).limit(1000).all()

    if out_format == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["ID", "Patient", "Doctor", "Scheduled", "Status", "Reason"])
        for a in appts:
            p = (
                a.patient.user.username
                if (a.patient and a.patient.user and a.patient.user.username)
                else (a.patient.user.email if (a.patient and a.patient.user) else "")
            )
            d = (
                a.doctor.user.username
                if (a.doctor and a.doctor.user and a.doctor.user.username)
                else (a.doctor.user.email if (a.doctor and a.doctor.user) else "")
            )
            w.writerow(
                [
                    a.id,
                    p,
                    d,
                    a.scheduled_at.strftime("%Y-%m-%d %H:%M") if a.scheduled_at else "",
                    a.status,
                    a.reason or "",
                ]
            )
        buf.seek(0)
        return Response(
            buf.read(),
            mimetype="text/csv",
            headers={"Content-Disposition": "attachment; filename=appointments.csv"},
        )

    doctors = db.session.query(Doctor).all()
    patients = db.session.query(Patient).all()
    return rt("appointments_admin.html", appointments=appts, doctors=doctors, patients=patients)


# -----------------------------------------------------------------------------
# Prescriptions (doctor flow + patient views + print-friendly)
# -----------------------------------------------------------------------------
@bp.route("/doctor/prescriptions", methods=["GET", "POST"])
@login_required
@roles_required("doctor")
def doctor_prescriptions():
    doc = _cur_doctor()
    if request.method == "GET":
        # Patients this doctor has seen
        patient_ids = [
            pid
            for (pid,) in db.session.query(Appointment.patient_id)
            .filter(Appointment.doctor_id == doc.id)
            .distinct()
            .all()
        ]
        patients = (
            db.session.query(Patient)
            .filter(Patient.id.in_(patient_ids) if patient_ids else False)
            .all()
        )
        my = (
            db.session.query(Prescription)
            .filter_by(doctor_id=doc.id)
            .order_by(Prescription.created_at.desc())
            .all()
        )
        return rt("prescriptions.html", patients=patients, prescriptions=my)

    # POST create prescription
    patient_id = int(request.form.get("patient_id") or 0)
    notes = request.form.get("notes") or ""
    items_json = request.form.get("items_json") or "[]"
    try:
        json.loads(items_json)
    except Exception:
        items_json = "[]"

    if not patient_id:
        flash("Please select a patient.", "warning")
        return redirect(url_for("hospital.doctor_prescriptions"))

    p = Prescription(doctor_id=doc.id, patient_id=patient_id, notes=notes, meds_json=items_json)
    db.session.add(p)
    db.session.flush()  # get id

    try:
        _apply_medicine_usage_from_json(items_json)
    except Exception:
        db.session.rollback()
        db.session.add(p)

    db.session.commit()

    pat = db.session.get(Patient, patient_id)
    _notify(pat.user_id, "A new prescription was added.", url_for("hospital.patient_prescriptions"))
    log_action(current_user.id, "doctor", "create", "Prescription", p.id)
    flash("Prescription saved.", "success")
    return redirect(url_for("hospital.doctor_prescriptions"))


@bp.route("/patient/prescriptions")
@login_required
@roles_required("patient")
def patient_prescriptions():
    pat = _cur_patient()
    items = (
        db.session.query(Prescription)
        .filter_by(patient_id=pat.id)
        .order_by(Prescription.created_at.desc())
        .all()
    )
    return rt("patient_prescriptions.html", rows=items, prescriptions=items)


@bp.route("/prescriptions/<int:prescription_id>")
@login_required
def prescription_view(prescription_id: int):
    """
    Print-friendly single prescription.
    Allowed for: the patient, the doctor who wrote it, or admin.
    """
    pres = db.session.get(Prescription, prescription_id)
    if not pres:
        abort(404)

    doc = db.session.get(Doctor, pres.doctor_id) if pres.doctor_id else None
    pat = db.session.get(Patient, pres.patient_id) if pres.patient_id else None
    doctor_user_id = getattr(doc, "user_id", None)
    patient_user_id = getattr(pat, "user_id", None)

    role = getattr(current_user, "role", None)
    if not (
        role == "admin"
        or (role == "doctor" and current_user.id == doctor_user_id)
        or (role == "patient" and current_user.id == patient_user_id)
    ):
        abort(403)

    try:
        items = json.loads(pres.meds_json or "[]")
        if not isinstance(items, list):
            items = []
    except Exception:
        items = []

    return rt("prescription_view.html", pres=pres, doctor=doc, patient=pat, items=items)

# NEW: conflict-safe alias so we avoid any collision with the `prescriptions` blueprint
@bp.route("/hospital/prescription/<int:prescription_id>", endpoint="hospital_prescription_view")
@login_required
def hospital_prescription_view(prescription_id: int):
    # Delegate to the same secure view above
    return prescription_view(prescription_id)


# -----------------------------------------------------------------------------
# Ratings (after completed appointment)
# -----------------------------------------------------------------------------
@bp.route("/patient/rate/<int:appointment_id>", methods=["POST"])
@login_required
@roles_required("patient")
def patient_rate_doctor(appointment_id: int):
    pat = _cur_patient()
    appt = db.session.get(Appointment, appointment_id)
    if not appt or appt.patient_id != pat.id:
        abort(404)

    if appt.status != "completed":
        flash("You can rate the doctor after the appointment is completed.", "warning")
        return redirect(url_for("hospital.patient_appointments"))

    existing = (
        db.session.query(DoctorRating)
        .filter(
            DoctorRating.patient_id == pat.id,
            DoctorRating.doctor_id == appt.doctor_id,
        )
        .first()
    )
    if existing:
        flash("You already submitted feedback for this appointment.", "info")
        return redirect(url_for("hospital.patient_appointments"))

    try:
        rating = int(request.form.get("rating", 5))
    except ValueError:
        rating = 5
    rating = max(1, min(5, rating))
    comment = (request.form.get("comment") or "").strip()

    dr = DoctorRating(doctor_id=appt.doctor_id, patient_id=pat.id, rating=rating, comment=comment)
    db.session.add(dr)

    doc = db.session.get(Doctor, appt.doctor_id)
    doc.apply_new_rating(rating)

    db.session.commit()
    log_action(current_user.id, "patient", "rate_doctor", "DoctorRating", dr.id)
    flash("Thanks for your feedback!", "success")
    return redirect(url_for("hospital.patient_appointments"))


# -----------------------------------------------------------------------------
# Admin analytics JSON
# -----------------------------------------------------------------------------
@bp.route("/admin/analytics")
@login_required
@roles_required("admin")
def admin_analytics():
    labels, data = [], []
    for i in range(6, -1, -1):
        d = date.today() - timedelta(days=i)
        labels.append(d.strftime("%a"))
        c = (
            db.session.query(Appointment)
            .filter(func.date(Appointment.scheduled_at) == d)
            .count()
        )
        data.append(c)
    return jsonify({"appointments_7d": {"labels": labels, "data": data}})


# -----------------------------------------------------------------------------
# Bed requests (doctor + patient)
# -----------------------------------------------------------------------------
@bp.route("/doctor/bed/request", methods=["GET", "POST"])
@login_required
@roles_required("doctor")
def doctor_request_bed_board():
    # optional import if present
    try:
        from .models import BedRequest  # noqa: F401
    except Exception:
        BedRequest = None  # noqa: N806

    patients = db.session.execute(
        text(
            """
        SELECT p.id, u.username AS name
        FROM patients p
        JOIN users u ON u.id = p.user_id
        ORDER BY u.username
    """
        )
    ).fetchall()

    if request.method == "POST":
        doc = _cur_doctor()
        patient_id = request.form.get("patient_id", type=int)
        ward_type = request.form.get("ward_type", default="General")
        reason = (request.form.get("reason") or "").strip()
        if not patient_id:
            flash("Please select a patient.", "warning")
        else:
            try:
                db.session.execute(
                    text(
                        """
                        INSERT INTO bed_requests (doctor_id, patient_id, reason, status)
                        VALUES (:d, :p, :r, 'pending')
                    """
                    ),
                    {"d": doc.id, "p": patient_id, "r": f"{ward_type}: {reason}" if reason else ward_type},
                )
                db.session.commit()
                flash("Bed request submitted.", "success")
                return redirect(url_for("hospital.doctor_request_bed_board"))
            except Exception as e:
                db.session.rollback()
                flash(f"Failed to submit request: {e}", "danger")

    wards = db.session.execute(
        text(
            """
        SELECT w.id, w.name, w.ward_type, w.total_beds,
               COALESCE(SUM(CASE WHEN b.status='occupied' THEN 1 ELSE 0 END),0) AS occupied
        FROM wards w
        LEFT JOIN beds b ON b.ward_id = w.id
        GROUP BY w.id, w.name, w.ward_type, w.total_beds
        ORDER BY FIELD(w.ward_type,'ICU','Ventilator','Private','General'), w.name
    """
        )
    ).fetchall()

    beds_by_ward = {}
    rows = db.session.execute(
        text(
            """
        SELECT b.id, b.ward_id, b.bed_no, b.status
        FROM beds b
        ORDER BY b.ward_id, LPAD(b.bed_no,5,'0')
   """
        )
    ).fetchall()
    for r in rows:
        beds_by_ward.setdefault(r.ward_id, []).append(r)

    return rt("request_bed.html", patients=patients, wards=wards, beds_by_ward=beds_by_ward)


@bp.route("/patient/bed")
@login_required
@roles_required("patient")
def patient_bed():
    pat = _cur_patient()
    assigned_bed = None
    if pat:
        assigned_bed = db.session.execute(
            text(
                """
            SELECT b.id, b.bed_no, b.status, w.name AS ward_name, w.ward_type
            FROM beds b
            JOIN wards w ON w.id = b.ward_id
            WHERE b.patient_id = :pid AND b.status = 'occupied'
            LIMIT 1
        """
            ),
            {"pid": pat.id},
        ).fetchone()
    return rt("patient_bed.html", assigned_bed=assigned_bed)


# -----------------------------------------------------------------------------
# Admin: Medicines CRUD
# -----------------------------------------------------------------------------
def _is_admin():
    return getattr(current_user, "role", None) == "admin"


@bp.route("/admin/medicines", methods=["GET", "POST"])
@login_required
def admin_medicines():
    if not _is_admin():
        abort(403)

    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        qty = request.form.get("quantity", type=int)
        min_th = request.form.get("min_threshold", type=int)
        price = request.form.get("price", type=float)

        if not name:
            flash("Medicine name is required.", "warning")
            return redirect("/admin/medicines")
        if qty is None or min_th is None:
            flash("Provide stock and minimum threshold.", "warning")
            return redirect("/admin/medicines")

        try:
            db.session.execute(
                text(
                    """
                INSERT INTO medicines (name, quantity, min_threshold, price)
                VALUES (:n, :q, :m, :p)
            """
                ),
                {"n": name, "q": qty, "m": min_th, "p": price if price is not None else 0.0},
            )
            db.session.commit()
            flash("Medicine added.", "success")
        except Exception:
            db.session.rollback()
            try:
                db.session.execute(
                    text(
                        """
                    INSERT INTO medicines (name, quantity, min_threshold)
                    VALUES (:n, :q, :m)
                """
                    ),
                    {"n": name, "q": qty, "m": min_th},
                )
                db.session.commit()
                flash("Medicine added.", "success")
            except Exception as e:
                db.session.rollback()
                flash(f"Failed to add medicine: {e}", "danger")

        return redirect("/admin/medicines")

    try:
        rows = db.session.execute(
            text(
                """
            SELECT id, name, quantity, min_threshold, price, updated_at
            FROM medicines
            ORDER BY name
        """
            )
        ).fetchall()
    except Exception:
        rows = db.session.execute(
            text(
                """
            SELECT id, name, quantity, min_threshold
            FROM medicines
            ORDER BY name
        """
            )
        ).fetchall()

    return rt("admin_medicines.html", medicines=rows)


@bp.route("/admin/medicines/<int:mid>/edit", methods=["GET", "POST"])
@login_required
def admin_medicine_edit(mid):
    if not _is_admin():
        abort(403)

    try:
        med = db.session.execute(
            text(
                """
            SELECT id, name, quantity, min_threshold, price, updated_at
            FROM medicines WHERE id=:id
        """
            ),
            {"id": mid},
        ).fetchone()
    except Exception:
        med = db.session.execute(
            text(
                """
            SELECT id, name, quantity, min_threshold
            FROM medicines WHERE id=:id
        """
            ),
            {"id": mid},
        ).fetchone()

    if not med:
        abort(404)

    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        qty = request.form.get("quantity", type=int)
        min_th = request.form.get("min_threshold", type=int)
        price = request.form.get("price", type=float)

        if not name or qty is None or min_th is None:
            flash("Please provide name, stock and min threshold.", "warning")
            return redirect(url_for("hospital.admin_medicine_edit", mid=mid))

        try:
            db.session.execute(
                text(
                    """
                UPDATE medicines
                   SET name=:n, quantity=:q, min_threshold=:m, price=:p
                 WHERE id=:id
            """
                ),
                {"n": name, "q": qty, "m": min_th, "p": price if price is not None else 0.0, "id": mid},
            )
            db.session.commit()
        except Exception:
            db.session.rollback()
            db.session.execute(
                text(
                    """
                UPDATE medicines
                   SET name=:n, quantity=:q, min_threshold=:m
                 WHERE id=:id
            """
                ),
                {"n": name, "q": qty, "m": min_th, "id": mid},
            )
            db.session.commit()

        flash("Medicine updated.", "success")
        return redirect(url_for("hospital.admin_medicines"))

    return rt("admin_edit_medicine.html", med=med)


@bp.route("/admin/medicines/<int:mid>/delete", methods=["POST"])
@login_required
def admin_medicine_delete(mid):
    if not _is_admin():
        abort(403)

    try:
        db.session.execute(text("DELETE FROM medicines WHERE id=:id"), {"id": mid})
        db.session.commit()
        flash("Medicine deleted.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Failed to delete: {e}", "danger")

    return redirect(url_for("hospital.admin_medicines"))


# -----------------------------------------------------------------------------
# Billing
# -----------------------------------------------------------------------------
@lru_cache(maxsize=1)
def _table_columns(table_name: str) -> set[str]:
    try:
        rows = db.session.execute(
            text(
                """
            SELECT COLUMN_NAME
            FROM INFORMATION_SCHEMA.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :t
        """
            ),
            {"t": table_name},
        ).fetchall()
        return {r[0] for r in rows}
    except Exception:
        return set()


def _has_col(table: str, col: str) -> bool:
    return col in _table_columns(table)


def _bill_compute_total(items):
    total = 0.0
    for it in items:
        try:
            qty = int(it.get("qty", 1) or 1)
        except Exception:
            qty = 1
        try:
            price = float(it.get("unit_price", it.get("price", 0)) or 0)
        except Exception:
            price = 0.0
        total += qty * price
    return round(total, 2)


@bp.route("/admin/bills/create", methods=["GET", "POST"])
@login_required
@roles_required("admin")
def admin_create_bill():
    patients = db.session.query(Patient).all()
    doctors = db.session.query(Doctor).all()
    appts = (
        db.session.query(Appointment)
        .order_by(Appointment.scheduled_at.desc())
        .limit(200)
        .all()
    )

    if request.method == "POST":
        patient_id = request.form.get("patient_id", type=int)
        doctor_id = request.form.get("doctor_id", type=int)
        appointment_id = request.form.get("appointment_id", type=int)
        notes = (request.form.get("notes") or "").strip()
        items_json = request.form.get("items_json") or "[]"

        try:
            items = json.loads(items_json)
            if not isinstance(items, list):
                items = []
        except Exception:
            items = []
            items_json = "[]"

        amount = _bill_compute_total(items)
        status = (request.form.get("status") or "pending").lower()
        if status not in {"pending", "paid", "cancelled"}:
            status = "pending"

        cols = ["patient_id", "amount", "status"]
        params = {"patient_id": patient_id, "amount": amount, "status": status}

        if _has_col("bills", "doctor_id") and doctor_id:
            cols.append("doctor_id")
            params["doctor_id"] = doctor_id
        if _has_col("bills", "appointment_id") and appointment_id:
            cols.append("appointment_id")
            params["appointment_id"] = appointment_id
        json_col = None
        for c in ("details_json", "items_json"):
            if _has_col("bills", c):
                json_col = c
                break
        if json_col:
            cols.append(json_col)
            params[json_col] = items_json
        if _has_col("bills", "notes") and notes:
            cols.append("notes")
            params["notes"] = notes

        placeholders = ",".join(f":{c}" for c in cols)
        sql = f"INSERT INTO bills ({', '.join(cols)}) VALUES ({placeholders})"

        try:
            db.session.execute(text(sql), params)
            db.session.commit()
            bill_id = db.session.execute(text("SELECT LAST_INSERT_ID()")).scalar()
        except Exception as e:
            db.session.rollback()
            flash(f"Failed to create bill: {e}", "danger")
            return redirect(url_for("hospital.admin_create_bill"))

        flash("Bill created.", "success")
        return redirect(url_for("hospital.bill_view", bill_id=bill_id))

    return rt("admin_create_bill.html", patients=patients, doctors=doctors, appointments=appts)


@bp.route("/admin/bills")
@login_required
@roles_required("admin")
def admin_bills():
    status = (request.args.get("status") or "").lower().strip()
    patient_id = request.args.get("patient_id", type=int)
    doctor_id = request.args.get("doctor_id", type=int)
    out_format = (request.args.get("format") or "").lower()

    rows = []
    used_sql = False
    try:
        q = db.session.query(Bill)
        if status in {"pending", "paid", "cancelled"}:
            q = q.filter(Bill.status == status)
        if patient_id:
            q = q.filter(Bill.patient_id == patient_id)
        if doctor_id and _has_col("bills", "doctor_id"):
            q = q.filter(Bill.doctor_id == doctor_id)
        rows = q.order_by(Bill.id.desc()).limit(500).all()
    except Exception:
        used_sql = True
        select_cols = ["id", "patient_id", "amount", "status"]
        if _has_col("bills", "doctor_id"):
            select_cols.insert(2, "doctor_id")
        if _has_col("bills", "created_at"):
            select_cols.append("created_at")
        sql = f"SELECT {', '.join(select_cols)} FROM bills WHERE 1=1"
        params = {}
        if status in {"pending", "paid", "cancelled"}:
            sql += " AND status=:s"
            params["s"] = status
        if patient_id:
            sql += " AND patient_id=:p"
            params["p"] = patient_id
        if doctor_id and _has_col("bills", "doctor_id"):
            sql += " AND doctor_id=:d"
            params["d"] = doctor_id
        sql += " ORDER BY id DESC LIMIT 500"
        rows = db.session.execute(text(sql), params).fetchall()

    if out_format == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["ID", "Patient", "Doctor", "Amount", "Status", "Created"])
        for r in rows:
            if used_sql:
                w.writerow(list(r))
            else:
                w.writerow(
                    [
                        r.id,
                        r.patient_id,
                        getattr(r, "doctor_id", ""),
                        getattr(r, "amount", 0.0),
                        getattr(r, "status", ""),
                        getattr(r, "created_at", ""),
                    ]
                )
        buf.seek(0)
        return Response(
            buf.read(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=bills.csv"}
        )

    patients = db.session.query(Patient).all()
    doctors = db.session.query(Doctor).all()
    return rt("admin_bills.html", rows=rows, patients=patients, doctors=doctors, used_sql=used_sql)


@bp.route("/admin/bills/<int:bill_id>/mark/<status>", methods=["POST"])
@login_required
@roles_required("admin")
def admin_bill_mark(bill_id: int, status: str):
    status = (status or "").lower()
    if status not in {"pending", "paid", "cancelled"}:
        abort(400)
    try:
        try:
            b = db.session.get(Bill, bill_id)
            if not b:
                raise ValueError("Not found")
            b.status = status
            db.session.commit()
        except Exception:
            db.session.rollback()
            res = db.session.execute(
                text("UPDATE bills SET status=:s WHERE id=:id"), {"s": status, "id": bill_id}
            )
            if res.rowcount == 0:
                db.session.rollback()
                abort(404)
            db.session.commit()
        flash(f"Bill marked {status}.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Failed to update bill: {e}", "danger")
    return redirect(url_for("hospital.admin_bills"))


@bp.route("/bills/<int:bill_id>")
@login_required
def bill_view(bill_id: int):
    """
    Print-friendly bill view.
    Access: patient owner, related doctor, or admin.
    """
    bill = None
    try:
        bill = db.session.get(Bill, bill_id)
    except Exception:
        bill = None

    if not bill:
        row = db.session.execute(text("SELECT * FROM bills WHERE id=:id"), {"id": bill_id}).mappings().first()
        if not row:
            abort(404)

        class O:
            pass

        o = O()
        for k, v in row.items():
            setattr(o, k, v)
        bill = o

    patient = db.session.get(Patient, getattr(bill, "patient_id", None)) if getattr(bill, "patient_id", None) else None
    doctor = db.session.get(Doctor, getattr(bill, "doctor_id", None)) if getattr(bill, "doctor_id", None) else None

    role = getattr(current_user, "role", None)
    if not (
        role == "admin"
        or (role == "patient" and patient and patient.user_id == current_user.id)
        or (role == "doctor" and doctor and doctor.user_id == current_user.id)
    ):
        abort(403)

    items = []
    for field in ("details_json", "items_json"):
        try:
            raw = getattr(bill, field, None)
            if raw:
                items = json.loads(raw)
                if isinstance(items, list):
                    break
        except Exception:
            items = []
    amount = getattr(bill, "amount", None)
    if amount is None:
        try:
            amount = _bill_compute_total(items)
        except Exception:
            amount = 0.0

    return rt("bill_view.html", bill=bill, patient=patient, doctor=doctor, items=items, amount=amount)


@bp.route("/patient/bills")
@login_required
@roles_required("patient")
def patient_bills():
    pat = _cur_patient()
    rows = []
    try:
        select_cols = ["id", "amount", "status"]
        if _has_col("bills", "created_at"):
            select_cols.append("created_at")
        sql = f"SELECT {', '.join(select_cols)} FROM bills WHERE patient_id = :p ORDER BY id DESC"
        rows = db.session.execute(text(sql), {"p": pat.id}).fetchall()
    except Exception:
        try:
            rows = (
                db.session.query(Bill)
                .filter(Bill.patient_id == pat.id)
                .order_by(Bill.id.desc())
                .all()
            )
        except Exception:
            rows = []
    return rt("patient_bills.html", rows=rows)


@bp.route("/patient/bills/<int:bill_id>/mark/<status>", methods=["POST"])
@login_required
@roles_required("patient")
def patient_bill_mark(bill_id: int, status: str):
    status = (status or "").lower().strip()
    if status not in {"paid", "pending", "unpaid"}:
        abort(400)
    if status == "unpaid":
        status = "pending"

    pat = _cur_patient()
    if not pat:
        abort(403)

    try:
        b = db.session.get(Bill, bill_id)
        if not b or getattr(b, "patient_id", None) != pat.id:
            abort(403)
        b.status = status
        db.session.commit()
    except Exception:
        db.session.rollback()
        res = db.session.execute(
            text("UPDATE bills SET status=:s WHERE id=:id AND patient_id=:p"),
            {"s": status, "id": bill_id, "p": pat.id},
        )
        if res.rowcount == 0:
            db.session.rollback()
            abort(403)
        db.session.commit()

    flash(f"Bill marked {status}.", "success")
    return redirect(url_for("hospital.patient_bills"))


# -----------------------------------------------------------------------------
# Patient & Doctor Profiles
# -----------------------------------------------------------------------------
@bp.route("/patient/profile", methods=["GET", "POST"])
@login_required
@roles_required("patient")
def patient_profile():
    pat = _cur_patient()
    if not pat:
        abort(404)

    if request.method == "POST":
        form = request.form

        if pat.user:
            pat.user.username = form.get("username", pat.user.username)
            email = form.get("email", pat.user.email)
            if email:
                pat.user.email = email

        raw_phone = (form.get("phone") or "").strip()
        if raw_phone:
            if not re.fullmatch(r"\+91[ -]?\d{10}", raw_phone):
                flash(
                    "Phone must start with +91 and contain exactly 10 digits (e.g., +91 9123456789 or +919123456789).",
                    "warning",
                )
                return redirect(url_for("hospital.patient_profile"))
            pat.phone = raw_phone
        else:
            pat.phone = None

        pat.address = form.get("address") or None
        pat.gender = form.get("gender") or None
        pat.blood_group = form.get("blood_group") or None
        pat.allergies = form.get("allergies") or None

        dob_str = (form.get("dob") or "").strip()
        if dob_str:
            try:
                pat.dob = datetime.strptime(dob_str, "%Y-%m-%d").date()
            except ValueError:
                flash("Invalid date format for DOB. Use yyyy-mm-dd.", "warning")
                return redirect(url_for("hospital.patient_profile"))

        try:
            db.session.commit()
            flash("Profile updated successfully.", "success")
        except Exception:
            db.session.rollback()
            flash("Could not update profile. Please try again.", "danger")

        return redirect(url_for("hospital.patient_profile"))

    return rt("patient_profile.html", patient=pat)


@bp.route("/patient/profile/delete", methods=["POST"])
@login_required
@roles_required("patient")
def patient_profile_delete():
    pat = _cur_patient()
    if not pat:
        abort(404)

    try:
        user = pat.user
        db.session.delete(pat)
        if user:
            db.session.delete(user)
        db.session.commit()
        flash("Your account has been deleted.", "success")
    except Exception:
        db.session.rollback()
        flash("Could not delete profile. Try again.", "danger")
        return redirect(url_for("hospital.patient_profile"))

    return redirect(url_for("auth.logout"))


@bp.route("/doctor/profile", methods=["GET", "POST"])
@login_required
@roles_required("doctor")
def doctor_profile():
    doc = _cur_doctor()
    if not doc:
        abort(404)

    if request.method == "POST":
        if getattr(doc, "user_id", None) != current_user.id and getattr(current_user, "role", "") != "admin":
            abort(403)

        doc.specialization = (request.form.get("specialization") or "").strip() or None
        years_raw = request.form.get("years_experience", "").strip()
        try:
            doc.years_experience = int(years_raw) if years_raw != "" else None
        except ValueError:
            flash("Years of experience must be a whole number.", "warning")
            return redirect(url_for("hospital.doctor_profile"))

        try:
            db.session.commit()
            flash("Profile updated successfully.", "success")
        except Exception:
            db.session.rollback()
            flash("Could not update profile. Please try again.", "danger")

        return redirect(url_for("hospital.doctor_profile"))

    return rt("doctor_profile.html", doctor=doc)


# -----------------------------------------------------------------------------
# Admin: People directories & detail pages
# -----------------------------------------------------------------------------
@bp.route("/admin/patients")
@login_required
@roles_required("admin")
def admin_patients():
    q = (request.args.get("q") or "").strip()
    query = db.session.query(Patient).join(User, Patient.user_id == User.id)
    if q:
        like = f"%{q}%"
        query = query.filter(
            (User.username.ilike(like)) | (User.email.ilike(like)) | (Patient.phone.ilike(like))
        )
    rows = query.order_by(User.username.asc()).all()
    return rt("admin_patients.html", rows=rows, q=q)


@bp.route("/admin/patients/<int:pid>")
@login_required
@roles_required("admin")
def admin_patient_detail(pid: int):
    pat = db.session.get(Patient, pid)
    if not pat:
        abort(404)

    appts = (
        db.session.query(Appointment)
        .filter_by(patient_id=pid)
        .order_by(Appointment.scheduled_at.desc())
        .limit(20)
        .all()
    )
    bills = []
    try:
        bills = (
            db.session.query(Bill)
            .filter_by(patient_id=pid)
            .order_by(Bill.id.desc())
            .limit(20)
            .all()
        )
    except Exception:
        pass
    pres = (
        db.session.query(Prescription)
        .filter_by(patient_id=pid)
        .order_by(Prescription.created_at.desc())
        .limit(20)
        .all()
    )
    return rt("admin_patient_detail.html", patient=pat, appointments=appts, bills=bills, prescriptions=pres)


@bp.route("/admin/doctors")
@login_required
@roles_required("admin")
def admin_doctors():
    q = (request.args.get("q") or "").strip()
    query = db.session.query(Doctor).join(User, Doctor.user_id == User.id)
    if q:
        like = f"%{q}%"
        query = query.filter(
            (User.username.ilike(like)) | (User.email.ilike(like)) | (Doctor.specialization.ilike(like))
        )
    orm_rows = query.order_by(User.username.asc()).all()

    rows = []
    for d in orm_rows:
        user = getattr(d, "user", None)
        rows.append(
            {
                "id": getattr(d, "id", None),
                "username": (getattr(user, "username", None) if user else None),
                "email": (getattr(user, "email", None) if user else None),
                "specialization": getattr(d, "specialization", None),
                "years_experience": getattr(d, "years_experience", None),
                "phone": getattr(d, "phone", None),
                "rating": getattr(d, "rating", None),
            }
        )

    return rt("admin_doctors.html", rows=rows, q=q)


@bp.route("/admin/doctors/<int:did>")
@login_required
@roles_required("admin")
def admin_doctor_detail(did: int):
    doc = db.session.get(Doctor, did)
    if not doc:
        abort(404)

    appts = (
        db.session.query(Appointment)
        .filter_by(doctor_id=did)
        .order_by(Appointment.scheduled_at.desc())
        .limit(20)
        .all()
    )

    user = getattr(doc, "user", None)
    doctor = {
        "id": getattr(doc, "id", None),
        "username": (getattr(user, "username", None) if user else None),
        "email": (getattr(user, "email", None) if user else None),
        "specialization": getattr(doc, "specialization", None),
        "years_experience": getattr(doc, "years_experience", None),
        "phone": getattr(doc, "phone", None),
        "address": getattr(doc, "address", None),
        "created_at": getattr(doc, "created_at", None),
        "rating": getattr(doc, "rating", None),
    }
    return rt("admin_doctor_detail.html", doctor=doctor, appointments=appts)


@bp.route("/admin/schedules")
@login_required
@roles_required("admin")
def admin_schedules():
    q = (request.args.get("q") or "").strip()
    query = db.session.query(Doctor).join(User, Doctor.user_id == User.id)
    if q:
        like = f"%{q}%"
        query = query.filter((User.username.ilike(like)) | (Doctor.specialization.ilike(like)))
    rows = query.order_by(User.username.asc()).all()
    return rt("admin_schedules.html", rows=rows, q=q)


@bp.route("/admin/appointments/<int:aid>")
@login_required
@roles_required("admin")
def admin_appointment_detail(aid: int):
    appt = db.session.get(Appointment, aid)
    if not appt:
        abort(404)

    try:
        doctor = db.session.get(Doctor, appt.doctor_id) if getattr(appt, "doctor_id", None) else None
    except Exception:
        doctor = None
    try:
        patient = db.session.get(Patient, appt.patient_id) if getattr(appt, "patient_id", None) else None
    except Exception:
        patient = None

    extras = {}
    for fld in ("reason", "notes"):
        try:
            val = getattr(appt, fld, None)
            if val:
                extras[fld] = val
        except Exception:
            pass

    return rt(
        "admin_appointment_detail.html",
        appointment=appt,
        doctor=doctor,
        patient=patient,
        extras=extras,
    )


# -----------------------------------------------------------------------------
# Doctor-facing limited views (stable endpoints used by templates)
# -----------------------------------------------------------------------------
def _doc_can_see_patient(patient_id: int) -> bool:
    role = getattr(current_user, "role", None)
    if role == "admin":
        return True
    d = _cur_doctor()
    if not d:
        return False
    return (
        db.session.query(Appointment.id)
        .filter(Appointment.doctor_id == d.id, Appointment.patient_id == patient_id)
        .first()
        is not None
    )


def _doc_can_see_appt(appt: Appointment) -> bool:
    role = getattr(current_user, "role", None)
    if role == "admin":
        return True
    d = _cur_doctor()
    return bool(d and appt and appt.doctor_id == d.id)


# Single, robust endpoint USED BY TEMPLATES — renders directly
@bp.route("/doctor/patient/<int:patient_id>", endpoint="doctor_patient_profile")
@login_required
def doctor_patient_profile(patient_id: int):
    role = getattr(current_user, "role", None)
    if role not in ("doctor", "admin"):
        abort(403)
    if not _doc_can_see_patient(patient_id):
        abort(403)

    pat = db.session.get(Patient, patient_id)
    if not pat:
        abort(404)

    # ---- Recent prescriptions (ORM first) ----
    try:
        recent_prescriptions = (
            db.session.query(Prescription)
            .filter_by(patient_id=pat.id)
            .order_by(Prescription.created_at.desc())
            .limit(10)
            .all()
        )
    except Exception:
        recent_prescriptions = []

    # ---- Raw SQL fallback if needed (older data / missing created_at) ----
    if not recent_prescriptions:
        try:
            rows = db.session.execute(
                text(
                    """
                    SELECT id, doctor_id, patient_id, notes,
                           COALESCE(created_at, NOW()) AS created_at
                    FROM prescriptions
                    WHERE patient_id = :p
                    ORDER BY COALESCE(created_at, NOW()) DESC
                    LIMIT 10
                    """
                ),
                {"p": pat.id},
            ).mappings().all()

            class P:
                __slots__ = ("id", "doctor_id", "patient_id", "notes", "created_at")

                def __init__(self, r):
                    self.id = r["id"]
                    self.doctor_id = r.get("doctor_id")
                    self.patient_id = r.get("patient_id")
                    self.notes = r.get("notes")
                    self.created_at = r.get("created_at")

            recent_prescriptions = [P(r) for r in rows]
        except Exception:
            recent_prescriptions = []

    # ---- Optional patient files (if table exists) ----
    try:
        files = db.session.execute(
            text(
                """
                SELECT id, file_name, file_url, uploaded_at
                FROM patient_files
                WHERE patient_id=:p
                ORDER BY uploaded_at DESC
                """
            ),
            {"p": pat.id},
        ).fetchall()
    except Exception:
        files = []

    return rt(
        "doctor_patient_profile.html",
        patient=pat,
        recent_prescriptions=recent_prescriptions,
        files=files,
    )


# Backwards-compatible alias; old links to .../profile still work
@bp.route("/doctor/patient/<int:patient_id>/profile", endpoint="doctor_patient_profile_view")
@login_required
def doctor_patient_profile_view(patient_id: int):
    return doctor_patient_profile(patient_id)


# Primary endpoint name matches templates (doctor_appointment_detail)
@bp.route("/doctor/appointment/<int:appt_id>", endpoint="doctor_appointment_detail")
@login_required
def doctor_appointment_detail(appt_id: int):
    role = getattr(current_user, "role", None)
    if role not in ("doctor", "admin"):
        abort(403)

    appt = db.session.get(Appointment, appt_id)
    if not appt:
        abort(404)
    if not _doc_can_see_appt(appt):
        abort(403)

    try:
        recent_prescriptions = (
            db.session.query(Prescription)
            .filter_by(patient_id=appt.patient_id)
            .order_by(Prescription.created_at.desc())
            .limit(5)
            .all()
        )
    except Exception:
        recent_prescriptions = []

    return rt(
        "doctor_appointment_detail.html",
        appt=appt,
        patient=appt.patient,
        recent_prescriptions=recent_prescriptions,
    )


# Back-compat alias with different URL path
@bp.route("/doctor/appointment/<int:appt_id>/view", endpoint="doctor_appointment_detail_view")
@login_required
def doctor_appointment_detail_view(appt_id: int):
    return doctor_appointment_detail(appt_id)
