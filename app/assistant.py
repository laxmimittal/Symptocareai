# app/assistant.py
from __future__ import annotations
from datetime import datetime
import json
import re
from typing import Optional, Dict, Any, List

from flask import Blueprint, request, jsonify, current_app, url_for
from flask_login import login_required, current_user
from sqlalchemy import text as sql_text

from . import db
from .models import User, Patient, Doctor, Appointment, Prescription, Bill

# Public blueprint names used by your factory
bp = Blueprint("assistant", __name__, url_prefix="/assistant")
assistant = bp  # backward compatibility

# ------------------------------------------------------------
# Simple per-user pending state (in-memory)
# ------------------------------------------------------------
PENDING: Dict[int, Dict[str, Any]] = {}

# ----------------------- helpers ----------------------------
def _cur_patient() -> Optional[Patient]:
    try:
        return db.session.query(Patient).filter_by(user_id=current_user.id).first()
    except Exception:
        return None

# map symptoms/phrases → specialties
_SPECIALTY_ALIASES = {
    "cardio": ["cardio", "cardiologist", "cardiology", "heart", "chest pain", "chestpain"],
    "general": ["general", "gp", "physician", "fever", "temperature", "flu", "cold"],
    "ent": ["ent", "ear", "nose", "throat", "sore throat"],
    "neurology": ["neuro", "neurolog", "brain", "headache", "migraine"],
    "pediatrics": ["pediatric", "child", "kid", "kids"],
}

def _normalize_specialty_hint(text: str) -> Optional[str]:
    t = (text or "").lower()
    for key, toks in _SPECIALTY_ALIASES.items():
        if any(tok in t for tok in toks):
            return key
    for key in _SPECIALTY_ALIASES.keys():
        if key in t:
            return key
    return None

def _find_doctors_by_specialty(text_or_hint: str) -> List[Doctor]:
    hint = _normalize_specialty_hint(text_or_hint) or (text_or_hint or "").lower()
    try:
        q = db.session.query(Doctor).join(User, Doctor.user_id == User.id)
        if hint and hint not in ("any", "all"):
            q = q.filter(Doctor.specialization.ilike(f"%{hint}%"))
        return q.order_by(User.username.asc()).limit(200).all()
    except Exception:
        # fallback raw SQL (best-effort)
        try:
            rows = db.session.execute(
                sql_text(
                    "SELECT d.id, d.specialization, d.years_experience, u.username "
                    "FROM doctors d JOIN users u ON u.id=d.user_id "
                    "WHERE d.specialization LIKE :s ORDER BY u.username LIMIT 200"
                ),
                {"s": f"%{hint}%"},
            ).fetchall()
            docs = []
            for r in rows:
                class D: pass
                d = D()
                d.id = r[0]
                d.specialization = r[1]
                d.years_experience = r[2]
                class U: pass
                u = U()
                u.username = r[3]
                d.user = u
                docs.append(d)
            return docs
        except Exception:
            return []

def _format_doc_items(docs: List[Doctor]) -> List[Dict[str, Any]]:
    items = []
    for d in docs:
        u = getattr(d, "user", None)
        items.append(
            {
                "id": getattr(d, "id", None),
                "name": getattr(u, "username", None) if u else None,
                "specialization": getattr(d, "specialization", None) or "—",
                "years_experience": getattr(d, "years_experience", None),
            }
        )
    return items

