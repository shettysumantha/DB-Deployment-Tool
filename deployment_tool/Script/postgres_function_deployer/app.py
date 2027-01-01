import os
import hmac
import hashlib
import re
import secrets
import threading
import time
from collections import deque
from io import BytesIO
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin

from flask import Flask, abort, flash, g, jsonify, redirect, render_template, request, send_file, send_from_directory, session, url_for
from PIL import Image, ImageOps, UnidentifiedImageError
import psycopg2
from psycopg2.errors import CheckViolation, UniqueViolation
from werkzeug.exceptions import HTTPException, InternalServerError

from core.config.config import ADMIN_BOOTSTRAP_PASSKEY, DEBUG, EXPECTED_FUNCTIONS, EXPECTED_TABLES, HOST, PG_DEFAULTS, PG_PASSWORD, PORT, SECRET_KEY, SESSION_TIMEOUT_MINUTES, TABLE_NAME_PATTERN
from core.airflow.airflow_client import AirflowError, airflow_base_url_from_environment, airflow_client_from_environment
from core.airflow.registry import list_registered_dags, register_dag, unregister_dag
from core.ai_assistant.ollama_service import AssistantError, UnsafePromptError, assistant_enabled, configured_model, generate_answer, generate_sql
from core.database.db_service import clean_config, safe_error, test_connection
from core.error_logging import DatabaseErrorLogHandler, count_error_logs, list_error_logs
from core.module_registry.module_service import ModuleCodeConflictError, check_module_health, convert_menu_to_module, create_internal_module, deregister_module, get_launch_target, get_module_by_code, list_api_endpoints, list_assignable_api_catalog, list_available_modules, list_configured_api_catalog, list_module_api_catalog_assignments, list_module_api_endpoint_assignments, list_module_permissions, list_modules as registered_modules, list_navigation_menus, list_parent_menus, module_permission, register_module, save_external_api, save_internal_api, save_module_permissions, set_api_enabled, set_module_enabled, sync_internal_api_catalog, sync_internal_api_endpoints, update_module, validate_module_registration
from core.security.security_service import UserNotFoundError, admin_exists, audit_event, authenticate, change_password, complete_password_reset, create_bootstrap_admin, create_user, credential_reveal_is_locked, delete_menu, get_profile, get_user_management_detail, get_user_management_edit_data, has_permission, initialize_security, list_menus, list_modules, list_role_permissions, list_roles, list_user_management_data, list_user_management_page, list_users, logout, record_failed_login, request_password_reset, save_menu, save_permissions, save_role, security_connection, update_profile, update_user, user_has_role, user_menus, user_roles, user_session_state, verify_user_password
from modules.database_management.credential_service import connection_config, delete_database, get_database, get_database_password, list_databases, save_database, update_database
from modules.database_management.operations_service import execute_read_query, inspect_database, validate_read_query, vacuum_analyze
from modules.db_compare.services.backup_service import create_backup, safe_backup_path
from modules.db_compare.services.comparison_service import compare_functions
from modules.db_compare.services.deployment_service import deploy_records
from modules.db_compare.services.function_service import parse_expected
from modules.db_compare.services.notification_service import send_deployment_notification
from modules.db_compare.services.registry_service import application_database_configured, ensure_registry, insert_backup, search_backups, update_status
from modules.db_compare.services.sql_generator import generate_script
from modules.db_compare.services.table_deployment_service import deploy_tables, generate_table_script
from modules.db_compare.services.table_service import _signature as table_signature, compare_tables, fetch_selected as fetch_tables, fetch_table_names, parse_expected as parse_table_names

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "generated_scripts"
app = Flask(__name__)
AVATAR_DIR = Path(app.instance_path) / "profile_avatars"
app.config.update(SECRET_KEY=SECRET_KEY, MAX_CONTENT_LENGTH=2 * 1024 * 1024)
app.config.update(
    SESSION_COOKIE_NAME="dba_platform_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("FLASK_COOKIE_SECURE", "false").lower() == "true",
    PERMANENT_SESSION_LIFETIME=timedelta(minutes=SESSION_TIMEOUT_MINUTES),
)
vault = {}
app.extensions["credential_vault"] = vault
_bootstrap_failures = {}
_bootstrap_failures_lock = threading.Lock()
_security_init_failure_logged = False
_security_database_available = False
_request_metrics = deque(maxlen=2000)
_request_metrics_lock = threading.Lock()
_application_started_at = time.monotonic()


def ensure_security_initialized():
    global _security_database_available, _security_init_failure_logged
    try:
        initialize_security()
        _security_database_available = True
        _security_init_failure_logged = False
        return True
    except Exception:
        _security_database_available = False
        if not _security_init_failure_logged:
            app.logger.exception("Required security database objects are unavailable; retrying validation on the next request")
            _security_init_failure_logged = True
        return False


with app.app_context():
    ensure_security_initialized()

if not any(
    isinstance(handler, DatabaseErrorLogHandler)
    for handler in app.logger.handlers
):
    app.logger.addHandler(DatabaseErrorLogHandler())


def bootstrap_rate_limited(remote_addr):
    now = time.monotonic()
    with _bootstrap_failures_lock:
        failures = [stamp for stamp in _bootstrap_failures.get(remote_addr, []) if now - stamp < 900]
        _bootstrap_failures[remote_addr] = failures
        return len(failures) >= 5


def record_bootstrap_failure(remote_addr):
    now = time.monotonic()
    with _bootstrap_failures_lock:
        failures = [stamp for stamp in _bootstrap_failures.get(remote_addr, []) if now - stamp < 900]
        failures.append(now)
        _bootstrap_failures[remote_addr] = failures


def clear_bootstrap_failures(remote_addr):
    with _bootstrap_failures_lock:
        _bootstrap_failures.pop(remote_addr, None)


@app.errorhandler(403)
def forbidden(_error):
    if request.path.startswith("/api/"):
        return jsonify({"error": "Access denied."}), 403
    return render_template("shared/error.html", code=403, title="Access Denied", message="You do not have permission to access this page."), 403


@app.errorhandler(404)
def not_found(_error):
    return render_template("shared/error.html", code=404, title="Page Not Found", message="The requested page could not be found."), 404


@app.errorhandler(Exception)
def handle_unexpected_error(error):
    if isinstance(error, HTTPException) and not isinstance(error, InternalServerError):
        return error

    original = getattr(error, "original_exception", None) or error
    g.error_http_status = 500
    app.logger.error(
        "Unhandled application error",
        exc_info=(type(original), original, original.__traceback__),
    )
    if request.path.startswith("/api/"):
        return jsonify({"error": "An internal server error occurred."}), 500
    return render_template(
        "shared/error.html",
        code=500,
        title="Internal Server Error",
        message="The server encountered an internal error. Contact an administrator with the request ID.",
    ), 500


# @app.before_request
# def enforce_login():
#     if request.endpoint in {"login", "health", "static"} or request.path.startswith("/static/"):
#         return None
#     if not session.get("user_id"):
#         if request.path.startswith("/api/"):
#             return jsonify({"error": "Authentication required."}), 401
#         return redirect(url_for("login", next=request.full_path))
#     session.permanent = True
#     return None

@app.before_request
def start_request_metrics():
    g.request_id = secrets.token_hex(16)
    session.pop("active_database_id", None)
    if not request.path.startswith("/static/") and request.path != "/health":
        g.request_started_at = time.perf_counter()


@app.after_request
def record_request_metrics(response):
    if hasattr(g, "request_id"):
        response.headers["X-Request-ID"] = g.request_id
    started_at = getattr(g, "request_started_at", None)
    if started_at is not None:
        sample = {
            "timestamp": time.time(),
            "endpoint": request.url_rule.rule if request.url_rule else "unmatched",
            "method": request.method,
            "status": response.status_code,
            "duration_ms": round((time.perf_counter() - started_at) * 1000, 2),
        }
        with _request_metrics_lock:
            _request_metrics.append(sample)
    return response


@app.before_request
def enforce_login():

    if request.path == "/health" or request.path.startswith("/static/"):
        return None

    ensure_security_initialized()

    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        expected = session.get("_csrf_token", "")
        supplied = request.form.get("csrf_token", "") or request.headers.get("X-CSRFToken", "")
        if not expected or not supplied or not secrets.compare_digest(expected, supplied):
            if request.endpoint == "login_submit":
                next_url = request.form.get("next", "").strip()
                session.clear()
                app.logger.info("Login form rejected because its CSRF token was missing or expired")
                login_args = {"error": "csrf"}
                if next_url:
                    login_args["next"] = next_url
                return redirect(url_for("login", **login_args))
            abort(400)

    if request.path in {"/login", "/admin/bootstrap", "/admin/register", "/forgot-password", "/api/module-manifest"} or request.path.startswith("/reset-password/"):
        return None

    if not session.get("user_id"):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Authentication required."}), 401
        return redirect(url_for("login", next=request.full_path))

    try:
        state = user_session_state(session["user_id"])
    except Exception:
        app.logger.exception("Session account status lookup failed")
        session.clear()
        if request.path.startswith("/api/"):
            return jsonify({"error": "Authentication service unavailable."}), 503
        return redirect(url_for("login"))
    if not state or not state["is_active"] or state["session_version"] != session.get("session_version"):
        session.clear()
        if request.path.startswith("/api/"):
            return jsonify({"error": "Authentication required."}), 401
        return redirect(url_for("login"))

    if state["must_change_password"] and request.endpoint not in {"profile_password", "logout_route"}:
        return redirect(url_for("profile_password"))

    session.permanent = True

@app.context_processor
def security_context():
    try:
        menus = user_menus(session["user_id"]) if session.get("user_id") else []
    except Exception:
        menus = []

    csrf_token = session.setdefault("_csrf_token", secrets.token_urlsafe(32))
    try:
        roles = user_roles(session["user_id"]) if session.get("user_id") else []
    except Exception:
        roles = []
    return {"sidebar_menus": menus, "csrf_token": csrf_token, "current_roles": roles}


@app.get("/login")
def login():

    if request.args.get("force") == "1":
        session.clear()

    if session.get("user_id"):
        return redirect(url_for("dashboard"))

    message = "Password changed successfully. Please login." if request.args.get("changed") else None
    login_error = (
        "Your sign-in page expired. Please sign in again."
        if request.args.get("error") == "csrf"
        else None
    )
    return render_template(
        "authentication/login.html",
        error=login_error,
        **login_page_context(
            admin_login_checked=request.args.get("admin") == "1",
            show_admin_access=request.args.get("admin") == "1",
            show_admin_registration=request.args.get("register") == "1",
        ),
        success=message,
    )


def login_page_context(
    *, admin_login_checked=False, show_admin_access=False,
    show_admin_registration=False, login_identifier="", bootstrap_values=None,
    field_errors=None, bootstrap_message=None,
):
    try:
        has_admin = admin_exists()
    except Exception:
        app.logger.exception("Admin setup status check failed")
        has_admin = False
    return {
        "admin_exists": has_admin,
        "show_admin_access": show_admin_access or admin_login_checked,
        "show_admin_registration": show_admin_registration and not has_admin,
        "admin_login_checked": admin_login_checked,
        "login_identifier": login_identifier,
        "bootstrap_values": bootstrap_values or {},
        "field_errors": field_errors or {},
        "bootstrap_message": bootstrap_message,
    }


