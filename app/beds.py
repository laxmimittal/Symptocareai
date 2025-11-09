# symptocare/app/beds.py
from flask import render_template, request, redirect, url_for, flash, abort, jsonify, current_app
from flask_login import login_required, current_user
from sqlalchemy import text
from datetime import datetime
from . import db
from .utils import roles_required
from .hospital import bp  # re-use your already-registered "hospital" blueprint
from .models import Patient, Doctor, BedRequest, User

def _cur_doctor():
    try:
        return db.session.query(Doctor).filter_by(user_id=current_user.id).first()
    except Exception:
        return None

def _cur_patient():
    try:
        return db.session.query(Patient).filter_by(user_id=current_user.id).first()
    except Exception:
        return None

# ---------------------------
# Wards & Beds (overview + live-ish refresh, color-coded)
# ---------------------------
@bp.route("/beds")
@login_required
def beds_page():
    # Ward summary (General / ICU / Ventilator / Private)
    wards = []
    try:
        wards = db.session.execute(text("""
            SELECT w.id, w.name, w.ward_type, w.total_beds,
                   COALESCE(SUM(CASE WHEN b.status='occupied' THEN 1 ELSE 0 END),0) AS occupied
            FROM wards w
            LEFT JOIN beds b ON b.ward_id = w.id
            GROUP BY w.id, w.name, w.ward_type, w.total_beds
            ORDER BY FIELD(w.ward_type,'ICU','Ventilator','Private','General'), w.name
        """)).fetchall()
    except Exception:
        wards = []

    beds_by_ward = {}
    try:
        rows = db.session.execute(text("""
            SELECT b.id, b.ward_id, b.bed_no, b.status, b.patient_id,
                   p.id AS pid, u.username AS patient_name
            FROM beds b
            LEFT JOIN patients p ON p.id = b.patient_id
            LEFT JOIN users u ON u.id = p.user_id
            ORDER BY b.ward_id, LPAD(b.bed_no,5,'0')
        """)).fetchall()
        for r in rows:
            beds_by_ward.setdefault(r.ward_id, []).append(r)
    except Exception:
        beds_by_ward = {}

    return render_template("beds_page.html", wards=wards, beds_by_ward=beds_by_ward)

@bp.route("/beds/data")
@login_required
def beds_data():
    try:
        rows = db.session.execute(text("SELECT id, ward_id, bed_no, status, patient_id FROM beds")).fetchall()
        return jsonify({"ok": True, "beds": [dict(r._mapping) for r in rows]})
    except Exception as e:
        current_app.logger.exception("beds_data error")
        return jsonify({"ok": False, "error": str(e)}), 500

@bp.route("/beds/allocate", methods=["POST"])
@login_required
def allocate_bed():
    bed_id = request.form.get("bed_id", type=int)
    patient_id = request.form.get("patient_id", type=int)
    if not (bed_id and patient_id):
        abort(400)
    if getattr(current_user, "role", None) not in ("doctor", "admin"):
        abort(403)
    try:
        b = db.session.execute(text("SELECT status FROM beds WHERE id=:id"), {"id": bed_id}).fetchone()
        if not b or (b.status and b.status.lower() == "occupied"):
            flash("Bed is not available.", "warning")
            return redirect(url_for("hospital.beds_page"))
        db.session.execute(text("UPDATE beds SET status='occupied', patient_id=:pid WHERE id=:bid"),
                           {"pid": patient_id, "bid": bed_id})
        db.session.commit()
        flash("Bed allocated successfully.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Failed to allocate bed: {e}", "danger")
    return redirect(url_for("hospital.beds_page"))

@bp.route("/beds/release", methods=["POST"])
@login_required
def release_bed():
    bed_id = request.form.get("bed_id", type=int)
    if not bed_id:
        abort(400)
    if getattr(current_user, "role", None) not in ("doctor", "admin"):
        abort(403)
    try:
        db.session.execute(text("UPDATE beds SET status='available', patient_id=NULL WHERE id=:bid"),
                           {"bid": bed_id})
        db.session.commit()
        flash("Bed released.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Failed to release bed: {e}", "danger")
    return redirect(url_for("hospital.beds_page"))