# ------------------- intent detection -----------------------
def _intent_rule(text: str) -> Optional[str]:
    t = (text or "").strip().lower()
    if not t:
        return "greeting"

    if re.search(r"\b(hi|hello|hey)\b", t):
        return "greeting"
    if re.search(r"\b(help|what can you do|commands)\b", t):
        return "help"

    if re.search(r"\b(chest ?pain|fever|headache|migraine|cough|sore throat)\b", t):
        return "symptom_triage"

    if re.search(r"\b(book|schedule).*(appointment|doctor|dr)\b", t):
        return "book_appointment"
    if re.search(r"\b(show|list).*(cardio|general|ent|neuro|neurology|pediatric|doctor|doctors|physician|physicians)\b", t):
        return "list_doctors_by_specialty"
    if re.search(r"\b(availability|available|slots|when)\b", t):
        return "show_availability"

    if re.search(r"\b(reschedul|move|change).*(appointment|appt)\b", t):
        return "reschedule_appointment"
    if re.search(r"\b(cancel).*(appointment|appt)\b", t):
        return "cancel_appointment"

    if re.search(r"\b(unpaid|pending).*(bill|bills|dues)\b", t) or "my unpaid bills" in t:
        return "my_unpaid_bills"
    if re.search(r"\b(explain|what is|what does).*(prescription|medication|medicine)\b", t):
        return "explain_prescription"

    # admin/manager intents
    if re.search(r"\b(show|list|give me).*(list of )?doctors\b", t):
        return "admin_list_doctors"
    if re.search(r"\b(show|list|give me).*(all )?patients\b", t):
        return "admin_list_patients"
    if re.search(r"\b(patients|list patients|patients treated|patients of)\b", t):
        return "admin_patients_by_doctor"
    if re.search(r"\b(low stock|low in stock|running out|stock low|reorder)\b", t) or re.search(r"\b(medicine|medicines).*(low|short)\b", t):
        return "admin_low_stock_medicines"
    if re.search(r"\b(bed|beds|ward|wards).*(status|available|occupied|vacant)\b", t) or re.search(r"\b(beds|wards)\b", t):
        return "admin_beds_status"
    if re.search(r"\b(pending dues|pending payments|patients with pending|patients.*dues|who has pending)\b", t) or re.search(r"\b(pending|unpaid).*(dues|bills|payments)\b", t):
        return "admin_patients_pending_dues"

    if re.search(r"\b(thanks|bye|goodbye)\b", t):
        return "goodbye"

    if t in ("yes", "confirm", "ok", "okay", "sure", "y", "yup"):
        return "confirm"

    if re.fullmatch(r"\d{1,6}", t) or re.search(r"\b(select|choose)\s+\d{1,6}\b", t):
        return "raw_doctor_choice"

    return None

_BOOK_PAT = re.compile(r"(?:book|schedule).*(?:doctor|dr)?\s*\.?\s*(\d+)", re.I)
_AVAIL_PAT = re.compile(r"(?:availability|available|slots).*(?:doctor|dr)?\s*\.?\s*(\d+)", re.I)

# -------- date parsing helpers (accept many forms) ----------
_ISO_DT = re.compile(
    r"(?P<y>\d{4})[-/](?P<m>\d{2})[-/](?P<d>\d{2})(?:[ T](?P<h>\d{2}):(?P<min>\d{2}))?"
)
_DDMMYYYY = re.compile(
    r"(?P<d>\d{2})[-/](?P<m>\d{2})[-/](?P<y>\d{4})(?:[ T](?P<h>\d{2}):(?P<min>\d{2}))?"
)

def _parse_dt_from_text(text: str) -> Optional[datetime]:
    """
    Accept:
      - 2025-11-11
      - 2025-11-11 09:22
      - 10-11-2025
      - 10-11-2025 09:22
      - yes (preferred 2025-11-10 09:22)
    Default time if not provided: 09:15
    """
    t = (text or "").strip()

    # pull out "(preferred YYYY-MM-DD HH:MM)" if present
    pref = re.search(r"preferred[^0-9]*(\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2})?)", t, re.I)
    if pref:
        t = pref.group(1)

    m = _ISO_DT.search(t)
    if m:
        y, mo, d = int(m.group("y")), int(m.group("m")), int(m.group("d"))
        hh = int(m.group("h") or 9)
        mm = int(m.group("min") or 15)
        try:
            return datetime(y, mo, d, hh, mm)
        except Exception:
            return None

    m = _DDMMYYYY.search(t)
    if m:
        d, mo, y = int(m.group("d")), int(m.group("m")), int(m.group("y"))
        hh = int(m.group("h") or 9)
        mm = int(m.group("min") or 15)
        try:
            return datetime(y, mo, d, hh, mm)
        except Exception:
            return None

    return None

# ---------------------- handlers ----------------------------
def h_greeting():
    return {"intent": "greeting", "reply": "Hi there 👋 — How can I help you today?"}

def h_help():
    return {
        "intent": "help",
        "reply": (
            "I can help with:\n"
            "• Triage symptoms (e.g. 'I have chest pain')\n"
            "• List doctors (e.g. 'show cardiologists')\n"
            "• Show availability (e.g. 'show availability doctor 5')\n"
            "• Book / reschedule / cancel appointments\n"
            "• Show your unpaid bills\n"
            "• Explain a prescription\n\n"
            "Admin: 'show me the list of doctors' (I'll ask for specialty), "
            "'show all patients', 'patients of doctor 12', 'low stock medicines', 'beds status' or 'patients with pending dues'."
        ),
    }

