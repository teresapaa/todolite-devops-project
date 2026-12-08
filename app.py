import logging
import os
from datetime import timedelta
from cachelib import FileSystemCache
from flask import Flask, g, jsonify
from flask_session import Session
from flask_wtf.csrf import CSRFProtect
from dotenv import load_dotenv
from sqlalchemy import inspect, text
from models import db

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

EXPERIMENT_FLAGS = ("empty_state_nudge", "priority_flag")


def add_missing_columns():
    """Tiny migration: older todo.db files predate the toggle columns."""
    existing = {column["name"] for column in inspect(db.engine).get_columns("todo")}
    new_columns = {"flagged": "BOOLEAN NOT NULL DEFAULT 0", "completed_at": "DATETIME"}
    with db.engine.begin() as connection:
        for name, ddl in new_columns.items():
            if name not in existing:
                connection.execute(text(f"ALTER TABLE todo ADD COLUMN {name} {ddl}"))


csrf = CSRFProtect()

# Browser-side defense in depth, sent with every response. The templates load only
# static/app.js and static/app.css, so the CSP needs no inline or third-party sources.
# Google login is a plain link plus redirects, so form-action 'self' does not affect it.
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
}


def env_flag(name, default):
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes")


def create_app(test_config=None):
    app = Flask(__name__)
    # Secrets come only from the environment (.env locally, GitHub Secrets in CI/CD).
    # No hardcoded fallback: a known default key would let anyone forge CSRF tokens.
    app.config["SECRET_KEY"] = os.getenv("SECRET_KEY")
    app.config["SQLALCHEMY_DATABASE_URI"] = os.getenv("DATABASE_URL", "sqlite:///todo.db")
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

    # Google OIDC client (Google Cloud Console -> APIs & Services -> Credentials).
    app.config["GOOGLE_CLIENT_ID"] = os.getenv("GOOGLE_CLIENT_ID")
    app.config["GOOGLE_CLIENT_SECRET"] = os.getenv("GOOGLE_CLIENT_SECRET")
    # Optional comma-separated allow list, e.g. "ntust.edu.tw"; empty allows every Google account.
    app.config["ALLOWED_EMAIL_DOMAINS"] = [
        d.strip().lower() for d in os.getenv("ALLOWED_EMAIL_DOMAINS", "").split(",") if d.strip()
    ]

    # Server-side sessions: the cookie only carries a random session id, the data
    # lives on the server, so logout really invalidates the session.
    app.config.update(
        SESSION_TYPE="cachelib",
        SESSION_PERMANENT=True,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        SESSION_COOKIE_HTTPONLY=True,
        # Secure by default; set SESSION_COOKIE_SECURE=false only for local http.
        SESSION_COOKIE_SECURE=env_flag("SESSION_COOKIE_SECURE", True),
        SESSION_COOKIE_SAMESITE="Lax",
    )

    if test_config:
        app.config.update(test_config)
    if not app.config.get("SECRET_KEY"):
        raise RuntimeError(
            "SECRET_KEY is not set. Put it in .env (local) or in GitHub Secrets (CI/CD); "
            "generate one with: python -c 'import secrets; print(secrets.token_hex(32))'"
        )
    missing = [k for k in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET") if not app.config.get(k)]
    if missing:
        raise RuntimeError(f"{', '.join(missing)} not set. Put them in .env (local) or in GitHub Secrets (CI/CD).")
    if "SESSION_CACHELIB" not in app.config:
        # File-based store under instance/ (git-ignored); shared by all workers on one host.
        app.config["SESSION_CACHELIB"] = FileSystemCache(
            os.path.join(app.instance_path, "sessions"),
            threshold=5000,
            default_timeout=int(app.config["PERMANENT_SESSION_LIFETIME"].total_seconds()),
        )

    db.init_app(app)
    Session(app)
    csrf.init_app(app)

    from admin import admin_bp
    from auth import auth_bp, init_oauth
    from authz import authz_bp
    from todos import todos_bp
    init_oauth(app)
    app.register_blueprint(authz_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(todos_bp)
    app.register_blueprint(admin_bp)
    with app.app_context():
        db.create_all()
        add_missing_columns()

    @app.after_request
    def set_security_headers(response):
        # setdefault: a route that needs a different value can still set its own header.
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    @app.get("/healthz")
    def healthz():
        # Lets the operator confirm what the running server sees, e.g. after a kill switch.
        # Same values the server decides with: a broken rollout shows as the clamped number
        # and a flag that is not an object shows as off, instead of the raw file content.
        from flags import clamp_rollout, killed_flags, load_flags
        killed = killed_flags()
        return jsonify(status="ok", flags={
            name: {"enabled": isinstance(cfg, dict) and cfg.get("enabled") is True
                   and name not in killed,
                   "rollout": clamp_rollout(cfg), "killed": name in killed}
            for name, cfg in load_flags().items()
        })

    @app.errorhandler(500)
    def server_error(error):
        # Guardrail: count server errors per variant of each experiment flag.
        from authz import feature_enabled
        from metrics import record
        db.session.rollback()
        user = g.get("user")
        if user is not None:
            for name in EXPERIMENT_FLAGS:
                record("error", name, "on" if feature_enabled(name) else "off", user.id)
        return "Internal server error", 500

    return app


if __name__ == "__main__":
    create_app().run()