# ---------------------------
# Doctor: Request Bed (button on doctor dashboard goes here)
# ---------------------------
@bp.route("/doctor/bed/request", methods=["GET", "POST"])
@login_required
@roles_required("doctor")
def doctor_request_bed_board():
    """Page shows a patient selector + categorized bed board; form POST creates a BedRequest."""
    doc = _cur_doctor()
    # Patients list (doctor picks the patient they’re requesting for)
    patients = db.session.execute(text("""
        SELECT p.id, u.username AS name
        FROM patients p JOIN users u ON u.id = p.user_id
        ORDER BY u.username
    """)).fetchall()

    if request.method == "POST":
        patient_id = request.form.get("patient_id", type=int)
        ward_type = request.form.get("ward_type", "General")
        reason = request.form.get("reason", "")
        if not patient_id:
            flash("Please select a patient.", "warning")
            return redirect(url_for("hospital.doctor_request_bed_board"))
        try:
            db.session.add(BedRequest(
                doctor_id=doc.id,
                patient_id=patient_id,
                reason=f"{ward_type}: {reason}".strip(),
                status="pending"
            ))
            db.session.commit()
            flash("Bed request submitted.", "success")
            return redirect(url_for("hospital.doctor_bed_requests"))
        except Exception as e:
            db.session.rollback()
            flash(f"Failed to submit request: {e}", "danger")

    # Needed to render the board (read-only; request is not an allocation)
    wards = db.session.execute(text("""
        SELECT w.id, w.name, w.ward_type, w.total_beds,
               COALESCE(SUM(CASE WHEN b.status='occupied' THEN 1 ELSE 0 END),0) AS occupied
        FROM wards w
        LEFT JOIN beds b ON b.ward_id = w.id
        GROUP BY w.id, w.name, w.ward_type, w.total_beds
        ORDER BY FIELD(w.ward_type,'ICU','Ventilator','Private','General'), w.name
    """)).fetchall()
    beds_by_ward = {}
    rows = db.session.execute(text("""
        SELECT b.id, b.ward_id, b.bed_no, b.status FROM beds b
        ORDER BY b.ward_id, LPAD(b.bed_no,5,'0')
    """)).fetchall()
    for r in rows:
        beds_by_ward.setdefault(r.ward_id, []).append(r)

    return render_template("request_bed.html", patients=patients, wards=wards, beds_by_ward=beds_by_ward)

@bp.route("/doctor/bed/requests")
@login_required
@roles_required("doctor")
def doctor_bed_requests():
    rows = (db.session.query(BedRequest, Patient, User)
            .join(Patient, BedRequest.patient_id == Patient.id)
            .join(User, Patient.user_id == User.id)
            .filter(BedRequest.doctor_id == _cur_doctor().id)
            .order_by(BedRequest.created_at.desc())
            .all())
    class Row: pass
    data = []
    for br, p, u in rows:
        r = Row(); r.id=br.id; r.patient_name=u.username; r.reason=br.reason
        r.status=br.status; r.created_at=br.created_at
        data.append(r)
    return render_template("doctor_bed_requests.html", requests=data)

@bp.route("/doctor/bed/requests/<int:req_id>/cancel", methods=["POST"])
@login_required
@roles_required("doctor")
def doctor_cancel_bed_request(req_id):
    br = db.session.query(BedRequest).filter_by(id=req_id, doctor_id=_cur_doctor().id).first()
    if not br:
        abort(404)
    try:
        if br.status == "pending":
            br.status = "rejected"
            db.session.commit()
            flash("Request cancelled.", "success")
        else:
            flash("Only pending requests can be cancelled.", "warning")
    except Exception as e:
        db.session.rollback()
        flash(f"Failed to cancel request: {e}", "danger")
    return redirect(url_for("hospital.doctor_bed_requests"))

# ---------------------------
# Patient: My Bed (button under Upcoming Appointments)
# ---------------------------
@bp.route("/patient/bed")
@login_required
@roles_required("patient")
def patient_bed():
    pat = _cur_patient()
    assigned_bed = None
    if pat:
        assigned_bed = db.session.execute(text("""
            SELECT b.id, b.bed_no, b.status, w.name AS ward_name, w.ward_type
            FROM beds b JOIN wards w ON w.id = b.ward_id
            WHERE b.patient_id = :pid AND b.status='occupied' LIMIT 1
        """), {"pid": pat.id}).fetchone()
    return render_template("patient_bed.html", assigned_bed=assigned_bed)