@app.post("/login")
def login_submit():

    identifier = request.form.get("identifier", "").strip()
    password = request.form.get("password", "")
    admin_login = request.form.get("admin_login") == "on"

    try:
        user = authenticate(identifier, password, admin_required=admin_login)
    except Exception:
        app.logger.exception("Authentication database request failed")
        user = None

    if user and user.get("admin_access_denied"):
        record_failed_login(identifier)
        return render_template(
            "authentication/login.html",
            error="This account does not have Admin access.",
            **login_page_context(admin_login_checked=True, show_admin_access=True, login_identifier=identifier),
        ), 403

    if user:
        session.clear()
        session.permanent = True
        session.update({
            "user_id": user["user_id"],
            "username": user["username"],
            "session_version": user["session_version"],
        })
        if user["must_change_password"]:
            return redirect(url_for("profile_password"))
        next_url = request.form.get("next", "").strip()
        if next_url.rstrip("?") == url_for("profile_password"):
            return redirect(url_for("profile_password"))
        if (
            next_url.startswith("/")
            and not next_url.startswith("//")
            and "\\" not in next_url
        ):
            return redirect(next_url)
        return redirect(url_for("dashboard"))

    record_failed_login(identifier)

    return render_template(
        "authentication/login.html",
        error="Invalid username or password.",
        **login_page_context(admin_login_checked=admin_login, show_admin_access=admin_login, login_identifier=identifier),
    ), 401


@app.route("/admin/register", methods=["GET", "POST"], endpoint="admin_register")
@app.route("/admin/bootstrap", methods=["GET", "POST"], endpoint="admin_bootstrap")
def admin_bootstrap():
    if request.method == "GET" and request.path == "/admin/bootstrap":
        return redirect(url_for("admin_register"))

    data = request.form.to_dict() if request.method == "POST" else {}
    values = {"username": data.get("username", "").strip(), "email": data.get("email", "").strip()}

    def registration_response(message=None, field=None, status=400, *, already_exists=False, success=None):
        field_errors = {field: message} if field else {}
        return render_template(
            "authentication/admin_register.html",
            error=None if field else message,
            success=success,
            already_exists=already_exists,
            values=values,
            field_errors=field_errors,
        ), status

    try:
        admin_exists()
    except Exception:
        app.logger.exception("Admin registration database check failed for local authentication database")
        return registration_response("Unable to connect to the local authentication database.", status=503)
    if request.method == "GET":
        return render_template("authentication/admin_register.html", values={}, field_errors={})

    remote_addr = request.remote_addr or "unknown"
    if bootstrap_rate_limited(remote_addr):
        try:
            audit_event("ADMIN_BOOTSTRAP_FAILED", details={"reason": "rate_limited"})
        except Exception:
            app.logger.exception("Admin bootstrap rate-limit audit write failed")
        return registration_response("Too many failed attempts. Try again in 15 minutes.", "passkey", 429)

    passkey = data.get("passkey", "")
    if not passkey:
        record_bootstrap_failure(remote_addr)
        try:
            audit_event("ADMIN_BOOTSTRAP_FAILED", details={"reason": "missing_passkey"})
        except Exception:
            app.logger.exception("Admin bootstrap failure audit write failed")
        return registration_response("Admin passkey is required.", "passkey")
    if not ADMIN_BOOTSTRAP_PASSKEY or not hmac.compare_digest(passkey, ADMIN_BOOTSTRAP_PASSKEY):
        record_bootstrap_failure(remote_addr)
        try:
            audit_event("ADMIN_BOOTSTRAP_FAILED", details={"reason": "invalid_passkey"})
        except Exception:
            app.logger.exception("Admin bootstrap failure audit write failed")
        return registration_response("Passkey is wrong.", "passkey")

    if not values["username"]:
        return registration_response("Username is required.", "username")
    if not values["email"]:
        return registration_response("Email is required.", "email")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", values["email"]):
        return registration_response("Enter a valid email address.", "email")
    if not data.get("password"):
        return registration_response("Password is required.", "password")
    if not data.get("confirm_password"):
        return registration_response("Confirm password is required.", "confirm_password")
    if data.get("password") != data.get("confirm_password"):
        try:
            audit_event("ADMIN_BOOTSTRAP_FAILED", details={"reason": "password_mismatch"})
        except Exception:
            app.logger.exception("Admin bootstrap failure audit write failed")
        return registration_response("Passwords do not match.", "confirm_password")
    try:
        create_bootstrap_admin(data, ADMIN_BOOTSTRAP_PASSKEY)
        clear_bootstrap_failures(remote_addr)
        return render_template(
            "authentication/admin_register.html",
            success="Admin account created successfully. Please login.",
            login_url=url_for("login", admin="1"),
            values=values,
            field_errors={},
        )
    except ValueError as exc:
        message = str(exc)
        field = "username" if "Username already exists" in message else "email" if "Email already exists" in message else None
        return registration_response(message, field)
    except Exception:
        app.logger.exception("Admin registration failed")
        return registration_response("Unable to create Admin account.")


@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "POST":
        identifier = request.form.get("identifier", "").strip()
        try:
            reset = request_password_reset(identifier)
            if reset and reset["token"]:
                reset_url = url_for("reset_password", token=reset["token"], _external=True)
                if reset["email"]:
                    from modules.db_compare.services.notification_service import send_password_reset_email
                    try:
                        send_password_reset_email(reset["email"], reset_url)
                    except Exception:
                        if DEBUG:
                            app.logger.info("Development password reset URL: %s", reset_url)
                        else:
                            app.logger.exception("Password reset email delivery failed")
                elif DEBUG:
                    app.logger.info("Development password reset URL: %s", reset_url)
        except Exception:
            app.logger.exception("Password reset request failed")
        return render_template("authentication/forgot_password.html", message="If the account exists, password reset instructions have been provided.")
    return render_template("authentication/forgot_password.html")


@app.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    if request.method == "POST":
        password = request.form.get("password", "")
        if password != request.form.get("confirm_password", ""):
            return render_template("authentication/reset_password.html", token=token, error="Passwords do not match."), 400
        try:
            if complete_password_reset(token, password):
                return render_template("authentication/login.html", success="Password reset successfully. Please login.")
        except ValueError as exc:
            return render_template("authentication/reset_password.html", token=token, error=str(exc)), 400
        except Exception:
            app.logger.exception("Password reset completion failed")
        return render_template("authentication/reset_password.html", token=token, error="This reset link is invalid or expired."), 400
    return render_template("authentication/reset_password.html", token=token)


def _store_profile_avatar(upload):
    content = upload.read(2 * 1024 * 1024 + 1)
    if not content:
        raise ValueError("Choose an image file to upload.")
    if len(content) > 2 * 1024 * 1024:
        raise ValueError("Profile images must be 2 MB or smaller.")

    try:
        with Image.open(BytesIO(content)) as candidate:
            if candidate.format not in {"PNG", "JPEG", "WEBP"}:
                raise ValueError("Upload a PNG, JPEG, or WebP image.")
            candidate.verify()
        with Image.open(BytesIO(content)) as image:
            if image.width * image.height > 16_000_000:
                raise ValueError("Profile image dimensions are too large.")
            image = ImageOps.exif_transpose(image)
            image.thumbnail((1024, 1024))
            if image.mode not in {"RGB", "RGBA"}:
                image = image.convert("RGBA" if "transparency" in image.info else "RGB")
            output = BytesIO()
            image.save(output, format="WEBP", quality=82, method=5)
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("The uploaded file is not a valid supported image.") from exc

    key = f"{secrets.token_hex(20)}.webp"
    AVATAR_DIR.mkdir(parents=True, exist_ok=True)
    (AVATAR_DIR / key).write_bytes(output.getvalue())
    return key


def _delete_profile_avatar(avatar_key):
    if isinstance(avatar_key, str) and re.fullmatch(r"[a-f0-9]{40}\.webp", avatar_key):
        (AVATAR_DIR / avatar_key).unlink(missing_ok=True)


@app.get("/profile")
def profile():
    try:
        user_profile = get_profile(session["user_id"])
    except psycopg2.Error as exc:
        _log_user_operation_error("profile query", exc)
        return render_template(
            "shared/error.html", code=503, title="Profile Unavailable",
            message="Profile information could not be loaded.",
        ), 503
    if user_profile is None:
        abort(404)
    return render_template("authentication/profile.html", profile=user_profile)


@app.get("/api/profile")
def profile_api():
    try:
        user_profile = get_profile(session["user_id"])
    except psycopg2.Error as exc:
        _log_user_operation_error("profile query", exc)
        return jsonify({"error": "Profile information could not be loaded."}), 503
    if user_profile is None:
        return jsonify({"error": "Profile not found."}), 404
    user_profile["avatar_url"] = (
        url_for("profile_avatar") if user_profile.get("avatar_key") else None
    )
    return jsonify({"profile": user_profile})


@app.post("/api/profile")
def update_profile_api():
    try:
        old_profile = get_profile(session["user_id"])
    except psycopg2.Error as exc:
        _log_user_operation_error("profile update preflight", exc)
        return jsonify({"error": "Profile could not be loaded."}), 503
    if old_profile is None:
        return jsonify({"error": "Profile not found."}), 404

    upload = request.files.get("avatar")
    avatar_key = None
    try:
        if upload and upload.filename:
            avatar_key = _store_profile_avatar(upload)
        profile_data = update_profile(
            session["user_id"], request.form, avatar_key=avatar_key
        )
    except ValueError as exc:
        if avatar_key:
            _delete_profile_avatar(avatar_key)
        return jsonify({"error": str(exc)}), 400
    except UniqueViolation:
        if avatar_key:
            _delete_profile_avatar(avatar_key)
        return jsonify({"error": "That email address is already in use."}), 409
    except psycopg2.Error as exc:
        if avatar_key:
            _delete_profile_avatar(avatar_key)
        _log_user_operation_error("profile update", exc)
        status = 503 if isinstance(exc, psycopg2.OperationalError) else 500
        return jsonify({"error": "Profile could not be saved."}), status

    if avatar_key and old_profile.get("avatar_key") != avatar_key:
        _delete_profile_avatar(old_profile.get("avatar_key"))
    profile_data["username"] = old_profile["username"]
    profile_data["avatar_key"] = avatar_key or old_profile.get("avatar_key")
    session["full_name"] = profile_data.get("full_name") or profile_data["username"]
    profile_data["avatar_url"] = (
        url_for("profile_avatar") if profile_data.get("avatar_key") else None
    )
    return jsonify({"profile": profile_data})


@app.get("/profile/avatar")
def profile_avatar():
    try:
        user_profile = get_profile(session["user_id"])
    except psycopg2.Error as exc:
        _log_user_operation_error("profile avatar query", exc)
        abort(503)
    avatar_key = (user_profile or {}).get("avatar_key")
    if not isinstance(avatar_key, str) or not re.fullmatch(r"[a-f0-9]{40}\.webp", avatar_key):
        abort(404)
    return send_from_directory(AVATAR_DIR, avatar_key, mimetype="image/webp", max_age=3600)


@app.route("/profile/password", methods=["GET", "POST"])
def profile_password():
    if request.method == "POST":
        password = request.form.get("new_password", "")
        if password != request.form.get("confirm_password", ""):
            return render_template("authentication/profile_password.html", error="New passwords do not match."), 400
        try:
            if not change_password(session["user_id"], request.form.get("current_password", ""), password):
                return render_template("authentication/profile_password.html", error="Current password is incorrect."), 400
            session.clear()
            return redirect(url_for("login", changed="1"))
        except ValueError as exc:
            return render_template("authentication/profile_password.html", error=str(exc)), 400
        except Exception:
            app.logger.exception("Password change failed")
            return render_template("authentication/profile_password.html", error="Unable to change password."), 400
    return render_template("authentication/profile_password.html")

