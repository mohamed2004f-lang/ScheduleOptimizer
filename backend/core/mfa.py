"""التحقق بخطوتين (TOTP) للأدوار القيادية."""
from __future__ import annotations

import logging
import os
from typing import Optional, Tuple

from flask import jsonify, redirect, request, session

logger = logging.getLogger(__name__)

SESSION_MFA_PENDING = "mfa_pending"
SESSION_MFA_USER = "mfa_user"
SESSION_MFA_SETUP = "mfa_setup_required"
SESSION_MFA_CTX = "mfa_ctx"
# مفتاح قديم في كوكي الجلسة — يُمسح فقط؛ السر يُخزَّن على الخادم
SESSION_MFA_SETUP_SECRET = "mfa_setup_secret"
MFA_SETUP_SECRET_TTL_SECONDS = 900

MFA_ROLES = frozenset(
    {
        "system_admin",
        "admin_main",
        "college_dean",
        "academic_vice_dean",
        "head_of_department",
    }
)

# توسيع اختياري عبر البيئة (مثال: MFA_EXTRA_ROLES=instructor)
# MFA_INSTRUCTOR_POLICY=off|soft|hard — soft لا يحجب الدخول؛ hard مثل القيادات
SESSION_MFA_SOFT_NAG = "mfa_soft_nag"

_MFA_PATH_PREFIXES = (
    "/auth/mfa",
    "/mfa",
    "/static/",
    "/health",
    "/favicon",
)
_MFA_PATH_EXACT = frozenset({
    "/login",
    "/logout",
    "/auth/login",
    "/auth/logout",
})


def _get_connection():
    try:
        from backend.services.utilities import get_connection
        return get_connection
    except Exception:
        return None


def mfa_enforce() -> bool:
    """الإنتاج يفرض MFA للأدوار المحددة. الاختبارات لا تفرض إلا بـ MFA_ENFORCE=1."""
    v = (os.environ.get("MFA_ENFORCE") or "").strip().lower()
    forced_on = v in ("1", "true", "yes", "on")
    forced_off = v in ("0", "false", "no", "off")
    testing = False
    try:
        from flask import current_app
        testing = bool(current_app.config.get("TESTING"))
    except Exception:
        pass
    env = (os.environ.get("FLASK_ENV") or "").strip().lower()
    if env in ("testing", "test"):
        testing = True
    if testing:
        return forced_on
    if forced_off:
        return False
    if forced_on:
        return True
    return env == "production"


def _parse_extra_roles() -> frozenset[str]:
    raw = (os.environ.get("MFA_EXTRA_ROLES") or "").strip()
    if not raw:
        return frozenset()
    out = set()
    for part in raw.replace(";", ",").split(","):
        p = part.strip().lower().replace("-", "_").replace(" ", "_")
        if p == "admin":
            p = "admin_main"
        if p:
            out.add(p)
    return frozenset(out)


def instructor_mfa_policy() -> str:
    """off = لا توسيع فعّال للأساتذة؛ soft = تذكير بلا حجب؛ hard = إلزام كامل."""
    v = (os.environ.get("MFA_INSTRUCTOR_POLICY") or "off").strip().lower()
    if v in ("soft", "grace", "nag"):
        return "soft"
    if v in ("hard", "enforce", "required", "on", "1", "true", "yes"):
        return "hard"
    return "off"


def role_requires_mfa(role: str) -> bool:
    r = (role or "").strip().lower().replace("-", "_").replace(" ", "_")
    if r == "admin":
        r = "admin_main"
    if r in MFA_ROLES:
        return True
    extra = _parse_extra_roles()
    if r not in extra:
        return False
    # أستاذ ضمن MFA_EXTRA_ROLES: لا يُعتبر «مطلوب MFA» في وضع off
    if r == "instructor":
        return instructor_mfa_policy() in ("soft", "hard")
    return True


