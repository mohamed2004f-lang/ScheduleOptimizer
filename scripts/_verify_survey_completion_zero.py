# -*- coding: utf-8 -*-
from backend.services.survey_completion import build_role_completion
from backend.services.utilities import get_connection, get_current_term
from backend.services.quality_metrics import normalize_term_label

with get_connection() as conn:
    tn, ty = get_current_term(conn=conn)
    sem = normalize_term_label(f"{(tn or '').strip()} {(ty or '').strip()}".strip(), conn)
    # قسم الميكانيكا = 2
    block = build_role_completion(conn, role_key="student", semester=sem, department_id=2)
    print(
        "semester",
        sem,
        "total",
        block.get("total"),
        "completed",
        block.get("completed"),
        "partial",
        block.get("partial"),
        "not_started",
        block.get("not_started"),
        "pending",
        block.get("pending"),
    )
    ok = int(block.get("completed") or 0) == 0
    print("VERIFY_OK" if ok else "VERIFY_FAIL")
    raise SystemExit(0 if ok else 1)
