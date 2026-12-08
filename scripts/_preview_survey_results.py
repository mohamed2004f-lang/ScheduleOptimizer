# -*- coding: utf-8 -*-
"""معاينة وتحقق لنتائج الاستبيانات المجمّعة + خريجون/قطاع."""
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

    page = client.get("/academic_quality/surveys/results")
    html = page.get_data(as_text=True)
    checks = {
        "title": "نتائج الاستبيانات المجمّعة" in html,
        "wide": "container-1400" in html,
        "kpi": 'id="srKpi"' in html,
        "meta": 'id="srMetaBar"' in html,
        "tabs": 'id="srViewTabs"' in html,
        "jump": "srCourseEvalSummary" in html or "srInternalAggregates" in html,
        "details_hint": "أين تُدخل البيانات" in html,
    }
    print("INTERNAL_PAGE", page.status_code, checks)
    assert page.status_code == 200
    assert all(checks.values()), checks

    # استخراج الفصل من الخيارات إن وُجد
    with get_connection() as conn:
        cur = conn.cursor()
        row = cur.execute(
            """
            SELECT semester, COUNT(*) AS n
            FROM course_evaluations
            WHERE semester IS NOT NULL AND trim(semester) <> ''
            GROUP BY semester
            ORDER BY n DESC
            LIMIT 1
            """
        ).fetchone()
    sem = None
    if row:
        sem = row["semester"] if hasattr(row, "keys") else row[0]
    if sem:
        p2 = client.get(f"/academic_quality/surveys/results?semester={quote(sem)}")
        h2 = p2.get_data(as_text=True)
        print(
            "SEM",
            sem,
            p2.status_code,
            {
                "kpi": 'id="srKpi"' in h2,
                "sections": 'id="srCourseEvalSections"' in h2 or "حسب الشعبة" in h2,
                "summary_kpi": "استبيانات جاهزة" in h2,
            },
        )
        assert p2.status_code == 200
        assert 'id="srKpi"' in h2

    ext = client.get("/academic_quality/surveys/results?view=external")
    eh = ext.get_data(as_text=True)
    ext_checks = {
        "wide": "container-1400" in eh,
        "kpi": 'id="srKpi"' in eh,
        "panel": 'id="srExternalPanel"' in eh,
        "tab_active": "خريجون وقطاع" in eh,
        "evidence_hook": "js-survey-evidence-external" in eh or "لا دورات" in eh or "دعوات" in eh,
    }
    print("EXTERNAL_PAGE", ext.status_code, ext_checks)
    assert ext.status_code == 200
    assert all(ext_checks.values()), ext_checks

    # إن وُجدت دورة — تحقق من بطاقات التقدم
    with get_connection() as conn:
        from backend.services.survey_invites import list_external_cycles

        cycles = list_external_cycles(conn) or []
    if cycles:
        cyc = cycles[0]
        e2 = client.get(f"/academic_quality/surveys/results?view=external&cycle={quote(cyc)}")
        e2h = e2.get_data(as_text=True)
        print(
            "CYCLE",
            cyc,
            e2.status_code,
            {
                "progress": "progress" in e2h,
                "alumni_or_employer": ("خريج" in e2h or "قطاع" in e2h or "employer" in e2h.lower()),
            },
        )
        assert e2.status_code == 200

    out = Path("/tmp/survey_results_preview.html")
    out.write_text(
        "<!doctype html><html lang=ar dir=rtl><meta charset=utf-8>"
        "<title>معاينة نتائج الاستبيانات</title>"
        f"<h1>داخلي OK · خارجي OK</h1><p>الفصل: {sem or '—'}</p>"
        f"<p>دورات: {len(cycles) if cycles else 0}</p>"
        '<p><a href="/academic_quality/surveys/results">افتح الصفحة</a> · '
        '<a href="/academic_quality/surveys/results?view=external">خريجون وقطاع</a></p>',
        encoding="utf-8",
    )
    print("WROTE", out)
    print("OK")


if __name__ == "__main__":
    main()
