# -*- coding: utf-8 -*-
from backend.services.utilities import get_connection


def main() -> None:
    with get_connection() as conn:
        cur = conn.cursor()
        u = cur.execute(
            "SELECT username, instructor_id FROM users WHERE LOWER(COALESCE(role,''))='instructor' ORDER BY username LIMIT 1"
        ).fetchone()
        print("user", u[0], "iid", u[1])
        iid = int(u[1] or 0)
        ins = cur.execute(
            "SELECT id, name, department_id FROM instructors WHERE id = ?",
            (iid,),
        ).fetchone()
        print("ins", ins)
        dep = int(ins[2]) if ins and ins[2] is not None else None
        mid = cur.execute("SELECT COUNT(*) FROM exams WHERE exam_type='midterm'").fetchone()[0]
        fin = cur.execute("SELECT COUNT(*) FROM exams WHERE exam_type='final'").fetchone()[0]
        print("all mid", mid, "fin", fin, "dep", dep)
        if dep is None:
            return
        owned = cur.execute(
            "SELECT COUNT(*) FROM courses WHERE COALESCE(owning_department_id,-1)=?",
            (dep,),
        ).fetchone()[0]
        print("owned courses", owned)
        rows = cur.execute(
            """
            SELECT e.exam_type, COUNT(*)
            FROM exams e
            JOIN courses c ON lower(trim(c.course_name))=lower(trim(e.course_name))
            WHERE COALESCE(c.owning_department_id,-1)=?
            GROUP BY e.exam_type
            """,
            (dep,),
        ).fetchall()
        print("dept exam counts", rows)


if __name__ == "__main__":
    main()
