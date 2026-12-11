# -*- coding: utf-8 -*-
from __future__ import annotations

import os
import sys


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")
    from app import app
    from backend.core.auth_constants import SESSION_KEY, SESSION_USER

    app.config["WTF_CSRF_ENABLED"] = False
    c = app.test_client()
    with c.session_transaction() as s:
        s[SESSION_KEY] = True
        s[SESSION_USER] = "MOHAMMED"
        s["username"] = "MOHAMMED"
        s["user_role"] = "instructor"
        s["role"] = "instructor"
        s["instructor_id"] = 2
        s["active_mode"] = "instructor"

    cn = "تصميم الآلات II"
    r = c.get("/course_delivery/baseline?course_name=" + cn)
    j = r.get_json() or {}
    print(
        "BL",
        r.status_code,
        (j.get("baseline") or {}).get("status"),
        len((j.get("baseline") or {}).get("topics") or []),
    )
    r2 = c.get("/course_delivery/report?teaching_group_id=29&phase=partial")
    j2 = r2.get_json() or {}
    print(
        "REP",
        r2.status_code,
        (j2.get("baseline") or {}).get("status"),
        len((j2.get("baseline") or {}).get("topics") or []),
        "topics_locked",
        (j2.get("course_page") or {}).get("topics_locked"),
    )
    assert (j.get("baseline") or {}).get("status") == "approved"
    assert len((j.get("baseline") or {}).get("topics") or []) == 15
    assert len((j2.get("baseline") or {}).get("topics") or []) == 15
    print("OK")


if __name__ == "__main__":
    main()
