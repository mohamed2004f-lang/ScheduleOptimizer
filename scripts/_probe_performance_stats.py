# -*- coding: utf-8 -*-
from collections import Counter
from app import app
from backend.core.auth_constants import SESSION_KEY, SESSION_USER
from backend.services.utilities import get_connection

with get_connection() as conn:
    hod = conn.cursor().execute(
        "SELECT username FROM users WHERE LOWER(COALESCE(role,''))='head_of_department' ORDER BY username LIMIT 1"
    ).fetchone()[0]

app.config["WTF_CSRF_ENABLED"] = False
c = app.test_client()
with c.session_transaction() as s:
    s[SESSION_KEY] = True
    s[SESSION_USER] = hod
    s["username"] = hod
    s["user_role"] = "head_of_department"
    s["role"] = "head_of_department"
    s["active_mode"] = "head"

d = c.get("/performance/report").get_json() or {}
st = d.get("students") or []
print("hod", hod)
print("n", len(st))
print("status", dict(Counter(x.get("status_code") for x in st)))
print("enroll", dict(Counter(x.get("enrollment_status") for x in st)))
top = (d.get("cumulative_top_students") or [{}])[0]
print("cum_top0", top)
print("meta", d.get("meta"))
