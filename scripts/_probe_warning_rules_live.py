# -*- coding: utf-8 -*-
"""تحقق حي: قواعد الإنذار 4 فصلية / 3 تراكمية على قسم الميكانيكا."""
from collections import Counter

from app import app
from backend.core.auth_constants import SESSION_KEY, SESSION_USER
from backend.services.academic_rules import _ensure_default_rules
from backend.services.utilities import get_connection

with get_connection() as conn:
    _ensure_default_rules(conn)
    rows = conn.cursor().execute(
        """
        SELECT rule_key, value_number
        FROM academic_rules
        WHERE rule_key IN (
          'max_consecutive_warnings',
          'max_consecutive_cumulative_warnings',
          'warning_semester_threshold',
          'warning_cumulative_threshold',
          'dismissal_min_semesters'
        )
        ORDER BY rule_key
        """
    ).fetchall()
    print("rules", {r[0]: r[1] for r in rows})

app.config["WTF_CSRF_ENABLED"] = False
c = app.test_client()
with c.session_transaction() as s:
    s[SESSION_KEY] = True
    s[SESSION_USER] = "ADMIN-MECH-ENG"
    s["username"] = "ADMIN-MECH-ENG"
    s["user_role"] = "head_of_department"
    s["role"] = "head_of_department"
    s["active_mode"] = "head"

d = c.get("/performance/report").get_json() or {}
st = d.get("students") or []
print("n", len(st))
print("status", dict(Counter(x.get("status_code") for x in st)))
focus = [
    x
    for x in st
    if (x.get("semester_warning_count") or 0) >= 3
    or (x.get("cumulative_warning_count") or 0) >= 2
    or x.get("status_code") == "dismissal_risk"
]
for x in sorted(focus, key=lambda r: (-int(r.get("semester_warning_count") or 0), r.get("student_id"))):
    print(
        x.get("student_id"),
        x.get("status_code"),
        f"sem={x.get('semester_warning_count')}/{x.get('semester_warning_limit')}",
        f"cum={x.get('cumulative_warning_count')}/{x.get('cumulative_warning_limit')}",
        "track",
        x.get("dismissal_track"),
        "|",
        (x.get("status_label") or "")[:90],
    )
