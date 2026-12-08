# -*- coding: utf-8 -*-
"""لقطات حية ببيانات فعلية — حقن واضح داخل الصفحة."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile


def esc(s: str) -> str:
    return (
        str(s or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def shot(html: str, png: str) -> None:
    # عطّل كل السكربتات بعد الحقن
    html = re.sub(r"<script\b[^>]*>[\s\S]*?</script>", "", html, flags=re.I)
    html = html.replace('href="/static/', 'href="http://127.0.0.1:5000/static/')
    html = html.replace("url(/static/", "url(http://127.0.0.1:5000/static/")
    html = html.replace('src="/courses/', 'src="http://127.0.0.1:5000/courses/')
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".html", prefix="livecat_", encoding="utf-8", mode="w")
    tmp.write(html)
    tmp.close()
    subprocess.run(
        [
            "chromium", "--headless", "--disable-gpu", "--no-sandbox",
            "--window-size=1400,1100", f"--screenshot={png}", f"file://{tmp.name}",
        ],
        check=False,
    )


def session_client(username: str, role: str, mode: str | None = None, instructor_id=None):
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
        if instructor_id is not None:
            sess["instructor_id"] = instructor_id
        if role == "instructor" and mode == "supervisor":
            sess["is_supervisor"] = 1
    return client


def course_cards_html(courses: list, prereqs: list) -> str:
    by = {}
    for row in prereqs:
        if isinstance(row, dict):
            by.setdefault(row.get("course_name") or "", []).append(row.get("required_course_name") or "")
    cards = []
    active = [c for c in courses if isinstance(c, dict) and int(c.get("is_archived") or 0) != 1]
    for c in active[:15]:
        name = c.get("course_name") or ""
        code = c.get("display_code") or c.get("dept_plan_code") or c.get("course_code") or "—"
        units = c.get("units") if c.get("units") is not None else 0
        cat = c.get("category") or "required"
        cat_ar = "إجباري" if cat == "required" else ("اختياري تخصصي" if cat == "elective_major" else "اختياري حر")
        reqs = [r for r in by.get(name, []) if r][:4]
        req_html = "".join(f'<span class="cat-prereq-chip">{esc(r)}</span>' for r in reqs) or '<span class="text-muted small">لا متطلبات</span>'
        cards.append(
            f'<div class="col-12 col-md-6 col-lg-4"><article class="cat-course-card">'
            f'<div class="fw-bold" style="color:#0f2744">{esc(name)}</div>'
            f'<div class="cat-course-code small" dir="ltr">{esc(code)}</div>'
            f'<div class="d-flex flex-wrap gap-1 my-2">'
            f'<span class="badge text-bg-light border">{cat_ar}</span>'
            f'<span class="badge text-bg-light border">{units} وحدة</span></div>'
            f'<div class="small text-muted mb-1">المتطلبات السابقة</div><div class="mb-2">{req_html}</div>'
            f'<a class="btn btn-sm btn-outline-primary" href="/prereqs_flowchart?course={esc(name)}">عرض على الخريطة</a>'
            f"</article></div>"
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
    return stats, "".join(cards)


def prereq_groups_html(prereqs: list) -> str:
    map_ = {}
    for row in prereqs:
        if not isinstance(row, dict):
            continue
        c = row.get("course_name") or ""
        r = row.get("required_course_name") or ""
        if c and r:
            map_.setdefault(c, []).append(r)
    groups = []
    for course, reqs in sorted(map_.items(), key=lambda x: x[0])[:18]:
        chips = "".join(
            f'<span class="pr-arrow"><span class="text-muted">يلزم</span> <strong>{esc(r)}</strong></span>'
            for r in sorted(set(reqs))[:8]
        )
        groups.append(
            f'<div class="pr-group"><div class="pr-group-head"><div>'
            f'<div class="fw-bold" style="color:#0f2744">{esc(course)}</div>'
            f'<div class="small text-muted">{len(set(reqs))} متطلب سابق</div></div>'
            f'<a class="btn btn-sm btn-outline-primary" href="/prereqs_flowchart?course={esc(course)}">الخريطة</a></div>'
            f'<div class="pr-group-body">{chips}</div></div>'
        )
    return len(map_), len(prereqs), "".join(groups)


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")
    from backend.services.utilities import get_connection

    out = "/tmp/catalog_live_shots"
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

    specs = [
        ("student", "student", student[0], None, None),
        ("instructor", "instructor", instructor[0], "instructor", int(instructor[1]) if instructor and instructor[1] else None),
        ("supervisor", "instructor", instructor[0], "supervisor", int(instructor[1]) if instructor and instructor[1] else None),
        ("hod", "head_of_department", hod[0], "head", int(hod[1]) if hod and hod[1] else None),
    ]

    for label, role, user, mode, iid in specs:
        if not user:
            print(label, "SKIP")
            continue
        client = session_client(user, role, mode, iid)
        courses = client.get("/courses/list").get_json(silent=True) or []
        prereqs = client.get("/courses/prereqs/list").get_json(silent=True) or []
        if not isinstance(courses, list):
            courses = []
        if not isinstance(prereqs, list):
            prereqs = []
        print(label, "courses", len(courses), "prereqs", len(prereqs))

        for page, path in (("courses", "/courses_form"), ("prereqs", "/prereqs_form"), ("map", "/prereqs_flowchart")):
            r = client.get(path)
            assert r.status_code == 200, (label, page, r.status_code)
            html = r.get_data(as_text=True)
            if label != "hod":
                assert "cat-browse" in html, (label, page)
                if page == "courses":
                    stats, cards = course_cards_html(courses, prereqs)
                    html = re.sub(r'<div class="d-flex flex-wrap gap-1 mt-1" id="coursesStats"></div>',
                                  f'<div class="d-flex flex-wrap gap-1 mt-1" id="coursesStats">{stats}</div>', html, count=1)
                    html = re.sub(r'<div id="coursesGrid" class="row g-3"></div>',
                                  f'<div id="coursesGrid" class="row g-3">{cards}</div>', html, count=1)
                    html = html.replace('id="coursesEmpty" class="cat-empty d-none"', 'id="coursesEmpty" class="cat-empty d-none" hidden')
                    assert "cat-course-card" in html, (label, "cards missing")
                elif page == "prereqs":
                    n_c, n_l, groups = prereq_groups_html(prereqs)
                    html = html.replace('id="prStatCourses">مقررات بمتطلبات: 0</span>', f'id="prStatCourses">مقررات بمتطلبات: {n_c}</span>', 1)
                    html = html.replace('id="prStatLinks">علاقات: 0</span>', f'id="prStatLinks">علاقات: {n_l}</span>', 1)
                    html = html.replace('<div id="prGroups"></div>', f'<div id="prGroups">{groups}</div>', 1)
                    html = html.replace('id="prEmpty" class="cat-empty d-none"', 'id="prEmpty" class="cat-empty d-none" hidden')
                    assert "pr-group" in html, (label, "pr groups missing")
            else:
                assert "إدارة المقررات" in html or "إدارة المتطلبات" in html or "خريطة" in html
            png = os.path.join(out, f"{label}_{page}.png")
            shot(html, png)
            print("shot", label, page, os.path.getsize(png))

    print("LIVE_SHOTS_OK")


if __name__ == "__main__":
    main()
