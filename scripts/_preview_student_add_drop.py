# -*- coding: utf-8 -*-
"""معاينة طلبات الإضافة/الإسقاط للطالب."""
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
            SELECT u.username, u.student_id
            FROM users u
            WHERE COALESCE(u.role, '') = 'student'
              AND COALESCE(u.student_id, '') <> ''
            ORDER BY u.username
            LIMIT 1
            """
        ).fetchone()
    assert row, "no student user"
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

    page = client.get("/my_requests")
    html = page.get_data(as_text=True)
    page_checks = {
        "status_200": page.status_code == 200,
        "title": "طلباتي" in html,
        "context_api": "/registration_requests/student_context" in html,
        "mine_api": "/registration_requests/mine" in html,
        "gates": "gateAdd" in html and "gateDrop" in html,
        "course_select": 'id="reqCourse"' in html,
    }
    print("PAGE", {k: v for k, v in page_checks.items() if not v} or "all_ok")
    assert all(page_checks.values()), page_checks

    ctx = client.get("/registration_requests/student_context")
    ctx_json = ctx.get_json() or {}
    print(
        "CONTEXT",
        ctx.status_code,
        {
            "term": ctx_json.get("term"),
            "add_allowed": (ctx_json.get("add") or {}).get("allowed"),
            "add_code": (ctx_json.get("add") or {}).get("code"),
            "drop_allowed": (ctx_json.get("drop") or {}).get("allowed"),
            "eligible": len(ctx_json.get("eligible_courses") or []),
            "registered": len(ctx_json.get("registered_courses") or []),
            "offerings": (ctx_json.get("add") or {}).get("offerings_published"),
        },
    )
    assert ctx.status_code == 200
    assert ctx_json.get("status") == "ok"
    assert ctx_json.get("student_id") == student_id

    mine = client.get("/registration_requests/mine")
    mine_json = mine.get_json() or {}
    print("MINE", mine.status_code, "items", len(mine_json.get("items") or []))
    assert mine.status_code == 200

    # محاولة إضافة عند إغلاق العرض يجب أن تُرفض برسالة واضحة
    if not (ctx_json.get("add") or {}).get("offerings_published"):
        bad = client.post(
            "/registration_requests/create",
            json={
                "student_id": student_id,
                "course_name": "__preview_missing_course__",
                "action": "add",
                "reason": "preview",
            },
        )
        bj = bad.get_json() or {}
        print("ADD_BLOCKED", bad.status_code, bj.get("code"), (bj.get("message") or "")[:80])
        assert bad.status_code in (400, 423)

    # إسقاط مقرر غير مسجّل
    drop_bad = client.post(
        "/registration_requests/create",
        json={
            "student_id": student_id,
            "course_name": "__not_registered_preview__",
            "action": "drop",
            "reason": "preview",
        },
    )
    dj = drop_bad.get_json() or {}
    print("DROP_BAD", drop_bad.status_code, dj.get("code"), (dj.get("message") or "")[:80])
    assert drop_bad.status_code in (400, 423)

    print("OK student add/drop preview")


if __name__ == "__main__":
    main()
