"""عرض امتحانات الأستاذ عبر /exams/*/rows = جدول القسم (وليس مقرراته الشخصية)."""

import uuid


def _ensure_exams_table(cur) -> None:
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS exams (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            exam_type TEXT NOT NULL,
            exam_id INTEGER,
            course_name TEXT,
            exam_date TEXT,
            exam_time TEXT,
            room TEXT DEFAULT '',
            instructor TEXT DEFAULT '',
            teaching_group_id INTEGER
        )
        """
    )


def test_instructor_exam_rows_use_department_scope(app, db_conn, instructor_auth_client):
    uid = uuid.uuid4().hex[:8]
    cur = db_conn.cursor()
    _ensure_exams_table(cur)

    code_a, code_b = f"DA{uid[:6]}", f"DB{uid[:6]}"
    cur.execute(
        "INSERT INTO departments (code, name_ar) VALUES (?, ?)",
        (code_a, f"DeptA-{uid}"),
    )
    cur.execute(
        "INSERT INTO departments (code, name_ar) VALUES (?, ?)",
        (code_b, f"DeptB-{uid}"),
    )
    db_conn.commit()
    dep_a = cur.execute("SELECT id FROM departments WHERE code = ?", (code_a,)).fetchone()[0]
    dep_b = cur.execute("SELECT id FROM departments WHERE code = ?", (code_b,)).fetchone()[0]

    mine_dept = f"DeptMine{uid}"
    peer_dept = f"DeptPeer{uid}"
    other_dept = f"OtherDept{uid}"

    cur.execute(
        "INSERT INTO courses (course_name, course_code, units, owning_department_id) VALUES (?, ?, 3, ?)",
        (mine_dept, f"M{uid[:6]}", int(dep_a)),
    )
    cur.execute(
        "INSERT INTO courses (course_name, course_code, units, owning_department_id) VALUES (?, ?, 3, ?)",
        (peer_dept, f"P{uid[:6]}", int(dep_a)),
    )
    cur.execute(
        "INSERT INTO courses (course_name, course_code, units, owning_department_id) VALUES (?, ?, 3, ?)",
        (other_dept, f"O{uid[:6]}", int(dep_b)),
    )

    prev = cur.execute("SELECT department_id FROM instructors WHERE id = 1").fetchone()
    prev_dep = prev[0] if prev else None
    cur.execute("UPDATE instructors SET department_id = ? WHERE id = 1", (int(dep_a),))
    for name, room in ((mine_dept, "E1"), (peer_dept, "E2"), (other_dept, "E3")):
        cur.execute(
            """
            INSERT INTO exams (exam_type, course_name, exam_date, exam_time, room, instructor)
            VALUES ('midterm', ?, '2026-05-09', '09:00-12:00', ?, 'أستاذ')
            """,
            (name, room),
        )
    db_conn.commit()
    try:
        rows = instructor_auth_client.get("/exams/midterm/rows").get_json() or []
        names = {(r.get("course_name") or "").strip() for r in rows}
        assert mine_dept in names
        assert peer_dept in names
        assert other_dept not in names
    finally:
        cur.execute("UPDATE instructors SET department_id = ? WHERE id = 1", (prev_dep,))
        db_conn.commit()
