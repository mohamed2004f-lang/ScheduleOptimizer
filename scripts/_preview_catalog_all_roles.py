# -*- coding: utf-8 -*-
"""لقطات مقارنة: استعراض (طالب/أستاذ/مشرف) مقابل إدارة رئيس القسم."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile

os.chdir("/app")
sys.path.insert(0, "/app")


def esc(s: str) -> str:
    return str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def shot(html: str, png: str) -> None:
    html = re.sub(r"<script\b[^>]*>[\s\S]*?</script>", "", html, flags=re.I)
    html = html.replace('href="/static/', 'href="http://127.0.0.1:5000/static/')
    html = html.replace("url(/static/", "url(http://127.0.0.1:5000/static/")
    html = html.replace('src="/courses/', 'src="http://127.0.0.1:5000/courses/')
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".html", prefix="catall_", encoding="utf-8", mode="w")
    tmp.write(html)
    tmp.close()
    subprocess.run(
        [
            "chromium", "--headless", "--disable-gpu", "--no-sandbox",
            "--window-size=1400,1100", f"--screenshot={png}", f"file://{tmp.name}",
        ],
        check=False,
    )


def client_for(username: str, role: str, mode=None, iid=None):
    from app import app
    from backend.core.auth_constants import SESSION_KEY, SESSION_USER

    app.config["WTF_CSRF_ENABLED"] = False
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
        if mode == "supervisor":
            sess["is_supervisor"] = 1
    return client


def fill_browse_courses(html: str, courses: list, prereqs: list) -> str:
    by = {}
    for row in prereqs:
        by.setdefault(row.get("course_name") or "", []).append(row.get("required_course_name") or "")
    cards = []
    active = [c for c in courses if int(c.get("is_archived") or 0) != 1]
    for c in active[:15]:
        name = c.get("course_name") or ""
        code = c.get("course_code") or "—"
        units = c.get("units") if c.get("units") is not None else 0
        cat = c.get("category") or "required"
        cat_ar = "إجباري" if cat == "required" else ("اختياري تخصصي" if cat == "elective_major" else "اختياري حر")
        reqs = [r for r in by.get(name, []) if r][:3]
        req_html = "".join(f'<span class="cat-prereq-chip">{esc(r)}</span>' for r in reqs) or '<span class="text-muted small">لا متطلبات</span>'
        cards.append(
            f'<div class="col-12 col-md-6 col-lg-4"><article class="cat-course-card">'
            f'<div class="fw-bold" style="color:#0f2744">{esc(name)}</div>'
            f'<div class="cat-course-code small" dir="ltr">{esc(code)}</div>'
            f'<div class="d-flex flex-wrap gap-1 my-2"><span class="badge text-bg-light border">{cat_ar}</span>'
            f'<span class="badge text-bg-light border">{units} وحدة</span></div>'
            f'<div class="small text-muted mb-1">المتطلبات السابقة</div><div class="mb-2">{req_html}</div>'
            f'<a class="btn btn-sm btn-outline-primary" href="#">عرض على الخريطة</a></article></div>'
        )
    req_n = sum(1 for c in active if (c.get("category") or "required") == "required")
    em = sum(1 for c in active if c.get("category") == "elective_major")
    ef = sum(1 for c in active if c.get("category") == "elective_free")
    stats = (
        f'<span class="cat-stat">الإجمالي: {len(active)}</span>'
        f'<span class="cat-stat">إجباري: {req_n}</span>'
        f'<span class="cat-stat">اختياري تخصصي: {em}</span>'
        f'<span class="cat-stat">اختياري حر: {ef}</span>'
    )
    html = html.replace(
        '<div class="d-flex flex-wrap gap-1 mt-1" id="coursesStats"></div>',
        f'<div class="d-flex flex-wrap gap-1 mt-1" id="coursesStats">{stats}</div>',
        1,
    )
    html = html.replace(
        '<div id="coursesGrid" class="row g-3"></div>',
        f'<div id="coursesGrid" class="row g-3">{"".join(cards)}</div>',
        1,
    )
    return html.replace('id="coursesEmpty" class="cat-empty d-none"', 'id="coursesEmpty" class="d-none"', 1)


def fill_browse_prereqs(html: str, prereqs: list) -> str:
    map_ = {}
    for row in prereqs:
        c = row.get("course_name") or ""
        r = row.get("required_course_name") or ""
        if c and r:
            map_.setdefault(c, []).append(r)
    groups = []
    for course, reqs in sorted(map_.items())[:16]:
        uniq = sorted(set(reqs))
        chips = "".join(
            f'<span class="pr-arrow"><span class="text-muted">يلزم</span> <strong>{esc(r)}</strong></span>'
            for r in uniq[:8]
        )
        groups.append(
            f'<div class="pr-group"><div class="pr-group-head"><div>'
            f'<div class="fw-bold" style="color:#0f2744">{esc(course)}</div>'
            f'<div class="small text-muted">{len(uniq)} متطلب سابق</div></div>'
            f'<a class="btn btn-sm btn-outline-primary" href="#">الخريطة</a></div>'
            f'<div class="pr-group-body">{chips}</div></div>'
        )
    html = html.replace('id="prStatCourses">مقررات بمتطلبات: 0</span>', f'id="prStatCourses">مقررات بمتطلبات: {len(map_)}</span>', 1)
    html = html.replace('id="prStatLinks">علاقات: 0</span>', f'id="prStatLinks">علاقات: {len(prereqs)}</span>', 1)
    html = html.replace('<div id="prGroups"></div>', f'<div id="prGroups">{"".join(groups)}</div>', 1)
    return html.replace('id="prEmpty" class="cat-empty d-none"', 'id="prEmpty" class="d-none"', 1)


def main() -> None:
    from backend.services.utilities import get_connection

    out = "/tmp/catalog_role_compare"
    os.makedirs(out, exist_ok=True)
    with get_connection() as conn:
        cur = conn.cursor()
        student = cur.execute(
            "SELECT username FROM users WHERE LOWER(COALESCE(role,''))='student' ORDER BY username LIMIT 1"
        ).fetchone()[0]
        instructor = cur.execute(
            "SELECT username, COALESCE(CAST(instructor_id AS TEXT),'') FROM users WHERE LOWER(COALESCE(role,''))='instructor' ORDER BY username LIMIT 1"
        ).fetchone()
        hod = cur.execute(
            "SELECT username, COALESCE(CAST(instructor_id AS TEXT),'') FROM users WHERE LOWER(COALESCE(role,''))='head_of_department' ORDER BY username LIMIT 1"
        ).fetchone()

    cases = [
        ("student", student, "student", None, None),
        ("instructor", instructor[0], "instructor", "instructor", int(instructor[1]) if instructor[1] else None),
        ("supervisor", instructor[0], "instructor", "supervisor", int(instructor[1]) if instructor[1] else None),
        ("hod", hod[0], "head_of_department", "head", int(hod[1]) if hod[1] else None),
    ]
    ok = True
    for label, user, role, mode, iid in cases:
        client = client_for(user, role, mode, iid)
        courses = client.get("/courses/list").get_json(silent=True) or []
        prereqs = client.get("/courses/prereqs/list").get_json(silent=True) or []
        print(label, "data", len(courses), len(prereqs))
        for page, path in (("courses", "/courses_form"), ("prereqs", "/prereqs_form"), ("map", "/prereqs_flowchart")):
            r = client.get(path)
            html = r.get_data(as_text=True)
            if r.status_code != 200:
                print(label, page, "FAIL", r.status_code)
                ok = False
                continue
            if label == "hod":
                if "cat-browse" in html or "cat-page" not in html:
                    print(label, page, "FAIL expected manage ui", "browse", "cat-browse" in html, "page", "cat-page" in html)
                    ok = False
                else:
                    print(label, page, "manage_ok")
            else:
                if "cat-browse" not in html:
                    print(label, page, "FAIL expected browse")
                    ok = False
                else:
                    if page == "courses":
                        html = fill_browse_courses(html, courses, prereqs)
                        if "cat-course-card" not in html:
                            print(label, page, "FAIL no cards")
                            ok = False
                    elif page == "prereqs":
                        html = fill_browse_prereqs(html, prereqs)
                        if "pr-group" not in html:
                            print(label, page, "FAIL no groups")
                            ok = False
                    print(label, page, "browse_ok")
            shot(html, os.path.join(out, f"{label}_{page}.png"))
    print("COMPARE_OK" if ok else "COMPARE_FAIL")
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
