# -*- coding: utf-8 -*-
"""معاينة صفحة المقرر للطالب: المحاضرات المنشورة ووسائل التواصل."""
from __future__ import annotations

import os
import sys
from urllib.parse import urlencode


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")
    from app import app
    from backend.services.utilities import get_connection

    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()

    with get_connection() as conn:
        cur = conn.cursor()
        row = cur.execute(
            """
            SELECT u.username, u.student_id, r.course_name, r.teaching_group_id
            FROM users u
            JOIN registrations r ON r.student_id = u.student_id
            WHERE COALESCE(u.role, '') = 'student'
              AND COALESCE(u.student_id, '') <> ''
              AND COALESCE(r.course_name, '') <> ''
            ORDER BY r.teaching_group_id DESC NULLS LAST, u.username
            LIMIT 1
            """
        ).fetchone()
    assert row, "no enrolled student"
    username = row["username"] if hasattr(row, "keys") else row[0]
    student_id = row["student_id"] if hasattr(row, "keys") else row[1]
    course_name = row["course_name"] if hasattr(row, "keys") else row[2]
    tgid = row["teaching_group_id"] if hasattr(row, "keys") else row[3]
    print("STUDENT", username, student_id, "COURSE", course_name, "TG", tgid)

    with client.session_transaction() as sess:
        sess["user"] = username
        sess["username"] = username
        sess["user_role"] = "student"
        sess["student_id"] = student_id
        sess["logged_in"] = True
        sess["authenticated"] = True

    idx = client.get("/my_course_pages")
    idx_html = idx.get_data(as_text=True)
    idx_ok = {
        "status": idx.status_code == 200,
        "title": "مقرراتي الدراسية" in idx_html,
        "wide": "container-1400" in idx_html,
        "api": "/course_pages/student/my_courses" in idx_html,
    }
    print("INDEX", {k: v for k, v in idx_ok.items() if not v} or "all_ok")
    assert all(idx_ok.values()), idx_ok

    my = client.get("/course_pages/student/my_courses")
    my_json = my.get_json() or {}
    items = my_json.get("items") or []
    print(
        "MY_COURSES",
        my.status_code,
        "n",
        len(items),
        "sample_keys",
        sorted((items[0] or {}).keys()) if items else [],
    )
    assert my.status_code == 200
    assert items
    sample = items[0]
    for key in (
        "materials_count",
        "lectures_count",
        "announcements_count",
        "contact_available",
        "contact_channels",
        "page_url",
    ):
        assert key in sample, key

    q = {"course_name": course_name}
    if tgid not in (None, ""):
        q["teaching_group_id"] = int(tgid)
    page = client.get("/my_course_page?" + urlencode(q) + "&tab=materials")
    page_html = page.get_data(as_text=True)
    page_ok = {
        "status": page.status_code == 200,
        "materials_tab": "المحاضرات والمواد" in page_html,
        "contact_title": "تواصل المقرر" in page_html,
        "meta": "metaLec" in page_html and "metaContact" in page_html,
        "api_course": "/course_pages/student/course" in page_html,
    }
    print("PAGE", {k: v for k, v in page_ok.items() if not v} or "all_ok")
    assert all(page_ok.values()), page_ok

    detail = client.get("/course_pages/student/course?" + urlencode(q))
    dj = detail.get_json() or {}
    contact = dj.get("contact") or {}
    mats = dj.get("materials") or []
    print(
        "DETAIL",
        detail.status_code,
        {
            "materials": len(mats),
            "lectures": sum(
                1
                for m in mats
                if (m.get("material_type") or "") in ("lecture_live", "lecture_recorded")
            ),
            "announcements": len(dj.get("announcements") or []),
            "contact_has_any": bool(contact.get("has_any")),
            "instructor": contact.get("instructor_name") or "",
            "email": bool(contact.get("email")),
            "wa": bool(contact.get("whatsapp_phone_link") or contact.get("whatsapp_username")),
            "group_links": len(contact.get("group_links") or []),
        },
    )
    assert detail.status_code == 200

    # التحويل من /course_page يحتفظ بالمعاملات
    redir = client.get("/course_page?" + urlencode(q), follow_redirects=False)
    loc = redir.headers.get("Location") or ""
    print("REDIRECT", redir.status_code, loc[:120])
    assert redir.status_code in (301, 302)
    assert "/my_course_page" in loc
    assert "course_name=" in loc

    portal = client.get("/my_portal")
    portal_html = portal.get_data(as_text=True)
    assert portal.status_code == 200
    assert "/my_course_pages" in portal_html
    print("PORTAL has course pages tile: ok")
    print("OK student course page preview")


if __name__ == "__main__":
    main()
