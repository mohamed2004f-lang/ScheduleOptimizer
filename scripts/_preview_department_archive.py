# -*- coding: utf-8 -*-
"""معاينة صفحة أرشيف القسم والتحقق من تباين العناوين."""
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
        dept = cur.execute(
            "SELECT id, name_ar, code FROM departments WHERE COALESCE(is_active, 1) = 1 ORDER BY id LIMIT 1"
        ).fetchone()
    assert dept, "no department"
    dept_id = dept["id"] if hasattr(dept, "keys") else dept[0]
    dept_name = dept["name_ar"] if hasattr(dept, "keys") else dept[1]
    print("DEPT", dept_id, dept_name)

    page = client.get(f"/academic_quality/archive?department_id={dept_id}")
    html = page.get_data(as_text=True)
    checks = {
        "status_200": page.status_code == 200,
        "title": "أرشيف القسم" in html,
        "wide": "container-1400" in html,
        "page_scope": "da-page" in html,
        "check_title_class": "da-check-title" in html,
        "filter_bar": "da-filter-bar" in html,
        "kpi": "da-kpi" in html,
        "table_light": "thead class=\"table-light\"" in html or "thead class='table-light'" in html,
        "contrast_css": "da-check-title" in html and "#0f2744" in html,
        "form_label_fix": ".da-page .form-label" in html,
        "term_closure_cta": "/academic_quality/term_closure" in html,
        "checklist_section": "قائمة التحقق الفصلية" in html,
    }
    print("PAGE", page.status_code, {k: v for k, v in checks.items() if not v} or "all_ok")
    assert all(checks.values()), checks

    css = client.get("/static/css/theme-mechanical-engineering.css")
    css_txt = css.get_data(as_text=True)
    theme_checks = {
        "css_200": css.status_code == 200,
        "table_light_dark_text": "thead.table-light" in css_txt and "#1a1a1a" in css_txt,
        "form_label_text_primary": ".form-label" in css_txt and "text-primary" in css_txt
        or "var(--text-primary)" in css_txt,
    }
    print("THEME", {k: v for k, v in theme_checks.items() if not v} or "all_ok")
    assert all(theme_checks.values()), theme_checks

    api = client.get(f"/academic_quality/api/archive/items?department_id={dept_id}")
    payload = api.get_json() or {}
    print(
        "API",
        api.status_code,
        {
            "items": len(payload.get("items") or payload.get("rows") or []),
            "keys": sorted(list(payload.keys()))[:12],
        },
    )
    assert api.status_code == 200

    print("OK department_archive preview")


if __name__ == "__main__":
    main()
