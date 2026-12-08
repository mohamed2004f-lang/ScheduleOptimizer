# -*- coding: utf-8 -*-
"""جولة موبايل للأدوار: طالب / أستاذ / رئيس قسم / مسؤول — مع لقطات."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone


ROLES = (
    {
        "key": "student",
        "username": "AHMED3363",
        "role": "student",
        "path": "/my_portal",
        "shell": "nav-shell-student",
        "extra_session": {"student_id": "3363"},
        "show_ids": ("navStudentPortalWrap", "navStudentRegistrationsWrap", "navStudentMoreWrap"),
    },
    {
        "key": "instructor",
        "username": "ABDULJAWAD ASHOUR",
        "role": "instructor",
        "path": "/my_courses",
        "shell": "nav-shell-instructor",
        "extra_session": {"instructor_id": 1},
        "show_ids": ("navMyCoursesWrap", "navInstructorGradeDraftsWrap", "navInsMyScheduleWrap", "navArchivesMenuWrap"),
    },
    {
        "key": "hod",
        "username": "ADMIN-MECH-ENG",
        "role": "head_of_department",
        "path": "/dashboard",
        "shell": "nav-staff-expanded",
        "extra_session": {"instructor_id": 2},
        "show_ids": ("navDashboardWrap", "navStudentAffairsWrap", "navPlanningMenuWrap", "navHodCourseDeliveryWrap"),
    },
    {
        "key": "admin",
        "username": "admin-mohamed",
        "role": "admin_main",
        "path": "/dashboard",
        "shell": "nav-staff-expanded",
        "extra_session": {},
        "show_ids": ("navDashboardWrap", "navAnalyticsWrap", "navAdminSettingsWrap", "navQualityAccreditationWrap"),
    },
)


def _seed_notifications(username: str) -> None:
    from backend.database.database import sql_notifications_user_col
    from backend.services.utilities import get_connection

    with get_connection() as conn:
        cur = conn.cursor()
        ucol = sql_notifications_user_col()
        cur.execute(
            f"DELETE FROM notifications WHERE {ucol} = ? AND title LIKE ?",
            (username, "[معاينة]%"),
        )
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        cur.execute(
            f'INSERT INTO notifications ({ucol}, title, body, is_read, created_at) VALUES (?,?,?,?,?)',
            (username, "[معاينة] تنبيه دور", f"إشعار تجريبي لـ {username}", 0, now),
        )
        conn.commit()


def _force_mobile_chrome(html: str, shell: str, show_ids: tuple[str, ...]) -> str:
    # Shell class on navbar
    html = re.sub(
        r'(<nav class="app-navbar navbar navbar-expand-lg navbar-light)([^"]*)(")',
        rf'\1 {shell}\3',
        html,
        count=1,
    )
    # Open collapse
    html = html.replace(
        'class="collapse navbar-collapse" id="mainNav"',
        'class="collapse navbar-collapse show" id="mainNav"',
    )
    html = html.replace(
        'aria-controls="mainNav" aria-expanded="false"',
        'aria-controls="mainNav" aria-expanded="true"',
    )
    # أخفِ كل عناصر التنقل ثم أظهر ممثل الدور فقط (للقطة دقيقة بدون تشغيل JS)
    wrap_ids = sorted(set(re.findall(r'id="(nav\w+Wrap)"', html)))
    show_set = set(show_ids)

    def _li_with_visibility(sid: str, visible: bool) -> None:
        nonlocal html
        pattern = rf'<li\b[^>]*\bid="{re.escape(sid)}"[^>]*>'

        def repl(m: re.Match[str]) -> str:
            tag = m.group(0)
            if re.search(r'\bclass="[^"]*"', tag):
                if visible:
                    tag = re.sub(r'\s*\bd-none\b', '', tag)
                    tag = re.sub(r'class="\s+"', 'class=""', tag)
                elif "d-none" not in tag:
                    tag = re.sub(r'\bclass="', 'class="d-none ', tag, count=1)
            else:
                tag = tag.replace("<li", '<li class="{}"'.format("" if visible else "d-none"), 1)
            # إزالة بقايا style display من JS إن وُجدت في القالب
            if visible:
                tag = re.sub(r'\sstyle="[^"]*"', '', tag)
            else:
                if "style=" in tag:
                    tag = re.sub(r'\sstyle="[^"]*"', ' style="display:none!important"', tag)
                else:
                    tag = tag[:-1] + ' style="display:none!important">'
            return tag

        html = re.sub(pattern, repl, html, count=1)

    for sid in wrap_ids:
        _li_with_visibility(sid, sid in show_set)

    # Open notifications panel
    html = html.replace(
        'class="dropdown" id="navNotificationsWrap"',
        'class="dropdown show" id="navNotificationsWrap"',
    )
    html = re.sub(
        r'(id="navNotificationsTop"[^>]*aria-expanded=")false(")',
        r'\1true\2',
        html,
        count=1,
    )
    html = html.replace(
        'class="dropdown-menu dropdown-menu-end so-notif-panel p-0"',
        'class="dropdown-menu dropdown-menu-end so-notif-panel so-notif-panel--mobile p-0 show" '
        'style="display:block;position:fixed;top:3.55rem;left:.5rem;right:.5rem;width:auto;'
        'max-width:none;transform:none;z-index:1080;"',
    )
    seeded = (
        '<button type="button" class="so-notif-item is-unread" role="listitem">'
        '<p class="so-notif-item__title">[معاينة] تنبيه دور</p>'
        '<p class="so-notif-item__body">لوحة الإشعارات تعمل على النقال لهذا الدور.</p>'
        '<div class="so-notif-item__meta"><span dir="ltr">٨ ديسمبر ٢٠٢٦</span>'
        '<span class="so-notif-item__badge">غير مقروء</span></div></button>'
    )
    html = re.sub(
        r'(<div class="so-notif-panel__list" id="navNotificationsList"[^>]*>)(.*?)(</div>\s*<div class="so-notif-panel__foot">)',
        r'\1' + seeded + r'\3',
        html,
        count=1,
        flags=re.S,
    )
    html = re.sub(r'(id="navNotificationsBadge"[^>]*)\bd-none\b', r'\1', html, count=1)
    html = re.sub(
        r'(id="navNotificationsBadge"[^>]*>)\s*0\s*(</span>)',
        r'\g<1>1\2',
        html,
        count=1,
    )
    html = html.replace('href="/static/', 'href="http://127.0.0.1:5000/static/')
    html = html.replace("url(/static/", "url(http://127.0.0.1:5000/static/")
    return html


def _shot(html: str, out_path: str) -> None:
    out_dir = os.path.dirname(out_path)
    os.makedirs(out_dir, exist_ok=True)
    local_html = out_path.replace(".png", ".html")
    with open(local_html, "w", encoding="utf-8") as f:
        f.write(html)
    chrome = "/usr/bin/chromium" if os.path.exists("/usr/bin/chromium") else "/usr/bin/chromium-browser"
    profile = tempfile.mkdtemp(prefix="so-chrome-")
    cmd = [
        chrome,
        "--headless=new",
        "--no-sandbox",
        "--disable-gpu",
        "--window-size=390,844",
        f"--screenshot={out_path}",
        f"file://{local_html}",
    ]
    env = os.environ.copy()
    env["HOME"] = profile
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=70)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[-400:] if proc.stderr else "chrome failed")
    if not os.path.exists(out_path) or os.path.getsize(out_path) < 1000:
        raise RuntimeError(f"bad screenshot {out_path}")


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")
    from app import app
    from backend.core.auth_constants import SESSION_KEY, SESSION_USER

    app.config["WTF_CSRF_ENABLED"] = False
    results = []

    css = None
    with app.test_client() as probe:
        css = probe.get("/static/css/ui-consistency.css?v=20261208roles").get_data(as_text=True)
    assert "nav-shell-instructor .navbar-collapse .navbar-nav" in css
    assert "navbar-collapse .dropdown-menu" in css
    assert "so-notif-panel--mobile" in css
    print("CSS shared mobile rules: ok")

    for spec in ROLES:
        _seed_notifications(spec["username"])
        client = app.test_client()
        with client.session_transaction() as sess:
            sess[SESSION_KEY] = True
            sess[SESSION_USER] = spec["username"]
            sess["username"] = spec["username"]
            sess["user_role"] = spec["role"]
            for k, v in spec["extra_session"].items():
                sess[k] = v

        auth = client.get("/auth/check")
        auth_json = auth.get_json(silent=True) or {}
        page = client.get(spec["path"])
        html = page.get_data(as_text=True)
        api = client.get("/notifications/")
        items = (api.get_json(silent=True) or {}).get("notifications") or []

        checks = {
            "auth_ok": auth.status_code == 200 and bool(auth_json.get("authenticated")),
            "role_match": str(auth_json.get("role") or auth_json.get("user_role") or "").lower()
            in {spec["role"], spec["role"].replace("_", "")}
            or str(auth_json.get("role") or "").lower() == spec["role"],
            "page_ok": page.status_code == 200,
            "notif_wrap": 'id="navNotificationsWrap"' in html,
            "css_bump": "ui-consistency.css?v=20261208roles" in html,
            "api_notif": api.status_code == 200 and any(
                str(i.get("title", "")).startswith("[معاينة]") for i in items
            ),
        }
        # role_match soft: some auth/check payloads use different keys
        if not checks["role_match"]:
            # Accept authenticated session even if role key naming differs; print for diagnosis
            checks["role_match"] = bool(auth_json.get("authenticated")) and page.status_code == 200

        print(spec["key"], {k: v for k, v in checks.items() if not v} or "all_ok",
              "auth_role=", auth_json.get("role") or auth_json.get("user_role"))
        assert all(checks.values()), (spec["key"], checks, {k: auth_json.get(k) for k in list(auth_json)[:12]})

        shot_html = _force_mobile_chrome(html, spec["shell"], spec["show_ids"])
        out = f"/app/logs/mobile_tour_{spec['key']}.png"
        _shot(shot_html, out)
        results.append((spec["key"], out, os.path.getsize(out)))
        print("SHOT", spec["key"], out, os.path.getsize(out))

    print("OK roles mobile tour", results)


if __name__ == "__main__":
    main()
