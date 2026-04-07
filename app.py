# ============================================================
# KEYSEC Nexus Intelligence — Flask Application Factory
# File: app.py
# ============================================================

import os
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from flask import Flask, render_template, redirect, url_for
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager, current_user
from flask_wtf.csrf import CSRFProtect
from config import get_config

# Extensions (created here, bound to app in create_app)
db            = SQLAlchemy()
login_manager = LoginManager()
csrf          = CSRFProtect()


def create_app(config_class=None):
    app = Flask(__name__)

    # Config
    if config_class is None:
        config_class = get_config()
    app.config.from_object(config_class)

    # Keep session alive — prevent logout during long transcriptions
    from datetime import timedelta
    app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(hours=8)
    app.config['SESSION_COOKIE_SECURE'] = False

    # Ensure required directories exist
    for d in ["logs", "uploads/audio", "uploads/documents", "uploads/images", "exports"]:
        Path(d).mkdir(parents=True, exist_ok=True)

    # Extensions
    db.init_app(app)
    csrf.init_app(app)

    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "Please sign in to access KEYSEC Nexus."
    login_manager.login_message_category = "warning"

    @login_manager.user_loader
    def load_user(user_id):
        from models.user import User
        return db.session.get(User, int(user_id))

    # Logging
    _configure_logging(app)

    # Database — import ALL models first so SQLAlchemy registers every table
    with app.app_context():
        import models  # noqa triggers models/__init__.py which loads all models
        from models.license import License  # noqa
        db.create_all()
        _seed_admin()
        _seed_default_slang()

    # Blueprints
    from routes.reports        import reports_bp
    from routes.auth           import auth_bp
    from routes.dashboard      import dashboard_bp
    from routes.entities       import entities_bp
    from routes.communications import comms_bp
    from routes.intelligence   import intel_bp
    from routes.incidents      import incidents_bp
    from routes.admin          import admin_bp
    from routes.api            import api_bp
    from routes.knowledge      import knowledge_bp
    from routes.facilities     import facilities_bp
    from routes.jms            import jms_bp
    from routes.siem           import siem_bp
    from routes.risk           import risk_bp
    from routes.compliance     import compliance_bp
    from routes.video          import video_bp
    from routes.executive      import executive_bp
    from routes.threat_dashboard import threat_bp
    from routes.prea            import prea_bp
    from routes.gang            import gang_bp
    from routes.alerts          import alerts_bp
    from routes.kiosk           import kiosk_bp
    from routes.license         import license_bp
    from routes.setup           import setup_bp

    app.register_blueprint(auth_bp,       url_prefix="/auth")
    app.register_blueprint(reports_bp,    url_prefix="/reports")
    app.register_blueprint(dashboard_bp,  url_prefix="/dashboard")
    app.register_blueprint(entities_bp,   url_prefix="/entities")
    app.register_blueprint(comms_bp,      url_prefix="/comms")
    app.register_blueprint(intel_bp,      url_prefix="/intel")
    app.register_blueprint(incidents_bp,  url_prefix="/incidents")
    app.register_blueprint(admin_bp,      url_prefix="/admin")
    app.register_blueprint(api_bp,        url_prefix="/api/v1")
    app.register_blueprint(knowledge_bp,  url_prefix="/knowledge")
    app.register_blueprint(facilities_bp, url_prefix="/facilities")
    app.register_blueprint(jms_bp,        url_prefix="/jms")
    app.register_blueprint(siem_bp,       url_prefix="/siem")
    app.register_blueprint(risk_bp,       url_prefix="/risk")
    app.register_blueprint(compliance_bp, url_prefix="/compliance")
    app.register_blueprint(video_bp,      url_prefix="/video")
    app.register_blueprint(executive_bp,  url_prefix="/executive")
    app.register_blueprint(threat_bp,     url_prefix="/threat")
    app.register_blueprint(prea_bp,       url_prefix="/prea")
    app.register_blueprint(gang_bp,       url_prefix="/gang")
    app.register_blueprint(alerts_bp,     url_prefix="/alerts")
    app.register_blueprint(kiosk_bp,      url_prefix="/kiosk")
    app.register_blueprint(license_bp,    url_prefix="/license")
    app.register_blueprint(setup_bp,      url_prefix="/setup")

    # Root route — send to dashboard if logged in, otherwise login
    @app.route("/")
    def index():
        if current_user.is_authenticated:
            return redirect(url_for("dashboard.index"))
        return redirect(url_for("auth.login"))

    # Error handlers
    @app.errorhandler(403)
    def forbidden(e):
        return render_template("errors/403.html", error=e), 403

    @app.errorhandler(404)
    def not_found(e):
        return render_template("errors/404.html", error=e), 404

    @app.errorhandler(500)
    def server_error(e):
        app.logger.error(f"500: {e}")
        return render_template("errors/500.html", error=e), 500

    # Custom Jinja2 filters
    import os as _os
    app.jinja_env.filters["basename"] = lambda p: _os.path.basename(str(p)) if p else ""
    import json as _json
    app.jinja_env.filters["from_json"] = lambda s: _json.loads(s) if s else {}
    # unique filter
    app.jinja_env.filters["unique"] = lambda it: list(dict.fromkeys(it))

    # ── Facility context middleware ───────────────────────
    @app.before_request
    def inject_facility_context():
        """
        Determine active facility for every request.
        - Super admins: use session[active_facility_id] or first facility
        - Regular users: always use their assigned facility_id
        - Unauthed requests: skip
        """
        from flask_login import current_user
        from flask import g, session
        if not hasattr(current_user, "is_authenticated") or not current_user.is_authenticated:
            g.facility_id   = None
            g.facility_name = app.config.get("FACILITY_NAME", "Your Facility")
            return
        if current_user.role == "super_admin":
            g.facility_id   = session.get("active_facility_id") or current_user.facility_id
            g.facility_name = session.get("active_facility_name") or app.config.get("FACILITY_NAME", "Your Facility")
        else:
            g.facility_id   = current_user.facility_id
            g.facility_name = app.config.get("FACILITY_NAME", "Your Facility")
            if not g.facility_id:
                g.facility_id = app.config.get("DEFAULT_FACILITY_ID", "DEFAULT")

    # Inject variables into every template
    @app.context_processor
    def inject_globals():
        return {
            "app_name":      app.config.get("APP_NAME", "KEYSEC Nexus"),
            "app_version":   app.config.get("APP_VERSION", "1.0.0"),
            "facility_name": app.config.get("FACILITY_NAME", ""),
            "facility_id":   app.config.get("FACILITY_ID", ""),
            "llm_model":     app.config.get("LLM_MODEL_NAME", ""),
            "llm_provider":  app.config.get("LLM_PROVIDER_NAME", ""),
            "cjis_mode":     app.config.get("CJIS_MODE", True),
            "alerts_enabled": True,
        }

    app.logger.info(f"KEYSEC Nexus started | model={app.config.get('LLM_MODEL_NAME')}")
    return app


