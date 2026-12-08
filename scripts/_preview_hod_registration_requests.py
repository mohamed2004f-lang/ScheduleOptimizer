# -*- coding: utf-8 -*-
"""معاينة مراجعة طلبات الإضافة/الإسقاط لرئيس القسم مع مسؤول القرار."""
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
        hod = cur.execute(
            """
            SELECT username, COALESCE(department_id, 0) AS department_id
            FROM users
            WHERE lower(COALESCE(role, '')) IN ('head_of_department', 'head')
            ORDER BY username
            LIMIT 1
            """
        ).fetchone()
        admin = cur.execute(
            """
            SELECT username FROM users
            WHERE lower(COALESCE(role, '')) IN ('admin', 'admin_main', 'system_admin')
            ORDER BY username LIMIT 1
            """
        ).fetchone()
    assert hod, "no HOD user"
    hod_user = hod["username"] if hasattr(hod, "keys") else hod[0]
    hod_dept = int(hod["department_id"] if hasattr(hod, "keys") else hod[1] or 0)
    print("HOD", hod_user, "dept", hod_dept)

    with client.session_transaction() as sess:
        sess["user"] = hod_user
        sess["username"] = hod_user
        sess["user_role"] = "head_of_department"
        sess["logged_in"] = True
        sess["authenticated"] = True
        sess["active_mode"] = "head"

    page = client.get("/registration_requests_page")
    html = page.get_data(as_text=True)
    page_checks = {
        "status_200": page.status_code == 200,
        "title": "طلبات الإضافة والإسقاط" in html,
        "decision_col": "المسؤول عن القرار" in html,
        "policy": "رئيس القسم" in html,
    }
    print("PAGE", {k: v for k, v in page_checks.items() if not v} or "all_ok")
    assert all(page_checks.values()), page_checks

    lst = client.get("/registration_requests/list")
    body = lst.get_json() or {}
    print(
        "LIST",
        lst.status_code,
        {
            "scope": body.get("scope"),
            "scope_ar": body.get("scope_ar"),
            "viewer_role": body.get("viewer_role"),
            "viewer_role_ar": body.get("viewer_role_ar"),
            "items": len(body.get("items") or []),
            "has_policy": bool(body.get("policy_ar")),
        },
    )
    assert lst.status_code == 200
    assert body.get("viewer_role") == "head_of_department"
    assert body.get("scope") == "department"
    assert body.get("policy_ar")

    # قارن مع الأدمن: نطاق أوسع متوقع
    if admin:
        admin_user = admin["username"] if hasattr(admin, "keys") else admin[0]
        with client.session_transaction() as sess:
            sess.clear()
            sess["user"] = admin_user
            sess["username"] = admin_user
            sess["user_role"] = "system_admin"
            sess["logged_in"] = True
            sess["authenticated"] = True
        admin_list = client.get("/registration_requests/list")
        admin_body = admin_list.get_json() or {}
        print(
            "ADMIN_LIST",
            admin_list.status_code,
            {
                "scope": admin_body.get("scope"),
                "items": len(admin_body.get("items") or []),
            },
        )
        assert admin_list.status_code == 200
        assert admin_body.get("scope") == "all"

    print("OK hod registration requests preview")


if __name__ == "__main__":
    main()
