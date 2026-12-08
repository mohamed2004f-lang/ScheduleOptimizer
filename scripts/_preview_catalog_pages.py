# -*- coding: utf-8 -*-
"""معاينة صفحات المقررات/المتطلبات/الخريطة لأدوار الإدارة والعرض فقط."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile


ROLE_CASES = [
    (
        "hod_edit",
        "head_of_department",
        "ABDULJAWAD ASHOUR",
        "head",
        1,
        None,
        [
            ("courses", "/courses_form", {
                "cat_page": "cat-page",
                "subnav": "المتطلبات السابقة",
                "create": "courseCreateCard",
                "tools": "coursesToolsCard",
            }),
            ("prereqs", "/prereqs_form", {
                "cat_page": "cat-page",
                "create": "prereqCreateCard",
                "subnav": "خريطة المتطلبات",
            }),
            ("flowchart", "/prereqs_flowchart", {
                "cat_page": "cat-page",
                "focus": "focusCourse",
                "subnav": "المتطلبات السابقة",
            }),
        ],
    ),
    (
        "student_ro",
        "student",
        None,
        None,
        None,
        None,
        [
            ("courses", "/courses_form", {
                "cat_page": "cat-page",
                "subnav": "المتطلبات السابقة",
                "no_edit_hint": "courseCreateCard",
            }),
            ("prereqs", "/prereqs_form", {
                "cat_page": "cat-page",
                "create": "prereqCreateCard",
            }),
            ("flowchart", "/prereqs_flowchart", {
                "cat_page": "cat-page",
                "focus": "focusCourse",
            }),
        ],
    ),
    (
        "instructor_ro",
        "instructor",
        None,
        "instructor",
        None,
        None,
        [
            ("courses", "/courses_form", {
                "cat_page": "cat-page",
                "subnav": "خريطة المتطلبات",
            }),
            ("prereqs", "/prereqs_form", {
                "cat_page": "cat-page",
            }),
            ("flowchart", "/prereqs_flowchart", {
                "cat_page": "cat-page",
            }),
        ],
    ),
    (
        "supervisor_ro",
        "instructor",
        None,
        "supervisor",
        None,
        None,
        [
            ("courses", "/courses_form", {
                "cat_page": "cat-page",
                "subnav": "المتطلبات السابقة",
            }),
            ("prereqs", "/prereqs_form", {
                "cat_page": "cat-page",
            }),
            ("flowchart", "/prereqs_flowchart", {
                "cat_page": "cat-page",
            }),
        ],
    ),
]


def _pick_user(role: str):
    from backend.services.utilities import get_connection

    with get_connection() as conn:
        cur = conn.cursor()
        row = cur.execute(
            """
            SELECT username, role, COALESCE(student_id,''), COALESCE(CAST(instructor_id AS TEXT),'')
            FROM users WHERE role = ? ORDER BY username LIMIT 1
            """,
            (role,),
        ).fetchone()
        if not row and role == "instructor":
            row = cur.execute(
                """
                SELECT username, role, COALESCE(student_id,''), COALESCE(CAST(instructor_id AS TEXT),'')
                FROM users WHERE role IN ('instructor','supervisor') ORDER BY username LIMIT 1
                """
            ).fetchone()
        return row


def _shot(html: str, png: str, inject: str | None = None) -> None:
    if inject:
        html = html.replace("</main>", inject + "</main>", 1)
    html = html.replace('href="/static/', 'href="http://127.0.0.1:5000/static/')
    html = html.replace("url(/static/", "url(http://127.0.0.1:5000/static/")
    tmp = tempfile.NamedTemporaryFile(
        delete=False, suffix=".html", prefix="cat_", encoding="utf-8", mode="w"
    )
    tmp.write(html)
    tmp.close()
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
    )


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")
    from app import app
    from backend.core.auth_constants import SESSION_KEY, SESSION_USER

    app.config["WTF_CSRF_ENABLED"] = False
    out_dir = "/tmp/catalog_preview"
    os.makedirs(out_dir, exist_ok=True)
    all_ok = True

    for case_name, role, fixed_user, active_mode, fixed_iid, _unused, pages in ROLE_CASES:
        row = None if fixed_user else _pick_user(role)
        if fixed_user:
            username = fixed_user
            student_id = ""
            instructor_id = fixed_iid
        else:
            if not row:
                print(case_name, "SKIP no user for", role)
                continue
            username, _r, student_id, instructor_id = row
            if instructor_id == "":
                instructor_id = None
            else:
                try:
                    instructor_id = int(instructor_id)
                except Exception:
                    instructor_id = None

        client = app.test_client()
        with client.session_transaction() as sess:
            sess[SESSION_KEY] = True
            sess[SESSION_USER] = username
            sess["username"] = username
            sess["user_role"] = role if role != "instructor" or case_name != "supervisor_ro" else "instructor"
            sess["role"] = sess["user_role"]
            if active_mode:
                sess["active_mode"] = active_mode
            if student_id:
                sess["student_id"] = student_id
            if instructor_id is not None:
                sess["instructor_id"] = instructor_id
            if case_name == "supervisor_ro":
                sess["is_supervisor"] = 1
                sess["active_mode"] = "supervisor"

        print("ROLE", case_name, username, "mode", active_mode)
        for page_name, path, checks in pages:
            r = client.get(path)
            ok = r.status_code == 200
            html = r.get_data(as_text=True) if ok else ""
            missing = [k for k, needle in checks.items() if needle not in html] if ok else ["http_" + str(r.status_code)]
            # للعرض فقط: تأكد أن صفحة المقررات لا تُظهر أزرار تحرير ظاهرة في HTML الثابت
            if ok and case_name.endswith("_ro") and page_name == "courses":
                if 'id="courseCreateCard"' not in html:
                    missing.append("missing_create_card_id")
            label = f"{case_name}_{page_name}"
            if missing:
                all_ok = False
                print(label, "FAIL", missing)
            else:
                print(label, "all_ok")

            if not ok:
                continue

            inject = None
            if page_name == "courses":
                sample = (
                    '<table class="table table-sm table-bordered mb-0"><thead class="table-light"><tr>'
                    '<th>الاسم</th><th>الرمز</th><th class="text-center">الوحدات</th>'
                    '<th class="text-center">النوع</th><th class="text-center">تصنيف التقييم</th>'
                    '<th class="text-center">الأوزان (أ/ج/ن)</th>'
                    + ('<th class="text-center">إجراءات</th>' if case_name == "hod_edit" else "")
                    + "</tr></thead><tbody><tr>"
                    "<td>ديناميكا حرارية 1</td><td dir=\"ltr\">ME201</td>"
                    '<td class="text-center">3</td><td class="text-center">إجباري</td>'
                    '<td class="text-center">نظري</td><td class="text-center" dir="ltr">10/30/60</td>'
                    + (
                        '<td class="text-center"><button class="btn btn-sm btn-outline-primary me-1">تحرير</button>'
                        '<button class="btn btn-sm btn-danger">حذف</button></td>'
                        if case_name == "hod_edit"
                        else ""
                    )
                    + "</tr></tbody></table>"
                )
                html2 = html.replace(
                    '<div id="coursesList" class="small mono"></div>',
                    f'<div id="coursesList" class="small mono">{sample}</div>',
                    1,
                )
                # منع سكربت الصفحة من مسح العيّنة عند فشل fetch في file://
                html2 = re.sub(r"window\.addEventListener\('load', async \(\)=>\{", "window.addEventListener('load', async ()=>{ return; // preview", html2, count=1)
                if case_name == "hod_edit":
                    html2 = html2.replace('id="courseCreateCard" class="card mb-3 chart-container shadow-sm d-none"', 'id="courseCreateCard" class="card mb-3 chart-container shadow-sm"')
                    html2 = html2.replace('id="coursesToolsCard" class="card mb-3 filter-section shadow-sm d-none"', 'id="coursesToolsCard" class="card mb-3 filter-section shadow-sm"')
                    html2 = html2.replace('class="card mb-3 chart-container shadow-sm d-none" id="courseCreateCard"', 'class="card mb-3 chart-container shadow-sm" id="courseCreateCard"')
                    html2 = html2.replace('class="card mb-3 filter-section shadow-sm d-none" id="coursesToolsCard"', 'class="card mb-3 filter-section shadow-sm" id="coursesToolsCard"')
                    html2 = html2.replace('class="mt-3 d-none" id="coursesAdminFooterLinks"', 'class="mt-3" id="coursesAdminFooterLinks"')
                    html2 = html2.replace(
                        'id="coursesModeChip">عرض فقط · بلا تعديل</span>',
                        'id="coursesModeChip">إدارة المقررات</span>',
                        1,
                    )
                    html2 = html2.replace(
                        'id="coursesPageSubtitle">استعراض مقررات القسم ووحداتها ومتطلباتها</p>',
                        'id="coursesPageSubtitle">إضافة/تعديل/حذف المقررات واستيرادها وتصديرها (حسب الصلاحيات)</p>',
                        1,
                    )
                _shot(html2, os.path.join(out_dir, f"{label}.png"))
            elif page_name == "prereqs":
                sample = (
                    '<div class="list-group-item pr-item d-flex justify-content-between align-items-center">'
                    "<div><strong>ديناميكا حرارية 2</strong> ← <em class=\"text-primary\">ديناميكا حرارية 1</em></div>"
                    + (
                        '<button class="btn btn-sm btn-outline-danger">حذف</button>'
                        if case_name == "hod_edit"
                        else ""
                    )
                    + "</div>"
                )
                html2 = html.replace(
                    '<div id="prList" class="list-group"></div>',
                    f'<div id="prList" class="list-group">{sample}</div>',
                    1,
                )
                html2 = re.sub(
                    r"\(async function init\(\)\{",
                    "(async function init(){ return; // preview\n",
                    html2,
                    count=1,
                )
                if case_name == "hod_edit":
                    html2 = html2.replace('class="card mb-3 shadow-sm d-none" id="prereqCreateCard"', 'class="card mb-3 shadow-sm" id="prereqCreateCard"')
                    html2 = html2.replace('class="btn btn-outline-secondary btn-sm d-none"', 'class="btn btn-outline-secondary btn-sm"', 1)
                    html2 = html2.replace(
                        'id="prereqsModeChip">عرض فقط · بلا تعديل</span>',
                        'id="prereqsModeChip">إدارة المتطلبات</span>',
                        1,
                    )
                    html2 = html2.replace(
                        'id="prereqsPageSubtitle">استعراض المتطلبات السابقة للمقررات</p>',
                        'id="prereqsPageSubtitle">إضافة وحذف المتطلبات المسبقة بين المقررات</p>',
                        1,
                    )
                _shot(html2, os.path.join(out_dir, f"{label}.png"))
            else:
                inject = (
                    '<div class="card shadow-sm mt-2"><div class="card-body text-center text-muted">'
                    "معاينة خريطة المتطلبات (صورة مولّدة على الخادم)</div></div>"
                )
                _shot(html, os.path.join(out_dir, f"{label}.png"), inject=inject)

    print("PREVIEW_OK" if all_ok else "PREVIEW_FAIL")
    if not all_ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
