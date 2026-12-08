# -*- coding: utf-8 -*-
import os
import sys

os.chdir("/app")
sys.path.insert(0, "/app")

from app import app, _catalog_browse_ui
from backend.core.auth_constants import SESSION_KEY, SESSION_USER
from backend.core.capability_gates import session_has_capability

app.config["WTF_CSRF_ENABLED"] = False
client = app.test_client()
with client.session_transaction() as s:
    s[SESSION_KEY] = True
    s[SESSION_USER] = "ADMIN-MECH-ENG"
    s["username"] = "ADMIN-MECH-ENG"
    s["user_role"] = "head_of_department"
    s["role"] = "head_of_department"
    s["active_mode"] = "head"
    s["instructor_id"] = 2

with client:
    with client.session_transaction():
        pass
    # trigger request context via get
    r = client.get("/courses_form")
    html = r.get_data(as_text=True)
    print("status", r.status_code)
    print("browse_marker", "cat-browse" in html)
    print("manage_marker", "cat-page" in html)
    print("dail", "دليل المقررات" in html)
    print("admin", "إدارة المقررات" in html)

# evaluate helper inside request
from flask import session

with app.test_request_context("/courses_form"):
    with client.session_transaction() as s:
        # copy into request session manually
        pass

# Use a before_request style check
@app.route("/__probe_catalog_mode")
def __probe_catalog_mode():
    return {
        "browse": _catalog_browse_ui(),
        "can_edit": session_has_capability("can_manage_courses_edit"),
        "role": session.get("user_role"),
        "mode": session.get("active_mode"),
    }

# register dynamically if missing
try:
    client.get("/__probe_catalog_mode")
except Exception:
    pass

r2 = client.get("/__probe_catalog_mode")
print("probe", r2.status_code, r2.get_json(silent=True))
