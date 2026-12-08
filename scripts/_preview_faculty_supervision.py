# -*- coding: utf-8 -*-
"""معاينة صفحتي أعضاء هيئة التدريس والإشراف الأكاديمي."""
from __future__ import annotations

import os
import re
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

    out_dir = "/tmp/faculty_sup_preview"
    os.makedirs(out_dir, exist_ok=True)

    cases = [
        ("instructors", "/instructors_form", {
            "fs_page": "fs-page",
            "subnav": "الإشراف الأكاديمي",
            "stats": "statShown",
            "list_header": "قائمة أعضاء هيئة التدريس",
        }),
        ("supervision", "/supervision_form", {
            "sup_page": "sup-page",
            "subnav": "أعضاء هيئة التدريس",
            "filter_mine": "مسندون لهذا المشرف",
            "sticky": "sup-sticky-save",
            "stats": "statUnassigned",
        }),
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
        # عيّنة صفوف مرئية للمعاينة إن كان الجدول فارغاً من الجلسة
        if name == "instructors" and "<tbody>" in html:
            sample = (
                '<tr><td>12</td><td>أ. تجريبي</td><td>من داخل القسم</td>'
                '<td>a@example.edu</td><td>الميكانيكا</td>'
                '<td><span class="badge text-bg-success">نشط</span></td>'
                '<td><button class="btn btn-sm btn-outline-primary">تعديل</button></td></tr>'
            )
            html = html.replace("<tbody>\n            </tbody>", f"<tbody>{sample}</tbody>", 1)
            html = html.replace("<tbody></tbody>", f"<tbody>{sample}</tbody>", 1)
        if name == "supervision":
            sample = (
                '<tr class="sup-row-selected"><td><input type="checkbox" checked></td>'
                '<td dir="ltr">20201234</td><td>طالب تجريبي</td>'
                '<td><span class="badge text-bg-primary">سيُحفظ لهذا المشرف</span></td></tr>'
                '<tr><td><input type="checkbox"></td><td dir="ltr">20205678</td><td>طالب آخر</td>'
                '<td><span class="badge text-bg-secondary">بلا مشرف</span></td></tr>'
            )
            html = re.sub(
                r'(<tbody>)([\s\S]*?)(</tbody>)',
                r'\1' + sample + r'\3',
                html,
                count=1,
            )

        tmp = tempfile.NamedTemporaryFile(
            delete=False, suffix=f"_{name}.html", prefix="fs_", encoding="utf-8", mode="w"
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
        print("SHOT", name, png if os.path.exists(png) else "missing")

    # API students shape
    api = client.get("/instructors/available_students")
    if api.status_code == 200:
        j = api.get_json(silent=True) or {}
        students = j.get("students") or []
        if students:
            assert "has_supervisor" in students[0]
            assert "supervisor_name" in students[0]
            print("API available_students fields OK", len(students))
        else:
            print("API available_students empty (ok for scoped empty dept)")
    else:
        print("API available_students status", api.status_code)

    print("PREVIEW_OK")


if __name__ == "__main__":
    main()
