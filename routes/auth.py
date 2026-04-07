# ============================================================
# KEYSEC Nexus — Authentication Routes
# File: routes/auth.py
# ============================================================
# CJIS-compliant auth:
#   - Password complexity (12+ chars, upper, lower, number, special)
#   - 90-day password expiry
#   - Account lockout after 5 failed attempts
#   - TOTP MFA (Google Authenticator compatible)
#   - Password history (no reuse of last 10)
#   - Session permanence (8hr)
# ============================================================

import logging
from datetime import datetime, timezone

from flask import (Blueprint, render_template, redirect, url_for,
                   request, flash, session, current_app, jsonify,
                   make_response)
from flask_login import (login_user, logout_user, login_required,
                          current_user)

from app import db
from models.user import User
from models.audit import AuditLog

logger = logging.getLogger(__name__)
auth_bp = Blueprint("auth", __name__)

MAX_FAILED_ATTEMPTS = 5


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))

    if request.method == "POST":
        username   = request.form.get("username", "").strip()
        password   = request.form.get("password", "")
        remember   = bool(request.form.get("remember"))
        client_ip  = request.headers.get("X-Forwarded-For", request.remote_addr)

        user = User.query.filter_by(username=username).first()

        # Unknown user
        if not user:
            flash("Invalid username or password.", "danger")
            return render_template("auth/login.html")

        # Locked account
        if user.is_locked:
            flash("Account locked due to failed login attempts. Contact an administrator.", "danger")
            AuditLog.log(
                action=AuditLog.ACTION_AUTH_FAILED,
                username=username,
                ip_address=client_ip,
                description=f"Login attempt on locked account: {username}",
            )
            db.session.commit()
            return render_template("auth/login.html")

        # Wrong password
        if not user.check_password(password):
            user.record_failed_login(MAX_FAILED_ATTEMPTS)
            remaining = MAX_FAILED_ATTEMPTS - user.failed_login_count
            AuditLog.log(
                action=AuditLog.ACTION_AUTH_FAILED,
                username=username,
                ip_address=client_ip,
                description=f"Failed login for {username} (attempt {user.failed_login_count})",
            )
            db.session.commit()
            if user.is_locked:
                flash("Account locked after too many failed attempts. Contact an administrator.", "danger")
            else:
                flash(f"Invalid username or password. {max(0,remaining)} attempts remaining.", "danger")
            return render_template("auth/login.html")

        # Inactive account
        if not user.is_active:
            flash("Account is inactive. Contact an administrator.", "danger")
            return render_template("auth/login.html")

        # MFA check — if enabled, require token before logging in
        if user.mfa_enabled and user.mfa_confirmed:
            mfa_token = request.form.get("mfa_token", "").strip()
            if not mfa_token:
                # Show MFA input form
                session["pending_user_id"] = user.id
                return render_template("auth/login.html", mfa_required=True, username=username)
            if not user.verify_mfa_token(mfa_token):
                user.record_failed_login(MAX_FAILED_ATTEMPTS)
                db.session.commit()
                flash("Invalid MFA code. Try again.", "danger")
                return render_template("auth/login.html", mfa_required=True, username=username)
            # Clear pending state
            session.pop("pending_user_id", None)

        # Successful login
        session.permanent = True
        user.record_login(client_ip)
        login_user(user, remember=remember)

        AuditLog.log(
            action=AuditLog.ACTION_AUTH_LOGIN,
            user_id=user.id,
            username=user.username,
            ip_address=client_ip,
            description=f"Successful login from {client_ip}",
        )
        db.session.commit()

        # Force password change
        if user.must_change_password or user.password_expired:
            flash("Your password must be changed before continuing.", "warning")
            return redirect(url_for("auth.change_password"))

        # Warn if expiry approaching (within 14 days)
        if 0 < user.days_until_password_expiry <= 14:
            flash(f"Your password expires in {user.days_until_password_expiry} days.", "warning")

        next_page = request.args.get("next")
        return redirect(next_page or url_for("dashboard.index"))

    # GET — check if MFA pending
    mfa_required = "pending_user_id" in session
    return render_template("auth/login.html", mfa_required=mfa_required)


@auth_bp.route("/logout")
@login_required
def logout():
    AuditLog.log(
        action=AuditLog.ACTION_AUTH_LOGOUT,
        user_id=current_user.id,
        username=current_user.username,
        description="User logged out",
    )
    db.session.commit()
    session.clear()
    logout_user()
    flash("You have been logged out.", "info")
    return redirect(url_for("auth.login"))