def h_symptom_triage(text: str):
    t = (text or "").lower()
    if "chest" in t or "heart" in t:
        spec, msg = "cardio", "That sounds like chest pain — I recommend a **cardiologist**. Shall I show some cardiologists?"
    elif "fever" in t or "temperature" in t:
        spec, msg = "general", "For fever, a **general physician** is a good start. Want me to list general physicians?"
    elif "headache" in t or "migraine" in t:
        spec, msg = "neurology", "For persistent headaches, consider **neurology**. Shall I list neurologists?"
    elif "sore throat" in t or "throat" in t:
        spec, msg = "ent", "Sore throat often needs **ENT**. Shall I list ENT doctors?"
    else:
        spec, msg = "general", "I suggest starting with a **general physician**. Want me to list them?"

    PENDING[current_user.id] = {"type": "want_list", "specialty": spec, "created_at": datetime.utcnow()}
    return {"intent": "symptom_triage", "reply": msg, "action": {"type": "prompt_yes", "specialty": spec}}

def h_list_doctors(text: str, explicit: Optional[str] = None):
    hint = explicit or _normalize_specialty_hint(text) or text
    docs = _find_doctors_by_specialty(hint)
    if not docs:
        return {"intent": "list_doctors_by_specialty", "reply": "Sorry, I couldn't find doctors for that specialty."}

    items = _format_doc_items(docs)
    # remember we’re in choose flow
    PENDING[current_user.id] = {"type": "choose_doctor", "candidates": items, "created_at": datetime.utcnow()}

    lines = [f"Found {len(items)} doctor(s) for '{hint}':"]
    for it in items[:20]:
        yrs = f" • {it['years_experience']} yrs" if it.get("years_experience") is not None else ""
        lines.append(f"- {it['name']} (id:{it['id']}) — {it['specialization']}{yrs}")
    lines.append("Reply with the **doctor id** to choose one, or say 'book with doctor <id>'.")
    return {
        "intent": "list_doctors_by_specialty",
        "reply": "\n".join(lines),
        "action": {"type": "doctor_list", "doctors": items}
    }

def h_show_availability(text: str):
    m = _AVAIL_PAT.search(text or "") or re.search(r"(?:doctor|dr)?\s*\.?\s*(\d+)", text or "", re.I)
    if not m:
        return {"intent": "show_availability", "reply": "Please specify the doctor id. Example: 'show availability 18'."}
    did = int(m.group(1))
    try:
        api_url = url_for("availability.doctor_availability_api", doctor_id=did)
    except Exception:
        api_url = f"/availability/doctor/{did}"
    return {
        "intent": "show_availability",
        "reply": f"Availability for doctor #{did}: {api_url}",
        "action": {"type": "availability_link", "doctor_id": did, "url": api_url}
    }

def _resolve_doctor_display(did: int) -> str:
    """
    Prefer the display name the user saw in the choose-doctor list (e.g., 'Doctor50').
    Fallback to DB username.
    """
    pend = PENDING.get(current_user.id)
    if pend and pend.get("type") in ("choose_doctor", "book_select_date"):
        for it in pend.get("candidates", []):
            try:
                if int(it.get("id", -1)) == int(did):
                    return it.get("name") or f"doctor #{did}"
            except Exception:
                continue
        if "doctor_name" in pend:
            return pend["doctor_name"]
    # Fallback to DB
    doc = db.session.get(Doctor, did)
    if doc and getattr(doc, "user", None):
        return doc.user.username or f"doctor #{did}"
    return f"doctor #{did}"

def h_book(text: str, fallback_id: Optional[int] = None):
    m = _BOOK_PAT.search(text or "")
    did = int(m.group(1)) if m else (int(fallback_id) if fallback_id else None)

    if not did:
        pend = PENDING.get(current_user.id)
        if pend and pend.get("type") == "choose_doctor":
            return {"intent": "book_appointment", "reply": "Which doctor id should I book with? (Reply with the id or say 'book with doctor <id>')"}
        return {"intent": "book_appointment", "reply": "Please specify a doctor. Example: 'book with doctor 18' or first say 'show cardiologists'."}

    # If we just came from choose_doctor, capture the display name for consistent messaging
    disp = _resolve_doctor_display(did)
    PENDING[current_user.id] = {
        "type": "book_select_date",
        "doctor_id": did,
        "doctor_name": disp,
        "created_at": datetime.utcnow(),
        # carry candidates if any — helps _resolve_doctor_display during confirm
        "candidates": (PENDING.get(current_user.id, {}).get("candidates", []) if PENDING.get(current_user.id) else [])
    }
    return {
        "intent": "book_appointment",
        "reply": f"Great — let's book with **{disp}**. Please pick a date below and click Confirm.",
        "action": {"type": "booking_prompt", "calendar": True, "doctor_id": did}
    }

