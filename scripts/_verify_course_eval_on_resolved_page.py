# -*- coding: utf-8 -*-
from urllib.parse import quote

from app import app
from backend.core.auth_constants import SESSION_KEY, SESSION_USER
from backend.services.survey_analytics import build_course_eval_report, build_course_eval_results_bundle
from backend.services.quality_metrics import resolve_survey_semester_label
from backend.services.utilities import get_connection

app.config["WTF_CSRF_ENABLED"] = False
c = app.test_client()
with c.session_transaction() as s:
    s[SESSION_KEY] = True
    s[SESSION_USER] = "ADMIN-MECH-ENG"
    s["username"] = "ADMIN-MECH-ENG"
    s["user_role"] = "head_of_department"
    s["role"] = "head_of_department"
    s["active_mode"] = "head"

markers = ["84.7", "اقتصاد هندسي", "خدمات الشؤون", "82.8", "تقييم المقرر"]
for sem in ("ربيع 25-26", "ربيع 2025/2026", "ربيع 2025-2026"):
    with get_connection() as conn:
        resolved = resolve_survey_semester_label(conn, sem)
        direct = build_course_eval_report(conn, semester=sem, department_id=2)
        via_res = build_course_eval_report(conn, semester=resolved, department_id=2)
        secs, _ = build_course_eval_results_bundle(conn, semester=resolved, department_id=2, summary_only=True)
    page = c.get(f"/academic_quality/surveys/results?semester={quote(sem)}")
    html = page.get_data(as_text=True)
    print(
        "sem",
        repr(sem),
        "resolved",
        repr(resolved),
        "direct_ce",
        direct.get("response_count"),
        direct.get("overall_score_percent"),
        "via_resolved_ce",
        via_res.get("response_count"),
        via_res.get("overall_score_percent"),
        "secs",
        len(secs or []),
    )
    for m in markers:
        print(" ", m, m in html)
    # must have course eval markers on page for spring data
    ok = all(m in html for m in ("84.7", "اقتصاد هندسي", "82.8"))
    print(" PAGE_OK" if ok else " PAGE_FAIL")