def role_requires_mfa_hard(role: str) -> bool:
    """إلزام حجب عند غياب TOTP (قيادات دائماً؛ أستاذ فقط عند hard)."""
    r = (role or "").strip().lower().replace("-", "_").replace(" ", "_")
    if r == "admin":
        r = "admin_main"
    if r in MFA_ROLES:
        return True
    if r == "instructor" and "instructor" in _parse_extra_roles():
        return instructor_mfa_policy() == "hard"
    if r in _parse_extra_roles() and r != "instructor":
        return True
    return False


def user_mfa_state(username: str) -> Tuple[bool, Optional[str]]:
    """(totp_enabled, secret). إن غابت الأعمدة يُعاد (False, None)."""
    get_connection = _get_connection()
    if get_connection is None or not (username or "").strip():
        return False, None
    try:
        with get_connection() as conn:
            row = conn.cursor().execute(
                """
                SELECT COALESCE(totp_enabled, 0), totp_secret
                FROM users WHERE lower(username) = lower(?)
                """,
                (username.strip(),),
            ).fetchone()
        if not row:
            return False, None
        enabled = int(row[0] or 0) == 1
        from backend.core.secret_box import decrypt_secret, is_encrypted

        stored = row[1]
        secret = decrypt_secret(stored)
        if secret and stored and not is_encrypted(str(stored)):
            # ترحيل للقراءة فقط — لا تفرض totp_enabled=1
            save_user_totp(username, secret, enable=enabled)
        return enabled, secret
    except Exception:
        logger.debug("user_mfa_state: totp columns unavailable", exc_info=True)
        return False, None


def save_user_totp(username: str, secret: str, *, enable: bool = True) -> bool:
    get_connection = _get_connection()
    if get_connection is None or not (username or "").strip() or not secret:
        return False
    try:
        with get_connection() as conn:
            cur = conn.cursor()
            from backend.core.secret_box import encrypt_secret

            cur.execute(
                """
                UPDATE users
                SET totp_secret = ?, totp_enabled = ?
                WHERE lower(username) = lower(?)
                """,
                (encrypt_secret(secret.strip()), 1 if enable else 0, username.strip()),
            )
            conn.commit()
        return True
    except Exception:
        logger.exception("save_user_totp failed username=%s", username)
        return False


