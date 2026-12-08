# -*- coding: utf-8 -*-
"""معاينة حية لتغطية تعبئة الاستبيانات ومعرفة من عبّأ."""
from collections import Counter

from backend.services.survey_completion import build_survey_completion_report, list_departments_for_completion
from backend.services.utilities import get_connection, get_current_term
from backend.database.database import fetch_table_columns

with get_connection() as conn:
    term_name, term_year = get_current_term(conn=conn)
    sem = f"{(term_name or '').strip()} {(term_year or '').strip()}".strip()
    print("current_term", sem)
    depts = list_departments_for_completion(conn)
    print("depts", [(d.get("id"), d.get("name") or d.get("name_ar") or d.get("code")) for d in depts[:10]])

    # try mech dept id 2 commonly
    for dept_id in [2, None]:
        report = build_survey_completion_report(conn, semester=sem, department_id=dept_id)
        print("--- dept", dept_id)
        print("keys", sorted(report.keys())[:30])
        summary = report.get("summary") or report.get("totals") or {}
        print("summary", summary)
        # find student course eval like rows
        for key in ("groups", "sections", "rows", "items", "by_role", "templates"):
            val = report.get(key)
            if val:
                print(key, "len", len(val) if hasattr(val, "__len__") else type(val))

    # inspect response tables
    cur = conn.cursor()
    for tbl in (
        "survey_responses",
        "evaluation_survey_responses",
        "course_eval_responses",
        "survey_submissions",
        "qa_survey_responses",
    ):
        try:
            cols = fetch_table_columns(conn, tbl)
            print("table", tbl, "cols", cols[:20])
            n = cur.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
            print("  count", n)
        except Exception as e:
            print("table", tbl, "missing", type(e).__name__)
