# -*- coding: utf-8 -*-
from backend.services.utilities import get_connection
from backend.database.database import fetch_table_columns

with get_connection() as conn:
    cur = conn.cursor()
    scols = fetch_table_columns(conn, "students")
    gcols = fetch_table_columns(conn, "grades")
    print("student transfer cols", [c for c in scols if "trans" in c or "equat" in c or "dept" in c])
    print("grade cols sample", [c for c in gcols if "equat" in c or "note" in c or "sem" in c][:20])

    if "transfer_kind" in scols:
        rows = cur.execute(
            """
            SELECT student_id, transfer_kind,
                   COALESCE(transfer_from_label,'') AS label,
                   transfer_from_department_id
            FROM students
            WHERE COALESCE(transfer_kind,'') <> ''
            ORDER BY student_id
            LIMIT 30
            """
        ).fetchall()
        print("transfer students", len(rows))
        for r in rows[:15]:
            print(dict(r) if hasattr(r, "keys") else r)

    if "is_equated" in gcols:
        eq = cur.execute(
            """
            SELECT student_id, semester, COUNT(*) AS n
            FROM grades
            WHERE COALESCE(is_equated,0)=1
            GROUP BY student_id, semester
            ORDER BY student_id, semester
            LIMIT 20
            """
        ).fetchall()
        print("equated semesters", len(eq))
        for r in eq[:10]:
            print(dict(r) if hasattr(r, "keys") else r)

    # course_name containing منتقل?
    hits = cur.execute(
        """
        SELECT student_id, semester, course_name, grade
        FROM grades
        WHERE course_name ILIKE '%منتقل%' OR COALESCE(course_code,'') ILIKE '%منتقل%'
        LIMIT 20
        """
    ).fetchall()
    print("منتقل in course_name", len(hits))
    for r in hits[:10]:
        print(dict(r) if hasattr(r, "keys") else r)
