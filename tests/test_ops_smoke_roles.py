# -*- coding: utf-8 -*-
"""جرد دخان تشغيلي: صفحات أساسية لكل دور بعد إصلاحات الشريط/القوائم."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from werkzeug.security import generate_password_hash

ROOT = Path(__file__).resolve().parents[1]
NAV_JS = (ROOT / "frontend" / "static" / "js" / "nav-auth.js").read_text(encoding="utf-8")
NAV_SHELL = (ROOT / "frontend" / "static" / "js" / "nav-shell.js").read_text(encoding="utf-8")

# صفحات مشتركة يفترض أن تفتح بدون 500 لأي جلسة مصادَق عليها (قد تكون 403 حسب الدور)
COMMON_PAGES = (
    "/dashboard",
    "/my_courses",
    "/grade_drafts",
    "/exams/finals",
    "/exams/midterms",
    "/schedule_form",
    "/transcript_page",
    "/students_form",
    "/registrations_form",
    "/supervisor_dashboard",
    "/academic_quality/dashboard",
    "/users_admin",
    "/notifications_center",
)

ROLE_HOME = {
    "system_admin": "/dashboard",
    "head_of_department": "/dashboard",
    "instructor": "/my_courses",
    "supervisor": "/supervisor_dashboard",
    "student": "/my_portal",
    "college_dean": "/dashboard",
}


def _login(client, username: str, password: str = "TestP@ssw0rd!") -> None:
    r = client.post(
        "/auth/login",
        json={"username": username, "password": password},
        headers={"Accept": "application/json"},
    )
    assert r.status_code == 200, f"login failed for {username}: {r.get_data(as_text=True)[:300]}"
    body = r.get_json() or {}
    assert body.get("status") == "ok" or body.get("authenticated") is True, body


def _ensure_user(db_conn, username: str, role: str, **extra) -> None:
    pw = generate_password_hash("TestP@ssw0rd!")
    row = db_conn.execute(
        "SELECT username FROM users WHERE username = ?", (username,)
    ).fetchone()
    if row:
        db_conn.execute(
            "UPDATE users SET role = ?, password_hash = ? WHERE username = ?",
            (role, pw, username),
        )
        for k, v in extra.items():
            db_conn.execute(f"UPDATE users SET {k} = ? WHERE username = ?", (v, username))
    else:
        cols = ["username", "password_hash", "role"]
        vals = [username, pw, role]
        for k, v in extra.items():
            cols.append(k)
            vals.append(v)
        placeholders = ", ".join("?" for _ in cols)
        db_conn.execute(
            f"INSERT INTO users ({', '.join(cols)}) VALUES ({placeholders})",
            vals,
        )
    db_conn.commit()


def test_nav_hide_not_recursive():
    m = re.search(
        r"function\s+navHide\s*\(\s*el\s*\)\s*\{([^}]{0,240})\}",
        NAV_JS,
    )
    assert m, "navHide missing"
    body = m.group(1)
    assert "navHide(" not in body
    # STYLE_STRICT: إخفاء عبر d-none فقط بدون element.style
    assert "d-none" in body
    assert "style.display" not in body
    assert "style.setProperty" not in body


def test_nav_shell_no_dropdown_dispose_loop():
    assert "dispose()" not in NAV_SHELL
    assert "display: 'static'" in NAV_SHELL or 'display: "static"' in NAV_SHELL
    assert "_dropdownInitRunning" in NAV_SHELL


@pytest.mark.parametrize(
    "username,role,extra",
    [
        ("smoke-admin", "system_admin", {"is_system_account": 1}),
        ("smoke-hod", "head_of_department", {}),
        ("smoke-dean", "college_dean", {}),
        ("smoke-inst", "instructor", {"instructor_id": 1}),
        ("smoke-sup", "supervisor", {"instructor_id": 1, "is_supervisor": 1}),
        ("smoke-stu", "student", {"student_id": "S001"}),
    ],
)
def test_role_auth_check_and_home(app, db_conn, username, role, extra):
    _ensure_user(db_conn, username, role, **extra)
    with app.test_client() as c:
        _login(c, username)
        chk = c.get("/auth/check", headers={"Accept": "application/json"})
        assert chk.status_code == 200
        data = chk.get_json() or {}
        assert data.get("authenticated") is True
        assert str(data.get("role") or "") == role
        caps = data.get("capabilities") or {}
        assert isinstance(caps, dict)

        home = ROLE_HOME[role]
        page = c.get(home, headers={"Accept": "text/html"})
        # 200 أو إعادة توجيه داخلية مقبولة؛ 500 خلل
        assert page.status_code < 500, f"{role} home {home} => {page.status_code}"
        html = page.get_data(as_text=True)
        if page.status_code == 200 and "<html" in html.lower():
            assert "nav-auth.js" in html or "base_nav" in html or 'id="logoutBtn"' in html or "تسجيل" in html


@pytest.mark.parametrize(
    "username,role,extra",
    [
        ("smoke-admin2", "system_admin", {"is_system_account": 1}),
        ("smoke-hod2", "head_of_department", {}),
        ("smoke-inst2", "instructor", {"instructor_id": 1}),
        ("smoke-stu2", "student", {"student_id": "S001"}),
    ],
)
def test_role_common_pages_no_500(app, db_conn, username, role, extra):
    _ensure_user(db_conn, username, role, **extra)
    with app.test_client() as c:
        _login(c, username)
        failures = []
        for path in COMMON_PAGES:
            resp = c.get(path, headers={"Accept": "text/html"}, follow_redirects=False)
            if resp.status_code >= 500:
                failures.append(f"{path}:{resp.status_code}")
            # صفحات HTML الناجحة يجب ألا تحتوي أثر traceback Flask الافتراضي
            if resp.status_code == 200:
                body = resp.get_data(as_text=True)
                if "Traceback (most recent call last)" in body:
                    failures.append(f"{path}:traceback")
        assert not failures, f"{role} page failures: {failures}"


def test_admin_can_switch_active_mode_endpoints(app, db_conn):
    """رئيس قسم: تبديل الوضع يجب أن يستجيب بدون 500."""
    _ensure_user(db_conn, "smoke-hod-mode", "head_of_department")
    with app.test_client() as c:
        _login(c, "smoke-hod-mode")
        for mode in ("head", "instructor", "supervisor"):
            r = c.post(
                "/auth/active_mode",
                json={"mode": mode},
                headers={
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    "X-Requested-With": "XMLHttpRequest",
                },
            )
            assert r.status_code < 500, f"active_mode {mode} => {r.status_code}"
            # 200/400/403 مقبولة حسب السياسة؛ المهم عدم انهيار الخادم
            if r.status_code == 200:
                chk = c.get("/auth/check", headers={"Accept": "application/json"})
                assert (chk.get_json() or {}).get("authenticated") is True
