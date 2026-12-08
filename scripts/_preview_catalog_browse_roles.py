# -*- coding: utf-8 -*-
"""معاينة واجهة الاستعراض (طالب/أستاذ) مقابل إدارة رئيس القسم."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile


def _shot(html: str, png: str) -> None:
    html = html.replace('href="/static/', 'href="http://127.0.0.1:5000/static/')
    html = html.replace("url(/static/", "url(http://127.0.0.1:5000/static/")
    # تعطيل سكربتات الصفحة حتى لا تمسح العيّنة في file://
    html = html.replace("<script>", "<script>/*preview*/ if(false){", 1)
    tmp = tempfile.NamedTemporaryFile(
        delete=False, suffix=".html", prefix="catb_", encoding="utf-8", mode="w"
    )
    tmp.write(html)
    tmp.close()
    subprocess.run(
        [
            "chromium", "--headless", "--disable-gpu", "--no-sandbox",
            "--window-size=1400,900", f"--screenshot={png}", f"file://{tmp.name}",
        ],
        check=False,
    )


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")
    from app import app
    from backend.core.auth_constants import SESSION_KEY, SESSION_USER
    from backend.services.utilities import get_connection

    app.config["WTF_CSRF_ENABLED"] = False
    out = "/tmp/catalog_browse_preview"
    os.makedirs(out, exist_ok=True)

    with get_connection() as conn:
        cur = conn.cursor()
        student = cur.execute(
            "SELECT username FROM users WHERE LOWER(COALESCE(role,''))='student' ORDER BY username LIMIT 1"
        ).fetchone()
        instructor = cur.execute(
            "SELECT username, COALESCE(CAST(instructor_id AS TEXT),'') FROM users WHERE LOWER(COALESCE(role,''))='instructor' ORDER BY username LIMIT 1"
        ).fetchone()
        hod = cur.execute(
            "SELECT username, COALESCE(CAST(instructor_id AS TEXT),'') FROM users WHERE LOWER(COALESCE(role,''))='head_of_department' ORDER BY username LIMIT 1"
        ).fetchone()

    cases = [
        ("student", "student", student[0] if student else None, None, None, {
            "courses": ("/courses_form", ["cat-browse", "دليل المقررات", "coursesGrid"]),
            "prereqs": ("/prereqs_form", ["cat-browse", "سلسلة المتطلبات", "prGroups"]),
            "map": ("/prereqs_flowchart", ["cat-browse", "خريطة تسلسل", "focusCourse"]),
        }),
        ("instructor", "instructor", instructor[0] if instructor else None, "instructor",
         int(instructor[1]) if instructor and instructor[1] else None, {
            "courses": ("/courses_form", ["cat-browse", "دليل المقررات"]),
            "prereqs": ("/prereqs_form", ["cat-browse", "سلسلة المتطلبات"]),
            "map": ("/prereqs_flowchart", ["cat-browse", "خريطة تسلسل"]),
        }),
        ("hod_manage", "head_of_department", hod[0] if hod else None, "head",
         int(hod[1]) if hod and hod[1] else None, {
            "courses": ("/courses_form", ["cat-page", "إدارة المقررات", "courseCreateCard"]),
            "prereqs": ("/prereqs_form", ["cat-page", "إدارة المتطلبات", "prereqCreateCard"]),
            "map": ("/prereqs_flowchart", ["cat-page", "خريطة المتطلبات"]),
        }),
    ]

    all_ok = True
    for label, role, username, mode, iid, pages in cases:
        if not username:
            print(label, "SKIP")
            continue
        client = app.test_client()
        with client.session_transaction() as sess:
            sess[SESSION_KEY] = True
            sess[SESSION_USER] = username
            sess["username"] = username
            sess["user_role"] = role
            sess["role"] = role
            if mode:
                sess["active_mode"] = mode
            if iid is not None:
                sess["instructor_id"] = iid
            if role == "instructor":
                sess["is_supervisor"] = 1
        print("ROLE", label, username)
        for pname, (path, needles) in pages.items():
            r = client.get(path)
            html = r.get_data(as_text=True) if r.status_code == 200 else ""
            missing = [n for n in needles if n not in html] if r.status_code == 200 else [f"http_{r.status_code}"]
            # تأكد أن الاستعراض ليس قالب الإدارة
            if label != "hod_manage" and r.status_code == 200:
                if "courseCreateCard" in html or "prereqCreateCard" in html:
                    missing.append("admin_ui_leaked")
            if missing:
                all_ok = False
                print(f"{label}_{pname}", "FAIL", missing)
            else:
                print(f"{label}_{pname}", "all_ok")
            if r.status_code == 200:
                _shot(html, os.path.join(out, f"{label}_{pname}.png"))

    # مشرف: نفس مستخدم الأستاذ بوضع supervisor
    if instructor:
        client = app.test_client()
        with client.session_transaction() as sess:
            sess[SESSION_KEY] = True
            sess[SESSION_USER] = instructor[0]
            sess["username"] = instructor[0]
            sess["user_role"] = "instructor"
            sess["role"] = "instructor"
            sess["active_mode"] = "supervisor"
            sess["is_supervisor"] = 1
            if instructor[1]:
                sess["instructor_id"] = int(instructor[1])
        r = client.get("/courses_form")
        html = r.get_data(as_text=True) if r.status_code == 200 else ""
        ok = r.status_code == 200 and "cat-browse" in html and "دليل المقررات" in html
        print("supervisor_courses", "all_ok" if ok else "FAIL")
        if not ok:
            all_ok = False
        if r.status_code == 200:
            _shot(html, os.path.join(out, "supervisor_courses.png"))

    print("PREVIEW_OK" if all_ok else "PREVIEW_FAIL")
    if not all_ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