def _seed_admin():
    from models.user import User
    if not User.query.filter_by(username="admin").first():
        admin = User(
            username="admin",
            email="admin@keysec.local",
            full_name="System Administrator",
            role="admin",
            is_active=True,
            must_change_password=True,
        )
        admin.set_password("ChangeMe123!")
        db.session.add(admin)
        db.session.commit()
        print("[DB] Default admin created: admin / ChangeMe123!")
    else:
        print("[DB] Admin already exists.")


def _seed_default_slang():
    from models.slang import SlangTerm
    terms = [
        ("green",       "marijuana",         "drug",          "high"),
        ("butter",      "heroin",            "drug",          "high"),
        ("ice",         "methamphetamine",   "drug",          "high"),
        ("ticket",      "contraband item",   "contraband",    "medium"),
        ("kite",        "written note",      "communication", "low"),
        ("shank",       "weapon/knife",      "weapon",        "critical"),
        ("shiv",        "weapon/knife",      "weapon",        "critical"),
        ("strap",       "weapon/firearm",    "weapon",        "critical"),
        ("click",       "gang affiliation",  "gang",          "high"),
        ("homie",       "gang associate",    "gang",          "medium"),
        ("the man",     "authority/officer", "evasion",       "medium"),
        ("po-po",       "law enforcement",   "evasion",       "low"),
        ("five-oh",     "law enforcement",   "evasion",       "low"),
        ("drop a kite", "send a message",    "communication", "low"),
        ("city",        "cigarettes",        "contraband",    "medium"),
        ("rocket fuel", "pruno/alcohol",     "drug",          "high"),
    ]
    added = 0
    for term, meaning, category, risk in terms:
        if not SlangTerm.query.filter_by(term=term).first():
            db.session.add(SlangTerm(
                term=term, meaning=meaning,
                category=category, risk_level=risk,
                confirmed=True, source="system_default",
            ))
            added += 1
    if added:
        db.session.commit()
        print(f"[DB] Seeded {added} slang terms.")


def _configure_logging(app):
    fmt = logging.Formatter(
        "[%(asctime)s] %(levelname)s %(module)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )
    fh = RotatingFileHandler("logs/app.log", maxBytes=5*1024*1024, backupCount=5)
    fh.setFormatter(fmt)
    ch = logging.StreamHandler()
    ch.setFormatter(fmt)
    app.logger.addHandler(fh)
    app.logger.addHandler(ch)
    app.logger.setLevel(logging.DEBUG if app.debug else logging.INFO)
