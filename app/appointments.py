# app/appointments.py
from flask import Blueprint, request, jsonify
from flask_login import login_required, current_user
from datetime import datetime
from .extensions import db
from .models import Appointment, Patient

appointments = Blueprint("appointments", __name__, url_prefix="/appointments")

@appointments.route("/book", methods=["POST"])
@login_required
def book_appointment():
    """
    Expected JSON:
    {
      "doctor_id": <int>,
      "date": "YYYY-MM-DD",
      "start": "HH:MM",
      "reason": "optional string"
    }
    """
    data = request.get_json(force=True, silent=True) or {}
    try:
        doctor_id = int(data.get("doctor_id"))
        date_s = (data.get("date") or "").strip()
        time_s = (data.get("start") or "").strip()
        reason = (data.get("reason") or "").strip() or None
        dt = datetime.strptime(f"{date_s} {time_s}", "%Y-%m-%d %H:%M")
    except Exception:
        return jsonify({"error": "Invalid payload"}), 400

    pat = db.session.query(Patient).filter_by(user_id=current_user.id).first()
    if not pat:
        return jsonify({"error": "Patient profile not found"}), 400

    appt = Appointment(
        patient_id=pat.id,
        doctor_id=doctor_id,
        scheduled_at=dt,
        status="pending",
        reason=reason
    )
    db.session.add(appt)
    db.session.commit()

    return jsonify({"appointment_id": appt.id, "scheduled_at": appt.scheduled_at.strftime("%Y-%m-%d %H:%M")}), 201
