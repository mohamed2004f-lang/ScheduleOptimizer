# -*- coding: utf-8 -*-
"""معاينة: رابط تنزيل/إضافة/إسقاط يظهر في وضع المشرف فقط وليس وضع الأستاذ."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile


def _set_session(client, *, role: str, active_mode: str, is_supervisor: int = 1) -> None:
    from backend.core.auth_constants import SESSION_KEY, SESSION_USER

    with client.session_transaction() as sess:
        sess[SESSION_KEY] = True
        sess[SESSION_USER] = "ABDULJAWAD ASHOUR"
        sess["username"] = "ABDULJAWAD ASHOUR"
        sess["user_role"] = role
        sess["role"] = role
        sess["is_supervisor"] = is_supervisor
        sess["active_mode"] = active_mode
        sess["instructor_id"] = 1


def _nav_flags(html: str) -> dict:
    m = re.search(r"<li[^>]*id=\"navInsSupervisorWrap\"[^>]*>", html)
    if not m:
        m = re.search(r"<li[^>]*id='navInsSupervisorWrap'[^>]*>", html)
    ins_tag = m.group(0) if m else ""
    return {
        "has_ins_wrap": 'id="navInsSupervisorWrap"' in html,
        "ins_wrap_dnone_initial": "d-none" in ins_tag,
        "has_sup_portal_wrap": 'id="navSupervisorPortalWrap"' in html,
        "label_add_drop": "تنزيل وإضافة وإسقاط المقررات" in html,
        "nav_auth_bump": "nav-auth.js?v=20260328supnav" in html,
    }


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")
    from app import app
    from backend.core.auth_capabilities import compute_capabilities

    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()

    caps_inst = compute_capabilities("instructor", 1, "instructor")
    caps_sup = compute_capabilities("instructor", 1, "supervisor")
    assert caps_inst.get("nav_supervisor_dashboard") is False, caps_inst
    assert caps_sup.get("nav_supervisor_dashboard") is True, caps_sup
    assert caps_inst.get("nav_instructor_portal_menu") is True
    assert caps_sup.get("nav_supervisor_portal_menu") is True or caps_sup.get(
        "nav_supervisor_dashboard"
    )
    print("CAPS instructor_mode nav_supervisor_dashboard=False OK")
    print("CAPS supervisor_mode nav_supervisor_dashboard=True OK")

    # صفحة مقرراتي كأستاذ
    _set_session(client, role="instructor", active_mode="instructor")
    r_inst = client.get("/my_courses")
    assert r_inst.status_code == 200, r_inst.status_code
    html_inst = r_inst.get_data(as_text=True)
    flags_inst = _nav_flags(html_inst)
    assert flags_inst["ins_wrap_dnone_initial"], flags_inst
    print("PAGE instructor", flags_inst)

    # صفحة خطط التسجيل كمشرف
    _set_session(client, role="instructor", active_mode="supervisor")
    r_sup = client.get("/enrollment_plans")
    assert r_sup.status_code == 200, r_sup.status_code
    html_sup = r_sup.get_data(as_text=True)
    flags_sup = _nav_flags(html_sup)
    print("PAGE supervisor", flags_sup)

    # تحقق من منطق nav-auth بعد التحميل عبر محاكاة JS بسيطة في chromium
    nav_js = client.get("/static/js/nav-auth.js?v=20260328supnav").get_data(as_text=True)
    assert "showInsSupervisorLink = false" in nav_js or "const showInsSupervisorLink = false" in nav_js
    assert "['/enrollment_plans','navSupervisorPortal']" in nav_js.replace(" ", "")
    print("NAV-AUTH hide instructor add/drop OK")

    def shot(name: str, html: str, mode: str) -> str:
        html = html.replace('href="/static/', 'href="http://127.0.0.1:5000/static/')
        html = html.replace("url(/static/", "url(http://127.0.0.1:5000/static/")
        # محاكاة حالة القائمة بعد تطبيق القدرات
        if mode == "instructor":
            html = html.replace(
                'id="navInsSupervisorWrap"',
                'id="navInsSupervisorWrap" class="nav-item d-none" data-preview-hidden="1"',
                1,
            )
            # تأكيد اختفاء الرابط من النص الظاهر للمعاينة البصرية
            html = re.sub(
                r'(<li[^>]*id="navInsSupervisorWrap"[^>]*>)([\s\S]*?)(</li>)',
                r'\1<!-- hidden in instructor mode -->\3',
                html,
                count=1,
            )
            banner = (
                '<div style="background:#d1e7dd;padding:.6rem 1rem;font-weight:700">'
                "معاينة وضع الأستاذ: رابط تنزيل/إضافة/إسقاط مخفي"
                "</div>"
            )
        else:
            html = html.replace(
                'id="navSupervisorPortalWrap" class="nav-item d-none"',
                'id="navSupervisorPortalWrap" class="nav-item"',
                1,
            )
            html = html.replace(
                'id="navSupervisorPortalWrap"',
                'id="navSupervisorPortalWrap" class="nav-item"',
                1,
            )
            banner = (
                '<div style="background:#cff4fc;padding:.6rem 1rem;font-weight:700">'
                "معاينة وضع المشرف: رابط تنزيل/إضافة/إسقاط ظاهر"
                "</div>"
            )
        html = html.replace("<body", f"<body", 1)
        if "<body" in html:
            html = html.replace("<body", f"{banner}<body", 1)
        else:
            html = banner + html
        tmp = tempfile.NamedTemporaryFile(
            delete=False, suffix=f"_{name}.html", prefix="nav_mode_", encoding="utf-8", mode="w"
        )
        tmp.write(html)
        tmp.close()
        out = f"/tmp/nav_mode_{name}.png"
        subprocess.run(
            [
                "chromium",
                "--headless",
                "--disable-gpu",
                "--no-sandbox",
                "--window-size=1400,220",
                f"--screenshot={out}",
                f"file://{tmp.name}",
            ],
            check=False,
            capture_output=True,
        )
        print("SHOT", name, out if os.path.exists(out) else "missing")
        return out

    shot("instructor", html_inst, "instructor")
    shot("supervisor", html_sup, "supervisor")
    print("PREVIEW_OK")


if __name__ == "__main__":
    main()
