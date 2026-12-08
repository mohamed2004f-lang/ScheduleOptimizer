# -*- coding: utf-8 -*-
from backend.database.database import fetch_table_columns, table_exists
from backend.services.utilities import get_connection, get_current_term

with get_connection() as conn:
    cur = conn.cursor()
    term_name, term_year = get_current_term(conn=conn)
    sem = f"{(term_name or '').strip()} {(term_year or '').strip()}".strip()
    print("term", sem)

    # related tables
    for tbl in sorted(
        [
            "survey_responses",
            "survey_response_answers",
            "survey_answers",
            "survey_response_items",
            "multi_survey_answers",
            "course_evaluations",
        ]
    ):
        if not table_exists(conn, tbl):
            continue
        cols = fetch_table_columns(conn, tbl)
        print(tbl, cols)

    # response ids for current student fills
    ids = [
        r[0]
        for r in cur.execute(
            """
            SELECT id FROM survey_responses
            WHERE semester = ? AND status = 'submitted'
            ORDER BY id
            """,
            (sem,),
        ).fetchall()
    ]
    print("current_term_response_ids", ids)
    print(
        "by_role",
        cur.execute(
            """
            SELECT respondent_role, COUNT(*), COUNT(DISTINCT respondent_id)
            FROM survey_responses
            WHERE semester = ? AND status = 'submitted'
            GROUP BY 1
            """,
            (sem,),
        ).fetchall(),
    )

    if table_exists(conn, "survey_response_answers") and ids:
        ph = ",".join("?" for _ in ids)
        n = cur.execute(
            f"SELECT COUNT(*) FROM survey_response_answers WHERE response_id IN ({ph})",
            tuple(ids),
        ).fetchone()[0]
        print("answers_for_those", n)

    # course evaluations current term
    if table_exists(conn, "course_evaluations"):
        ce = cur.execute(
            """
            SELECT semester, COUNT(*), COUNT(DISTINCT student_id)
            FROM course_evaluations
            GROUP BY 1
            ORDER BY 1 DESC
            LIMIT 10
            """
        ).fetchall()
        print("course_evaluations by sem", ce)
        ce_cur = cur.execute(
            "SELECT COUNT(*), COUNT(DISTINCT student_id) FROM course_evaluations WHERE semester = ?",
            (sem,),
        ).fetchone()
        print("course_eval current", ce_cur)

    # who are the 6 students and their dept
    rows = cur.execute(
        """
        SELECT DISTINCT r.respondent_id, COALESCE(s.student_name,''), s.department_id, s.enrollment_status
        FROM survey_responses r
        LEFT JOIN students s ON s.student_id = r.respondent_id
        WHERE r.respondent_role='student' AND r.semester=? AND r.status='submitted'
        ORDER BY r.respondent_id
        """,
        (sem,),
    ).fetchall()
    print("students filled", len(rows))
    for r in rows:
        print(dict(r) if hasattr(r, "keys") else r)
