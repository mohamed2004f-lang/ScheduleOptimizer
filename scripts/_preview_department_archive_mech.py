# -*- coding: utf-8 -*-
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
    with client.session_transaction() as sess:
        sess["user"] = "admin-mohamed"
        sess["username"] = "admin-mohamed"
        sess["user_role"] = "system_admin"
        sess["logged_in"] = True
        sess["authenticated"] = True

    with get_connection() as conn:
        cur = conn.cursor()
        row = cur.execute(
            """
            SELECT id, code, name_ar FROM departments
            WHERE code ILIKE ? OR name_ar LIKE ?
            LIMIT 1
            """,
            ("%MECH%", "%ميكانيك%"),
        ).fetchone()
    assert row, "MECH not found"
    dept_id = row["id"] if hasattr(row, "keys") else row[0]
    code = row["code"] if hasattr(row, "keys") else row[1]
    name = row["name_ar"] if hasattr(row, "keys") else row[2]
    print("MECH", dept_id, code, name)

    url = f"/academic_quality/archive?department_id={dept_id}&semester=خريف 2026/2027"
    resp = client.get(url)
    html = resp.get_data(as_text=True)
    markers = {
        "status": resp.status_code,
        "check_titles": html.count("da-check-title"),
        "kpi": "da-kpi" in html,
        "table_light": "table-light" in html,
        "gap_or_ok": ("نواقص" in html) or ("مكتمل" in html),
        "minutes": "محاضر" in html,
        "label_css": ".da-page .form-label" in html,
        "term_cta": "إغلاق الفصل" in html,
    }
    print("MARKERS", markers)
    assert resp.status_code == 200
    assert markers["check_titles"] >= 1
    assert markers["kpi"] and markers["label_css"]
    print("OK mech archive")


if __name__ == "__main__":
    main()