def h_confirm(text: str):
    pend = PENDING.get(current_user.id)
    if not pend:
        return {"intent": "confirm", "reply": "There’s nothing pending to confirm."}

    # Accept many date/time inputs
    dt = _parse_dt_from_text(text)

    if pend.get("type") == "book_select_date":
        did = int(pend["doctor_id"])
        disp = pend.get("doctor_name") or _resolve_doctor_display(did)

        if not dt:
            # User typed yes but no parseable date — prompt calendar again
            return {
                "intent": "confirm",
                "reply": f"Please select a date to book with **{disp}**.",
                "action": {"type": "booking_prompt", "calendar": True, "doctor_id": did}
            }

        pat = _cur_patient()
        if not pat:
            PENDING.pop(current_user.id, None)
            return {"intent": "confirm", "reply": "No patient profile found for your account."}

        try:
            appt = Appointment(
                patient_id=pat.id,
                doctor_id=did,
                scheduled_at=dt,
                status="pending",  # doctor will approve/reject
                reason="Requested via assistant",
            )
            db.session.add(appt)
            db.session.commit()

            # (Lightweight) notify doctor hook — replace this log with your real notifier
            current_app.logger.info(
                "Assistant: notify doctor_id=%s about appointment request id=%s for patient_id=%s at %s",
                did, appt.id, pat.id, dt.isoformat()
            )

            PENDING.pop(current_user.id, None)
            when = appt.scheduled_at.strftime("%d %b %Y, %I:%M %p")
            return {
                "intent": "confirm",
                "reply": (
                    f"📝 Booking request has been sent to **{disp}** for **{when}** "
                    f"(request id #{appt.id}). You'll be notified once the doctor approves or rejects."
                )
            }
        except Exception as e:
            db.session.rollback()
            return {"intent": "confirm", "reply": f"Failed to create appointment: {e}"}

    if pend.get("type") == "want_list":
        spec = pend.get("specialty") or "general"
        return h_list_doctors(spec, explicit=spec)

    if pend.get("type") == "reschedule":
        aid = pend.get("appointment_id")
        appt = db.session.get(Appointment, aid)
        if not appt:
            PENDING.pop(current_user.id, None)
            return {"intent": "reschedule_appointment", "reply": "Appointment not found."}
        try:
            appt.scheduled_at = datetime.utcnow()
            db.session.commit()
            PENDING.pop(current_user.id, None)
            return {"intent": "reschedule_appointment", "reply": f"Appointment #{aid} rescheduled to the next slot."}
        except Exception as e:
            db.session.rollback()
            return {"intent": "reschedule_appointment", "reply": f"Failed to reschedule: {e}"}

    return {"intent": "confirm", "reply": "Okay."}

def h_reschedule(text: str):
    m = re.search(r"appointment.*?(\d+)", text or "", flags=re.I)
    if not m:
        return {"intent": "reschedule_appointment", "reply": "Tell me which appointment id to reschedule. Example: 'reschedule appointment 12'."}
    aid = int(m.group(1))
    if not db.session.get(Appointment, aid):
        return {"intent": "reschedule_appointment", "reply": "Appointment not found."}
    PENDING[current_user.id] = {"type": "reschedule", "appointment_id": aid, "created_at": datetime.utcnow()}
    return {"intent": "reschedule_appointment", "reply": f"Reschedule appointment #{aid} to the next available time? Reply **'yes'** to confirm."}

