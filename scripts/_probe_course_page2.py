# -*- coding: utf-8 -*-
import json
import sys
from urllib.parse import quote

sys.path.insert(0, "/app")
from app import app
from backend.services.utilities import get_connection

app.config["WTF_CSRF_ENABLED"] = False
c = app.test_client()

with get_connection() as conn:
    cur = conn.cursor()
    r12 = cur.execute(
        "SELECT id, course_name, instructor_id, semester FROM teaching_groups WHERE id=12"
    ).fetchone()
    print("TG12", dict(r12) if r12 and hasattr(r12, "keys") else r12)
    # catalog tables
    tabs = cur.execute(
        """
        SELECT table_name FROM information_schema.tables
        WHERE table_schema='public' AND (
          table_name LIKE '%catalog%' OR table_name LIKE '%course_page%' OR table_name LIKE '%weekly%'
        ) ORDER BY 1
        """
    ).fetchall()
    print("TABLES", [t["table_name"] if hasattr(t, "keys") else t[0] for t in tabs][:30])
    # sample catalog pages
    try:
        rows = cur.execute(
            "SELECT id, course_name, topics_status, objectives_status, outcomes_status FROM course_catalog_pages ORDER BY id DESC LIMIT 10"
        ).fetchall()
        for r in rows:
            print("CAT", dict(r) if hasattr(r, "keys") else r)
    except Exception as e:
        print("CAT_ERR", e)

with c.session_transaction() as s:
    s["user"] = "admin-mohamed"
    s["username"] = "admin-mohamed"
    s["user_role"] = "system_admin"
    s["logged_in"] = True
    s["authenticated"] = True

for cn in ("كتابة تقارير فنية", "تصميم الآلات II", "رياضيات III"):
    r = c.get("/course_pages/catalog?course_name=" + quote(cn))
    j = r.get_json(silent=True) or {}
    cat = j.get("catalog") or {}
    print(
        "CATALOG",
        cn,
        r.status_code,
        {
            "field_status": cat.get("field_status"),
            "obj": len(cat.get("objectives") or []),
            "out": len(cat.get("outcomes") or []),
            "top": len(cat.get("topics") or []),
            "links": len(cat.get("outcome_links") or []),
            "kind": cat.get("ownership_kind"),
        },
    )

r3 = c.get("/course_pages/section?teaching_group_id=12&course_name=" + quote("كتابة تقارير فنية"))
print("SECTION", r3.status_code)
s3 = r3.get_json(silent=True) or {}
print("SECTION_KEYS", list(s3.keys())[:20])
sec = s3.get("section") or s3
if isinstance(sec, dict):
    print("assess_methods", len(sec.get("assessment_methods") or sec.get("assessments") or []))
    print("refs_len", len((sec.get("references_text") or sec.get("references") or "") if isinstance(sec.get("references_text") or sec.get("references") or "", str) else (sec.get("references") or [])))

r5 = c.get(
    "/course_pages/weekly_plan?teaching_group_id=12&course_name=" + quote("كتابة تقارير فنية")
)
print("WEEKLY", r5.status_code, list((r5.get_json(silent=True) or {}).keys())[:15])
w = r5.get_json(silent=True) or {}
print("weeks", len((w.get("weeks") or w.get("plan") or {}).get("weeks") if isinstance(w.get("plan"), dict) else (w.get("weeks") or [])))

r6 = c.get("/course_pages/materials?course_name=" + quote("كتابة تقارير فنية") + "&teaching_group_id=12")
print("MAT", r6.status_code, len((r6.get_json(silent=True) or {}).get("items") or (r6.get_json(silent=True) or {}).get("materials") or []))
