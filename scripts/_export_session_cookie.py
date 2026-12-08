# -*- coding: utf-8 -*-
"""اطبع قيمة كوكي الجلسة الموقّعة لدور معيّن."""
from __future__ import annotations

import os
import sys

os.chdir("/app")
sys.path.insert(0, "/app")

role = (sys.argv[1] if len(sys.argv) > 1 else "student").strip()
from flask.sessions import SecureCookieSessionInterface
from app import app
from backend.core.auth_constants import SESSION_KEY, SESSION_USER
from backend.services.utilities import get_connection

query_role = "instructor" if role == "supervisor" else role
with get_connection() as conn:
    cur = conn.cursor()
    row = cur.execute(
        """
        SELECT username, COALESCE(CAST(instructor_id AS TEXT),'')
        FROM users WHERE LOWER(COALESCE(role,'')) = ?
        ORDER BY username LIMIT 1
        """,
        (query_role,),
    ).fetchone()

username, iid = row
payload = {
    SESSION_KEY: True,
    SESSION_USER: username,
    "username": username,
    "user_role": query_role if role != "supervisor" else "instructor",
    "role": query_role if role != "supervisor" else "instructor",
}
if role == "supervisor":
    payload["active_mode"] = "supervisor"
    payload["is_supervisor"] = 1
elif role == "instructor":
    payload["active_mode"] = "instructor"
elif role == "head_of_department":
    payload["active_mode"] = "head"
    payload["user_role"] = "head_of_department"
    payload["role"] = "head_of_department"
if iid:
    try:
        payload["instructor_id"] = int(iid)
    except Exception:
        pass

si = SecureCookieSessionInterface()
serializer = si.get_signing_serializer(app)
cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
value = serializer.dumps(payload)
print("USER", username)
print("NAME", cookie_name)
print("VALUE", value)