def h_cancel(text: str):
    m = re.search(r"appointment.*?(\d+)", text or "", flags=re.I)
    if not m:
        return {"intent": "cancel_appointment", "reply": "Tell me which appointment id to cancel. Example: 'cancel appointment 12'."}
    aid = int(m.group(1))
    appt = db.session.get(Appointment, aid)
    if not appt:
        return {"intent": "cancel_appointment", "reply": "Appointment not found."}
    pat = _cur_patient()
    if pat and appt.patient_id != pat.id and getattr(current_user, "role", "") != "admin":
        return {"intent": "cancel_appointment", "reply": "You don't have permission to cancel that appointment."}
    try:
        appt.status = "cancelled"
        db.session.commit()
        return {"intent": "cancel_appointment", "reply": f"Appointment #{aid} cancelled."}
    except Exception as e:
        db.session.rollback()
        return {"intent": "cancel_appointment", "reply": f"Failed to cancel appointment: {e}"}

def h_unpaid_bills():
    pat = _cur_patient()
    if not pat:
        return {"intent": "my_unpaid_bills", "reply": "No patient profile found for your account."}
    try:
        bills = (
            db.session.query(Bill)
            .filter(Bill.patient_id == pat.id, Bill.status.in_(["pending", "unpaid"]))
            .order_by(Bill.id.desc())
            .all()
        )
        if not bills:
            return {"intent": "my_unpaid_bills", "reply": "You have no unpaid bills."}
        lines = ["Your unpaid bills:"]
        for b in bills:
            lines.append(f"- #{getattr(b,'id','?')}: {getattr(b,'amount',0.0):.2f} — {getattr(b,'status','')}")
        return {"intent": "my_unpaid_bills", "reply": "\n".join(lines)}
    except Exception as e:
        return {"intent": "my_unpaid_bills", "reply": f"Failed to fetch bills: {e}"}

def h_explain_prescription(text: str):
    m = re.search(r"prescription.*?(\d+)", text or "", flags=re.I)
    if not m:
        return {"intent": "explain_prescription", "reply": "Please specify a prescription id, e.g. 'explain prescription 7'."}
    pid = int(m.group(1))
    pres = db.session.get(Prescription, pid)
    if not pres:
        return {"intent": "explain_prescription", "reply": "Prescription not found."}
    try:
        meds = json.loads(getattr(pres, "meds_json", "[]") or "[]")
    except Exception:
        meds = []
    if not meds:
        return {"intent": "explain_prescription", "reply": "No medicines are listed in that prescription."}
    lines = ["Prescription:"]
    for it in meds:
        name = it.get("name") or it.get("medicine") or "unknown"
        qty = it.get("qty") or it.get("quantity") or 1
        lines.append(f"- {name}: take {qty} unit(s) as directed.")
    return {"intent": "explain_prescription", "reply": "\n".join(lines)}

def h_goodbye():
    return {"intent": "goodbye", "reply": "You're welcome — take care! 👋"}

def h_fallback():
    return {"intent": "fallback", "reply": "Sorry, I didn't understand that. Try 'Help' to see what I can do."}

# ---------------- Admin-specific handlers --------------------

def _is_admin_user() -> bool:
    return getattr(current_user, "role", None) == "admin"

def h_admin_list_doctors(text: str):
    if not _is_admin_user():
        return {"intent": "admin_list_doctors", "reply": "This action is available to admins only."}
    # try to detect a specialty in the text
    hint = _normalize_specialty_hint(text)
    if hint:
        return h_list_doctors(text, explicit=hint)
    # else gather specialties from DB
    try:
        rows = db.session.execute(sql_text("SELECT DISTINCT specialization FROM doctors WHERE specialization IS NOT NULL")).fetchall()
        specialties = [r[0] for r in rows if r[0]]
        if not specialties:
            specialties = list(_SPECIALTY_ALIASES.keys())
        return {
            "intent": "admin_list_doctors",
            "reply": "Which specialty would you like to list? Choose one from the dropdown.",
            "action": {"type": "specialty_prompt", "specialties": specialties}
        }
    except Exception:
        specialties = list(_SPECIALTY_ALIASES.keys())
        return {
            "intent": "admin_list_doctors",
            "reply": "Which specialty would you like to list? Choose one from the dropdown.",
            "action": {"type": "specialty_prompt", "specialties": specialties}
        }

