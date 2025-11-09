# app/models.py
from datetime import datetime
from flask_login import UserMixin
from sqlalchemy import CheckConstraint, UniqueConstraint, Index
from . import db

# -----------------------------
# Core Users & Roles (kept)
# -----------------------------
class User(db.Model, UserMixin):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)

    username = db.Column(db.String(80))
    email = db.Column(db.String(150), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.Enum('patient', 'doctor', 'admin'), nullable=False, default='patient')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # NEW (non-breaking): enable/disable without deleting
    is_active_bool = db.Column(db.Boolean, nullable=False, default=True)

    # Relationships (kept)
    patient = db.relationship("Patient", back_populates="user", uselist=False)
    doctor = db.relationship("Doctor", back_populates="user", uselist=False)

    # Flask-Login uses this property
    @property
    def is_active(self):  # type: ignore[override]
        return bool(self.is_active_bool)

    def __repr__(self) -> str:
        return f"<User {self.id} {self.username or self.email} ({self.role}) active={self.is_active_bool}>"


# -----------------------------
# Patient / Doctor (kept)
# -----------------------------
class Doctor(db.Model):
    __tablename__ = "doctors"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), unique=True, nullable=False)

    specialization = db.Column(db.String(100))
    years_experience = db.Column(db.Integer, default=0)

    rating_avg = db.Column(db.Numeric(3, 2), default=0)
    rating_count = db.Column(db.Integer, default=0)

    # Optional: department (Phase "Departments")
    department_id = db.Column(db.Integer, db.ForeignKey("departments.id"))

    user = db.relationship("User", back_populates="doctor")
    appointments = db.relationship("Appointment", back_populates="doctor", lazy="dynamic")
    department = db.relationship("Department", backref=db.backref("doctors", lazy="dynamic"))

    def apply_new_rating(self, rating_value: int):
        if rating_value is None:
            return
        try:
            curr_avg = float(self.rating_avg or 0)
        except Exception:
            curr_avg = 0.0
        n = int(self.rating_count or 0)
        total = curr_avg * n + float(rating_value)
        n += 1
        self.rating_avg = round(total / float(n), 2)
        self.rating_count = n

    def __repr__(self) -> str:
        return f"<Doctor {self.id} user={self.user_id} rating={self.rating_avg} (n={self.rating_count})>"


class Patient(db.Model):
    __tablename__ = "patients"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), unique=True, nullable=False)

    dob = db.Column(db.Date)
    gender = db.Column(db.Enum('male', 'female', 'other'))
    address = db.Column(db.String(255))
    age = db.Column(db.Integer)
    blood_group = db.Column(db.String(10))
    phone = db.Column(db.String(20))
    allergies = db.Column(db.String(255))
    diseases = db.Column(db.String(255))
    chronic_conditions = db.Column(db.String(255))
    surgeries = db.Column(db.String(255))
    emergency_name = db.Column(db.String(100))
    emergency_phone = db.Column(db.String(20))

    user = db.relationship("User", back_populates="patient")
    appointments = db.relationship("Appointment", back_populates="patient", lazy="dynamic")

    def __repr__(self) -> str:
        return f"<Patient {self.id} user={self.user_id}>"


# -----------------------------
# Appointment (kept)
# -----------------------------
class Appointment(db.Model):
    __tablename__ = "appointments"
    id = db.Column(db.Integer, primary_key=True)
    patient_id = db.Column(db.Integer, db.ForeignKey("patients.id"), nullable=False)
    doctor_id = db.Column(db.Integer, db.ForeignKey("doctors.id"), nullable=False)

    scheduled_at = db.Column(db.DateTime, nullable=False)
    status = db.Column(
        db.Enum('pending', 'scheduled', 'approved', 'rejected', 'completed', 'cancelled'),
        default='pending'
    )
    reason = db.Column(db.String(255))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    patient = db.relationship("Patient", back_populates="appointments")
    doctor = db.relationship("Doctor", back_populates="appointments")

    def __repr__(self) -> str:
        return f"<Appointment {self.id} P={self.patient_id} D={self.doctor_id} {self.status}>"


