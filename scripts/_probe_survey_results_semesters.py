# -*- coding: utf-8 -*-
from backend.services.multi_surveys import aggregate_template, list_templates
from backend.services.quality_metrics import normalize_term_label, term_label_from_conn
from backend.services.survey_snapshots import list_available_semesters_for_trends
from backend.services.utilities import get_connection

with get_connection() as conn:
    current = term_label_from_conn(conn)
    print("current", current)
    avail = list_available_semesters_for_trends(conn, 2)
    print("available_mech", avail)
    avail_all = list_available_semesters_for_trends(conn, None)
    print("available_all", avail_all)

    # distinct semesters in responses
    cur = conn.cursor()
    rows = cur.execute(
        """
        SELECT semester, respondent_role, COUNT(*) n
        FROM survey_responses
        WHERE status='submitted'
        GROUP BY semester, respondent_role
        ORDER BY semester, respondent_role
        """
    ).fetchall()
    print("response semesters:")
    for r in rows:
        print(" ", dict(r) if hasattr(r, "keys") else r)

    # course evaluations semesters
    ce = cur.execute(
        "SELECT semester, COUNT(*) n FROM course_evaluations GROUP BY semester ORDER BY semester"
    ).fetchall()
    print("course_eval semesters:")
    for r in ce:
        print(" ", dict(r) if hasattr(r, "keys") else r)

    candidates = [
        "ربيع 25-26",
        "ربيع 2025/2026",
        "ربيع 2025-2026",
        normalize_term_label("ربيع 25-26", conn),
        normalize_term_label("ربيع 2025/2026", conn),
    ]
    print("normalize candidates:")
    for c in candidates:
        print(" ", repr(c), "->", repr(normalize_term_label(c, conn)))

    # try aggregate for student_services on spring labels
    for sem in ("ربيع 25-26", "ربيع 2025/2026", normalize_term_label("ربيع 25-26", conn)):
        for code in ("student_services", "student_facilities", "student_course"):
            agg = aggregate_template(conn, code, semester=sem, department_id=2)
            print(
                "agg",
                code,
                "sem",
                repr(sem),
                "n",
                agg.get("response_count") or agg.get("n") or agg.get("count"),
                "keys",
                [k for k in (agg or {}).keys() if "count" in k.lower() or k in ("title_ar", "status")],
            )
            # print brief
            print("   sample", {k: agg.get(k) for k in list(agg.keys())[:12]})
