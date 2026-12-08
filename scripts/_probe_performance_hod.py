# -*- coding: utf-8 -*-
import os
import sys

os.chdir("/app")
sys.path.insert(0, "/app")

from app import app
from backend.core.auth_constants import SESSION_KEY, SESSION_USER
from backend.services.utilities import get_connection

app.config["WTF_CSRF_ENABLED"] = False


def main() -> None:
    with get_connection() as conn:
        cur = conn.cursor()
        hod = cur.execute(
            "SELECT username, COALESCE(CAST(instructor_id AS TEXT),'') FROM users WHERE LOWER(COALESCE(role,''))='head_of_department' ORDER BY username LIMIT 1"
        ).fetchone()
        print("hod", hod[0] if hod else None)

    if not hod:
        return
    client = app.test_client()
    with client.session_transaction() as sess:
        sess[SESSION_KEY] = True
        sess[SESSION_USER] = hod[0]
        sess["username"] = hod[0]
        sess["user_role"] = "head_of_department"
        sess["role"] = "head_of_department"
        sess["active_mode"] = "head"
        if hod[1]:
            sess["instructor_id"] = int(hod[1])

    page = client.get("/performance_report")
    print("page", page.status_code, "title", "تقرير أداء الطلبة" in page.get_data(as_text=True))
    r = client.get("/performance/report")
    j = r.get_json(silent=True) or {}
    students = j.get("students") or []
    print("report", r.status_code, "students", len(students))
    print("meta keys", list((j.get("meta") or {}).keys()))
    print("departments", len(j.get("departments") or []))
    print("sem_top", len(j.get("semester_top_students") or []))
    print("cum_top", len(j.get("cumulative_top_students") or []))
    from collections import Counter
    c = Counter((s.get("status_code") or "?") for s in students)
    print("status", dict(c))
    e = Counter((s.get("enrollment_status") or "active") for s in students)
    print("enrollment", dict(e))
    sample = students[:3]
    for s in sample:
        print("sample", s.get("student_id"), s.get("status_label"), s.get("cumulative_gpa"), s.get("completed_units"))


if __name__ == "__main__":
    main()
