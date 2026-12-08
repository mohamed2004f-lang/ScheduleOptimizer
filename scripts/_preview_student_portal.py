# -*- coding: utf-8 -*-
"""معاينة بوابة الطالب المطوّرة."""
from __future__ import annotations

import os
import sys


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
            SELECT username, student_id FROM users
            WHERE COALESCE(role, '') = 'student' AND COALESCE(student_id, '') <> ''
            ORDER BY username LIMIT 1
            """
        ).fetchone()
    assert row, "no student"
    username = row["username"] if hasattr(row, "keys") else row[0]
    student_id = row["student_id"] if hasattr(row, "keys") else row[1]
    print("STUDENT", username, student_id)

    with client.session_transaction() as sess:
        sess["user"] = username
        sess["username"] = username
        sess["user_role"] = "student"
        sess["student_id"] = student_id
        sess["logged_in"] = True
        sess["authenticated"] = True

    page = client.get("/my_portal")
    html = page.get_data(as_text=True)
    checks = {
        "status_200": page.status_code == 200,
        "title": "بوابتي" in html,
        "wide": "container-1400" in html,
        "meta": "metaBar" in html and "chipTerm" in html,
        "courses_card": "coursesCard" in html,
        "hubs": "hubAcademic" in html and "hubQuality" in html,
        "portal_api": "/students/portal_summary" in html,
        "course_pages_cta": "/my_course_pages" in html,
        "cache_v6": "stu_portal_v6" in html,
    }
    print("PAGE", {k: v for k, v in checks.items() if not v} or "all_ok")
    assert all(checks.values()), checks

    summary = client.get("/students/portal_summary")
    body = summary.get_json() or {}
    print(
        "SUMMARY",
        summary.status_code,
        {
            "name": body.get("student_name"),
            "term": body.get("term_label"),
            "regs": body.get("registrations_count"),
            "pending_req": body.get("pending_registration_requests"),
            "preview_n": len(body.get("registrations_preview") or []),
            "has_page_url": bool(
                (body.get("registrations_preview") or [{}])[0].get("page_url")
            )
            if body.get("registrations_preview")
            else None,
            "actions": len(body.get("action_items") or []),
            "ann": body.get("announcements_total"),
        },
    )
    assert summary.status_code == 200
    assert "pending_registration_requests" in body
    if body.get("registrations_preview"):
        assert "page_url" in (body["registrations_preview"][0] or {})

    print("OK student portal preview")


if __name__ == "__main__":
    main()
