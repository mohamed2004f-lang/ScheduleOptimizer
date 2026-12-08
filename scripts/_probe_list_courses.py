# -*- coding: utf-8 -*-
import os
import sys

os.chdir("/app")
sys.path.insert(0, "/app")

from app import app
from backend.core.auth_constants import SESSION_KEY, SESSION_USER
from backend.services.utilities import get_connection

app.config["WTF_CSRF_ENABLED"] = False

with get_connection() as conn:
    cur = conn.cursor()
    n = cur.execute("SELECT COUNT(*) FROM courses WHERE COALESCE(is_archived,0)=0").fetchone()[0]
    print("db_courses_active", n)
    student = cur.execute(
        "SELECT username FROM users WHERE LOWER(COALESCE(role,''))='student' ORDER BY username LIMIT 1"
    ).fetchone()[0]
    hod = cur.execute(
        "SELECT username FROM users WHERE LOWER(COALESCE(role,''))='head_of_department' ORDER BY username LIMIT 1"
    ).fetchone()[0]

for label, user, role, mode in (
    ("student", student, "student", None),
    ("hod", hod, "head_of_department", "head"),
):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess[SESSION_KEY] = True
        sess[SESSION_USER] = user
        sess["username"] = user
        sess["user_role"] = role
        sess["role"] = role
        if mode:
            sess["active_mode"] = mode
    r1 = client.get("/list_courses", follow_redirects=False)
    print(label, "list_courses status", r1.status_code, "loc", r1.headers.get("Location"))
    r2 = client.get("/list_courses", follow_redirects=True)
    print(label, "follow status", r2.status_code, "ctype", r2.content_type, "len", len(r2.data))
    j = r2.get_json(silent=True)
    print(label, "json type", type(j).__name__, "n", (len(j) if isinstance(j, list) else j))
    r3 = client.get("/courses/list")
    j3 = r3.get_json(silent=True)
    print(label, "courses/list", r3.status_code, "n", (len(j3) if isinstance(j3, list) else j3))
