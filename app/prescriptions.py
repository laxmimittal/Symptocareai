# app/prescriptions.py
from __future__ import annotations
from datetime import datetime
import json
from typing import Optional

from flask import Blueprint, render_template, abort, current_app
from flask_login import login_required, current_user

from . import db
from .models import Prescription, Doctor, Patient, User

# Blueprint name expected by your factory: `prescriptions`
prescriptions = Blueprint("prescriptions", __name__, url_prefix="")

# Helper to load patient/doctor safely
def _get_doctor(doc_id: Optional[int]) -> Optional[Doctor]:
    try:
        if doc_id is None:
            return None
        return db.session.get(Doctor, doc_id)
    except Exception:
        current_app.logger.exception("Failed to load doctor %s", doc_id)
        return None

def _get_patient(pat_id: Optional[int]) -> Optional[Patient]:
    try:
        if pat_id is None:
            return None
        return db.session.get(Patient, pat_id)
    except Exception:
        current_app.logger.exception("Failed to load patient %s", pat_id)
        return None

# Print-friendly single prescription view
# Routes kept simple so both /prescriptions/<id> and /prescription/<id> work if template/links expect either
@prescriptions.route("/prescriptions/<int:prescription_id>")
@prescriptions.route("/prescription/<int:prescription_id>")
@login_required
def view_prescription(prescription_id: int):
    """
    Render a single prescription. Allowed for:
      - admin
      - the doctor who wrote it
      - the patient who owns it
    Always passes `presc` into the template (fixes Jinja UndefinedError).
    """
    # Try ORM first
    presc = None
    try:
        presc = db.session.get(Prescription, prescription_id)
    except Exception:
        presc = None

    # If not found by ORM, try raw SQL fallback (defensive)
    if not presc:
        try:
            row = db.session.execute(
                "SELECT * FROM prescriptions WHERE id=:id", {"id": prescription_id}
            ).mappings().first()
            if not row:
                abort(404)
            # create a simple object with attributes accessed in template
            class PObj:
                pass
            presc = PObj()
            for k, v in row.items():
                setattr(presc, k, v)
        except Exception:
            current_app.logger.exception("Failed to load prescription %s", prescription_id)
            abort(404)

    # resolve doctor / patient objects if possible
    doc = _get_doctor(getattr(presc, "doctor_id", None))
    pat = _get_patient(getattr(presc, "patient_id", None))

    # permission check: admin OR the doctor who wrote it OR the patient owner
    role = getattr(current_user, "role", None)
    allowed = False
    if role == "admin":
        allowed = True
    elif role == "doctor" and doc and getattr(doc, "user_id", None) == current_user.id:
        allowed = True
    elif role == "patient" and pat and getattr(pat, "user_id", None) == current_user.id:
        allowed = True

    if not allowed:
        abort(403)

    # Load items (meds JSON) defensively
    items = []
    for field in ("meds_json", "items_json", "details_json"):
        try:
            raw = getattr(presc, field, None)
            if raw:
                items = json.loads(raw)
                if isinstance(items, list):
                    break
        except Exception:
            items = []
    # Ensure items is a list
    if not isinstance(items, list):
        items = []

    # amount fallback (if template expects it)
    amount = getattr(presc, "amount", None)
    if amount is None:
        # attempt to compute a naive total if items contain unit_price/price/qty
        try:
            total = 0.0
            for it in items:
                qty = int(it.get("qty", it.get("quantity", 1)) or 1)
                price = float(it.get("unit_price", it.get("price", 0)) or 0)
                total += qty * price
            amount = round(total, 2)
        except Exception:
            amount = 0.0

    # Render template; pass `presc` (exact name template expects) and other helpers
    return render_template(
        "prescription_detail.html",
        presc=presc,
        doctor=doc,
        patient=pat,
        items=items,
        amount=amount,
    )
