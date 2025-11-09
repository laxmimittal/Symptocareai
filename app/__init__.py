# app/__init__.py
import logging
from types import SimpleNamespace
from flask import Flask, redirect, url_for, render_template, request, flash, current_app
from flask_login import LoginManager, current_user
from flask_bcrypt import Bcrypt
from jinja2 import TemplateNotFound

# IMPORTANT: use the shared db instance from extensions
from .extensions import db

login_manager = LoginManager()
bcrypt = Bcrypt()

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)


def create_app(config_object="config.Config"):
    app = Flask(__name__, template_folder="templates", static_folder="static")

    # Load configuration safely
    try:
        app.config.from_object(config_object)
    except Exception as e:
        app.config.setdefault("SECRET_KEY", "dev-secret")
        app.logger.warning(f"Config load failed ({config_object}): {e}. Using minimal defaults.")

    # Init extensions
    db.init_app(app)
    login_manager.init_app(app)
    bcrypt.init_app(app)

    # Flask-Login config
    login_manager.login_view = "auth.login"
    login_manager.login_message = "Please login to access that page."

    @login_manager.user_loader
    def load_user(user_id: str):
        try:
            from app.models import User  # avoid circular import
            return db.session.get(User, int(user_id))
        except Exception:
            return None

    @login_manager.unauthorized_handler
    def _unauthorized():
        next_url = request.url
        flash("Please login to continue.", "warning")
        try:
            return redirect(url_for("auth.login", next=next_url))
        except Exception:
            return redirect("/auth/login")

    # Global 401/403 → Login
    @app.errorhandler(401)
    def _handle_401(e):
        next_url = request.url
        flash("Please login to access that page.", "warning")
        try:
            return redirect(url_for("auth.login", next=next_url))
        except Exception:
            return redirect("/auth/login")

    @app.errorhandler(403)
    def _handle_403(e):
        next_url = request.url
        flash("You don't have permission to view that page.", "danger")
        try:
            return redirect(url_for("auth.login", next=next_url))
        except Exception:
            return redirect("/auth/login")

    # Inject helpers (and current_app) into templates
    @app.context_processor
    def inject_utilities():
        def has_endpoint(name: str) -> bool:
            try:
                return name in current_app.view_functions
            except Exception:
                return False

        def endpoint_url(name: str, **kwargs) -> str:
            if has_endpoint(name):
                try:
                    return url_for(name, **kwargs)
                except Exception:
                    pass
            return "#"

        return dict(current_app=current_app, has_endpoint=has_endpoint, endpoint_url=endpoint_url)

    # --- Explicit blueprint registration ---
    with app.app_context():
        try:
            from app.auth import auth as auth_bp
            app.register_blueprint(auth_bp)
            app.logger.info("Registered blueprint: auth")
        except Exception as e:
            app.logger.warning(f"Auth blueprint not registered: {e}")

        try:
            from app.admin import admin as admin_bp
            app.register_blueprint(admin_bp)
            app.logger.info("Registered blueprint: admin")
        except Exception as e:
            app.logger.warning(f"Admin blueprint not registered: {e}")

        try:
            from app.appointments import appointments as appointments_bp
            app.register_blueprint(appointments_bp)
            app.logger.info("Registered blueprint: appointments")
        except Exception as e:
            app.logger.warning(f"Appointments blueprint not registered: {e}")

        try:
            from app.prescriptions import prescriptions as prescriptions_bp
            app.register_blueprint(prescriptions_bp)
            app.logger.info("Registered blueprint: prescriptions")
        except Exception as e:
            app.logger.warning(f"Prescriptions blueprint not registered: {e}")

        try:
            from app.assistant import assistant as assistant_bp
            app.register_blueprint(assistant_bp)
            app.logger.info("Registered blueprint: assistant")
        except Exception as e:
            app.logger.warning(f"Assistant blueprint not registered: {e}")

        # Hospital blueprint (variable is named `bp` in hospital.py)
        try:
            from app.hospital import bp as hospital_bp
            app.register_blueprint(hospital_bp)
            app.logger.info("Registered blueprint: hospital")
        except Exception as e:
            app.logger.warning(f"Hospital blueprint not registered: {e}")

        # Slot APIs
        try:
            from app.slot_booking import slot_booking as slot_booking_bp
            app.register_blueprint(slot_booking_bp)
            app.logger.info("Registered blueprint: slot_booking")
        except Exception as e:
            app.logger.warning(f"slot_booking blueprint not registered: {e}")

        # Availability (manage schedule)  ✅ FIXED: import the correct symbol `bp`
        try:
            from app.availability import bp as availability_bp
            app.register_blueprint(availability_bp)
            app.logger.info("Registered blueprint: availability")
        except Exception as e:
            app.logger.warning(f"availability blueprint not registered: {e}")

        # --- Ensure new tables exist (one-time auto-create) ---
        from sqlalchemy import inspect

        def _ensure_new_tables():
            try:
                from app.models import (
                    DoctorAvailability, DoctorBreak, DoctorException, AppointmentSlotLock
                )
                insp = inspect(db.engine)
                needed = {
                    "doctor_availabilities",
                    "doctor_breaks",
                    "doctor_exceptions",
                    "appointment_slot_locks",
                }
                existing = set(insp.get_table_names())
                missing = needed - existing
                if missing:
                    db.create_all()
                    app.logger.info("Created missing tables: %s", ", ".join(sorted(missing)))
            except Exception as e:
                app.logger.warning(f"Could not auto-create schedule tables: {e}")

        _ensure_new_tables()

    # ---- Fallback helpers ----
    def pick_first_template(*template_candidates: str) -> str:
        env = current_app.jinja_env
        last_exc = None
        for tpl in template_candidates:
            try:
                env.get_template(tpl)
                return tpl
            except TemplateNotFound as ex:
                last_exc = ex
                continue
        raise last_exc or TemplateNotFound(template_candidates[-1] if template_candidates else "unknown.html")

    def _build_context_for(endpoint: str):
        """
        Minimal context so fallbacks don't crash templates.
        Fills the common variables used by your templates without changing behavior
        when the real blueprint routes are present.
        """
        ctx = {}
        try:
            from app.models import (
                User, Patient, Doctor, BedRequest, Appointment, Bill, Medicine, Prescription
            )
        except Exception:
            User = Patient = Doctor = BedRequest = Appointment = Bill = Medicine = Prescription = None  # type: ignore

        role = getattr(current_user, "role", None) if current_user.is_authenticated else None

        # Doctor-related pages
        if any(endpoint.endswith(suffix) for suffix in (
            "doctor_dashboard", "doctor_appointments", "doctor_prescriptions", "doctor_bed_requests"
        )): 
            doc = None
            patients = []
            requests = []
            try:
                if role == "doctor" and Doctor:
                    doc = db.session.query(Doctor).filter_by(user_id=current_user.id).first()
                    if doc and Patient and Appointment:
                        pids = [pid for (pid,) in db.session.query(Appointment.patient_id)
                                .filter(Appointment.doctor_id == doc.id).distinct().all()]
                        if pids:
                            patients = db.session.query(Patient).filter(Patient.id.in_(pids)).all()
                    if doc and BedRequest:
                        requests = db.session.query(BedRequest).filter_by(doctor_id=doc.id).all()
            except Exception:
                pass
            if doc is None:
                username = getattr(current_user, "username", "Doctor") if current_user.is_authenticated else "Doctor"
                doc = SimpleNamespace(
                    user=SimpleNamespace(username=username),
                    specialization=None,
                    years_experience=0,
                )
            ctx.update({"doctor": doc, "doc": doc, "patients": patients, "requests": requests})

        # Patient-related pages + book_appointment
        if any(endpoint.endswith(suffix) for suffix in (
            "patient_dashboard", "patient_profile", "patient_profile_print",
            "patient_notifications", "patient_files", "patient_notes",
            "patient_appointments", "book_appointment"
        )):
            pat = None
            if role == "patient" and Patient:
                try:
                    pat = db.session.query(Patient).filter_by(user_id=current_user.id).first()
                except Exception:
                    pass
            if pat is None:
                username = getattr(current_user, "username", "Patient") if current_user.is_authenticated else "Patient"
                pat = SimpleNamespace(
                    user=SimpleNamespace(username=username),
                    age=None, gender=None, address=None,
                )
            ctx.update({"patient": pat, "pat": pat})

            # doctors (for compatibility) and specializations for dropdown
            doctors = []
            if Doctor:
                try:
                    doctors = db.session.query(Doctor).order_by(Doctor.id.asc()).all()
                except Exception:
                    pass

            specializations = []
            if Doctor:
                try:
                    rows = db.session.execute(
                        db.text("SELECT DISTINCT specialization FROM doctors WHERE specialization IS NOT NULL AND specialization <> '' ORDER BY specialization ASC")
                    ).all()
                    specializations = [r[0] for r in rows if r[0]]
                except Exception:
                    pass

            ctx.update({"doctors": doctors, "specializations": specializations})

        # Admin dashboard context
        if endpoint.endswith("admin_dashboard"):
            def _safe_count(model):
                try:
                    return db.session.query(model).count()
                except Exception:
                    return 0

            stats = SimpleNamespace(
                patients=_safe_count(Patient) if Patient else 0,
                doctors=_safe_count(Doctor) if Doctor else 0,
                admins=_safe_count(User) if User else 0,
                appointments=_safe_count(Appointment) if Appointment else 0,
                medicines=_safe_count(Medicine) if Medicine else 0,
                beds_total=0,
                beds_occupied=0,
                bills_paid=0,
                bills_pending=0,
            )
            if Bill:
                try:
                    stats.bills_paid = db.session.query(Bill).filter_by(status="paid").count()
                    stats.bills_pending = db.session.query(Bill).filter(Bill.status.in_(["unpaid", "pending"])).count()
                except Exception:
                    pass

            appt_chart = {"labels": ["Mon","Tue","Wed","Thu","Fri","Sat","Sun"], "data": [0,0,0,0,0,0,0]}
            pending_requests = []
            if BedRequest:
                try:
                    pending_requests = (
                        db.session.query(BedRequest)
                        .filter_by(status="pending")
                        .order_by(BedRequest.created_at.desc())
                        .limit(10)
                        .all()
                    )
                except Exception:
                    pass

            ctx.update({"stats": stats, "appt_chart": appt_chart, "pending_requests": pending_requests})

        # Admin medicines page context
        if endpoint.endswith("admin_medicines"):
            medicines = []
            if Medicine:
                try:
                    medicines = db.session.query(Medicine).order_by(Medicine.name.asc()).all()
                except Exception:
                    pass
            ctx.update({"medicines": medicines})

        # Admin create bill page context
        if endpoint.endswith("admin_create_bill"):
            patients = []
            doctors = []
            if Patient:
                try:
                    patients = db.session.query(Patient).all()
                except Exception:
                    pass
            if Doctor:
                try:
                    doctors = db.session.query(Doctor).all()
                except Exception:
                    pass
            ctx.update({"patients": patients, "doctors": doctors})

        return ctx

    def ensure_template_endpoint(endpoint: str, route: str, *template_candidates: str):
        """
        Install GET-only endpoint named `endpoint` if missing; renders chosen template
        with a minimal context built from the current user.
        """
        if endpoint in app.view_functions:
            return

        def _view():
            ctx = _build_context_for(endpoint)
            tpl = pick_first_template(*template_candidates)
            return render_template(tpl, **ctx)

        _view.__name__ = f"fallback__{endpoint.replace('.', '_')}"
        try:
            app.add_url_rule(route, endpoint=endpoint, view_func=_view, methods=["GET"])
            app.logger.info(f"Installed fallback endpoint: {endpoint} -> {route} ({', '.join(template_candidates)})")
        except Exception as e:
            app.logger.warning(f"Could not install fallback for {endpoint}: {e}")

    # --- Ensure commonly referenced hospital.* endpoints exist ---
    ensure_template_endpoint("hospital.patient_dashboard",      "/dashboard/patient",
                             "patient_dashboard.html")
    ensure_template_endpoint("hospital.doctor_dashboard",       "/dashboard/doctor",
                             "doctor_dashboard.html")
    ensure_template_endpoint("hospital.admin_dashboard",        "/dashboard/admin",
                             "admin_dashboard.html")

    ensure_template_endpoint("hospital.patient_profile",        "/patient/profile",
                             "patient_profile.html", "profile.html")
    ensure_template_endpoint("hospital.patient_profile_print",  "/patient/profile/print",
                             "patient_profile_print.html", "profile_print.html")
    ensure_template_endpoint("hospital.patient_notifications",  "/patient/notifications",
                             "patient_notifications.html", "notifications.html")

    ensure_template_endpoint("hospital.patient_appointments",   "/patient/appointments",
                             "my_appointments.html", "appointments_list.html", "appointments.html")
    ensure_template_endpoint("hospital.book_appointment",       "/patient/book",
                             "book_appointment.html")

    ensure_template_endpoint("hospital.doctor_appointments",    "/doctor/appointments",
                             "appointments_list.html", "doctor_appointments.html", "appointments.html")
    ensure_template_endpoint("hospital.doctor_prescriptions",   "/doctor/prescriptions",
                             "prescriptions.html", "prescriptions_list.html")
    ensure_template_endpoint("hospital.doctor_bed_requests",    "/doctor/bed-requests",
                             "doctor_bed_requests.html")

    ensure_template_endpoint("hospital.prescriptions_list",     "/patient/prescriptions",
                             "prescriptions_list.html", "prescriptions.html")
    ensure_template_endpoint("hospital.prescriptions",          "/prescriptions",
                             "prescriptions.html", "prescriptions_list.html")

    ensure_template_endpoint("hospital.patient_files",          "/patient/files",
                             "patient_files.html", "files.html", "documents.html")

    ensure_template_endpoint("hospital.patient_notes",          "/patient/notes",
                             "patient_notes.html", "add_patient_notes.html", "notes.html")

    ensure_template_endpoint("hospital.admin_medicines",        "/admin/medicines",
                             "admin_medicines.html", "medicines.html")

    ensure_template_endpoint("hospital.admin_create_bill",      "/admin/bills/create",
                             "admin_create_bill.html", "create_bill.html", "bill_create.html")

    # --- Root + health (unchanged behavior) ---
    @app.route("/")
    def index():
        try:
            return redirect(url_for("auth.login"))
        except Exception:
            return "<h2>Welcome to SymptoCare</h2>"

    @app.route("/health")
    def health():
        return {"status": "ok"}, 200

    logger.info("App created")
    return app
