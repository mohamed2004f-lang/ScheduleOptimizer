# -*- coding: utf-8 -*-
"""معاينة صفحات إدارة التسجيل تحت شؤون الطلبة."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")
    from app import app
    from backend.core.auth_constants import SESSION_KEY, SESSION_USER

    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    with client.session_transaction() as sess:
        sess[SESSION_KEY] = True
        sess[SESSION_USER] = "ABDULJAWAD ASHOUR"
        sess["username"] = "ABDULJAWAD ASHOUR"
        sess["user_role"] = "head_of_department"
        sess["role"] = "head_of_department"
        sess["active_mode"] = "head"
        sess["instructor_id"] = 1

    out_dir = "/tmp/reg_mgmt_preview"
    os.makedirs(out_dir, exist_ok=True)

    cases = [
        (
            "registrations",
            "/registrations_form",
            {
                "reg_page": "reg-page",
                "title": "إدارة التسجيل",
                "subnav": "تنزيل وإضافة وإسقاط",
                "tools": "استيراد وتصدير",
                "list": "قائمة الطلبة والتسجيلات",
            },
        ),
        (
            "enrollment_plans",
            "/enrollment_plans",
            {
                "ep_page": "ep-page",
                "subnav_active": 'href="/enrollment_plans"',
                "review": "الخطط المعلقة للمراجعة",
                "compose": "خطة تنزيل مواد",
            },
        ),
        (
            "registration_requests",
            "/registration_requests_page",
            {
                "subnav": "التسجيلات الفعلية",
                "title": "طلبات الإضافة والإسقاط",
            },
        ),
        (
            "add_drop_forms",
            "/add_drop_forms_page",
            {
                "title": "نماذج الإسقاط والإضافة",
                "subnav": "التسجيلات الفعلية",
            },
        ),
    ]

    for name, path, checks in cases:
        r = client.get(path)
        assert r.status_code == 200, (name, r.status_code)
        html = r.get_data(as_text=True)
        missing = [k for k, needle in checks.items() if needle not in html]
        print(name, "missing" if missing else "all_ok", missing or "")
        assert not missing, (name, missing)

        html = html.replace('href="/static/', 'href="http://127.0.0.1:5000/static/')
        html = html.replace("url(/static/", "url(http://127.0.0.1:5000/static/")
        if name == "registrations":
            sample = (
                '<div class="list-group-item student-row d-flex align-items-start">'
                '<div class="flex-grow-1"><div><strong>طالب تجريبي</strong> '
                '<small class="text-muted">(20201234)</small> '
                '<span class="badge bg-success-subtle text-success-emphasis ms-2">الوحدات: 15</span></div>'
                '<div class="courses-badges mt-2"><span class="badge bg-primary">ME 301</span></div></div>'
                '<div class="ms-3 student-actions"><button class="btn btn-sm btn-outline-secondary">تعديل</button></div>'
                "</div>"
            )
            html = html.replace(
                '<div id="studentsList" class="list-group"></div>',
                f'<div id="studentsList" class="list-group">{sample}</div>',
                1,
            )
            html = html.replace(
                'id="stats" class="small text-muted ms-auto d-flex flex-wrap gap-1 align-items-center justify-content-end"></div>',
                'id="stats" class="small text-muted ms-auto d-flex flex-wrap gap-1 align-items-center justify-content-end">'
                '<span class="badge bg-primary-subtle text-primary-emphasis">معروض: 1</span>'
                '<span class="badge bg-success-subtle text-success-emphasis">مسجل: 1</span></div>',
                1,
            )

        tmp = tempfile.NamedTemporaryFile(
            delete=False, suffix=f"_{name}.html", prefix="reg_", encoding="utf-8", mode="w"
        )
        tmp.write(html)
        tmp.close()
        png = os.path.join(out_dir, f"{name}.png")
        subprocess.run(
            [
                "chromium",
                "--headless",
                "--disable-gpu",
                "--no-sandbox",
                "--window-size=1400,900",
                f"--screenshot={png}",
                f"file://{tmp.name}",
            ],
            check=False,
            capture_output=True,
        )
        print("SHOT", name, "ok" if os.path.exists(png) else "missing")

    print("PREVIEW_OK")


if __name__ == "__main__":
    main()
