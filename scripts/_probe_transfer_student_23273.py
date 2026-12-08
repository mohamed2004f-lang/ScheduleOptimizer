# -*- coding: utf-8 -*-
from app import app
from backend.core.auth_constants import SESSION_KEY, SESSION_USER
from backend.services.grades import _load_transcript_data
from backend.services.performance import _compute_status

app.config["WTF_CSRF_ENABLED"] = False
sid = "23273"
data = _load_transcript_data(sid)
print("transfer", data.get("transfer"))
print("equated", data.get("equated_semesters"))
print("ordered", data.get("ordered_semesters"))
print("sem_gpas", data.get("semester_gpas"))
st = _compute_status(
    data.get("ordered_semesters") or [],
    data.get("semester_gpas") or {},
    data.get("cumulative_gpa"),
    semester_cumulative_gpas=data.get("semester_cumulative_gpas") or {},
    transcript=data.get("transcript") or {},
)
print("status", st)

# also 24365
for sid2 in ("24365", "3409"):
    d2 = _load_transcript_data(sid2)
    print("---", sid2, d2.get("transfer"), d2.get("equated_semesters"))
    print("ordered", d2.get("ordered_semesters"))
    print("gpas", d2.get("semester_gpas"))
    st2 = _compute_status(
        d2.get("ordered_semesters") or [],
        d2.get("semester_gpas") or {},
        d2.get("cumulative_gpa"),
        semester_cumulative_gpas=d2.get("semester_cumulative_gpas") or {},
        transcript=d2.get("transcript") or {},
    )
    print("status", st2)
