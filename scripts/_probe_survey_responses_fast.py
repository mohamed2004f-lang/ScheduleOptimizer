# -*- coding: utf-8 -*-
from collections import Counter

from backend.database.database import fetch_table_columns, table_exists
from backend.services.utilities import get_connection, get_current_term

with get_connection() as conn:
    cur = conn.cursor()
    term_name, term_year = get_current_term(conn=conn)
    sem = f"{(term_name or '').strip()} {(term_year or '').strip()}".strip()
    print("term", sem)
    print("survey_responses exists", table_exists(conn, "survey_responses"))
    cols = fetch_table_columns(conn, "survey_responses")
    print("cols", cols)

    rows = cur.execute(
        """
        SELECT respondent_role, status, semester, COUNT(*) AS n
        FROM survey_responses
        GROUP BY 1,2,3
        ORDER BY 1,3,2
        """
    ).fetchall()
    for r in rows:
        print("agg", dict(r) if hasattr(r, "keys") else r)

    # submitted students for current term (flexible match)
    submitted = cur.execute(
        """
        SELECT id, respondent_id, template_id, semester, status, submitted_at, created_at
        FROM survey_responses
        WHERE respondent_role = 'student' AND status = 'submitted'
        ORDER BY submitted_at DESC NULLS LAST, id DESC
        LIMIT 50
        """
    ).fetchall()
    print("submitted_students_sample", len(submitted))
    for r in submitted[:20]:
        print(dict(r) if hasattr(r, "keys") else r)

    # templates
    if table_exists(conn, "survey_templates"):
        tcols = fetch_table_columns(conn, "survey_templates")
        print("template cols", tcols)
        ts = cur.execute("SELECT id, code, title_ar, respondent_role FROM survey_templates ORDER BY id").fetchall()
        for t in ts:
            print("tpl", dict(t) if hasattr(t, "keys") else t)

    # course eval responses?
    for tbl in ("course_evaluation_responses", "evaluation_responses", "course_evaluations"):
        if table_exists(conn, tbl):
            print("also", tbl, "count", cur.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
            print(" cols", fetch_table_columns(conn, tbl)[:25])
