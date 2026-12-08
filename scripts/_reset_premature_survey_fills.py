# -*- coding: utf-8 -*-
"""
تصفير تعبئة استبيانات الفصل الحالي التي حصلت قبل الموعد.
يحذف survey_responses (+ survey_answers عبر CASCADE) لفصل التشغيل الحالي فقط.
لا يمس فصولاً سابقة ولا استبيانات خارجية/خريجين.
"""
from __future__ import annotations

from backend.database.database import fetch_table_columns, table_exists
from backend.services.utilities import get_connection, get_current_term


def main() -> None:
    with get_connection() as conn:
        cur = conn.cursor()
        term_name, term_year = get_current_term(conn=conn)
        sem = f"{(term_name or '').strip()} {(term_year or '').strip()}".strip()
        if not sem:
            print("FAIL no current term")
            raise SystemExit(1)
        if not table_exists(conn, "survey_responses"):
            print("FAIL no survey_responses")
            raise SystemExit(1)

        before = cur.execute(
            """
            SELECT respondent_role, COUNT(*) AS n, COUNT(DISTINCT respondent_id) AS people
            FROM survey_responses
            WHERE semester = ? AND status = 'submitted'
            GROUP BY respondent_role
            ORDER BY respondent_role
            """,
            (sem,),
        ).fetchall()
        print("term", sem)
        print("before", [dict(r) if hasattr(r, "keys") else r for r in before])

        detail = cur.execute(
            """
            SELECT id, respondent_role, respondent_id, template_id, template_code, submitted_at
            FROM survey_responses
            WHERE semester = ?
            ORDER BY id
            """,
            (sem,),
        ).fetchall()
        ids = [int(r["id"] if hasattr(r, "keys") else r[0]) for r in detail]
        print("deleting_response_ids", ids)
        for r in detail:
            print(" ", dict(r) if hasattr(r, "keys") else r)

        answers_n = 0
        if ids and table_exists(conn, "survey_answers"):
            ph = ",".join("?" for _ in ids)
            answers_n = int(
                cur.execute(
                    f"SELECT COUNT(*) FROM survey_answers WHERE response_id IN ({ph})",
                    tuple(ids),
                ).fetchone()[0]
            )
        print("answers_to_cascade", answers_n)

        # حذف كل استجابات الفصل الحالي (مسودات ومُرسلة) لإعادة العدّ إلى صفر
        cur.execute("DELETE FROM survey_responses WHERE semester = ?", (sem,))
        deleted = cur.rowcount
        conn.commit()
        print("deleted_rows", deleted)

        after = cur.execute(
            """
            SELECT COUNT(*) FROM survey_responses
            WHERE semester = ?
            """,
            (sem,),
        ).fetchone()[0]
        print("remaining_for_term", after)

        # تحقق سريع لتغطية الطلبة في الميكانيكا عبر عدد المعبّئين فقط
        remaining_students = cur.execute(
            """
            SELECT COUNT(DISTINCT respondent_id)
            FROM survey_responses
            WHERE respondent_role='student' AND semester=? AND status='submitted'
            """,
            (sem,),
        ).fetchone()[0]
        print("remaining_submitted_students", remaining_students)
        if int(after) != 0 or int(remaining_students) != 0:
            print("RESET_FAIL")
            raise SystemExit(1)
        print("RESET_OK")


if __name__ == "__main__":
    main()
