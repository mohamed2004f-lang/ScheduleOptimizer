# -*- coding: utf-8 -*-
"""معاينة وتحقق لصفحة المقرر (واجهة + API)."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import quote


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

    page = client.get("/course_page")
    page_html = page.get_data(as_text=True)
    checks = {
        "title": "صفحة المقرر" in page_html,
        "wide": "container-1400" in page_html,
        "kpi": "cpStatPct" in page_html,
        "readiness": "cpReadiness" in page_html,
        "meta": "cpMetaBar" in page_html,
        "tabs": 'data-tab="overview"' in page_html and 'data-tab="weekly"' in page_html,
        "hash": "hashTab" in page_html or "activateTab" in page_html,
        "tgid_resolve": "teaching_group_id" in page_html,
    }
    print("PAGE", page.status_code, checks)
    assert page.status_code == 200
    assert all(checks.values()), checks

    with get_connection() as conn:
        cur = conn.cursor()
        row = cur.execute(
            """
            SELECT id, course_name, instructor_id, semester, group_code
            FROM teaching_groups
            WHERE course_name IS NOT NULL AND trim(course_name) <> ''
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()
    assert row, "no teaching_groups"
    tgid = row["id"] if hasattr(row, "keys") else row[0]
    course = row["course_name"] if hasattr(row, "keys") else row[1]
    sem_db = (row["semester"] if hasattr(row, "keys") else row[3]) or ""
    print("PICK", tgid, course, sem_db)

    # tgid فقط — يجب أن يحلّ course_name
    api_tg = client.get(f"/course_pages/section?teaching_group_id={tgid}")
    j_tg = api_tg.get_json(silent=True) or {}
    print(
        "API_TGID_ONLY",
        api_tg.status_code,
        {
            "course_name": j_tg.get("course_name"),
            "semester": j_tg.get("semester"),
            "ready_pct": (j_tg.get("readiness") or {}).get("pct"),
            "soft": len(j_tg.get("soft_hints") or []),
            "topics": len((j_tg.get("catalog") or {}).get("topics") or []),
        },
    )
    assert api_tg.status_code == 200, j_tg
    assert j_tg.get("status") == "ok"
    assert (j_tg.get("course_name") or "").strip() == (course or "").strip()
    assert j_tg.get("readiness") is not None or j_tg.get("catalog") is not None
    if sem_db:
        assert (j_tg.get("semester") or "").strip() == sem_db.strip(), (
            j_tg.get("semester"),
            sem_db,
        )

    api = client.get(
        f"/course_pages/section?teaching_group_id={tgid}&course_name={quote(course)}"
    )
    j = api.get_json(silent=True) or {}
    assert api.status_code == 200 and j.get("status") == "ok"
    cat = j.get("catalog") or {}
    rd = j.get("readiness") or {}
    print(
        "API_FULL",
        {
            "field_status": cat.get("field_status"),
            "obj": len(cat.get("objectives") or []),
            "out": len(cat.get("outcomes") or []),
            "top": len(cat.get("topics") or []),
            "links": len(cat.get("outcome_links") or []),
            "assess_ok": rd.get("assessment_ok"),
            "pct": rd.get("pct"),
            "blockers": (rd.get("blockers") or [])[:3],
            "soft_hints": (j.get("soft_hints") or [])[:3],
            "weeks": len(((j.get("weekly_plan") or {}).get("my_plan") or {}).get("weeks") or []),
            "can_write": j.get("can_write_section"),
        },
    )

    page_tg = client.get(f"/course_page?teaching_group_id={tgid}")
    ph = page_tg.get_data(as_text=True)
    assert page_tg.status_code == 200
    assert "cpReadiness" in ph and "cpStatPct" in ph

    out = Path("/tmp/course_page_preview.html")
    summary = (
        "<!doctype html><html lang=ar dir=rtl><head><meta charset=utf-8>"
        "<title>معاينة صفحة المقرر</title>"
        "<link href='/static/vendor/bootstrap/bootstrap.rtl.min.css' rel='stylesheet'>"
        "</head><body class='p-4'>"
        f"<h1>صفحة المقرر — {course}</h1>"
        f"<p>مجموعة #{tgid} · الفصل: {j_tg.get('semester') or '—'}</p>"
        f"<p>جاهزية: {(rd.get('pct') if rd else (j_tg.get('readiness') or {}).get('pct'))}%</p>"
        "<ul>"
        f"<li>أهداف: {len(cat.get('objectives') or [])}</li>"
        f"<li>مخرجات: {len(cat.get('outcomes') or [])}</li>"
        f"<li>مفردات: {len(cat.get('topics') or [])}</li>"
        f"<li>روابط CLO: {len(cat.get('outcome_links') or [])}</li>"
        "</ul>"
        f"<p><a href='/course_page?teaching_group_id={tgid}'>افتح صفحة المقرر</a></p>"
        "</body></html>"
    )
    out.write_text(summary, encoding="utf-8")
    print("WROTE", out)
    print("OK")


if __name__ == "__main__":
    main()