def h_admin_list_patients(text: str):
    """
    Return all patients (admin only). If dataset large, this returns up to 500.
    """
    if not _is_admin_user():
        return {"intent": "admin_list_patients", "reply": "This action is available to admins only."}
    try:
        rows = db.session.execute(
            sql_text(
                "SELECT p.id, u.username, u.email FROM patients p JOIN users u ON u.id = p.user_id "
                "ORDER BY u.username LIMIT 500"
            )
        ).fetchall()
        if not rows:
            return {"intent": "admin_list_patients", "reply": "No patients found in the system."}
        items = []
        lines = [f"Found {len(rows)} patient(s):"]
        for r in rows:
            pid, uname, email = r
            lines.append(f"- #{pid}: {uname} ({email})")
            items.append({"id": pid, "username": uname, "email": email})
        return {"intent": "admin_list_patients", "reply": "\n".join(lines), "action": {"type": "patients_list", "patients": items}}
    except Exception as e:
        current_app.logger.exception("admin_list_patients failed")
        return {"intent": "admin_list_patients", "reply": f"Failed to fetch patients: {e}"}

def h_admin_patients_by_doctor(text: str):
    if not _is_admin_user():
        return {"intent": "admin_patients_by_doctor", "reply": "This action is available to admins only."}

    # Try several patterns:
    #  - explicit id: "patients of doctor 12" or "patients of 12"
    #  - username-like token: "patients of doctor50" or "patients of Doctor50" or "patients of Doctor 50"
    #  - 'patients of Dr. Name' (fallback to username partial match)
    did = None
    # 1) explicit numeric id
    m = re.search(r"(?:doctor|dr)?\s*\.?\s*(\d+)", text or "", re.I)
    if m:
        did = int(m.group(1))

    # 2) "patients of X" where X might be username-like (doctor50) or name
    if not did:
        # capture token after "of" or "patients of"
        m2 = re.search(r"(?:patients\s+(?:of|for)\s*)([A-Za-z0-9_.-]+)", text or "", re.I)
        if not m2:
            # try looser: last token after 'of'
            m2 = re.search(r"of\s+([A-Za-z0-9_.-]+)$", text or "", re.I)
        if m2:
            token = m2.group(1).strip()
            # if token ends with digits like doctor50, try to split numeric suffix
            mnum = re.search(r"(\d+)$", token)
            if mnum:
                did = int(mnum.group(1))
            else:
                # try to find user with username like token
                try:
                    user = db.session.query(User).filter(User.username.ilike(f"%{token}%")).first()
                    if user:
                        doc = db.session.query(Doctor).filter(Doctor.user_id == user.id).first()
                        if doc:
                            did = getattr(doc, "id", None)
                except Exception:
                    did = None

    if not did:
        # last resort: look for "doctor <name>" phrase and try partial match
        m3 = re.search(r"doctor\s+([A-Za-z0-9 _.-]+)", text or "", re.I)
        if m3:
            name = m3.group(1).strip()
            try:
                user = db.session.query(User).filter(User.username.ilike(f"%{name}%")).first()
                if user:
                    doc = db.session.query(Doctor).filter(Doctor.user_id == user.id).first()
                    if doc:
                        did = getattr(doc, "id", None)
            except Exception:
                did = None

    if not did:
        return {"intent": "admin_patients_by_doctor", "reply": "Please specify the doctor id or include the doctor's name. Example: 'patients of doctor 12' or 'patients of doctor50'."}

    # query distinct patients who had appointments with the doctor
    try:
        rows = db.session.execute(
            sql_text(
                """
                SELECT DISTINCT p.id, u.username, u.email
                FROM appointments a
                JOIN patients p ON p.id = a.patient_id
                JOIN users u ON u.id = p.user_id
                WHERE a.doctor_id = :d
                ORDER BY u.username
                LIMIT 500
                """
            ),
            {"d": did}
        ).fetchall()
        if not rows:
            return {"intent": "admin_patients_by_doctor", "reply": f"No patients found for doctor #{did}."}
        lines = [f"Patients treated by doctor #{did} ({len(rows)}):"]
        items = []
        for r in rows:
            pid, uname, email = r
            lines.append(f"- #{pid}: {uname} ({email})")
            items.append({"id": pid, "username": uname, "email": email})
        return {"intent": "admin_patients_by_doctor", "reply": "\n".join(lines), "action": {"type": "patients_list", "patients": items}}
    except Exception as e:
        current_app.logger.exception("admin patients by doctor failed")
        return {"intent": "admin_patients_by_doctor", "reply": f"Failed to fetch patients: {e}"}

