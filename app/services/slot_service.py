# app/services/slot_service.py
from __future__ import annotations
from datetime import datetime, date, time, timedelta
from typing import List, Tuple, Dict
from flask import current_app
from sqlalchemy import func, and_
from .. import db
from ..models import (
    DoctorAvailability, DoctorBreak, DoctorException,
    AppointmentSlotLock, APPT_ACTIVE_STATUSES,
    Appointment, Doctor, Patient
)

# ---------- Config with safe defaults ----------
def cfg(name: str, default):
    return getattr(current_app.config, name, default)

# Defaults if not provided:
# APPT_DEFAULT_SLOT_MINUTES = 15
# APPT_DEFAULT_SLOT_BUFFER_MINUTES = 0
# APPT_DEFAULT_SLOT_CAPACITY = 1
# APPT_LEAD_MINUTES = 30
# APPT_LOCK_TTL_SECONDS = 120

# ---------- Time helpers ----------
def to_minutes(t: time) -> int:
    return t.hour * 60 + t.minute

def to_time(m: int) -> time:
    return time(hour=m // 60, minute=m % 60)

def window_minus_breaks(win_start: time, win_end: time, breaks: List[Tuple[time, time]]) -> List[Tuple[time, time]]:
    segs: List[Tuple[int,int]] = [(to_minutes(win_start), to_minutes(win_end))]
    for b_start, b_end in breaks:
        b1, b2 = to_minutes(b_start), to_minutes(b_end)
        next_segs: List[Tuple[int,int]] = []
        for s1, s2 in segs:
            if b2 <= s1 or b1 >= s2:
                next_segs.append((s1, s2))
            else:
                if b1 > s1:
                    next_segs.append((s1, b1))
                if b2 < s2:
                    next_segs.append((b2, s2))
        segs = next_segs
    return [(to_time(a), to_time(b)) for a, b in segs if b > a]

def iter_slots(win_start: time, win_end: time, slot_min: int, buffer_min: int) -> List[Tuple[time, time]]:
    slots: List[Tuple[time, time]] = []
    step = slot_min + max(0, buffer_min)
    cur = to_minutes(win_start)
    end = to_minutes(win_end)
    while cur + slot_min <= end:
        s, e = cur, cur + slot_min
        slots.append((to_time(s), to_time(e)))
        cur += step
    return slots

# ---------- Core: generate all slots for a doctor/date ----------
def generate_slots(doctor_id: int, for_date: date) -> List[Dict]:
    now = datetime.utcnow()
    lead_min = cfg("APPT_LEAD_MINUTES", 30)
    default_slot = cfg("APPT_DEFAULT_SLOT_MINUTES", 15)
    default_buffer = cfg("APPT_DEFAULT_SLOT_BUFFER_MINUTES", 0)
    default_capacity = cfg("APPT_DEFAULT_SLOT_CAPACITY", 1)

    weekday = for_date.weekday()

    # Exceptions first
    ex = DoctorException.query.filter_by(doctor_id=doctor_id, date=for_date).first()
    if ex and ex.is_closed:
        return []
    if ex and ex.custom_start and ex.custom_end:
        base_windows = [(ex.custom_start, ex.custom_end)]
        avs = []
    else:
        avs = (DoctorAvailability.query
               .filter_by(doctor_id=doctor_id, weekday=weekday)
               .order_by(DoctorAvailability.start_time.asc())
               .all())
        base_windows = [(av.start_time, av.end_time) for av in avs]

    if not base_windows:
        return []

    brks = (DoctorBreak.query
            .filter_by(doctor_id=doctor_id, weekday=weekday)
            .order_by(DoctorBreak.break_start.asc())
            .all())
    breaks = [(b.break_start, b.break_end) for b in brks]

    slot_min = avs[0].slot_duration_min if (avs and avs[0].slot_duration_min) else default_slot
    buffer_min = avs[0].buffer_min if (avs and avs[0].buffer_min is not None) else default_buffer
    capacity = avs[0].max_per_slot if (avs and avs[0].max_per_slot) else default_capacity

    effective: List[Tuple[time, time]] = []
    for w_start, w_end in base_windows:
        effective.extend(window_minus_breaks(w_start, w_end, breaks))

    # Appointment counts by start time (using scheduled_at)
    appt_counts = (
        db.session.query(func.time(Appointment.scheduled_at), func.count(Appointment.id))
        .filter(
            Appointment.doctor_id == doctor_id,
            func.date(Appointment.scheduled_at) == for_date,
            Appointment.status.in_(APPT_ACTIVE_STATUSES),
        )
        .group_by(func.time(Appointment.scheduled_at))
        .all()
    )
    count_map = {st: cnt for (st, cnt) in appt_counts}

    # Clear expired locks, then count active locks
    nowdt = datetime.utcnow()
    AppointmentSlotLock.query.filter(AppointmentSlotLock.expires_at < nowdt).delete(synchronize_session=False)
    db.session.commit()
    lock_counts = (
        db.session.query(AppointmentSlotLock.start_time, func.count(AppointmentSlotLock.id))
        .filter(
            AppointmentSlotLock.doctor_id == doctor_id,
            AppointmentSlotLock.date == for_date,
            AppointmentSlotLock.expires_at >= nowdt,
        )
        .group_by(AppointmentSlotLock.start_time)
        .all()
    )
    lock_map = {st: cnt for (st, cnt) in lock_counts}

    # Build slots
    slots: List[Dict] = []
    for w_start, w_end in effective:
        for s_start, s_end in iter_slots(w_start, w_end, slot_min, buffer_min):
            slot_dt = datetime.combine(for_date, s_start)
            if slot_dt <= now + timedelta(minutes=lead_min):
                slots.append({"start": s_start.strftime("%H:%M"), "end": s_end.strftime("%H:%M"),
                              "status": "past", "remaining": 0})
                continue
            booked = count_map.get(s_start, 0)
            locked = lock_map.get(s_start, 0)
            remaining = max(0, capacity - booked - locked)
            slots.append({
                "start": s_start.strftime("%H:%M"),
                "end": s_end.strftime("%H:%M"),
                "status": "available" if remaining > 0 else "full",
                "remaining": remaining
            })
    return slots

# ---------- Available doctors for a specialization/department ----------
def doctors_available_on(specialization: str | None, department_id: int | None,
                         the_date: date, at_time: time | None) -> List[Doctor]:
    """
    Returns doctors who are available on the date (and optional time)
    considering availability - breaks +/- exceptions, and capacity.
    Works with either specialization string or department_id.
    """
    q = Doctor.query
    if specialization:
        # tolerate various field names; default to attribute if exists
        if hasattr(Doctor, "specialization"):
            q = q.filter(Doctor.specialization == specialization)
    if department_id:
        if hasattr(Doctor, "department_id"):
            q = q.filter(Doctor.department_id == department_id)

    docs = q.all()
    out: List[Doctor] = []

    for d in docs:
        slots = generate_slots(d.id, the_date)
        if at_time is None:
            # any available slot that day qualifies
            if any(s["status"] == "available" for s in slots):
                out.append(d)
        else:
            hhmm = at_time.strftime("%H:%M")
            if any(s["status"] == "available" and s["start"] == hhmm for s in slots):
                out.append(d)

    return out

# ---------- Locks & Booking ----------
def create_slot_lock(doctor_id: int, for_date: date, start_time: time, patient_id: int | None):
    ttl = cfg("APPT_LOCK_TTL_SECONDS", 120)
    AppointmentSlotLock.query.filter(AppointmentSlotLock.expires_at < datetime.utcnow()).delete(synchronize_session=False)
    lock = AppointmentSlotLock(
        doctor_id=doctor_id,
        date=for_date,
        start_time=start_time,
        patient_id=patient_id,
        expires_at=datetime.utcnow() + timedelta(seconds=ttl),
    )
    db.session.add(lock)
    db.session.commit()
    return lock

def book_appointment(doctor_id: int, patient_id: int, for_date: date, start_time: time,
                     duration_min: int | None = None, reason: str | None = None) -> Appointment:
    default_slot = cfg("APPT_DEFAULT_SLOT_MINUTES", 15)
    duration = duration_min or default_slot
    start_dt = datetime.combine(for_date, start_time)

    # determine capacity
    weekday = for_date.weekday()
    av = (DoctorAvailability.query
          .filter_by(doctor_id=doctor_id, weekday=weekday)
          .order_by(DoctorAvailability.start_time.asc())
          .first())
    capacity = av.max_per_slot if (av and av.max_per_slot) else cfg("APPT_DEFAULT_SLOT_CAPACITY", 1)

    active_appts = db.session.query(func.count(Appointment.id)).filter(
        Appointment.doctor_id == doctor_id,
        func.date(Appointment.scheduled_at) == for_date,
        func.time(Appointment.scheduled_at) == start_time,
        Appointment.status.in_(APPT_ACTIVE_STATUSES),
    ).scalar() or 0

    active_locks = db.session.query(func.count(AppointmentSlotLock.id)).filter(
        AppointmentSlotLock.doctor_id == doctor_id,
        AppointmentSlotLock.date == for_date,
        AppointmentSlotLock.start_time == start_time,
        AppointmentSlotLock.expires_at >= datetime.utcnow(),
    ).scalar() or 0

    if active_appts + active_locks >= capacity:
        raise ValueError("This slot is no longer available.")

    appt = Appointment(
        doctor_id=doctor_id,
        patient_id=patient_id,
        scheduled_at=start_dt,
        status="requested",
        reason=reason or None,
    )
    db.session.add(appt)
    db.session.commit()
    return appt