@app.post("/logout")
def logout_route():
    if session.get("user_id"):
        try:
            logout(session["user_id"], session.get("username", ""))
        except Exception:
            pass
    session.clear()
    return redirect(url_for("login"))


@app.get("/")
@app.get("/dashboard")
def dashboard():
    return render_template(
        "shared/dashboard.html",
        assistant_enabled=assistant_enabled(),
    )


@app.get("/assistant")
def assistant_page():
    enabled = assistant_enabled()
    can_run_sql = _permission_granted("SQL_QUERY_TOOL", "can_execute")
    return render_template(
        "ai_assistant/index.html",
        assistant_enabled=enabled,
        assistant_model=configured_model(),
        can_run_sql=can_run_sql,
        databases=list_databases() if can_run_sql else [],
        connected_database=_connected_database_record() if can_run_sql else None,
    )


@app.post("/api/assistant/chat")
def assistant_chat_api():
    if not assistant_enabled():
        return jsonify({"error": "The local AI assistant is disabled."}), 503

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "A JSON object is required."}), 400
    prompt = payload.get("message")
    if not isinstance(prompt, str):
        return jsonify({"error": "Enter a question for the assistant."}), 400

    try:
        answer = generate_answer(prompt)
    except UnsafePromptError as exc:
        return jsonify({"error": str(exc)}), 400
    except AssistantError as exc:
        return jsonify({"error": str(exc)}), 503

    return jsonify({"answer": answer})


@app.post("/api/assistant/sql")
def assistant_sql_api():
    if not assistant_enabled():
        return jsonify({"error": "The local AI assistant is disabled."}), 503
    require_permission("SQL_QUERY_TOOL", "can_execute")
    record = _connected_database_record()
    if not record:
        return jsonify({"error": "Connect to a saved database connection first."}), 409

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or not isinstance(payload.get("message"), str):
        return jsonify({"error": "Enter a question for the assistant."}), 400

    try:
        sql = generate_sql(payload["message"])
        validate_read_query(sql)
    except UnsafePromptError as exc:
        return jsonify({"error": str(exc)}), 400
    except ValueError as exc:
        return jsonify({"error": f"The generated query was rejected: {exc}"}), 422
    except AssistantError as exc:
        return jsonify({"error": str(exc)}), 503

    return jsonify({"sql": sql})


@app.post("/api/assistant/execute")
def assistant_execute_sql_api():
    require_permission("SQL_QUERY_TOOL", "can_execute")
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "A JSON object is required."}), 400
    if payload.get("approved") is not True:
        return jsonify({"error": "Review and approve the query before execution."}), 400

    record = _connected_database_record()
    if not record:
        return jsonify({"error": "Connect to a saved database connection first."}), 409
    g.database_error_context = {
        "id": record["id"],
        "name": record["databaseName"],
        "host": record["host"],
    }

    try:
        sql = validate_read_query(payload.get("sql"))
    except ValueError as exc:
        audit_event(
            "AI_SQL_BLOCKED",
            actor_id=session["user_id"],
            details={"database_id": record["id"], "reason": "query_validation"},
        )
        return jsonify({"error": str(exc)}), 400

    sql_hash = hashlib.sha256(sql.encode("utf-8")).hexdigest()
    audit_details = {
        "database_id": record["id"],
        "database_name": record["databaseName"],
        "sql_sha256": sql_hash,
    }
    audit_event(
        "AI_SQL_EXECUTION_APPROVED",
        actor_id=session["user_id"],
        details=audit_details,
    )

    try:
        result = execute_read_query(
            _payload_config({"database_id": record["id"]}),
            sql,
        )
    except ValueError as exc:
        audit_event(
            "AI_SQL_EXECUTION_FAILED",
            actor_id=session["user_id"],
            details={**audit_details, "error_type": type(exc).__name__},
        )
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        app.logger.exception(
            "AI assistant query failed for saved database connection %s",
            record["id"],
        )
        audit_event(
            "AI_SQL_EXECUTION_FAILED",
            actor_id=session["user_id"],
            details={**audit_details, "error_type": type(exc).__name__},
        )
        status = 503 if isinstance(exc, psycopg2.OperationalError) else 400
        return jsonify({"error": safe_error(exc)}), status

    audit_event(
        "AI_SQL_EXECUTED",
        actor_id=session["user_id"],
        details={
            **audit_details,
            "row_count": len(result["rows"]),
            "truncated": result["truncated"],
        },
    )
    return jsonify(result)


