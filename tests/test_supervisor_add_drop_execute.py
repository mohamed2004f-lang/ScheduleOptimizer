"""تنفيذ إضافة/إسقاط مباشر من المشرف لطلبته المسندين."""
from __future__ import annotations


def _login_supervisor(client, db_conn):
    cur = db_conn.cursor()
    cur.execute("UPDATE users SET is_supervisor = 1 WHERE username = 'inst-test'")
    cur.execute(
        "INSERT OR IGNORE INTO student_supervisor (student_id, instructor_id) VALUES ('S001', 1)"
    )
    db_conn.commit()
    assert client.post(
        "/auth/login",
        json={"username": "inst-test", "password": "TestP@ssw0rd!"},
    ).status_code == 200
    assert client.post("/auth/active_mode", json={"mode": "supervisor"}).status_code == 200


def test_supervisor_execute_drop_advisee(app, db_conn):
    cur = db_conn.cursor()
    cur.execute(
        "INSERT OR IGNORE INTO registrations (student_id, course_name) VALUES ('S001', 'رياضيات 1')"
    )
    db_conn.commit()

    with app.test_client() as c:
        _login_supervisor(c, db_conn)
        r = c.post(
            "/registration_requests/supervisor_execute",
            json={
                "student_id": "S001",
                "course_name": "رياضيات 1",
                "action": "drop",
                "reason": "تعارض جدول — اختبار",
            },
        )
        assert r.status_code == 200, r.get_data(as_text=True)
        body = r.get_json()
        assert body.get("status") == "ok"
        assert body.get("action") == "drop"

        left = db_conn.cursor().execute(
            "SELECT 1 FROM registrations WHERE student_id = ? AND course_name = ?",
            ("S001", "رياضيات 1"),
        ).fetchone()
        assert left is None


def test_supervisor_execute_forbidden_for_non_advisee(app, db_conn):
    with app.test_client() as c:
        _login_supervisor(c, db_conn)
        r = c.post(
            "/registration_requests/supervisor_execute",
            json={
                "student_id": "S002",
                "course_name": "فيزياء 1",
                "action": "drop",
                "reason": "محاولة خارج النطاق",
            },
        )
        assert r.status_code == 403


def test_supervisor_execute_requires_reason(app, db_conn):
    with app.test_client() as c:
        _login_supervisor(c, db_conn)
        r = c.post(
            "/registration_requests/supervisor_execute",
            json={
                "student_id": "S001",
                "course_name": "رياضيات 1",
                "action": "add",
                "reason": "",
            },
        )
        assert r.status_code == 400
        assert "سبب" in (r.get_json() or {}).get("message", "")


def test_plain_instructor_cannot_supervisor_execute(app, db_conn):
    cur = db_conn.cursor()
    cur.execute("UPDATE users SET is_supervisor = 0 WHERE username = 'inst-test'")
    db_conn.commit()
    with app.test_client() as c:
        assert c.post(
            "/auth/login",
            json={"username": "inst-test", "password": "TestP@ssw0rd!"},
        ).status_code == 200
        r = c.post(
            "/registration_requests/supervisor_execute",
            json={
                "student_id": "S001",
                "course_name": "رياضيات 1",
                "action": "drop",
                "reason": "بدون صلاحية مشرف",
            },
        )
        assert r.status_code in (403, 401)