@auth_bp.route("/change-password", methods=["GET", "POST"])
@login_required
def change_password():
    if request.method == "POST":
        current_pw  = request.form.get("current_password", "")
        new_pw      = request.form.get("new_password", "")
        confirm_pw  = request.form.get("confirm_password", "")

        # Verify current password
        if not current_user.check_password(current_pw):
            flash("Current password is incorrect.", "danger")
            return render_template("auth/change_password.html")

        # Confirm match
        if new_pw != confirm_pw:
            flash("New passwords do not match.", "danger")
            return render_template("auth/change_password.html")

        # Complexity check
        errors = User.validate_password_complexity(new_pw)
        if errors:
            for e in errors:
                flash(e, "danger")
            return render_template("auth/change_password.html")

        # History check
        if current_user.is_password_reused(new_pw):
            flash("You cannot reuse any of your last 10 passwords.", "danger")
            return render_template("auth/change_password.html")

        # Same as current
        if current_user.check_password(new_pw):
            flash("New password must be different from your current password.", "danger")
            return render_template("auth/change_password.html")

        current_user.set_password(new_pw)

        AuditLog.log(
            action="auth.password_changed",
            user_id=current_user.id,
            username=current_user.username,
            description="Password changed successfully",
        )
        db.session.commit()
        flash("Password changed successfully.", "success")
        return redirect(url_for("dashboard.index"))

    expiry_warning = None
    if current_user.password_expired:
        expiry_warning = "Your password has expired. You must set a new password."
    elif current_user.days_until_password_expiry <= 14:
        expiry_warning = f"Your password expires in {current_user.days_until_password_expiry} days."

    return render_template("auth/change_password.html", expiry_warning=expiry_warning)


# ── MFA Setup ────────────────────────────────────────────────

@auth_bp.route("/mfa/setup")
@login_required
def mfa_setup():
    """Show QR code for MFA setup."""
    if not current_user.mfa_secret:
        current_user.generate_mfa_secret()
        db.session.commit()

    uri    = current_user.get_mfa_uri()
    qr_b64 = _generate_qr_b64(uri)

    return render_template("auth/mfa_setup.html",
                           secret=current_user.mfa_secret,
                           qr_b64=qr_b64)


@auth_bp.route("/mfa/enable", methods=["POST"])
@login_required
def mfa_enable():
    """Verify first TOTP token and enable MFA."""
    token = request.form.get("token", "").strip()
    if current_user.enable_mfa(token):
        AuditLog.log(
            action="auth.mfa_enabled",
            user_id=current_user.id,
            username=current_user.username,
            description="MFA enabled successfully",
        )
        db.session.commit()
        flash("MFA enabled. Your account is now protected.", "success")
    else:
        flash("Invalid code. Please try again.", "danger")
    return redirect(url_for("auth.mfa_setup"))


@auth_bp.route("/mfa/disable", methods=["POST"])
@login_required
def mfa_disable():
    """Disable MFA (requires password confirmation)."""
    password = request.form.get("password", "")
    if not current_user.check_password(password):
        flash("Incorrect password.", "danger")
        return redirect(url_for("auth.mfa_setup"))

    current_user.mfa_enabled   = False
    current_user.mfa_confirmed = False
    current_user.mfa_secret    = None

    AuditLog.log(
        action="auth.mfa_disabled",
        user_id=current_user.id,
        username=current_user.username,
        description="MFA disabled",
    )
    db.session.commit()
    flash("MFA disabled.", "warning")
    return redirect(url_for("auth.mfa_setup"))


@auth_bp.route("/mfa/regenerate", methods=["POST"])
@login_required
def mfa_regenerate():
    """Generate a fresh MFA secret (invalidates old authenticator entry)."""
    current_user.generate_mfa_secret()
    db.session.commit()
    flash("New MFA secret generated. Scan the new QR code.", "warning")
    return redirect(url_for("auth.mfa_setup"))


def _generate_qr_b64(uri: str) -> str:
    """Generate base64-encoded QR code PNG for embedding in HTML."""
    try:
        import qrcode
        import io
        import base64
        qr = qrcode.QRCode(version=1, box_size=6, border=2)
        qr.add_data(uri)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode()
    except Exception as e:
        logger.error(f"QR generation failed: {e}")
        return ""
