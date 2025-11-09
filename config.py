# config.py
from urllib.parse import quote_plus
import os

class Config:
    # Main Flask secret key (used for sessions, CSRF, cookies)
    SECRET_KEY = os.environ.get("SECRET_KEY", "change-me-to-a-strong-random-value")

    # ✅ Admin secret key for creating admin accounts
    # If not provided via environment, defaults to "letmein"
    ADMIN_CREATE_SECRET = os.environ.get("ADMIN_CREATE_SECRET", "letmein")
    # ✅ Optional: If you want admin secret to be SAME as SECRET_KEY instead:
    # ADMIN_CREATE_SECRET = os.environ.get("ADMIN_CREATE_SECRET", SECRET_KEY)

    # Database credentials
    DB_USER = os.environ.get("DB_USER", "root")
    DB_PASSWORD = os.environ.get("DB_PASSWORD", "laxmi@%123")  # your password
    DB_HOST = os.environ.get("DB_HOST", "localhost")
    DB_PORT = os.environ.get("DB_PORT", "3306")
    DB_NAME = os.environ.get("DB_NAME", "symptocareai")

    # Percent-encode the password so special chars don't break the URI
    SQLALCHEMY_DATABASE_URI = (
        f"mysql+pymysql://{DB_USER}:{quote_plus(DB_PASSWORD)}@{DB_HOST}:{DB_PORT}/{DB_NAME}"
    )

    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Flask-Login optional message
    LOGIN_MESSAGE = "Please login to access that page."