# -----------------------------
# Prescriptions / Billing / Ratings (kept)
# -----------------------------
class Prescription(db.Model):
    __tablename__ = "prescriptions"
    id = db.Column(db.Integer, primary_key=True)
    patient_id = db.Column(db.Integer, db.ForeignKey("patients.id"), nullable=False)
    doctor_id = db.Column(db.Integer, db.ForeignKey("doctors.id"))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    notes = db.Column(db.Text)
    meds_json = db.Column(db.Text)
    purchased = db.Column(db.Boolean, default=False)

    patient = db.relationship("Patient", backref=db.backref("prescriptions", lazy="dynamic"))
    doctor = db.relationship("Doctor", backref=db.backref("prescriptions", lazy="dynamic"))


class Bill(db.Model):
    __tablename__ = "bills"
    id = db.Column(db.Integer, primary_key=True)
    patient_id = db.Column(db.Integer, db.ForeignKey("patients.id"), nullable=False)
    amount = db.Column(db.Numeric(10, 2), default=0)
    status = db.Column(db.Enum('paid', 'unpaid', 'pending'), default='unpaid')
    details = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    patient = db.relationship("Patient", backref=db.backref("bills", lazy="dynamic"))


class DoctorRating(db.Model):
    __tablename__ = "doctor_ratings"
    id = db.Column(db.Integer, primary_key=True)
    doctor_id = db.Column(db.Integer, db.ForeignKey("doctors.id"), nullable=False)
    patient_id = db.Column(db.Integer, db.ForeignKey("patients.id"), nullable=False)
    rating = db.Column(db.Integer, nullable=False)
    comment = db.Column(db.Text)

    __table_args__ = (CheckConstraint('rating BETWEEN 1 AND 5', name='ck_doctor_rating_1_5'),)

    doctor = db.relationship("Doctor", backref=db.backref("ratings", lazy="dynamic"))
    patient = db.relationship("Patient")


class PatientNote(db.Model):
    __tablename__ = "patient_notes"
    id = db.Column(db.Integer, primary_key=True)
    patient_id = db.Column(db.Integer, db.ForeignKey("patients.id"), nullable=False)
    title = db.Column(db.String(160))
    content = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    patient = db.relationship("Patient", backref=db.backref("notes", lazy="dynamic"))


class Notification(db.Model):
    __tablename__ = "notifications"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    message = db.Column(db.String(255), nullable=False)
    link = db.Column(db.String(255))
    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship("User", backref=db.backref("notifications", lazy="dynamic"))


# =============================
# NEW: Hospital Management (kept)
# =============================
class Bed(db.Model):
    __tablename__ = "beds"
    id = db.Column(db.Integer, primary_key=True)
    ward = db.Column(db.String(64), nullable=False)
    number = db.Column(db.String(32), nullable=False, unique=True)
    is_occupied = db.Column(db.Boolean, default=False)
    patient_id = db.Column(db.Integer, db.ForeignKey("patients.id"))

    patient = db.relationship("Patient", backref=db.backref("bed", uselist=False))


class BedRequest(db.Model):
    __tablename__ = "bed_requests"
    id = db.Column(db.Integer, primary_key=True)
    doctor_id = db.Column(db.Integer, db.ForeignKey("doctors.id"), nullable=False)
    patient_id = db.Column(db.Integer, db.ForeignKey("patients.id"), nullable=False)
    reason = db.Column(db.String(255))
    status = db.Column(db.Enum('pending', 'approved', 'rejected'), default='pending')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    doctor = db.relationship("Doctor", backref=db.backref("bed_requests", lazy="dynamic"))
    patient = db.relationship("Patient", backref=db.backref("bed_requests", lazy="dynamic"))


class Medicine(db.Model):
    __tablename__ = "medicines"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(128), nullable=False, unique=True)
    description = db.Column(db.String(255))
    quantity = db.Column(db.Integer, default=0)
    min_threshold = db.Column(db.Integer, default=5)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# Optional Departments (Admin)
class Department(db.Model):
    __tablename__ = "departments"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), unique=True, nullable=False)
    description = db.Column(db.String(255))


