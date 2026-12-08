# -*- coding: utf-8 -*-
from collections import Counter

from app import app
from backend.core.auth_constants import SESSION_KEY, SESSION_USER
from backend.services.grades import _load_transcript_data
from backend.services.performance import _compute_status

for sid in ("23273", "24365", "3409"):
    data = _load_transcript_data(sid)
    st = _compute_status(
        data.get("ordered_semesters") or [],
        data.get("semester_gpas") or {},
        data.get("cumulative_gpa"),
        semester_cumulative_gpas=data.get("semester_cumulative_gpas") or {},
        transcript=data.get("transcript") or {},
        transfer=data.get("transfer") or {},
        equated_semesters=data.get("equated_semesters") or [],
    )
    print(
        sid,
        (data.get("transfer") or {}).get("kind"),
        (data.get("transfer") or {}).get("badge"),
        "eq",
        data.get("equated_semesters"),
        "=>",
        st.get("code"),
        f"sem={st.get('semester_warning_count')}/{st.get('semester_warning_limit')}",
        f"cum={st.get('cumulative_warning_count')}/{st.get('cumulative_warning_limit')}",
        "reset",
        st.get("internal_transfer_semester_reset"),
    )
    print(" ", (st.get("label") or "")[:140])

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
st_rows = d.get("students") or []
print("status", dict(Counter(x.get("status_code") for x in st_rows)))
for x in st_rows:
    if x.get("student_id") == "23273" or x.get("internal_transfer_semester_reset"):
        print(
            "row",
            x.get("student_id"),
            x.get("status_code"),
            f"sem={x.get('semester_warning_count')}/{x.get('semester_warning_limit')}",
            "reset",
            x.get("internal_transfer_semester_reset"),
            (x.get("status_label") or "")[:100],
        )
