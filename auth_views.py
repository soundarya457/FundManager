"""Login, sign up, guest mode, logout and the forgot-password (OTP by email) pages."""
import logging
import sqlite3

from flask import Blueprint, flash, g, redirect, render_template, request, session, url_for

import auth
import database
import mailer

bp = Blueprint("auth", __name__)
log = logging.getLogger("fund_manager.auth")

OTP_SUBJECT = "Your Fund Manager password reset OTP"
OTP_BODY = ("Your Fund Manager password reset OTP is {otp}.\n\n"
            "It is valid for 10 minutes. Do not share it with anyone.\n"
            "If you did not ask to reset your password, you can ignore this email.\n")
MAIL_FAILED = "We could not send the email right now. Please try again in a few minutes."
NO_MAIL_SERVICE = ("Email sending is not set up on this server yet, so no email was sent. "
                   "The app owner can add the Gmail details (see README, Email setup).")
SENT_NOTICE = ("If this email address has an account, a 6-digit OTP has been sent to it. "
               "It is valid for 10 minutes. Please check your Spam folder too.")
EMAIL_HELP = "Enter a valid email address, for example name@gmail.com."


def safe_next(value):
    """Only allow going back to a page of this app (never to another website)."""
    value = (value or "").strip()
    if value.startswith("/") and not value.startswith("//") and "\\" not in value and "\n" not in value:
        return value
    return ""


def start_session(user):
    session.clear()                      # new session = new CSRF token (no session fixation)
    session["uid"] = user["id"]
    session["sv"] = user["session_version"]
    session.permanent = not user["is_guest"]


# ------------------------------------------------------------------- login
@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.user and not g.user["is_guest"]:
        return redirect(url_for("index"))
    next_url = safe_next(request.values.get("next"))
    if request.method == "POST":
        email = auth.normalize_email(request.form.get("email"))
        password = request.form.get("password", "")
        error, user = None, None
        if email is None:
            error = EMAIL_HELP
        else:
            conn = database.get_db()
            try:
                user = auth.authenticate(conn, email, password)
                if user is None:
                    error = "Incorrect email or password."
            except auth.Throttled as e:
                error = str(e)
            finally:
                conn.commit()                # keeps the record of a failed attempt
                conn.close()
        if not error:
            start_session(user)
            flash(f"Welcome back, {user['name']}.", "success")
            return redirect(next_url or url_for("index"))
        flash(error, "error")
    return render_template("auth/login.html", email=request.form.get("email", ""), next=next_url)


# ------------------------------------------------------------------ sign up
@bp.route("/signup", methods=["GET", "POST"])
def signup():
    if g.user and not g.user["is_guest"]:
        return redirect(url_for("index"))
    form = {"name": request.form.get("name", ""), "email": request.form.get("email", "")}
    if request.method == "POST":
        errors = []
        name, name_error = auth.clean_person_name(form["name"])
        if name_error:
            errors.append(name_error)
        email = auth.normalize_email(form["email"])
        if email is None:
            errors.append(EMAIL_HELP)
        password = request.form.get("password", "")
        password_error = auth.check_password(password, request.form.get("confirm", ""), email)
        if password_error:
            errors.append(password_error)

        if not errors:
            conn = database.get_db()
            try:
                if g.user and g.user["is_guest"]:
                    user_id = auth.upgrade_guest(conn, g.user["id"], name, email, password)   # keeps guest records
                else:
                    user_id = auth.create_user(conn, name, email, password)
                conn.commit()
                user = auth.get_user(conn, user_id)
            except (ValueError, sqlite3.IntegrityError):
                conn.rollback()
                errors.append("An account with this email address already exists. Please log in instead.")
            finally:
                conn.close()
        if not errors:
            start_session(user)
            flash(f"Account created. Welcome, {user['name']}.", "success")
            return redirect(url_for("index"))
        for e in errors:
            flash(e, "error")
    return render_template("auth/signup.html", form=form)


# -------------------------------------------------------------- guest / logout
@bp.route("/guest", methods=["POST"])
def guest():
    if g.user:
        return redirect(url_for("index"))
    conn = database.get_db()
    try:
        user_id = auth.create_guest(conn)
        conn.commit()
        user = auth.get_user(conn, user_id)
    finally:
        conn.close()
    start_session(user)
    flash("You are using guest mode. Your records are temporary.", "success")
    return redirect(url_for("index"))