def clear_user_totp(username: str) -> bool:
    """إلغاء تفعيل MFA لحساب (بعد فقدان Authenticator) — يُستدعى من مسار إداري فقط."""
    get_connection = _get_connection()
    if get_connection is None or not (username or "").strip():
        return False
    try:
        with get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                UPDATE users
                SET totp_secret = NULL, totp_enabled = 0
                WHERE lower(username) = lower(?)
                """,
                (username.strip(),),
            )
            conn.commit()
        return True
    except Exception:
        logger.exception("clear_user_totp failed username=%s", username)
        return False


def _mfa_setup_cache_key(username: str) -> str:
    return f"mfa_setup:{(username or '').strip().casefold()}"


def store_mfa_setup_secret(username: str, secret: str) -> None:
    """يحفظ سر الإعداد على الخادم (Redis/ذاكرة) وليس في كوكي الجلسة."""
    from backend.core.auth_throttle import kv_set

    user = (username or "").strip()
    sec = (secret or "").strip()
    if not user or not sec:
        return
    kv_set(_mfa_setup_cache_key(user), sec, MFA_SETUP_SECRET_TTL_SECONDS)
    # إزالة أي سر قديم عالق في كوكي الجلسة الموقّعة
    session.pop(SESSION_MFA_SETUP_SECRET, None)
    session.modified = True


def load_mfa_setup_secret(username: str) -> Optional[str]:
    from backend.core.auth_throttle import kv_get

    user = (username or "").strip()
    if not user:
        return None
    val = kv_get(_mfa_setup_cache_key(user))
    return (val or "").strip() or None


def clear_mfa_setup_secret(username: str) -> None:
    from backend.core.auth_throttle import kv_delete

    user = (username or "").strip()
    if user:
        kv_delete(_mfa_setup_cache_key(user))
    session.pop(SESSION_MFA_SETUP_SECRET, None)
    session.modified = True


def park_mfa_session(login_ctx: dict, *, setup: bool) -> None:
    session.clear()
    session.permanent = False
    session[SESSION_MFA_PENDING] = True
    session[SESSION_MFA_USER] = (login_ctx.get("canonical_user") or "").strip()
    session[SESSION_MFA_SETUP] = bool(setup)
    session[SESSION_MFA_CTX] = login_ctx
    session.modified = True


def park_and_respond(login_ctx: dict, *, setup: bool, wants_json: bool):
    park_mfa_session(login_ctx, setup=setup)
    if wants_json:
        if setup:
            return jsonify({
                "status": "mfa_setup_required",
                "code": "MFA_SETUP_REQUIRED",
                "message": (
                    "وفقاً لسياسة أمن الحسابات الأكاديمية: يلزم تفعيل المصادقة الثنائية "
                    "قبل متابعة استخدام النظام. انتقل إلى صفحة الإعداد واتبع التعليمات."
                ),
                "setup_url": "/mfa/setup",
            }), 200
        return jsonify({
            "status": "mfa_required",
            "code": "MFA_REQUIRED",
            "message": "أدخل رمز التحقق الحالي من تطبيق المصادقة (Authenticator).",
        }), 200
    return redirect("/mfa/setup" if setup else "/mfa/verify")


def intercept_login_mfa(login_ctx: dict, *, totp_code: str, wants_json: bool):
    """
    إن لزم MFA: أكمل الدخول إن كان الرمز صالحاً (None)، أو أعد استجابة التحدي.
    """
    from backend.core.totp import verify_totp

    role = login_ctx.get("role") or ""
    user = (login_ctx.get("canonical_user") or "").strip()
    enabled, secret = user_mfa_state(user)
    code = "".join(ch for ch in str(totp_code or "") if ch.isdigit())

    if enabled and secret:
        if code and verify_totp(secret, code):
            return None
        return park_and_respond(login_ctx, setup=False, wants_json=wants_json)

    if not mfa_enforce():
        return None

    # أستاذ + soft: اسمح بالدخول مع علامة تذكير (بدون قطع الجلسة)
    rnorm = (role or "").strip().lower().replace("-", "_").replace(" ", "_")
    if (
        rnorm == "instructor"
        and "instructor" in _parse_extra_roles()
        and instructor_mfa_policy() == "soft"
        and not enabled
    ):
        login_ctx["_mfa_soft_nag"] = True
        return None

    if role_requires_mfa_hard(role):
        return park_and_respond(login_ctx, setup=True, wants_json=wants_json)
    return None


def mfa_path_allowed(path: str) -> bool:
    p = (path or "/").split("?")[0] or "/"
    if p in _MFA_PATH_EXACT:
        return True
    return any(p.startswith(prefix) for prefix in _MFA_PATH_PREFIXES)


def register_mfa_pending_guard(app) -> None:
    @app.before_request
    def _block_until_mfa():
        if request.method == "OPTIONS":
            return None
        if not session.get(SESSION_MFA_PENDING):
            return None
        if mfa_path_allowed(request.path or "/"):
            return None
        accept = (request.headers.get("Accept") or "").lower()
        is_api = (
            request.is_json
            or "application/json" in accept
            or (request.path or "").startswith("/api/")
            or request.headers.get("X-Requested-With") == "XMLHttpRequest"
        )
        if is_api:
            return jsonify({
                "status": "error",
                "message": "أكمل التحقق بخطوتين أولاً",
                "code": "MFA_PENDING",
            }), 401
        if session.get(SESSION_MFA_SETUP):
            return redirect("/mfa/setup")
        return redirect("/mfa/verify")
