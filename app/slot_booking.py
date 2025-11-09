# app/slot_booking.py
from __future__ import annotations
from datetime import datetime, date
from flask import Blueprint, request, jsonify, abort
from flask_login import login_required, current_user
from app import db
from app.models import Doctor, Appointment
from app.services.slot_service import generate_slots  # your existing generator

slot_booking = Blueprint("slot_booking", __name__, url_prefix="/appointments")


def _parse_date(s: str) -> date:
    return datetime.strptime(s, "%Y-%m-%d").date()


def _parse_time_str(s: str) -> str:
    # Expect "HH:MM"
    datetime.strptime(s, "%H:%M")
    return s


def _hhmm_to_min(hhmm: str) -> int:
    hhmm = hhmm.strip()
    # Accept "HH:MM" or "HH:MM:SS"
    try:
        t = datetime.strptime(hhmm, "%H:%M").time()
    except ValueError:
        t = datetime.strptime(hhmm, "%H:%M:%S").time()
    return t.hour * 60 + t.minute


def _extract_start_hhmm(slot) -> str | None:
    """
    Normalizes various possible slot formats to 'HH:MM'.
    Supported:
      - dict with 'start' / 'start_time' / 'time' / 't'
      - plain string 'HH:MM' or 'HH:MM:SS'
    """
    raw = None
    if isinstance(slot, dict):
        for k in ("start", "start_time", "time", "t"):
            if k in slot and slot[k]:
                raw = str(slot[k]).strip()
                break
    elif isinstance(slot, str):
        raw = slot.strip()

    if not raw:
        return None

    # If a datetime string was returned (rare), trim to time part
    if " " in raw and ":" in raw:
        raw = raw.split()[-1]  # take trailing time part

    # Normalize to HH:MM
    try:
        dt = datetime.strptime(raw, "%H:%M")
        return dt.strftime("%H:%M")
    except ValueError:
        try:
            dt = datetime.strptime(raw, "%H:%M:%S")
            return dt.strftime("%H:%M")
        except ValueError:
            return None


def _slot_is_open(slot) -> bool:
    """
    Determine whether a slot is available.
    If keys are missing, choose permissive defaults (open with 1 remaining).
    """
    status = ""
    remaining = 1
    if isinstance(slot, dict):
        status = str(slot.get("status", "") or "").lower().strip()
        try:
            remaining = int(slot.get("remaining", 1))
        except Exception:
            remaining = 1

    # Consider these as "not open"
    closed_keywords = {"closed", "block", "blocked", "break", "exception", "full", "busy"}
    if any(kw in status for kw in closed_keywords):
        return False
    if remaining <= 0:
        return False
    return True


@login_required
@slot_booking.get("/available-doctors")
def available_doctors():
    """
    Returns doctors who:
      - Match specialization (contains, case-insensitive) if provided
      - Have an OPEN slot with remaining capacity at or AFTER the requested time for that date
    Response: { doctors: [ { id, name, specialization } ] }
    """
    spec = (request.args.get("specialization") or "").strip()
    date_str = request.args.get("date")
    time_str = request.args.get("time")

    if not date_str or not time_str:
        abort(400, description="date and time are required")

    try:
        day = _parse_date(date_str)
        start_hhmm = _parse_time_str(time_str)  # validates format
    except Exception:
        abort(400, description="Invalid date or time format")

    selected_min = _hhmm_to_min(start_hhmm)

    # Query doctors (filter by specialization if provided; contains/ILIKE)
    q = Doctor.query
    if spec:
        q = q.filter(Doctor.specialization.ilike(f"%{spec}%"))
    docs = q.order_by(Doctor.id.asc()).all()

    results = []
    for d in docs:
        try:
            slots = generate_slots(d.id, day) or []
        except Exception:
            slots = []

        # Normalize and search
        found = False
        for s in slots:
            if not _slot_is_open(s):
                continue
            hhmm = _extract_start_hhmm(s)
            if not hhmm:
                continue
            if _hhmm_to_min(hhmm) >= selected_min:
                found = True
                break

        if found:
            name = d.user.username if d.user and d.user.username else f"Doctor #{d.id}"
            results.append({
                "id": d.id,
                "name": name,
                "specialization": d.specialization or ""
            })

    return jsonify({"doctors": results})


@login_required
@slot_booking.post("/book")
def book_slot():
    """
    Body: { doctor_id, date: 'YYYY-MM-DD', start: 'HH:MM', reason: optional }
    Books the exact slot if it exists; otherwise snaps forward to the next open slot
    at/after the requested time (same date). Returns 409 if none available.
    """
    from app.models import Patient  # local import to avoid circulars

    data = request.get_json(silent=True) or {}
    doctor_id = int(data.get("doctor_id") or 0)
    date_str = data.get("date")
    start = data.get("start")
    reason = (data.get("reason") or "").strip()

    if not (doctor_id and date_str and start):
        abort(400, description="doctor_id, date and start are required")

    try:
        day = _parse_date(date_str)
        _parse_time_str(start)
    except Exception:
        abort(400, description="Invalid date/time")

    # Ensure patient exists for current user
    pat = Patient.query.filter_by(user_id=current_user.id).first()
    if not pat:
        abort(403, description="Only patients can book appointments")

    selected_min = _hhmm_to_min(start)
    try:
        slots = generate_slots(doctor_id, day) or []
    except Exception:
        slots = []

    # Gather open slots with normalized HH:MM
    norm_open = []
    for s in slots:
        if not _slot_is_open(s):
            continue
        hhmm = _extract_start_hhmm(s)
        if not hhmm:
            continue
        norm_open.append(hhmm)

    if not norm_open:
        abort(409, description="No available slots for this day")

    # Prefer exact start, else the nearest forward
    exact = [t for t in norm_open if t == start]
    chosen = exact[0] if exact else None
    if not chosen:
        forward = sorted([t for t in norm_open if _hhmm_to_min(t) >= selected_min], key=_hhmm_to_min)
        if forward:
            chosen = forward[0]

    if not chosen:
        abort(409, description="No available slot at or after the selected time")

    dt = datetime.strptime(f"{date_str} {chosen}", "%Y-%m-%d %H:%M")

    appt = Appointment(
        patient_id=pat.id,
        doctor_id=doctor_id,
        scheduled_at=dt,
        status="pending",  # doctor approval flow unchanged
        reason=reason or None,
    )
    db.session.add(appt)
    db.session.commit()

    return jsonify({
        "appointment_id": appt.id,
        "scheduled_at": appt.scheduled_at.strftime("%Y-%m-%d %H:%M"),
        "status": appt.status
    }), 201
