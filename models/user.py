# ============================================================
# KEYSEC Nexus Intelligence — User Model
# File: models/user.py
# ============================================================
# CJIS-compliant user accounts with role-based access control.
# Roles: admin | analyst | supervisor | read_only
# ============================================================

from datetime import datetime, timezone
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash
from app import db


class User(UserMixin, db.Model):
    """
    Platform user account.
    Supports CJIS-required audit fields: last login, failed attempts,
    account lock, and password change tracking.
    """
    __tablename__ = "users"

    id            = db.Column(db.Integer, primary_key=True)
    username      = db.Column(db.String(64), unique=True, nullable=False, index=True)
    email         = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    full_name     = db.Column(db.String(128), nullable=False)
    badge_number  = db.Column(db.String(32), nullable=True)
    department    = db.Column(db.String(64), nullable=True)

    # --- Facility Scoping ---
    facility_id   = db.Column(db.String(32), db.ForeignKey("facilities.id"), nullable=True)
    facility      = db.relationship("Facility", foreign_keys=[facility_id])

    # --- Role-Based Access Control ---
    # admin      : full access including user management
    # analyst    : full intel access, no user management
    # supervisor : read + approve narratives
    # read_only  : view only, no edits
    role          = db.Column(db.String(32), default="analyst", nullable=False)

    # --- Account State ---
    is_active         = db.Column(db.Boolean, default=True, nullable=False)
    is_locked         = db.Column(db.Boolean, default=False, nullable=False)
    failed_login_count = db.Column(db.Integer, default=0)
    locked_at         = db.Column(db.DateTime, nullable=True)

    # --- CJIS Compliance Fields ---
    last_login_at       = db.Column(db.DateTime, nullable=True)
    last_login_ip       = db.Column(db.String(45), nullable=True)
    password_changed_at = db.Column(db.DateTime, nullable=True)
    must_change_password = db.Column(db.Boolean, default=True)  # Force on first login

    # --- MFA (TOTP — Google Authenticator compatible) ---
    mfa_enabled   = db.Column(db.Boolean, default=False, nullable=False)
    mfa_secret    = db.Column(db.String(64), nullable=True)   # Base32 TOTP secret
    mfa_confirmed = db.Column(db.Boolean, default=False)      # True after first verify

    # --- Password History (prevent reuse of last 10) ---
    password_history = db.Column(db.Text, nullable=True)      # JSON list of old hashes

    # --- Password Expiry (CJIS: 90-day maximum) ---
    password_expires_at = db.Column(db.DateTime, nullable=True)
    PASSWORD_EXPIRY_DAYS = 90

    # --- Timestamps ---
    created_at  = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at  = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc),
                            onupdate=lambda: datetime.now(timezone.utc))

    # --- Relationships ---
    # foreign_keys must be explicit — AuditLog has multiple FK columns pointing to users
    audit_logs    = db.relationship("AuditLog", back_populates="user",
                                    lazy="dynamic", cascade="all, delete-orphan",
                                    foreign_keys="[AuditLog.user_id]")

    # --- Role Constants ---
    ROLES = {
        "super_admin": "Super Administrator",   # Cross-facility access
        "admin":       "Administrator",
        "analyst":     "Intelligence Analyst",
        "supervisor":  "Supervisor",
        "read_only":   "Read Only",
    }


    def check_password(self, password: str) -> bool:
        """Verify password against stored hash."""
        return check_password_hash(self.password_hash, password)

    @staticmethod
    def validate_password_complexity(password: str) -> list[str]:
        """
        CJIS-compliant password validation.
        Returns list of errors (empty = valid).
        """
        import re
        errors = []
        if len(password) < 12:
            errors.append("Password must be at least 12 characters")
        if not re.search(r"[A-Z]", password):
            errors.append("Must contain at least one uppercase letter")
        if not re.search(r"[a-z]", password):
            errors.append("Must contain at least one lowercase letter")
        if not re.search(r"[0-9]", password):
            errors.append("Must contain at least one number")
        if not re.search(r"[^A-Za-z0-9]", password):
            errors.append("Must contain at least one special character (!@#$%^&*...)")
        return errors

    def is_password_reused(self, new_password: str) -> bool:
        """Check if new password matches any of the last 10 used passwords."""
        import json
        if not self.password_history:
            return False
        history = json.loads(self.password_history)
        for old_hash in history[-10:]:
            if check_password_hash(old_hash, new_password):
                return True
        return False

    def set_password(self, password: str) -> None:
        """Hash and store password. Maintains history and sets expiry."""
        import json
        from datetime import timedelta
        # Save current hash to history before changing
        if self.password_hash:
            history = json.loads(self.password_history) if self.password_history else []
            history.append(self.password_hash)
            self.password_history = json.dumps(history[-10:])  # keep last 10

        self.password_hash          = generate_password_hash(password)
        self.password_changed_at    = datetime.now(timezone.utc)
        self.password_expires_at    = datetime.now(timezone.utc) + timedelta(days=self.PASSWORD_EXPIRY_DAYS)
        self.must_change_password   = False

    @property
    def password_expired(self) -> bool:
        """True if password has exceeded 90-day CJIS limit."""
        if not self.password_expires_at:
            return False
        exp = self.password_expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) > exp

    @property
    def days_until_password_expiry(self) -> int:
        """Days remaining before password expires. Negative = already expired."""
        if not self.password_expires_at:
            return self.PASSWORD_EXPIRY_DAYS
        exp = self.password_expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        delta = exp - datetime.now(timezone.utc)
        return delta.days

    # --- MFA methods ---
    def generate_mfa_secret(self) -> str:
        """Generate a new TOTP secret. Call before showing QR code."""
        import pyotp
        self.mfa_secret    = pyotp.random_base32()
        self.mfa_confirmed = False
        return self.mfa_secret

    def get_mfa_uri(self, issuer: str = "KEYSEC Nexus") -> str:
        """TOTP provisioning URI for QR code generation."""
        import pyotp
        totp = pyotp.TOTP(self.mfa_secret)
        return totp.provisioning_uri(name=self.username, issuer_name=issuer)

    def verify_mfa_token(self, token: str) -> bool:
        """Verify a 6-digit TOTP token. Window=1 allows 30s clock drift."""
        if not self.mfa_secret:
            return False
        import pyotp
        totp = pyotp.TOTP(self.mfa_secret)
        return totp.verify(token, valid_window=1)

    def enable_mfa(self, token: str) -> bool:
        """Confirm and enable MFA after user verifies first token."""
        if self.verify_mfa_token(token):
            self.mfa_enabled   = True
            self.mfa_confirmed = True
            return True
        return False

    def record_login(self, ip: str) -> None:
        """Update login tracking fields after successful auth."""
        self.last_login_at = datetime.now(timezone.utc)
        self.last_login_ip = ip
        self.failed_login_count = 0
        self.is_locked = False

    def record_failed_login(self, max_attempts: int = 5) -> None:
        """Increment failed login counter and lock if threshold reached."""
        self.failed_login_count += 1
        if self.failed_login_count >= max_attempts:
            self.is_locked = True
            self.locked_at = datetime.now(timezone.utc)

    def has_role(self, *roles) -> bool:
        """Check if user has any of the specified roles."""
        return self.role in roles

    def can_edit(self) -> bool:
        return self.role in ("admin", "analyst")

    def can_admin(self) -> bool:
        return self.role in ("admin", "super_admin")

    def is_super_admin(self) -> bool:
        return self.role == "super_admin"

    def can_access_facility(self, facility_id: str) -> bool:
        """Super admins can access any facility. Others only their own."""
        if self.role == "super_admin":
            return True
        return self.facility_id == facility_id

    def can_approve(self) -> bool:
        return self.role in ("admin", "supervisor")

    @property
    def role_display(self) -> str:
        return self.ROLES.get(self.role, self.role)

    def __repr__(self) -> str:
        return f"<User {self.username} [{self.role}]>"
