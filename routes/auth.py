# ============================================================
# KEYSEC Nexus Intelligence — Authentication Routes
# File: routes/auth.py
# ============================================================

import logging
from flask import Blueprint, render_template, redirect, url_for, flash, request
from flask_login import login_user, logout_user, login_required, current_user
from app import db
from models.user import User
from models.audit import AuditLog

logger = logging.getLogger(__name__)
auth_bp = Blueprint("auth", __name__)


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        remember = bool(request.form.get("remember"))

        user = User.query.filter_by(username=username).first()

        if not user or not user.check_password(password):
            # Log failed attempt
            if user:
                user.record_failed_login()
                db.session.commit()
                AuditLog.log(
                    action=AuditLog.ACTION_AUTH_FAILED,
                    username=username,
                    ip_address=request.remote_addr,
                    description=f"Failed login for user '{username}'",
                    status="failure",
                )
                db.session.commit()
                if user.is_locked:
                    flash("Account locked after too many failed attempts. Contact administrator.", "danger")
                    return render_template("auth/login.html")
            flash("Invalid username or password.", "danger")
            return render_template("auth/login.html")

        if not user.is_active:
            flash("Account is inactive. Contact administrator.", "danger")
            return render_template("auth/login.html")

        if user.is_locked:
            flash("Account is locked. Contact administrator.", "danger")
            return render_template("auth/login.html")

        # Successful login
        user.record_login(request.remote_addr)
        db.session.commit()
        from flask import session
        session.permanent = True
        login_user(user, remember=remember)

        AuditLog.log(
            action=AuditLog.ACTION_AUTH_LOGIN,
            user_id=user.id,
            username=user.username,
            ip_address=request.remote_addr,
            description=f"Successful login from {request.remote_addr}",
        )
        db.session.commit()

        if user.must_change_password:
            flash("You must change your password before continuing.", "warning")
            return redirect(url_for("auth.change_password"))

        next_page = request.args.get("next")
        return redirect(next_page or url_for("dashboard.index"))

    return render_template("auth/login.html")


@auth_bp.route("/logout")
@login_required
def logout():
    AuditLog.log(
        action=AuditLog.ACTION_AUTH_LOGOUT,
        user_id=current_user.id,
        username=current_user.username,
        ip_address=request.remote_addr,
        description="User logged out",
    )
    db.session.commit()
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

        if not current_user.check_password(current_pw):
            flash("Current password is incorrect.", "danger")
            return render_template("auth/change_password.html")

        if new_pw != confirm_pw:
            flash("New passwords do not match.", "danger")
            return render_template("auth/change_password.html")

        if len(new_pw) < 12:
            flash("Password must be at least 12 characters.", "danger")
            return render_template("auth/change_password.html")

        current_user.set_password(new_pw)
        db.session.commit()

        AuditLog.log(
            action=AuditLog.ACTION_USER_PASSWD,
            user_id=current_user.id,
            username=current_user.username,
            ip_address=request.remote_addr,
            description="Password changed successfully",
        )
        db.session.commit()

        flash("Password changed successfully.", "success")
        return redirect(url_for("dashboard.index"))

    return render_template("auth/change_password.html")
