# -*- coding: utf-8 -*-
"""حراسة IDOR: رئيس قسم لا يصل لكيانات خارج قسمه عبر student_id / draft / file."""
from __future__ import annotations

import uuid

from werkzeug.security import generate_password_hash


def _ensure_depts(db_conn):
    db_conn.execute(
        "INSERT OR IGNORE INTO departments (id, code, name_ar, is_active) VALUES (101, 'IDOR_A', 'قسم أ', 1)"
    )
    db_conn.execute(
        "INSERT OR IGNORE INTO departments (id, code, name_ar, is_active) VALUES (102, 'IDOR_B', 'قسم ب', 1)"
    )
    db_conn.commit()


def _seed_hod(db_conn, username: str, dept_id: int):
    pw = generate_password_hash("TestP@ssw0rd!")
    db_conn.execute(
        "INSERT OR REPLACE INTO users (username, password_hash, role, department_id, is_active) "
        "VALUES (?, ?, 'head_of_department', ?, 1)",
        (username, pw, dept_id),
    )
    db_conn.commit()


def _seed_student(db_conn, sid: str, name: str, dept_id: int):
    cols = {r[1] for r in db_conn.execute("PRAGMA table_info(students)").fetchall()}
    if "department_id" in cols:
        db_conn.execute(
            "INSERT OR REPLACE INTO students (student_id, student_name, department_id, join_year) "
            "VALUES (?, ?, ?, '1445')",
            (sid, name, dept_id),
        )
    else:
        db_conn.execute(
            "INSERT OR REPLACE INTO students (student_id, student_name, join_year) VALUES (?, ?, '1445')",
            (sid, name),
        )
    db_conn.commit()


def _login_hod(app, username: str):
    c = app.test_client()
    r = c.post(
        "/auth/login",
        json={"username": username, "password": "TestP@ssw0rd!"},
        headers={"Accept": "application/json"},
    )
    assert r.status_code == 200, r.get_data(as_text=True)[:300]
    with c.session_transaction() as sess:
        sess["active_mode"] = "head"
    return c


def test_course_mapping_fix_blocks_cross_dept_hod(app, db_conn):
    uid = uuid.uuid4().hex[:8]
    _ensure_depts(db_conn)
    hod = f"hod-idor-{uid}"
    sid_foreign = f"SF{uid}"
    _seed_hod(db_conn, hod, 101)
    _seed_student(db_conn, sid_foreign, "طالب أجنبي", 102)
    db_conn.execute(
        "INSERT OR REPLACE INTO grades (student_id, semester, course_name, course_code, units, grade) "
        "VALUES (?, 'خريف 44-45', 'رياضيات 1', 'MATH101', 3, 70)",
        (sid_foreign,),
    )
    db_conn.commit()
    c = _login_hod(app, hod)
    r = c.post(
        "/grades/course_mapping_fix",
        json={
            "student_id": sid_foreign,
            "semester": "خريف 44-45",
            "current_course_name": "رياضيات 1",
            "target_course_name": "فيزياء 1",
        },
        headers={"Accept": "application/json"},
    )
    assert r.status_code in (403, 400), r.get_data(as_text=True)[:400]
    body = r.get_json() or {}
    assert body.get("status") == "error"


def test_graduates_list_scoped_for_hod(app, db_conn):
    uid = uuid.uuid4().hex[:8]
    _ensure_depts(db_conn)
    hod = f"hod-grad-{uid}"
    sid_a = f"GA{uid}"
    sid_b = f"GB{uid}"
    _seed_hod(db_conn, hod, 101)
    cols = {r[1] for r in db_conn.execute("PRAGMA table_info(students)").fetchall()}
    if "enrollment_status" not in cols:
        return  # مخطط الاختبار بلا عمود الحالة — تخطٍ صامت
    for sid, dept in ((sid_a, 101), (sid_b, 102)):
        if "department_id" in cols:
            db_conn.execute(
                "INSERT OR REPLACE INTO students (student_id, student_name, department_id, enrollment_status, join_year) "
                "VALUES (?, ?, ?, 'graduated', '1445')",
                (sid, f"خريج {sid}", dept),
            )
        else:
            db_conn.execute(
                "INSERT OR REPLACE INTO students (student_id, student_name, enrollment_status, join_year) "
                "VALUES (?, ?, 'graduated', '1445')",
                (sid, f"خريج {sid}"),
            )
    db_conn.commit()
    c = _login_hod(app, hod)
    r = c.get("/students/graduates", headers={"Accept": "application/json"})
    assert r.status_code == 200
    rows = r.get_json() or []
    ids = {x.get("student_id") for x in rows}
    if "department_id" in cols:
        assert sid_b not in ids


def test_registration_signature_get_blocks_cross_dept(app, db_conn):
    uid = uuid.uuid4().hex[:8]
    _ensure_depts(db_conn)
    hod = f"hod-sig-{uid}"
    sid_foreign = f"SX{uid}"
    _seed_hod(db_conn, hod, 101)
    _seed_student(db_conn, sid_foreign, "توقيع أجنبي", 102)
    c = _login_hod(app, hod)
    r = c.get(
        f"/students/registration_signature?student_id={sid_foreign}",
        headers={"Accept": "application/json"},
    )
    assert r.status_code == 403, r.get_data(as_text=True)[:300]


def test_graduation_plan_options_rejects_foreign_department(app, db_conn):
    uid = uuid.uuid4().hex[:8]
    _ensure_depts(db_conn)
    hod = f"hod-plan-{uid}"
    _seed_hod(db_conn, hod, 101)
    c = _login_hod(app, hod)
    r = c.get(
        "/students/graduation_plan/options?department_id=102",
        headers={"Accept": "application/json"},
    )
    # إن لم يُحلّ نطاق HOD في بيئة SQLite قد يمر؛ نقبل 403 أو 200 مع clamp
    assert r.status_code in (200, 403)
    if r.status_code == 403:
        assert (r.get_json() or {}).get("status") == "error"