def h_admin_low_stock_medicines(text: str):
    if not _is_admin_user():
        return {"intent": "admin_low_stock_medicines", "reply": "This action is available to admins only."}
    try:
        rows = db.session.execute(
            sql_text(
                """
                SELECT id, name, quantity, min_threshold
                FROM medicines
                WHERE (min_threshold IS NOT NULL AND quantity <= min_threshold)
                   OR (min_threshold IS NULL AND quantity <= 5)
                ORDER BY quantity ASC
                LIMIT 200
                """
            )
        ).fetchall()
        if not rows:
            return {"intent": "admin_low_stock_medicines", "reply": "No medicines are currently low in stock."}
        lines = ["Low-stock medicines:"]
        items = []
        for r in rows:
            mid, name, qty, min_th = r
            lines.append(f"- #{mid}: {name} — qty={qty} (min_threshold={min_th})")
            items.append({"id": mid, "name": name, "quantity": qty, "min_threshold": min_th})
        return {"intent": "admin_low_stock_medicines", "reply": "\n".join(lines), "action": {"type": "meds_list", "medicines": items}}
    except Exception:
        return {"intent": "admin_low_stock_medicines", "reply": "Cannot access medicines inventory on this installation."}

def h_admin_beds_status(text: str):
    if not _is_admin_user():
        return {"intent": "admin_beds_status", "reply": "This action is available to admins only."}
    try:
        rows = db.session.execute(
            sql_text(
                """
                SELECT w.id, w.name, w.ward_type, w.total_beds,
                       COALESCE(SUM(CASE WHEN b.status='occupied' THEN 1 ELSE 0 END),0) AS occupied
                FROM wards w
                LEFT JOIN beds b ON b.ward_id = w.id
                GROUP BY w.id, w.name, w.ward_type, w.total_beds
                ORDER BY w.name
                """
            )
        ).fetchall()
        if not rows:
            return {"intent": "admin_beds_status", "reply": "No ward/bed information is available on this installation."}
        lines = ["Ward / bed summary:"]
        wards = []
        for r in rows:
            wid, name, wtype, total, occ = r
            vacant = (total - occ) if total is not None else 0
            lines.append(f"- {name} ({wtype}): total={total} occupied={occ} vacant={vacant}")
            wards.append({"id": wid, "name": name, "ward_type": wtype, "total": total, "occupied": occ, "vacant": vacant})
        return {"intent": "admin_beds_status", "reply": "\n".join(lines), "action": {"type": "beds_summary", "wards": wards}}
    except Exception:
        return {"intent": "admin_beds_status", "reply": "Bed/ward data not available on this installation."}

def h_admin_patients_pending_dues(text: str):
    if not _is_admin_user():
        return {"intent": "admin_patients_pending_dues", "reply": "This action is available to admins only."}
    try:
        rows = db.session.execute(
            sql_text(
                """
                SELECT p.id AS patient_id, u.username, u.email, COALESCE(SUM(b.amount),0) AS total_pending
                FROM bills b
                JOIN patients p ON p.id = b.patient_id
                JOIN users u ON u.id = p.user_id
                WHERE b.status IN ('pending', 'unpaid')
                GROUP BY p.id, u.username, u.email
                HAVING total_pending > 0
                ORDER BY total_pending DESC
                LIMIT 200
                """
            )
        ).fetchall()
        if not rows:
            return {"intent": "admin_patients_pending_dues", "reply": "No patients with pending dues found."}
        lines = ["Patients with pending dues:"]
        items = []
        for r in rows:
            pid, uname, email, tot = r
            lines.append(f"- #{pid}: {uname} ({email}) — pending: {float(tot):.2f}")
            items.append({"id": pid, "username": uname, "email": email, "pending": float(tot)})
        return {"intent": "admin_patients_pending_dues", "reply": "\n".join(lines), "action": {"type": "pending_dues", "patients": items}}
    except Exception:
        return {"intent": "admin_patients_pending_dues", "reply": "Could not fetch pending dues at this time."}

