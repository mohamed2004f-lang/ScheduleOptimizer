# -*- coding: utf-8 -*-
from app import app
from backend.core.auth_constants import SESSION_KEY, SESSION_USER
from backend.services.survey_analytics import build_course_eval_results_bundle, build_course_eval_report
from backend.services.multi_surveys import aggregate_template, list_templates
from backend.services.survey_snapshots import get_semester_closure, list_available_semesters_for_trends
from backend.services.utilities import get_connection

SEM = "ربيع 25-26"

with get_connection() as conn:
    print("avail", list_available_semesters_for_trends(conn, 2))
    print("closure_dept2", get_semester_closure(conn, SEM, 2))
    print("closure_college", get_semester_closure(conn, SEM, None))
    secs, byc = build_course_eval_results_bundle(conn, semester=SEM, department_id=2, summary_only=True)
    print("sections", len(secs), "by_course", len(byc or {}))
    if secs:
        print("sec0", {k: secs[0].get(k) for k in ("course_name", "response_count", "enrolled_count", "aggregated", "overall_score_percent")})
    summary = build_course_eval_report(conn, semester=SEM, department_id=2)
    print("course_summary", {k: summary.get(k) for k in ("response_count", "aggregated", "overall_score_percent", "enrolled_count")})

    # templates department_scoped
    for t in list_templates(conn):
        if t.get("respondent_role") in ("student", "instructor", "supervisor", "staff"):
            print("tpl", t["code"], "dept_scoped", t.get("department_scoped"), "legacy", t.get("legacy_course_eval"))

    for code in ("student_services", "faculty_hod", "supervisor_advising", "staff_workplace"):
        a = aggregate_template(conn, code, semester=SEM, department_id=2)
        print("agg_dept", code, a.get("response_count"), a.get("aggregated"), a.get("overall_score_percent"))
        a0 = aggregate_template(conn, code, semester=SEM, department_id=None)
        print("agg_all ", code, a0.get("response_count"), a0.get("aggregated"), a0.get("overall_score_percent"))

app.config["WTF_CSRF_ENABLED"] = False
c = app.test_client()
with c.session_transaction() as s:
    s[SESSION_KEY] = True
    s[SESSION_USER] = "ADMIN-MECH-ENG"
    s["username"] = "ADMIN-MECH-ENG"
    s["user_role"] = "head_of_department"
    s["role"] = "head_of_department"
    s["active_mode"] = "head"

for sem in (SEM, "ربيع 2025/2026", "خريف 2026/2027"):
    r = c.get(f"/academic_quality/surveys/results?semester={sem}")
    html = r.get_data(as_text=True)
    print(
        "page",
        repr(sem),
        r.status_code,
        "len",
        len(html),
        "has_82",
        "82.8" in html or "82,8" in html,
        "has_services_title",
        "خدمات الشؤون" in html,
        "has_no_data",
        "لا توجد" in html[:5000],
        "selected",
        f'value="{sem}" selected' in html or f"value='{sem}' selected" in html,
        "option_spring_short",
        "ربيع 25-26" in html,
        "option_spring_long",
        "ربيع 2025/2026" in html,
    )
