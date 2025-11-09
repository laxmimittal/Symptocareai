# app/auth.py
from flask import Blueprint, render_template, request, redirect, url_for, flash, current_app
from flask_login import login_user, logout_user, login_required, current_user
from sqlalchemy import or_
from werkzeug.security import check_password_hash as check_pbkdf2_hash
import re

from . import db, bcrypt
from .models import User, Doctor, Patient

auth = Blueprint("auth", __name__, url_prefix="/auth")


# ------------------------------
# Utilities (unchanged behavior)
# ------------------------------
def _verify_password(stored_hash: str, plain: str) -> bool:
    """
    Accepts old PBKDF2 hashes (e.g., 'pbkdf2:sha256:...') and bcrypt ($2b$...).
    Returns True if the password matches; otherwise False.
    """
    if not stored_hash or not plain:
        return False

    # bcrypt signatures
    if stored_hash.startswith(("$2a$", "$2b$", "$2y$")):
        try:
            return bcrypt.check_password_hash(stored_hash, plain)
        except (ValueError, TypeError):
            return False

    # legacy PBKDF2
    if stored_hash.startswith("pbkdf2:"):
        try:
            return check_pbkdf2_hash(stored_hash, plain)
        except Exception:
            return False

    # Unknown format
    return False


def _migrate_to_bcrypt(user: User, plain_password: str) -> None:
    """
    If the user has a legacy PBKDF2 hash and login succeeds, migrate to bcrypt for future logins.
    Safe no-op if already bcrypt.
    """
    if user.password_hash and user.password_hash.startswith("pbkdf2:"):
        new_hash = bcrypt.generate_password_hash(plain_password).decode("utf-8")
        user.password_hash = new_hash
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()  # failing to migrate should not block login


def _is_valid_email(addr: str) -> bool:
    """Simple, safe email validator (does not block common real-world emails)."""
    if not addr:
        return False
    return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", addr))


def _get_password_fields(form) -> tuple[str, str]:
    """
    Be tolerant to different confirm field names used by various role forms.
    Does NOT strip whitespace (passwords are exact), only falls back across names.
    """
    password = form.get("password")
    confirm = (
        form.get("confirm_password")
        or form.get("confirm")
        or form.get("password2")
        or form.get("password_confirm")
        or form.get("confirm-password")
    )
    return (password or ""), (confirm or "")


# ------------------------------
# Login (messages only; no flow change)
# ------------------------------
@auth.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        # Optional role hint to preselect a tab (purely cosmetic; templates handle it)
        role = request.args.get("role", "").strip().lower() or None
        return render_template("login.html", role=role)

    # POST
    identifier = (request.form.get("identifier") or "").strip()
    password = request.form.get("password") or ""
    role_hint = (request.form.get("role_hint") or "").strip().lower()

    if not identifier or not password:
        flash("Please enter your email/username and password.", "warning")
        return redirect(url_for("auth.login"))

    user = (
        db.session.query(User)
        .filter(or_(User.email == identifier, User.username == identifier))
        .first()
    )

    if not user or not _verify_password(user.password_hash, password):
        flash("Invalid credentials. Please try again.", "danger")
        return redirect(url_for("auth.login"))

    # If legacy PBKDF2 matched, migrate to bcrypt silently
    _migrate_to_bcrypt(user, password)

    login_user(user)
    flash("Login successful.", "success")

    # Redirect by role; use your existing dashboard endpoints
    if user.role == "admin":
        return redirect(url_for("hospital.admin_dashboard"))
    if user.role == "doctor":
        return redirect(url_for("hospital.doctor_dashboard"))
    return redirect(url_for("hospital.patient_dashboard"))


# ------------------------------
# Logout (message only)
# ------------------------------
@auth.route("/logout")
@login_required
def logout():
    logout_user()
    flash("You have been logged out.", "info")
    return redirect(url_for("auth.login"))


# ------------------------------
# Register (adds gentle validations & messages; keeps flow/roles)
# ------------------------------
@auth.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "GET":
        # templates handle the UI; no backend change
        return render_template("register.html")

    # POST
    username = (request.form.get("username") or "").strip()
    email = (request.form.get("email") or "").strip().lower()
    # tolerant confirm field names (fixes your issue)
    password, confirm = _get_password_fields(request.form)
    role = (request.form.get("role") or "patient").strip().lower()

    # Required fields
    if not username or not email or not password:
        flash("Please fill all required fields.", "warning")
        return redirect(url_for("auth.register"))

    # Email format
    if not _is_valid_email(email):
        flash("Please enter a valid email address.", "warning")
        return redirect(url_for("auth.register"))

    # Password confirmation (now robust to varying field names)
    if password != confirm:
        flash("Passwords do not match.", "warning")
        return redirect(url_for("auth.register"))

    # Password length (gentle constraint)
    if len(password) < 6:
        flash("Password must be at least 6 characters.", "warning")
        return redirect(url_for("auth.register"))

    # Uniqueness checks
    if db.session.query(User).filter_by(email=email).first():
        flash("Email is already in use.", "danger")
        return redirect(url_for("auth.register"))
    if db.session.query(User).filter_by(username=username).first():
        flash("Username is already in use.", "danger")
        return redirect(url_for("auth.register"))

    # Hash with bcrypt for all new users going forward
    pw_hash = bcrypt.generate_password_hash(password).decode("utf-8")

    # Enforce roles (keep your default = patient)
    if role not in {"patient", "doctor", "admin"}:
        role = "patient"

    # Admin secret if admin (matches your existing logic; default to 'letmein')
    if role == "admin":
        secret = request.form.get("admin_secret") or ""
        required = current_app.config.get("ADMIN_CREATE_SECRET", "") or "letmein"
        if secret != required:
            flash("Admin creation requires a valid secret.", "danger")
            return redirect(url_for("auth.register"))

    # Create user record
    user = User(username=username, email=email, password_hash=pw_hash, role=role)
    db.session.add(user)
    db.session.flush()  # get user.id

    # Create role-specific profile rows if needed (same behavior as before)
    if role == "doctor":
        specialization = (request.form.get("specialization") or "").strip() or "General Medicine"
        try:
            years_experience = int(request.form.get("years_experience") or 0)
        except ValueError:
            years_experience = 0

        doc = Doctor(
            user_id=user.id,
            specialization=specialization,
            years_experience=years_experience,
        )
        db.session.add(doc)

    elif role == "patient":
        pat = Patient(user_id=user.id)
        db.session.add(pat)

    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        # Keep message friendly; avoid leaking DB internals to user
        flash("Could not create account right now. Please try again.", "danger")
        return redirect(url_for("auth.register"))

    flash("Registration successful. You can log in now.", "success")
    return redirect(url_for("auth.login"))