# ---------------- payload extractor (very permissive) -------
def _extract_text_and_intent():
    """
    Accept JSON, form, args, raw text. Never fail — return ("", None) if not found.
    """
    # 1) JSON body
    data = request.get_json(silent=True) or {}
    intent = (data.get("intent") or request.form.get("intent") or request.args.get("intent") or "").strip() or None

    for key in ("text", "message", "q", "query", "prompt"):
        v = data.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip(), intent

    # 2) Form
    for key in ("text", "message", "q", "query", "prompt"):
        v = request.form.get(key)
        if v:
            return v.strip(), intent

    # 3) Query string
    for key in ("text", "message", "q", "query", "prompt"):
        v = request.args.get(key)
        if v:
            return v.strip(), intent

    # 4) Raw body
    if request.data:
        try:
            raw = request.data.decode("utf-8", errors="ignore").strip()
            if raw:
                return raw, intent
        except Exception:
            pass

    # 5) last resort: first string in JSON dict
    if isinstance(data, dict):
        for _, v in data.items():
            if isinstance(v, str) and v.strip():
                return v.strip(), intent

    return "", intent

# ------------------------ API route --------------------------
@bp.route("/api/message", methods=["POST", "GET"])
@login_required
def api_message():
    text, forced = _extract_text_and_intent()
    # If no text at all, do not 400 — return greeting/help so the widget never shows "...".
    if not text:
        res = h_greeting()
        return jsonify({"ok": True, "intent": res["intent"], "reply": res["reply"], "action": res.get("action", {})})

    t_norm = text.strip().lower()

    # interpret quick “yes/ok” and doctor-id choices early
    if re.fullmatch(r"\d{1,6}", t_norm) or re.search(r"\b(select|choose)\s+(\d{1,6})\b", t_norm):
        pend = PENDING.get(current_user.id)
        if pend and pend.get("type") == "choose_doctor":
            did = int(re.search(r"(\d{1,6})", t_norm).group(1))
            res = h_book("", fallback_id=did)
            return jsonify({"ok": True, **res})

    # 'yes' / 'confirm' or anything that obviously carries a datetime
    if (t_norm in ("yes", "confirm", "ok", "okay", "sure", "y", "yup")
        or "preferred" in t_norm
        or _ISO_DT.search(text) is not None
        or _DDMMYYYY.search(text) is not None
        or t_norm.startswith("book appointment on")):
        res = h_confirm(text)
        return jsonify({"ok": True, **res})

    # detect intent
    intent = forced or _intent_rule(text) or "fallback"

    try:
        if intent == "greeting":
            res = h_greeting()
        elif intent == "help":
            res = h_help()
        elif intent == "symptom_triage":
            res = h_symptom_triage(text)
        elif intent == "list_doctors_by_specialty":
            res = h_list_doctors(text)
        elif intent == "show_availability":
            res = h_show_availability(text)
        elif intent == "book_appointment":
            res = h_book(text)
        elif intent == "confirm":
            res = h_confirm(text)
        elif intent == "reschedule_appointment":
            res = h_reschedule(text)
        elif intent == "cancel_appointment":
            res = h_cancel(text)
        elif intent == "my_unpaid_bills":
            res = h_unpaid_bills()
        elif intent == "explain_prescription":
            res = h_explain_prescription(text)
        elif intent == "goodbye":
            res = h_goodbye()

        # admin-specific intents
        elif intent == "admin_list_doctors":
            res = h_admin_list_doctors(text)
        elif intent == "admin_list_patients":
            res = h_admin_list_patients(text)
        elif intent == "admin_patients_by_doctor":
            res = h_admin_patients_by_doctor(text)
        elif intent == "admin_low_stock_medicines":
            res = h_admin_low_stock_medicines(text)
        elif intent == "admin_beds_status":
            res = h_admin_beds_status(text)
        elif intent == "admin_patients_pending_dues":
            res = h_admin_patients_pending_dues(text)

        elif intent == "raw_doctor_choice":
            pend = PENDING.get(current_user.id)
            if pend and pend.get("type") == "choose_doctor":
                did = int(re.search(r"(\d{1,6})", t_norm).group(1))
                res = h_book("", fallback_id=did)
            else:
                res = h_fallback()
        else:
            # last-chance “book with doctor 18”
            if _BOOK_PAT.search(text or ""):
                res = h_book(text)
            else:
                res = h_fallback()
    except Exception:
        current_app.logger.exception("Assistant error")
        return jsonify({"ok": False, "reply": "Sorry, something went wrong. Please try again."})

    return jsonify({"ok": True, "intent": res["intent"], "reply": res["reply"], "action": res.get("action", {})})

# (Optional) simple page (if you ever navigate to it)
@bp.route("/chat")
@login_required
def chat_page():
    # minimal page exists in assistant_chat.html; this route is here for completeness
    return current_app.render_template("assistant_chat.html", user=current_user)