# =============================
# NEW: Audit Log (kept)
# =============================
class AuditLog(db.Model):
    __tablename__ = "audit_logs"
    id = db.Column(db.Integer, primary_key=True)
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    actor_role = db.Column(db.String(20))
    action = db.Column(db.String(64), nullable=False)
    entity = db.Column(db.String(64))
    entity_id = db.Column(db.Integer)
    ip = db.Column(db.String(64))
    meta = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    actor = db.relationship("User", backref=db.backref("audit_logs", lazy="dynamic"))


# =========================================================
# Smart Slot Booking (NEW) – single, clean definitions
# =========================================================
class DoctorAvailability(db.Model):
    __tablename__ = "doctor_availabilities"
    id = db.Column(db.Integer, primary_key=True)
    doctor_id = db.Column(db.Integer, db.ForeignKey("doctors.id"), nullable=False)
    weekday = db.Column(db.Integer, nullable=False)  # 0=Mon..6=Sun
    start_time = db.Column(db.Time, nullable=False)
    end_time = db.Column(db.Time, nullable=False)

    # optional per-window overrides (fallback to config defaults when NULL)
    slot_duration_min = db.Column(db.Integer, nullable=True)
    buffer_min = db.Column(db.Integer, nullable=True)
    max_per_slot = db.Column(db.Integer, nullable=True)

    __table_args__ = (
        CheckConstraint("weekday >= 0 AND weekday <= 6", name="ck_av_weekday"),
        CheckConstraint("end_time > start_time", name="ck_av_time_order"),
        Index("ix_av_doctor_weekday", "doctor_id", "weekday"),
    )


class DoctorBreak(db.Model):
    __tablename__ = "doctor_breaks"
    id = db.Column(db.Integer, primary_key=True)
    doctor_id = db.Column(db.Integer, db.ForeignKey("doctors.id"), nullable=False)
    weekday = db.Column(db.Integer, nullable=False)
    break_start = db.Column(db.Time, nullable=False)
    break_end = db.Column(db.Time, nullable=False)

    __table_args__ = (
        CheckConstraint("weekday >= 0 AND weekday <= 6", name="ck_br_weekday"),
        CheckConstraint("break_end > break_start", name="ck_br_time_order"),
        Index("ix_br_doctor_weekday", "doctor_id", "weekday"),
    )


class DoctorException(db.Model):
    __tablename__ = "doctor_exceptions"
    id = db.Column(db.Integer, primary_key=True)
    doctor_id = db.Column(db.Integer, db.ForeignKey("doctors.id"), nullable=False)
    date = db.Column(db.Date, nullable=False)
    is_closed = db.Column(db.Boolean, default=False)
    custom_start = db.Column(db.Time, nullable=True)
    custom_end = db.Column(db.Time, nullable=True)
    notes = db.Column(db.String(255))

    __table_args__ = (
        UniqueConstraint("doctor_id", "date", name="uq_ex_doctor_date"),
        CheckConstraint(
            "(custom_start IS NULL AND custom_end IS NULL) OR (custom_end > custom_start)",
            name="ck_ex_time_order"
        ),
        Index("ix_ex_doctor_date", "doctor_id", "date"),
    )


class AppointmentSlotLock(db.Model):
    """
    Soft lock to prevent double-booking during selection. Auto-expires.
    """
    __tablename__ = "appointment_slot_locks"
    id = db.Column(db.Integer, primary_key=True)
    doctor_id = db.Column(db.Integer, db.ForeignKey("doctors.id"), nullable=False)
    date = db.Column(db.Date, nullable=False)
    start_time = db.Column(db.Time, nullable=False)
    patient_id = db.Column(db.Integer, db.ForeignKey("patients.id"), nullable=True)
    expires_at = db.Column(db.DateTime, nullable=False)

    __table_args__ = (
        Index("ix_lock_doctor_date_time", "doctor_id", "date", "start_time"),
    )


# Active appointment statuses that should count towards slot capacity
# (aligned to your app's enum)
APPT_ACTIVE_STATUSES = ("pending", "scheduled", "approved")
# =========================================================


