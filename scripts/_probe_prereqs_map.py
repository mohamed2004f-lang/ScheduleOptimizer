# -*- coding: utf-8 -*-
from backend.services.utilities import get_connection


def main() -> None:
    with get_connection() as conn:
        cur = conn.cursor()
        n_c = cur.execute("SELECT COUNT(*) FROM courses").fetchone()[0]
        n_p = cur.execute("SELECT COUNT(*) FROM prereqs").fetchone()[0]
        print("courses", n_c, "prereqs", n_p)
        sample = cur.execute(
            "SELECT course_name, required_course_name FROM prereqs ORDER BY course_name LIMIT 8"
        ).fetchall()
        for r in sample:
            print("edge", r[0], "<-", r[1])
        # courses with most dependents
        top = cur.execute(
            """
            SELECT required_course_name, COUNT(*) AS n
            FROM prereqs
            GROUP BY required_course_name
            ORDER BY n DESC
            LIMIT 5
            """
        ).fetchall()
        print("top_required", [(r[0], r[1]) for r in top])


if __name__ == "__main__":
    main()