@app.get("/api/assistant/audit-log")
def assistant_audit_log_api():
    with security_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT action, details, created_at
                FROM app_security.audit_logs
                WHERE user_id = %s
                  AND action LIKE 'AI!_SQL!_%%' ESCAPE '!'
                ORDER BY created_at DESC, audit_id DESC
                LIMIT 100
                """,
                (session["user_id"],),
            )
            rows = cur.fetchall()

    events = []
    for action, details, created_at in rows:
        details = details if isinstance(details, dict) else {}
        events.append({
            "action": action,
            "database": details.get("database_name", "—"),
            "row_count": details.get("row_count"),
            "sql_sha256": details.get("sql_sha256"),
            "timestamp": created_at.isoformat(),
        })
    return jsonify({"events": events})


@app.get("/airflow")
def airflow_page():
    require_permission("AIRFLOW", "can_view")
    try:
        airflow_base_url = airflow_base_url_from_environment()
    except AirflowError:
        airflow_base_url = ""
    airflow_api_configured = bool(
        airflow_base_url
        and os.getenv("AIRFLOW_API_USERNAME", "").strip()
        and os.getenv("AIRFLOW_API_PASSWORD", "")
    )
    registry_error = None
    try:
        airflow_dags = list_registered_dags()
    except psycopg2.Error:
        app.logger.exception("Airflow workflow registry could not be loaded")
        airflow_dags = []
        registry_error = (
            "The Airflow workflow registry is unavailable. Apply the "
            "20270102_airflow_workflow_registry.sql migration."
        )
    return render_template(
        "airflow/index.html",
        airflow_base_url=airflow_base_url,
        airflow_api_configured=airflow_api_configured,
        airflow_dags=airflow_dags,
        airflow_registry_error=registry_error,
        can_manage_airflow=_permission_granted("AIRFLOW", "can_execute"),
        can_pause_airflow=_permission_granted("AIRFLOW", "can_edit"),
        can_admin_airflow=user_has_role(session["user_id"], "ADMIN"),
    )


@app.get("/api/airflow/overview")
def airflow_overview_api():
    require_permission("AIRFLOW", "can_view")
    page = max(1, request.args.get("page", 1, type=int) or 1)
    try:
        return jsonify(
            airflow_client_from_environment().overview(
                list_registered_dags(),
                run_page=page,
            )
        )
    except AirflowError as exc:
        return jsonify({"error": str(exc)}), exc.status_code
    except psycopg2.Error:
        app.logger.exception("Airflow workflow registry could not be loaded")
        return jsonify({
            "error": "The Airflow workflow registry is unavailable. Apply the "
            "20270102_airflow_workflow_registry.sql migration."
        }), 503


@app.get("/api/admin/airflow/dags")
def airflow_registry_options_api():
    if not user_has_role(session["user_id"], "ADMIN"):
        abort(403)
    require_permission("AIRFLOW", "can_view")
    try:
        client = airflow_client_from_environment()
        registered = {dag["dag_id"] for dag in list_registered_dags()}
        dags = [
            {
                "dag_id": dag["dag_id"],
                "display_name": dag.get("dag_display_name") or dag["dag_id"],
                "description": dag.get("description") or "",
                "schedule": (
                    dag.get("timetable_description")
                    or dag.get("schedule_interval")
                    or "Unknown"
                ),
                "registered": dag["dag_id"] in registered,
            }
            for dag in client.discovered_dags()
            if isinstance(dag.get("dag_id"), str)
        ]
        return jsonify({"dags": dags})
    except AirflowError as exc:
        return jsonify({"error": str(exc)}), exc.status_code
    except psycopg2.Error:
        app.logger.exception("Airflow workflow registry could not be loaded")
        return jsonify({
            "error": "The Airflow workflow registry is unavailable. Apply the "
            "20270102_airflow_workflow_registry.sql migration."
        }), 503


@app.post("/api/admin/airflow/dags")
def register_airflow_dag_api():
    if not user_has_role(session["user_id"], "ADMIN"):
        abort(403)
    require_permission("AIRFLOW", "can_create")
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Provide an Airflow DAG ID."}), 400
    dag_id = str(payload.get("dag_id", "")).strip()

    try:
        discovered = {
            dag.get("dag_id"): dag
            for dag in airflow_client_from_environment().discovered_dags()
            if isinstance(dag.get("dag_id"), str)
        }
        airflow_dag = discovered.get(dag_id)
        if airflow_dag is None:
            return jsonify({"error": "The DAG is not currently available in Airflow."}), 404
        registered = register_dag(
            dag_id,
            str(airflow_dag.get("dag_display_name") or dag_id)[:250],
            str(airflow_dag.get("description") or "")[:4000],
            session["user_id"],
        )
    except AirflowError as exc:
        return jsonify({"error": str(exc)}), exc.status_code
    except psycopg2.Error:
        app.logger.exception("Airflow workflow could not be registered")
        return jsonify({"error": "The Airflow workflow could not be registered."}), 503
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"dag": registered}), 201


@app.delete("/api/admin/airflow/dags/<dag_id>")
def unregister_airflow_dag_api(dag_id):
    if not user_has_role(session["user_id"], "ADMIN"):
        abort(403)
    require_permission("AIRFLOW", "can_delete")
    try:
        if not unregister_dag(dag_id):
            return jsonify({"error": "The Airflow workflow is not registered."}), 404
    except psycopg2.Error:
        app.logger.exception("Airflow workflow could not be unregistered")
        return jsonify({"error": "The Airflow workflow could not be unregistered."}), 503
    return jsonify({"success": True})


@app.post("/api/airflow/dags/<dag_id>/runs")
def trigger_airflow_dag_api(dag_id):
    require_permission("AIRFLOW", "can_execute")
    try:
        if dag_id not in {dag["dag_id"] for dag in list_registered_dags()}:
            return jsonify({"error": "This Airflow workflow is not available."}), 404
    except psycopg2.Error:
        app.logger.exception("Airflow workflow registry could not be loaded")
        return jsonify({
            "error": "The Airflow workflow registry is unavailable. Apply the "
            "20270102_airflow_workflow_registry.sql migration."
        }), 503

    run_id = f"manual__{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{secrets.token_hex(4)}"
    try:
        run = airflow_client_from_environment().trigger_dag(dag_id, run_id)
    except AirflowError as exc:
        return jsonify({"error": str(exc)}), exc.status_code
    return jsonify({"run": run}), 202


@app.post("/api/airflow/dags/<dag_id>/pause")
def set_airflow_dag_paused_api(dag_id):
    require_permission("AIRFLOW", "can_edit")
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or not isinstance(payload.get("paused"), bool):
        return jsonify({"error": "Choose whether to pause or resume the DAG."}), 400
    try:
        if dag_id not in {dag["dag_id"] for dag in list_registered_dags()}:
            return jsonify({"error": "This Airflow workflow is not available."}), 404
        paused = airflow_client_from_environment().set_dag_paused(
            dag_id,
            payload["paused"],
        )
    except AirflowError as exc:
        return jsonify({"error": str(exc)}), exc.status_code
    except psycopg2.Error:
        app.logger.exception("Airflow workflow registry could not be loaded")
        return jsonify({"error": "The Airflow workflow registry is unavailable."}), 503
    return jsonify({"dag_id": dag_id, "is_paused": paused})


@app.get("/api/airflow/dags/<dag_id>/runs/<dag_run_id>/graph")
def airflow_run_graph_api(dag_id, dag_run_id):
    require_permission("AIRFLOW", "can_view")
    try:
        if dag_id not in {dag["dag_id"] for dag in list_registered_dags()}:
            return jsonify({"error": "This Airflow workflow is not available."}), 404
        graph = airflow_client_from_environment().dag_graph(dag_id, dag_run_id)
    except AirflowError as exc:
        return jsonify({"error": str(exc)}), exc.status_code
    except psycopg2.Error:
        app.logger.exception("Airflow workflow registry could not be loaded")
        return jsonify({"error": "The Airflow workflow registry is unavailable."}), 503
    return jsonify(graph)


@app.get("/api/airflow/dags/<dag_id>/runs/<dag_run_id>/logs")
def airflow_run_logs_api(dag_id, dag_run_id):
    require_permission("AIRFLOW", "can_view")
    try:
        if dag_id not in {dag["dag_id"] for dag in list_registered_dags()}:
            return jsonify({"error": "This Airflow workflow is not available."}), 404
        logs = airflow_client_from_environment().failed_task_logs(dag_id, dag_run_id)
    except AirflowError as exc:
        return jsonify({"error": str(exc)}), exc.status_code
    except psycopg2.Error:
        app.logger.exception("Airflow workflow registry could not be loaded")
        return jsonify({"error": "The Airflow workflow registry is unavailable."}), 503
    return jsonify(logs)


@app.post("/api/airflow/dags/<dag_id>/runs/<dag_run_id>/retry")
def retry_airflow_run_api(dag_id, dag_run_id):
    require_permission("AIRFLOW", "can_execute")
    try:
        if dag_id not in {dag["dag_id"] for dag in list_registered_dags()}:
            return jsonify({"error": "This Airflow workflow is not available."}), 404
        result = airflow_client_from_environment().retry_failed_tasks(dag_id, dag_run_id)
    except AirflowError as exc:
        return jsonify({"error": str(exc)}), exc.status_code
    except psycopg2.Error:
        app.logger.exception("Airflow workflow registry could not be loaded")
        return jsonify({"error": "The Airflow workflow registry is unavailable."}), 503
    return jsonify({"retry": result}), 202


@app.get("/api/dashboard/metrics")
def dashboard_metrics_api():
    cutoff = time.time() - 300
    with _request_metrics_lock:
        samples = [sample for sample in _request_metrics if sample["timestamp"] >= cutoff]

    durations = sorted(sample["duration_ms"] for sample in samples)
    p95_index = max(0, int(len(durations) * 0.95 + 0.999) - 1) if durations else 0
    endpoint_samples = {}
    for sample in samples:
        endpoint_samples.setdefault(sample["endpoint"], []).append(sample["duration_ms"])
    slowest_endpoints = []
    for endpoint, endpoint_durations in endpoint_samples.items():
        ordered = sorted(endpoint_durations)
        endpoint_p95_index = max(0, int(len(ordered) * 0.95 + 0.999) - 1)
        slowest_endpoints.append({
            "endpoint": endpoint,
            "requests": len(ordered),
            "average_ms": round(sum(ordered) / len(ordered), 2),
            "p95_ms": ordered[endpoint_p95_index],
        })
    slowest_endpoints.sort(key=lambda item: item["average_ms"], reverse=True)

    errors = sum(sample["status"] >= 500 for sample in samples)
    recommendations = []
    if errors:
        recommendations.append("Review recent server errors in Admin → Error Logs.")
    if durations and durations[p95_index] >= 750:
        recommendations.append("Inspect the slowest endpoints for database waits or expensive work.")
    if not recommendations:
        recommendations.append("No latency or server-error threshold was exceeded in this sample.")
    return jsonify({
        "health": {
            "web": "UP",
            "application_database": "UP" if _security_database_available else "DEGRADED",
        },
        "performance": {
            "window_seconds": 300,
            "sample_count": len(samples),
            "requests": len(samples),
            "errors": errors,
            "average_ms": round(sum(durations) / len(durations), 2) if durations else 0,
            "p95_ms": durations[p95_index] if durations else 0,
            "max_ms": durations[-1] if durations else 0,
            "slowest_endpoints": slowest_endpoints[:5],
            "recommendations": recommendations,
        },
        "uptime_seconds": int(time.monotonic() - _application_started_at),
    })


def require_permission(menu_code, permission="can_view"):
    if menu_code in {"USER_MANAGEMENT", "ROLE_MANAGEMENT", "ROLE_PERMISSIONS", "MENU_MANAGEMENT", "DATABASE_MANAGEMENT", "MODULE_MANAGEMENT"} and not user_has_role(session["user_id"], "ADMIN"):
        abort(403)
    if not _permission_granted(menu_code, permission):
        abort(403)


def _permission_granted(menu_code, permission="can_view"):
    if menu_code in {"COMPARISON_RESULTS", "DEPLOYMENT_MANAGER", "DEPLOYMENT_HISTORY", "BACKUP_REPOSITORY"}:
        return module_permission(session["user_id"], "DB_COMPARE", permission)
    return has_permission(session["user_id"], menu_code, permission)


def _log_user_operation_error(action, error):
    app.logger.error(
        "User %s failed (error_type=%s, sqlstate=%s)",
        action,
        type(error).__name__,
        getattr(error, "pgcode", None),
    )


def _user_mutation_error(error, action):
    _log_user_operation_error(action, error)
    if isinstance(error, UniqueViolation):
        return jsonify({"error": "Username or email already exists."}), 409
    if isinstance(error, psycopg2.OperationalError):
        return jsonify({"error": "User service is temporarily unavailable."}), 503
    return jsonify({"error": "Unable to save user."}), 500


def require_any_permission(*menu_codes, permission="can_view"):
    if not any(_permission_granted(code, permission) for code in menu_codes):
        abort(403)


@app.get("/admin/error-logs")
def admin_error_logs():
    require_permission("ERROR_LOG")
    page = max(1, request.args.get("page", 1, type=int) or 1)
    page_size = 10
    search = request.args.get("q", "").strip()[:100]
    try:
        total = count_error_logs(search)
        total_pages = max(1, (total + page_size - 1) // page_size)
        page = min(page, total_pages)
        logs = list_error_logs(page_size, (page - 1) * page_size, search)
        log_error = None
    except psycopg2.Error:
        app.logger.exception("Application error log records could not be loaded")
        logs = []
        total = 0
        total_pages = 1
        log_error = (
            "The error log table is unavailable. Apply "
            "database/migrations/20261101_module_endpoint_catalog.sql."
        )
    return render_template(
        "error_logging/admin_error_logs.html",
        logs=logs,
        page=page,
        page_size=page_size,
        total=total,
        total_pages=total_pages,
        search=search,
        log_error=log_error,
    )


@app.get("/api/admin/error-logs")
def admin_error_logs_api():
    require_permission("ERROR_LOG")
    page = max(1, request.args.get("page", 1, type=int) or 1)
    page_size = 10
    search = request.args.get("q", "").strip()[:100]
    try:
        total = count_error_logs(search)
        total_pages = max(1, (total + page_size - 1) // page_size)
        page = min(page, total_pages)
        logs = list_error_logs(page_size, (page - 1) * page_size, search)
    except psycopg2.Error:
        app.logger.exception("Application error log records could not be loaded")
        return jsonify({"error": "Application error logs are temporarily unavailable."}), 503
    return jsonify({
        "logs": logs,
        "page": page,
        "page_size": page_size,
        "total": total,
        "total_pages": total_pages,
    })


@app.get("/api/menus")
def menus_api():
    return jsonify({"success": True, "menus": user_menus(session["user_id"])})


@app.get("/admin/menus")
def admin_menus():
    require_permission("MENU_MANAGEMENT")
    menus = list_menus()
    for menu in menus:
        menu["menu_id"] = str(menu["menu_id"])
        if menu["parent_menu_id"] is not None:
            menu["parent_menu_id"] = str(menu["parent_menu_id"])
    return render_template("menu_management/admin_menus.html", menus=menus)


@app.get("/api/admin/menus")
def admin_menus_api():
    require_permission("MENU_MANAGEMENT")
    return jsonify({"menus": list_menus()})


@app.post("/api/admin/menus")
def admin_menu_create():
    require_permission("MENU_MANAGEMENT", "can_create")
    try:
        return jsonify({"menu_id": save_menu(request.get_json(silent=True) or {})}), 201
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.put("/api/admin/menus/<int:menu_id>")
def admin_menu_update(menu_id):
    require_permission("MENU_MANAGEMENT", "can_edit")
    try:
        return jsonify({"menu_id": save_menu(request.get_json(silent=True) or {}, menu_id)})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.delete("/api/admin/menus/<int:menu_id>")
def admin_menu_delete(menu_id):
    require_permission("MENU_MANAGEMENT", "can_delete")
    delete_menu(menu_id)
    return jsonify({"success": True})


@app.get("/admin/users")
def admin_users():
    require_permission("USER_MANAGEMENT")
    page = max(1, request.args.get("page", 1, type=int) or 1)
    page_size = 10
    search = request.args.get("q", "").strip()
    try:
        users, roles, modules, total = list_user_management_page(
            page_size + 1, (page - 1) * page_size, search
        )
    except ValueError as exc:
        abort(400, description=str(exc))
    except psycopg2.Error as exc:
        _log_user_operation_error("management page query", exc)
        status = 503 if isinstance(exc, psycopg2.OperationalError) else 500
        return render_template(
            "shared/error.html",
            code=status,
            title="User Management Unavailable",
            message="The user list could not be loaded. Please try again later.",
        ), status
    has_next = len(users) > page_size
    return render_template(
        "user_management/admin_users.html", users=users[:page_size], roles=roles, modules=modules,
        page=page, page_size=page_size, has_next=has_next, total=total, search=search,
    )


@app.get("/api/admin/users")
def admin_users_api():
    require_permission("USER_MANAGEMENT")
    page = max(1, request.args.get("page", 1, type=int) or 1)
    page_size = 10
    search = request.args.get("q", "").strip()
    try:
        users, _roles, _modules, total = list_user_management_page(
            page_size + 1, (page - 1) * page_size, search
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except psycopg2.Error as exc:
        _log_user_operation_error("list API query", exc)
        status = 503 if isinstance(exc, psycopg2.OperationalError) else 500
        return jsonify({"error": "The user list could not be loaded."}), status
    has_next = len(users) > page_size
    return jsonify({
        "users": users[:page_size], "page": page,
        "page_size": page_size, "has_next": has_next, "total": total,
    })


@app.get("/api/admin/users/<int:user_id>")
def admin_user_detail_api(user_id):
    require_permission("USER_MANAGEMENT")
    try:
        user = get_user_management_detail(user_id)
        if user is None:
            return jsonify({"error": "User not found."}), 404
        return jsonify({"user": user})
    except psycopg2.Error as exc:
        _log_user_operation_error("user detail query", exc)
        status = 503 if isinstance(exc, psycopg2.OperationalError) else 500
        return jsonify({"error": "User details could not be loaded."}), status


@app.get("/api/admin/users/<int:user_id>/edit")
def admin_user_edit_data_api(user_id):
    require_permission("USER_MANAGEMENT", "can_edit")
    try:
        user = get_user_management_edit_data(user_id)
        if user is None:
            return jsonify({"error": "User not found."}), 404
        return jsonify({"user": user})
    except psycopg2.Error as exc:
        _log_user_operation_error("user edit data query", exc)
        status = 503 if isinstance(exc, psycopg2.OperationalError) else 500
        return jsonify({"error": "User edit data could not be loaded."}), status


@app.post("/api/admin/users")
def admin_user_create():
    require_permission("USER_MANAGEMENT", "can_create")
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "A JSON object is required."}), 400
    try:
        data["actor_id"] = session["user_id"]
        return jsonify({"user_id": create_user(data)}), 201
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except psycopg2.Error as exc:
        return _user_mutation_error(exc, "creation")


@app.post("/admin/users/create")
def admin_user_create_form():
    require_permission("USER_MANAGEMENT", "can_create")
    try:
        data = request.form.to_dict()
        if data.get("password") != data.get("confirm_password"):
            raise ValueError("Passwords do not match.")
        data["module_ids"] = request.form.getlist("module_ids")
        data["actor_id"] = session["user_id"]
        create_user(data)
        flash("User created.", "success")
    except Exception as exc:
        _log_user_operation_error("creation", exc)
        flash("Unable to create user. Check that username and email are unique.", "error")
    return redirect(url_for("admin_users"))


@app.post("/admin/users/<int:user_id>/edit")
def admin_user_update_form(user_id):
    require_permission("USER_MANAGEMENT", "can_edit")
    try:
        data = request.form.to_dict()
        data["is_active"] = "is_active" in request.form
        data["module_ids"] = request.form.getlist("module_ids")
        data["actor_id"] = session["user_id"]
        update_user(user_id, data)
        flash("User updated.", "success")
    except Exception as exc:
        _log_user_operation_error("update", exc)
        flash("Unable to update user. Verify the supplied user and role values.", "error")
    return redirect(url_for("admin_users"))


@app.post("/api/admin/users/<int:user_id>")
def admin_user_update_api(user_id):
    require_permission("USER_MANAGEMENT", "can_edit")
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "A JSON object is required."}), 400
    try:
        data["actor_id"] = session["user_id"]
        update_user(user_id, data)
        return jsonify({"success": True})
    except UserNotFoundError:
        return jsonify({"error": "User not found."}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except psycopg2.Error as exc:
        return _user_mutation_error(exc, "update")


@app.post("/admin/users/<int:user_id>/deactivate")
def admin_user_deactivate(user_id):
    require_permission("USER_MANAGEMENT", "can_edit")
    try:
        data = request.form.to_dict()
        data["is_active"] = "is_active" in request.form
        update_user(user_id, data)
        flash("User status updated.", "success")
    except Exception as exc:
        _log_user_operation_error("status update", exc)
        flash("Unable to update user status.", "error")
    return redirect(url_for("admin_users"))


@app.post("/admin/users/<int:user_id>/send-password-reset")
def admin_user_password_reset(user_id):
    require_permission("USER_MANAGEMENT", "can_edit")
    try:
        user = next(iter(list_users(limit=1, user_id=user_id)), None)
        if user:
            reset = request_password_reset(user["username"])
            if reset and reset["token"]:
                reset_url = url_for("reset_password", token=reset["token"], _external=True)
                if reset["email"]:
                    from modules.db_compare.services.notification_service import send_password_reset_email
                    send_password_reset_email(reset["email"], reset_url)
                elif DEBUG:
                    app.logger.info("Development password reset URL: %s", reset_url)
        flash("If the account is active, password reset instructions have been sent.", "success")
    except Exception as exc:
        _log_user_operation_error("admin password reset request", exc)
        flash("Unable to send reset instructions.", "error")
    return redirect(url_for("admin_users"))


@app.get("/admin/roles")
def admin_roles():
    require_permission("ROLE_MANAGEMENT")
    return render_template("role_management/admin_roles.html", roles=list_roles(), menus=list_menus())


@app.get("/api/admin/roles")
def admin_roles_api():
    require_permission("ROLE_MANAGEMENT")
    return jsonify({"roles": list_roles()})


@app.post("/api/admin/roles")
def admin_role_create():
    require_permission("ROLE_MANAGEMENT", "can_create")
    try:
        save_role(request.get_json(silent=True) or {}, actor_id=session["user_id"])
        return jsonify({"success": True}), 201
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.post("/admin/roles/create")
def admin_role_create_form():
    require_permission("ROLE_MANAGEMENT", "can_create")
    try:
        save_role(request.form, actor_id=session["user_id"])
        flash("Role created.", "success")
    except Exception:
        app.logger.exception("Role creation failed")
        flash("Unable to create role. Check that the role name is unique.", "error")
    return redirect(url_for("admin_roles"))


@app.post("/admin/roles/<int:role_id>/edit")
def admin_role_update_form(role_id):
    require_permission("ROLE_MANAGEMENT", "can_edit")
    try:
        data = request.form.to_dict()
        data["is_active"] = "is_active" in request.form
        save_role(data, role_id, actor_id=session["user_id"])
        flash("Role updated.", "success")
    except Exception:
        app.logger.exception("Role update failed")
        flash("Unable to update role.", "error")
    return redirect(url_for("admin_roles"))


@app.get("/admin/databases")
def admin_databases():
    require_permission("DATABASE_MANAGEMENT")
    return render_template(
        "database_management/admin_databases.html",
        **_database_connection_page_context(),
    )


def _database_connection_page_context():
    databases = list_databases()
    connected_database_id = session.get("connected_database_id")
    if connected_database_id not in {database["id"] for database in databases}:
        _clear_database_connection_state()
        connected_database_id = None
    return {
        "databases": databases,
        "connected_database_id": connected_database_id,
    }


def _require_database_tool_permission():
    require_any_permission(
        "DATABASE_HEALTH", "SQL_QUERY_TOOL",
        "DATABASE_MANAGEMENT", "DEPLOYMENT_MANAGER", "COMPARISON_RESULTS",
        permission="can_execute",
    )


@app.get("/database-tools")
def database_tools_page():
    require_permission("SQL_QUERY_TOOL")
    return render_template(
        "database_management/database_tools.html",
        **_database_connection_page_context(),
    )


@app.get("/database-health")
def database_health_page():
    require_permission("DATABASE_HEALTH")
    return render_template(
        "database_management/database_health.html",
        **_database_connection_page_context(),
    )


@app.get("/api/database-health")
def database_health_api():
    require_permission("DATABASE_HEALTH", "can_execute")
    record = _connected_database_record()
    if not record:
        return jsonify({"error": "Connect to a saved database connection first."}), 409
    g.database_error_context = {
        "id": record["id"],
        "name": record["databaseName"],
        "host": record["host"],
    }
    try:
        config = _payload_config({"database_id": record["id"]})
        return jsonify({
            "connection": {
                "id": record["id"],
                "host": record["host"],
                "port": record["port"],
                "databaseName": record["databaseName"],
                "environment": record["environment"],
            },
            **inspect_database(config),
        })
    except Exception as exc:
        g.error_http_status = 503
        app.logger.exception("Database health inspection failed for connection %s", record["id"])
        return jsonify({"error": safe_error(exc)}), 503


@app.post("/api/database-query")
def database_query_api():
    require_permission("SQL_QUERY_TOOL", "can_execute")
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "A JSON object is required."}), 400
    record = _connected_database_record()
    if not record:
        return jsonify({"error": "Connect to a saved database connection first."}), 409
    g.database_error_context = {
        "id": record["id"],
        "name": record["databaseName"],
        "host": record["host"],
    }
    operation = payload.get("operation", "query")
    try:
        config = _payload_config({"database_id": record["id"]})
        if operation == "query":
            result = execute_read_query(config, payload.get("sql"))
        elif operation == "vacuum_analyze":
            if payload.get("confirm_vacuum") is not True:
                return jsonify({"error": "Confirm the VACUUM ANALYZE operation before running it."}), 400
            result = vacuum_analyze(config, payload.get("sql"))
            app.logger.info(
                "VACUUM ANALYZE requested by user %s for saved database connection %s",
                session.get("user_id"),
                record["id"],
            )
        else:
            return jsonify({"error": "Unsupported database operation."}), 400
        return jsonify(result)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        g.error_http_status = 400
        app.logger.exception(
            "Database operation failed for saved connection %s",
            record["id"],
        )
        return jsonify({"error": safe_error(exc)}), 400


@app.post("/admin/databases/create")
def admin_database_create():
    require_permission("DATABASE_MANAGEMENT", "can_create")
    try:
        payload = request.form.to_dict()
        config = _payload_config(payload)
        test_connection(config)
        save_database(payload.get("database_alias"), config, payload.get("environment"))
        flash("Database connection saved.", "success")
    except RuntimeError as exc:
        app.logger.error("Database credential encryption configuration failed: %s", exc)
        flash(str(exc), "error")
    except Exception:
        app.logger.exception("Database configuration creation failed")
        flash("Unable to save the database. Verify its connection details.", "error")
    return redirect(url_for("admin_databases"))


@app.post("/admin/databases/<int:database_id>/edit")
def admin_database_update(database_id):
    require_permission("DATABASE_MANAGEMENT", "can_edit")
    try:
        payload = request.form.to_dict()
        payload.pop("database_id", None)
        config = _payload_config(payload, saved_database_id=database_id)
        test_connection(config)
        update_database(database_id, payload.get("database_alias"), config, payload.get("environment"))
        flash("Database connection updated.", "success")
    except RuntimeError as exc:
        app.logger.error("Database credential encryption configuration failed: %s", exc)
        flash(str(exc), "error")
    except Exception:
        app.logger.exception("Database configuration update failed")
        flash("Unable to update the database. Verify its connection details.", "error")
    return redirect(url_for("admin_databases"))


@app.post("/admin/databases/<int:database_id>/delete")
def admin_database_delete(database_id):
    require_permission("DATABASE_MANAGEMENT", "can_delete")
    try:
        delete_database(database_id)
        flash("Saved connection removed. The database itself was not deleted.", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    except Exception:
        app.logger.exception("Database connection removal failed")
        flash("Unable to remove the saved database connection.", "error")
    return redirect(url_for("admin_databases"))


@app.post("/api/admin/database-connections")
def admin_database_connection_create_api():
    require_permission("DATABASE_MANAGEMENT", "can_create")
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "A JSON object is required."}), 400
    try:
        config = _payload_config(payload)
        details = test_connection(config)
        record = save_database(None, config, payload.get("environment"))
        return jsonify({"database": record, "connection": details}), 201
    except RuntimeError as exc:
        app.logger.error("Database credential encryption configuration failed: %s", exc)
        return jsonify({"error": str(exc)}), 503
    except Exception as exc:
        return jsonify({"error": safe_error(exc, payload.get("password", ""))}), 400


@app.put("/api/admin/database-connections/<int:database_id>")
def admin_database_connection_update_api(database_id):
    require_permission("DATABASE_MANAGEMENT", "can_edit")
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "A JSON object is required."}), 400
    try:
        config = _payload_config(payload, saved_database_id=database_id)
        details = test_connection(config)
        record = update_database(
            database_id, None, config, payload.get("environment")
        )
        if session.get("connected_database_id") == database_id:
            _clear_database_connection_state()
        return jsonify({"database": record, "connection": details})
    except RuntimeError as exc:
        app.logger.error("Database credential encryption configuration failed: %s", exc)
        return jsonify({"error": str(exc)}), 503
    except Exception as exc:
        return jsonify({"error": safe_error(exc, payload.get("password", ""))}), 400


@app.delete("/api/admin/database-connections/<int:database_id>")
def admin_database_connection_delete_api(database_id):
    require_permission("DATABASE_MANAGEMENT", "can_delete")
    try:
        delete_database(database_id)
        if session.get("connected_database_id") == database_id:
            _clear_database_connection_state()
        return jsonify({"success": True})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 404
    except Exception:
        app.logger.exception("Database connection removal failed")
        return jsonify({"error": "Unable to remove the saved database connection."}), 500


@app.post("/api/admin/database-connections/<int:database_id>/reveal")
def admin_database_connection_reveal_api(database_id):
    require_permission("DATABASE_MANAGEMENT")
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "A JSON object is required."}), 400

    current_password = payload.get("current_password")
    if not isinstance(current_password, str) or not current_password or len(current_password) > 1024:
        return jsonify({"error": "Enter your current Admin password."}), 400

    actor_id = session["user_id"]
    remote_ip = request.remote_addr or "unknown"
    try:
        if credential_reveal_is_locked(actor_id, remote_ip):
            return jsonify({"error": "Too many failed attempts. Try again in 15 minutes."}), 429

        if not verify_user_password(actor_id, current_password):
            audit_event(
                "DATABASE_CREDENTIAL_REVEAL_FAILED",
                actor_id=actor_id,
                details={"credential_id": database_id, "remote_ip": remote_ip},
            )
            return jsonify({"error": "Admin password verification failed."}), 403

        password = get_database_password(database_id)
        if password is None:
            return jsonify({"error": "This saved connection has no stored password."}), 404

        audit_event(
            "DATABASE_CREDENTIAL_REVEALED",
            actor_id=actor_id,
            details={"credential_id": database_id, "remote_ip": remote_ip},
        )
        response = jsonify({"password": password})
        response.headers["Cache-Control"] = "no-store, private"
        response.headers["Pragma"] = "no-cache"
        return response
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 404
    except Exception:
        app.logger.exception(
            "Database credential reveal failed for connection %s",
            database_id,
        )
        return jsonify({"error": "Unable to reveal this saved database password."}), 503


def _clear_database_connection_state():
    session.pop("active_database_id", None)
    session.pop("connected_database_id", None)
    sid = session.get("sid")
    if sid:
        state = vault.get(sid)
        if state:
            state.pop("active_database", None)
            state.pop("database_health", None)


def _connected_database_record():
    database_id = session.get("connected_database_id")
    if not database_id:
        return None
    try:
        return get_database(database_id)
    except ValueError:
        _clear_database_connection_state()
        return None


@app.post("/api/database-connections/<int:database_id>/connect")
def connect_saved_database_api(database_id):
    _require_database_tool_permission()
    g.database_error_context = {"id": database_id}
    try:
        record = get_database(database_id)
        g.database_error_context.update({
            "name": record["databaseName"],
            "host": record["host"],
        })
        details = test_connection(_payload_config({"database_id": database_id}))
    except Exception as exc:
        _clear_database_connection_state()
        if isinstance(exc, psycopg2.Error):
            g.error_http_status = 400
            app.logger.exception(
                "Saved database connection failed for connection %s",
                database_id,
            )
        return jsonify({"error": safe_error(exc), "connected_connection": None}), 400
    session["connected_database_id"] = record["id"]
    session.permanent = True
    return jsonify({"connected_connection": record, "connection": details})


@app.post("/api/database-connections/<int:database_id>/disconnect")
def disconnect_saved_database_api(database_id):
    _require_database_tool_permission()
    if session.get("connected_database_id") == database_id:
        _clear_database_connection_state()
    return jsonify({"connected_connection": _connected_database_record()})


@app.get("/admin/permissions")
def admin_permissions():
    require_permission("ROLE_PERMISSIONS")
    roles = list_roles()
    permissions = {role["role_id"]: list_role_permissions(role["role_id"]) for role in roles}
    return render_template("role_permissions/admin_permissions.html", roles=roles, permissions=permissions)


@app.get("/api/admin/permissions")
def admin_permissions_api():
    require_permission("ROLE_PERMISSIONS")
    roles = list_roles()
    permissions = {role["role_id"]: list_role_permissions(role["role_id"]) for role in roles}
    return jsonify({"roles": roles, "permissions": permissions})


@app.post("/api/admin/permissions/<int:role_id>")
def admin_permissions_save(role_id):
    require_permission("ROLE_PERMISSIONS", "can_edit")
    save_permissions(role_id, request.get_json(silent=True) or [], actor_id=session["user_id"])
    return jsonify({"success": True})


@app.get("/admin/modules")
def admin_modules():
    require_permission("MODULE_MANAGEMENT")
    try:
        modules = registered_modules(include_inactive=True)
        permissions = {
            module["module_id"]: list_module_permissions(module["module_id"])
            for module in modules
        }
        endpoints = sync_internal_api_endpoints(
            ((rule.rule, rule.endpoint) for rule in app.url_map.iter_rules()),
            session["user_id"],
        )
        sync_internal_api_catalog(endpoints, session["user_id"])
        module_endpoint_assignments = list_module_api_endpoint_assignments()
        module_api_assignments = list_module_api_catalog_assignments()
        api_catalog = list_configured_api_catalog()
        parents = list_parent_menus()
        roles = list_roles()
        navigation_menus = list_navigation_menus()
        endpoint_catalog_available = True
    except (psycopg2.errors.UndefinedTable, psycopg2.errors.UndefinedColumn):
        app.logger.exception("Module endpoint catalog migration has not been applied")
        modules = []
        permissions = {}
        module_endpoint_assignments = {}
        module_api_assignments = {}
        api_catalog = []
        parents = []
        roles = []
        navigation_menus = []
        endpoint_catalog_available = False
    return render_template(
        "module_management/admin_modules.html", modules=modules, permissions=permissions,
        parents=parents, roles=roles,
        module_endpoint_assignments=module_endpoint_assignments,
        module_api_assignments=module_api_assignments,
        api_catalog=api_catalog,
        navigation_menus=navigation_menus,
        endpoint_catalog_available=endpoint_catalog_available,
    )


@app.get("/api/admin/modules")
def admin_modules_api():
    require_permission("MODULE_MANAGEMENT")
    page = max(1, request.args.get("page", 1, type=int) or 1)
    page_size = max(1, min(100, request.args.get("page_size", 50, type=int) or 50))
    modules = registered_modules(page_size + 1, (page - 1) * page_size, include_inactive=True)
    has_next = len(modules) > page_size
    return jsonify({"modules": modules[:page_size], "page": page, "page_size": page_size, "has_next": has_next})


@app.get("/api/admin/module-endpoints")
def admin_module_endpoints_api():
    require_permission("MODULE_MANAGEMENT")
    try:
        endpoints = sync_internal_api_endpoints(
            ((rule.rule, rule.endpoint) for rule in app.url_map.iter_rules()),
            session["user_id"],
        )
        sync_internal_api_catalog(endpoints, session["user_id"])
        return jsonify({"endpoints": endpoints})
    except psycopg2.Error:
        app.logger.exception("Module endpoint catalog could not be loaded")
        return jsonify({
            "error": (
                "The API catalog is unavailable. Apply "
                "20261101_module_endpoint_catalog.sql, "
                "20261101_database_tool_modules.sql, and "
                "20261101_z_module_api_catalog.sql."
            )
        }), 503


@app.get("/api/admin/module-apis")
def admin_module_apis_api():
    require_permission("MODULE_MANAGEMENT")
    try:
        endpoints = sync_internal_api_endpoints(
            ((rule.rule, rule.endpoint) for rule in app.url_map.iter_rules()),
            session["user_id"],
        )
        sync_internal_api_catalog(endpoints, session["user_id"])
        return jsonify({"apis": list_assignable_api_catalog()})
    except psycopg2.Error:
        app.logger.exception("Module API catalog could not be loaded")
        return jsonify({"error": "The API catalog is unavailable. Apply the module API catalog migration."}), 503


@app.post("/api/admin/module-apis")
def admin_module_api_create():
    require_permission("MODULE_MANAGEMENT", "can_create")
    try:
        api_id = save_external_api(request.get_json(silent=True) or {}, session["user_id"])
        return jsonify({"api_id": api_id}), 201
    except UniqueViolation:
        return jsonify({"error": "An external API with this name is already registered."}), 409
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.post("/api/admin/module-apis/internal")
def admin_internal_module_api_create():
    require_permission("MODULE_MANAGEMENT", "can_create")
    try:
        api_id = save_internal_api(request.get_json(silent=True) or {}, session["user_id"])
        return jsonify({"api_id": str(api_id)}), 201
    except UniqueViolation:
        return jsonify({"error": "An API with this name or base URL is already registered."}), 409
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.put("/api/admin/module-apis/<int:api_id>")
def admin_module_api_update(api_id):
    require_permission("MODULE_MANAGEMENT", "can_edit")
    try:
        save_external_api(request.get_json(silent=True) or {}, session["user_id"], api_id)
        return jsonify({"success": True})
    except UniqueViolation:
        return jsonify({"error": "An external API with this name is already registered."}), 409
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.put("/api/admin/module-apis/<int:api_id>/enabled")
def admin_module_api_enabled(api_id):
    require_permission("MODULE_MANAGEMENT", "can_edit")
    try:
        enabled = (request.get_json(silent=True) or {}).get("enabled")
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be a boolean.")
        set_api_enabled(api_id, enabled, session["user_id"])
        return jsonify({"success": True, "enabled": enabled})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.post("/api/admin/modules/internal")
def admin_internal_module_create():
    require_permission("MODULE_MANAGEMENT", "can_create")
    try:
        module = create_internal_module(request.get_json(silent=True) or {}, session["user_id"])
        return jsonify({"module": module}), 201
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.post("/api/admin/modules/from-menu/<int:menu_id>")
def admin_module_from_menu(menu_id):
    require_permission("MODULE_MANAGEMENT", "can_create")
    try:
        module = convert_menu_to_module(
            menu_id, request.get_json(silent=True) or {}, session["user_id"]
        )
        return jsonify({"module": module}), 201
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.get("/api/modules/available")
def available_modules_api():
    page = max(1, request.args.get("page", 1, type=int) or 1)
    page_size = max(1, min(100, request.args.get("page_size", 50, type=int) or 50))
    modules = list_available_modules(session["user_id"], page_size + 1, (page - 1) * page_size)
    has_next = len(modules) > page_size
    return jsonify({"modules": modules[:page_size], "page": page, "page_size": page_size, "has_next": has_next})


@app.post("/api/admin/modules/validate")
def validate_module_manifest_api():
    require_permission("MODULE_MANAGEMENT", "can_create")
    try:
        payload = request.get_json(silent=True) or {}
        module = validate_module_registration(payload)
        return jsonify({"manifest": module, "validation_mode": module["validation_mode"]})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.post("/api/admin/modules")
def register_module_api():
    require_permission("MODULE_MANAGEMENT", "can_create")
    try:
        payload = request.get_json(silent=True) or {}
        manifest = validate_module_registration(payload)
        requested_name = str(payload.get("module_name") or "").strip()
        if requested_name:
            if len(requested_name) > 150:
                raise ValueError("Module name must be 150 characters or fewer.")
            manifest["module_name"] = requested_name
        parent_value = payload.get("parent_menu_id")
        parent_menu_id = int(parent_value) if parent_value not in (None, "") else None
        registration_args = (
            manifest,
            session["user_id"],
            parent_menu_id,
            int(payload.get("display_order", 0)),
        )
        registration_options = {}
        registration_options["module_classification"] = payload.get(
            "module_classification", "NON_CONFIGURATION"
        )
        if payload.get("endpoint_id") not in (None, ""):
            registration_options["endpoint_id"] = payload["endpoint_id"]
        if payload.get("api_id") not in (None, ""):
            registration_options["api_id"] = payload["api_id"]
        module = register_module(*registration_args, **registration_options)
        registration_reused = module.pop("registration_reused", False)
        if registration_reused:
            if module.get("is_enabled"):
                message = f"{module['module_code']} is already registered and enabled."
            else:
                message = (
                    f"{module['module_code']} is already registered but disabled. "
                    "Enable it from the Registered Modules list."
                )
            return jsonify({
                "module": module, "already_registered": True,
                "message": message, "is_enabled": bool(module.get("is_enabled")),
            }), 200
        return jsonify({"module": module, "is_enabled": False}), 201
    except ModuleCodeConflictError as exc:
        return jsonify({"error": str(exc), "code": "MODULE_CODE_CONFLICT"}), 409
    except (psycopg2.errors.UndefinedTable, psycopg2.errors.UndefinedColumn):
        app.logger.exception("Module endpoint catalog migration is missing")
        return jsonify({
            "error": (
                "Apply database/migrations/20261101_module_endpoint_catalog.sql, "
                "20261101_database_tool_modules.sql, and "
                "20261101_z_module_api_catalog.sql before registering modules."
            ),
            "code": "MODULE_ENDPOINT_CATALOG_MISSING",
        }), 503
    except CheckViolation:
        app.logger.exception("Module registry schema rejected an external module registration")
        return jsonify({
            "error": "The module registry schema is outdated. Run database/database_security.sql to enable optional API URLs.",
            "code": "MODULE_REGISTRY_SCHEMA_OUTDATED",
        }), 503
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception:
        app.logger.exception("Module registration failed")
        return jsonify({"error": "Unable to register this module because of a registry or database error."}), 500


@app.put("/api/admin/modules/<int:module_id>")
def update_module_api(module_id):
    require_permission("MODULE_MANAGEMENT", "can_edit")
    try:
        module = update_module(module_id, request.get_json(silent=True) or {}, session["user_id"])
        return jsonify({"module": module})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except psycopg2.errors.UndefinedTable:
        app.logger.exception("Module endpoint catalog migration is missing")
        return jsonify({
            "error": (
                "Apply database/migrations/20261101_module_endpoint_catalog.sql "
                "and 20261101_z_module_api_catalog.sql before changing API assignments."
            ),
            "code": "MODULE_ENDPOINT_CATALOG_MISSING",
        }), 503


@app.post("/api/admin/modules/<int:module_id>/health-check")
def module_health_check_api(module_id):
    require_permission("MODULE_MANAGEMENT", "can_edit")
    try:
        return jsonify(check_module_health(module_id, session["user_id"]))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 404


@app.put("/api/admin/modules/<int:module_id>/enabled")
def set_module_enabled_api(module_id):
    require_permission("MODULE_MANAGEMENT", "can_edit")
    try:
        enabled = (request.get_json(silent=True) or {}).get("enabled")
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be a boolean value.")
        set_module_enabled(module_id, enabled, session["user_id"])
        return jsonify({"module_id": module_id, "is_enabled": enabled})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 404


@app.put("/api/admin/modules/<int:module_id>/permissions/<int:role_id>")
def save_module_permissions_api(module_id, role_id):
    require_permission("MODULE_MANAGEMENT", "can_edit")
    try:
        save_module_permissions(
            module_id, role_id, request.get_json(silent=True) or {}, session["user_id"],
        )
        return jsonify({"success": True})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.delete("/api/admin/modules/<int:module_id>")
def deregister_module_api(module_id):
    require_permission("MODULE_MANAGEMENT", "can_delete")
    try:
        deregister_module(module_id, session["user_id"])
        return jsonify({"success": True})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 404


@app.get("/modules/<module_code>/launch")
def launch_module(module_code):
    if not module_permission(session["user_id"], module_code, "can_view"):
        abort(403)
    module = get_launch_target(module_code)
    if not module:
        abort(404)
    if module["module_type"] == "INTERNAL":
        target = module["web_url"]
        if not target.startswith("/") or target.startswith("//") or ".." in target.split("/"):
            abort(404)
        return redirect(target)
    base_url = module["web_url"].rstrip("/") + "/"
    destination = urljoin(base_url, module["entry_path"].lstrip("/"))
    return redirect(destination)


def vault_for_session():
    sid = session.get("sid")
    if not sid:
        sid = secrets.token_urlsafe(24)
        session["sid"] = sid
    return vault.setdefault(sid, {"td": None, "live": None, "results": [], "table_results": [], "history": []})


def public_connection(role, status, details=None, error=None):
    response = {"role": role, "connected": status}
    if details:
        response.update(details)
    if error:
        response["error"] = error
    return response


def public_record(record):
    if not record:
        return None
    return {
        "key": record["key"],
        "name": record["name"],
        "schema": record["schema"],
        "identity_arguments": record["identity_arguments"],
        "arguments": record["arguments"],
        "result": record["result"],
        "definition": record["definition"],
    }


def public_result(item):
    return {
        "key": item["key"],
        "name": item["name"],
        "signature": item["signature"],
        "status": item["status"],
        "source": public_record(item["source"]),
        "live": public_record(item["live"]),
    }


def public_table_result(item):
    return {"key": item["key"], "name": item["name"], "schema": item["schema"],
        "status": item["status"], "changes": item["changes"], "destructive": item["destructive"],
        "source": item["source"], "live": item["live"]}


def require_role(role):
    config = vault_for_session().get(role)
    if not config:
        raise ValueError(f"Connect the {role.upper()} database first.")
    return config


@app.get("/deployment")
def index():
    require_permission("DEPLOYMENT_MANAGER")
    return render_template(
        "db_compare/index.html",
        database_defaults=PG_DEFAULTS,
        can_deploy=module_permission(session["user_id"], "DB_COMPARE", "can_execute"),
    )


@app.get("/comparison")
def comparison_page():
    require_permission("COMPARISON_RESULTS")
    return render_template(
        "db_compare/index.html",
        database_defaults=PG_DEFAULTS,
        can_deploy=module_permission(session["user_id"], "DB_COMPARE", "can_execute"),
    )


@app.get("/history")
def history_page():
    require_permission("DEPLOYMENT_HISTORY")
    return render_template(
        "db_compare/index.html",
        database_defaults=PG_DEFAULTS,
        can_deploy=False,
    )


@app.get("/backups")
def backups_page():
    require_permission("BACKUP_REPOSITORY")
    return render_template(
        "db_compare/index.html",
        database_defaults=PG_DEFAULTS,
        can_deploy=False,
    )


@app.get("/health")
def health():
    module = get_module_by_code("DB_COMPARE")
    if not module:
        return jsonify({"status": "DOWN", "module_code": "DB_COMPARE"}), 503
    return jsonify({"status": "UP", "module_code": "DB_COMPARE", "version": module["version"]})


@app.get("/api/module-manifest")
def module_manifest():
    module = get_launch_target("DB_COMPARE")
    if not module:
        return jsonify({"error": "DB_COMPARE is disabled or not registered."}), 404
    return jsonify({
        "module_code": module["module_code"], "module_name": module["module_name"],
        "version": module["version"], "description": module["description"],
        "web_url": module["web_url"], "api_base_url": module["api_base_url"],
        "manifest_url": module["manifest_url"], "health_url": module["health_url"],
        "entry_path": module["entry_path"], "icon": module["icon"],
        "capabilities": module["capabilities"],
    })


@app.post("/api/connect-td")
def connect_td():
    return _connect("td")


@app.post("/api/test-live-connection")
def test_live_connection():
    return _connect("live")


def _payload_config(payload, saved_database_id=None):
    if payload.get("database_id"):
        record = get_database(payload["database_id"])
        config = connection_config(record, payload.get("password"))
    else:
        config = dict(payload)
    if not config.get("password"):
        stored_database_id = saved_database_id if not payload.get("database_id") else None
        if stored_database_id:
            config["password"] = get_database_password(stored_database_id) or ""
    matches_environment = all(
        str(config.get(field, "")).strip() == str(PG_DEFAULTS[field])
        for field in ("host", "port", "database", "username")
    )
    if not config.get("password") and matches_environment:
        config["password"] = PG_PASSWORD
    return clean_config(config)


def _connect(role):
    require_any_permission("DEPLOYMENT_MANAGER", "COMPARISON_RESULTS")
    payload = request.get_json(silent=True) or {}
    if not module_permission(session["user_id"], "DB_COMPARE", "can_execute"):
        abort(403)
    try:
        config = _payload_config(payload)
        details = test_connection(config)
        if role == "live":
            ensure_registry(config)
        vault_for_session()[role] = config
        return jsonify(public_connection(role, True, details))
    except Exception as exc:
        return jsonify(public_connection(role, False, error=safe_error(exc, payload.get("password", "")))), 400


@app.get("/databases")
@app.get("/api/databases")
def databases():
    require_any_permission("DEPLOYMENT_MANAGER", "COMPARISON_RESULTS")
    return jsonify({"databases": list_databases()})


@app.get("/databases/<int:database_id>")
@app.get("/api/databases/<int:database_id>")
def database_detail(database_id):
    require_any_permission("DEPLOYMENT_MANAGER", "COMPARISON_RESULTS")
    try:
        return jsonify(get_database(database_id))
    except Exception as exc:
        return jsonify({"error": safe_error(exc)}), 404


@app.post("/databases/test-connection")
@app.post("/api/databases/test-connection")
def test_saved_database():
    require_any_permission("DEPLOYMENT_MANAGER", "COMPARISON_RESULTS")
    payload = request.get_json(silent=True) or {}
    if payload.get("databaseId") and not payload.get("database_id"):
        payload["database_id"] = payload["databaseId"]
    if payload.get("database_id"):
        if not module_permission(session["user_id"], "DB_COMPARE", "can_execute"):
            abort(403)
    elif not has_permission(session["user_id"], "DEPLOYMENT_MANAGER", "can_execute"):
        abort(403)
    try:
        config = _payload_config(payload)
        details = test_connection(config)
        return jsonify({"success": True, **details})
    except Exception as exc:
        return jsonify({"error": safe_error(exc, (request.get_json(silent=True) or {}).get("password", ""))}), 400


@app.post("/databases")
@app.post("/api/databases")
def add_database():
    require_permission("DEPLOYMENT_MANAGER", "can_execute")
    payload = request.get_json(silent=True) or {}
    try:
        config = _payload_config(payload)
        test_connection(config)
        record = save_database(payload.get("database_alias"), config)
        return jsonify({"database": record}), 201
    except Exception as exc:
        return jsonify({"error": safe_error(exc, payload.get("password", ""))}), 400


@app.put("/databases/<int:database_id>")
@app.put("/api/databases/<int:database_id>")
def edit_database(database_id):
    require_permission("DEPLOYMENT_MANAGER", "can_execute")
    payload = request.get_json(silent=True) or {}
    try:
        config_payload = dict(payload)
        config_payload.pop("database_id", None)
        config = _payload_config(config_payload, saved_database_id=database_id)
        test_connection(config)
        record = update_database(database_id, payload.get("database_alias"), config)
        return jsonify({"database": record})
    except Exception as exc:
        return jsonify({"error": safe_error(exc, payload.get("password", ""))}), 400


@app.post("/api/compare")
def compare():
    require_any_permission("DEPLOYMENT_MANAGER", "COMPARISON_RESULTS")
    try:
        state = vault_for_session()
        td = require_role("td")
        live = require_role("live")
        payload = request.get_json(silent=True) or {}
        raw_expected = payload.get("function_search") or payload.get("expected_functions", "")
        names = sorted(set(EXPECTED_FUNCTIONS) | set(parse_expected(raw_expected)))
        state["expected_names"] = names
        state["results"] = compare_functions(td, live, names)
        return jsonify({"results": [public_result(item) for item in state["results"]], "expected_functions": names})
    except Exception as exc:
        return jsonify({"error": safe_error(exc)}), 400


@app.get("/api/functions")
def functions():
    require_any_permission("DEPLOYMENT_MANAGER", "COMPARISON_RESULTS")
    return jsonify({"results": [public_result(item) for item in vault_for_session().get("results", [])]})


@app.get("/api/function/<path:key>/diff")
def function_diff(key):
    require_any_permission("DEPLOYMENT_MANAGER", "COMPARISON_RESULTS")
    item = next((item for item in vault_for_session().get("results", []) if item["key"] == key), None)
    if not item:
        return jsonify({"error": "Function was not found in the comparison."}), 404
    return jsonify(public_result(item))


@app.post("/api/tables/compare")
def compare_table_route():
    require_any_permission("DEPLOYMENT_MANAGER", "COMPARISON_RESULTS")
    try:
        state = vault_for_session()
        payload = request.get_json(silent=True) or {}
        search = str(payload.get("table_search", "")).strip()
        names = sorted(set(EXPECTED_TABLES) | set(parse_table_names(payload.get("expected_tables", ""))))
        if search:
            names = sorted(set(names) | {search})
        state["expected_tables"] = names
        pattern = f"%{search}%" if search else TABLE_NAME_PATTERN
        state["table_results"] = compare_tables(require_role("td"), require_role("live"), names, pattern=pattern)
        return jsonify({"results": [public_table_result(item) for item in state["table_results"]], "expected_tables": names})
    except Exception as exc:
        return jsonify({"error": safe_error(exc)}), 400


@app.get("/api/tables")
def tables():
    require_any_permission("DEPLOYMENT_MANAGER", "COMPARISON_RESULTS")
    return jsonify({"results": [public_table_result(item) for item in vault_for_session().get("table_results", [])]})


@app.get("/api/tables/catalog")
def table_catalog():
    require_any_permission("DEPLOYMENT_MANAGER", "COMPARISON_RESULTS")
    try:
        query = request.args.get("q", "").strip()
        return jsonify({"tables": fetch_table_names(require_role("td"), TABLE_NAME_PATTERN, query)})
    except Exception as exc:
        return jsonify({"error": safe_error(exc)}), 400


@app.get("/api/table/<path:key>/diff")
def table_diff(key):
    require_any_permission("DEPLOYMENT_MANAGER", "COMPARISON_RESULTS")
    item = next((item for item in vault_for_session().get("table_results", []) if item["key"] == key), None)
    return jsonify(public_table_result(item)) if item else (jsonify({"error": "Table was not found in the comparison."}), 404)


def selected_tables():
    requested = set((request.get_json(silent=True) or {}).get("keys", []))
    comparison = vault_for_session().get("table_results", [])
    if not comparison:
        raise ValueError("The comparison expired or is not available. Reconnect both databases and compare again.")
    items = [item for item in comparison if item["key"] in requested]
    if len(items) != len(requested) or not items: raise ValueError("Select at least one changed table from the current comparison.")
    if any(item["status"] not in ("NEW", "MODIFIED") or not item["source"] for item in items):
        raise ValueError("Only NEW and MODIFIED tables can be deployed or scripted.")
    return items


def stale_table_keys(items, current):
    stale = []
    for item in items:
        current_item = current.get(item["key"])
        if not current_item:
            current_item = next(
                (
                    record
                    for record in current.values()
                    if record.get("schema") == item.get("schema")
                    and record.get("name") == item.get("name")
                ),
                None,
            )
        if item["status"] == "NEW":
            changed = current_item is not None
        else:
            changed = (
                not item["live"]
                or not current_item
                or table_signature(item["live"]) != table_signature(current_item)
            )
        if changed:
            stale.append(item["key"])
    return stale


@app.post("/api/tables/generate-script")
def generate_tables():
    require_permission("DEPLOYMENT_MANAGER", "can_execute")
    try:
        items = selected_tables()
        path = generate_table_script(items, OUTPUT_DIR, bool((request.get_json(silent=True) or {}).get("confirm_destructive")))
        return jsonify({"success": True, "count": len(items), "filename": path.name, "download": f"/downloads/{path.name}", "destructive": any(item["destructive"] for item in items)})
    except Exception as exc: return jsonify({"error": safe_error(exc)}), 400


@app.post("/api/tables/deploy")
@app.post("/api/tables/deploy-selected")
def deploy_table_route():
    require_permission("DEPLOYMENT_MANAGER", "can_execute")
    try:
        payload = request.get_json(silent=True) or {}
        items = selected_tables()
        current = fetch_tables(require_role("live"), [item["name"] for item in items], pattern=TABLE_NAME_PATTERN)
        stale = stale_table_keys(items, current)
        if stale:
            raise ValueError("Live changed after comparison. Refresh the comparison before deploying: " + ", ".join(stale))
        if any(item["destructive"] for item in items) and not payload.get("confirm_destructive"):
            return jsonify({"error": "Destructive table changes require explicit confirmation."}), 400
        deployment_id = "DEP_" + datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_") + secrets.token_hex(2).upper()
        version = (payload.get("version") or datetime.now().strftime("%Y%m%d_%H%M%S")).strip()
        result = deploy_tables(require_role("live"), items, deployment_id, version, bool(payload.get("confirm_destructive")))
        result["notification"] = send_deployment_notification(result)
        for item in items:
            vault_for_session()["history"].insert(0, {"timestamp": result["timestamp"], "key": item["key"], "name": item["name"], "status_before": item["status"], "result": "SUCCESS" if result["success"] else "FAILED", "error": result.get("error", ""), "object_type": "TABLE", "deployment_id": deployment_id, "version": version, "backup_ids": result.get("backup_ids", []), "notification": result.get("notification", {})})
        return jsonify(result), 200 if result["success"] else 400
    except Exception as exc: return jsonify({"error": safe_error(exc)}), 400


def selected_items():
    requested = set((request.get_json(silent=True) or {}).get("keys", []))
    comparison = vault_for_session().get("results", [])
    if not comparison:
        raise ValueError("The comparison expired or is not available. Reconnect both databases and compare again.")
    items = [item for item in comparison if item["key"] in requested]
    invalid = [item["key"] for item in items if item["status"] not in ("NEW", "MODIFIED") or not item["source"]]
    if invalid:
        raise ValueError("Only NEW and MODIFIED functions can be deployed or scripted.")
    if len(items) != len(requested):
        raise ValueError("One or more selected functions are not in the current comparison.")
    if not items:
        raise ValueError("Select at least one changed function.")
    return items


def stale_function_keys(items, current):
    stale = []
    for item in items:
        current_item = current.get(item["key"])
        if item["status"] == "NEW":
            changed = current_item is not None
        else:
            changed = (
                not item["live"]
                or not current_item
                or item["live"]["definition"] != current_item["definition"]
            )
        if changed:
            stale.append(item["key"])
    return stale


@app.post("/api/generate-script")
def generate():
    require_permission("DEPLOYMENT_MANAGER", "can_execute")
    try:
        items = selected_items()
        path = generate_script(items, OUTPUT_DIR)
        return jsonify({"success": True, "count": len(items), "filename": path.name,
            "download": f"/downloads/{path.name}", "sql": path.read_text(encoding="utf-8")})
    except Exception as exc:
        return jsonify({"error": safe_error(exc)}), 400


@app.post("/api/deploy-function")
def deploy_function():
    return _deploy()


@app.post("/api/deploy-selected")
def deploy_selected():
    return _deploy()


def _deploy():
    require_permission("DEPLOYMENT_MANAGER", "can_execute")
    try:
        state = vault_for_session()
        live = require_role("live")
        items = selected_items()
        from modules.db_compare.services.function_service import fetch_matching_keys
        current = fetch_matching_keys(live, {item["key"] for item in items})
        stale = stale_function_keys(items, current)
        if stale:
            raise ValueError("Live changed after comparison. Refresh the comparison before deploying: " + ", ".join(stale))
        result = deploy_records(live, items)
        result["notification"] = send_deployment_notification(result)
        for item in items:
            state["history"].insert(0, {
                "timestamp": result["timestamp"], "key": item["key"], "name": item["name"],
                "status_before": item["status"], "result": "SUCCESS" if result["success"] else "FAILED",
                "error": result.get("error", ""), "object_type": "FUNCTION",
                "deployment_id": result.get("deployment_id", ""), "version": result.get("version", ""),
                "backup_ids": result.get("backup_ids", []), "notification": result.get("notification", {}),
            })
        if result["success"]:
            state["results"] = compare_functions(
                require_role("td"), live, state.get("expected_names", [])
            )
            result["results"] = [public_result(item) for item in state["results"]]
        return jsonify(result), 200 if result["success"] else 400
    except Exception as exc:
        return jsonify({"error": safe_error(exc)}), 400


@app.get("/api/deployment-history")
def deployment_history():
    require_permission("DEPLOYMENT_HISTORY")
    return jsonify({"history": vault_for_session().get("history", [])[:100]})


@app.get("/api/deployments")
def deployments():
    return deployment_history()


@app.get("/api/deployments/<deployment_id>")
def deployment_detail(deployment_id):
    require_permission("DEPLOYMENT_HISTORY")
    records = [item for item in vault_for_session().get("history", []) if item.get("deployment_id") == deployment_id]
    return jsonify({"deployment_id": deployment_id, "history": records})


@app.get("/api/backups")
@app.get("/api/backups/search")
def backups():
    require_permission("BACKUP_REPOSITORY")
    try:
        live_config = vault_for_session().get("live")
        if not live_config and not application_database_configured():
            raise ValueError("Connect the LIVE database first or configure APP_DATABASE_URL.")
        return jsonify({"backups": search_backups(live_config, request.args.to_dict())})
    except Exception as exc:
        return jsonify({"error": safe_error(exc)}), 400


@app.get("/api/backups/<int:backup_id>/view")
@app.get("/api/backups/<int:backup_id>/download")
def backup_file(backup_id):
    require_permission("BACKUP_REPOSITORY")
    try:
        live_config = vault_for_session().get("live")
        if not live_config and not application_database_configured():
            raise ValueError("Connect the LIVE database first or configure APP_DATABASE_URL.")
        records = search_backups(live_config, {"backup_id": str(backup_id)})
        if not records: return jsonify({"error": "Backup metadata was not found."}), 404
        path = safe_backup_path(records[0]["backup_file_path"])
        if not path.exists(): return jsonify({"error": "Backup file metadata exists, but the physical file was not found."}), 404
        return send_file(path, as_attachment=request.path.endswith('/download'), download_name=path.name)
    except Exception as exc:
        return jsonify({"error": safe_error(exc)}), 400


@app.get("/downloads/<path:filename>")
def download(filename):
    require_permission("DEPLOYMENT_MANAGER", "can_execute")
    return send_from_directory(OUTPUT_DIR, filename, as_attachment=True)


if __name__ == "__main__":
    app.run(host=HOST, port=PORT, debug=DEBUG)