@bp.route("/logout", methods=["POST"])
def logout():
    if g.user and g.user["is_guest"]:
        conn = database.get_db()
        try:
            auth.delete_user(conn, g.user["id"])          # a guest's workspace disappears on exit
            conn.commit()
        finally:
            conn.close()
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("auth.login"))


# ---------------------------------------------------------- forgot password
def _send_otp(email):
    """Creates an OTP and emails it. Returns an error message, or None when the flow can continue.
    Behaves the same whether or not the address has an account."""
    conn = database.get_db()
    try:
        try:
            otp = auth.start_password_reset(conn, email)
        except auth.Throttled as e:
            conn.commit()
            return str(e)
        conn.commit()
    finally:
        conn.close()
    if otp:
        try:
            mailer.send_email(email, OTP_SUBJECT, OTP_BODY.format(otp=otp))
        except mailer.MailError as e:
            log.error("Could not send OTP email: %s", e)
            conn = database.get_db()
            try:
                auth.undo_otp_request(conn, email)
                conn.commit()
            finally:
                conn.close()
            return MAIL_FAILED
    return None


def _sent_message():
    """What to tell the user after the OTP step. Honest when no real email service is configured."""
    if mailer.provider_name() == "console":
        return NO_MAIL_SERVICE, "warning"
    return SENT_NOTICE, "success"


@bp.route("/forgot", methods=["GET", "POST"])
def forgot():
    if request.method == "POST":
        email = auth.normalize_email(request.form.get("email"))
        if email is None:
            flash("Enter the email address you signed up with, for example name@gmail.com.", "error")
        else:
            error = _send_otp(email)
            if error:
                flash(error, "error")
            else:
                session.pop("reset_uid", None)
                session["otp_email"] = email
                flash(*_sent_message())
                return redirect(url_for("auth.forgot_verify"))
    return render_template("auth/forgot.html", email=request.form.get("email", ""))


@bp.route("/forgot/verify", methods=["GET", "POST"])
def forgot_verify():
    email = session.get("otp_email")
    if not email:
        return redirect(url_for("auth.forgot"))
    if request.method == "POST":
        conn = database.get_db()
        try:
            user_id, message = auth.verify_otp(conn, email, request.form.get("otp", ""))
            conn.commit()                                  # keeps the wrong-attempt count
        finally:
            conn.close()
        if user_id:
            session.pop("otp_email", None)
            session["reset_uid"] = user_id
            session["reset_until"] = auth.now() + auth.RESET_SESSION_TTL
            return redirect(url_for("auth.forgot_reset"))
        flash(message, "error")
    return render_template("auth/verify.html", masked=auth.mask_email(email))


@bp.route("/forgot/resend", methods=["POST"])
def forgot_resend():
    email = session.get("otp_email")
    if not email:
        return redirect(url_for("auth.forgot"))
    error = _send_otp(email)
    if error:
        flash(error, "error")
    else:
        flash(*_sent_message())
    return redirect(url_for("auth.forgot_verify"))


@bp.route("/forgot/reset", methods=["GET", "POST"])
def forgot_reset():
    user_id = session.get("reset_uid")
    if not user_id or session.get("reset_until", 0) < auth.now():
        session.pop("reset_uid", None)
        session.pop("reset_until", None)
        flash("Your reset session has expired. Please start again.", "error")
        return redirect(url_for("auth.forgot"))
    if request.method == "POST":
        password = request.form.get("password", "")
        conn = database.get_db()
        try:
            user = auth.get_user(conn, user_id)
            error = auth.check_password(password, request.form.get("confirm", ""), user["email"] if user else None)
            if not error and user:
                auth.set_new_password(conn, user_id, password)
                conn.commit()
        finally:
            conn.close()
        if error:
            flash(error, "error")
        else:
            session.pop("reset_uid", None)
            session.pop("reset_until", None)
            flash("Your password has been updated. Please log in with your new password.", "success")
            return redirect(url_for("auth.login"))
    return render_template("auth/reset.html")
