# -*- coding: utf-8 -*-
import sys

sys.path.insert(0, "/app")
from app import app
from backend.services.utilities import get_connection

app.config["WTF_CSRF_ENABLED"] = False
c = app.test_client()
with c.session_transaction() as s:
    s["user"] = "admin-mohamed"
    s["username"] = "admin-mohamed"
    s["user_role"] = "system_admin"
    s["logged_in"] = True
    s["authenticated"] = True
    # try as instructor if needed later

page = c.get("/course_page")
html = page.get_data(as_text=True)
print("PAGE", page.status_code, "len", len(html))
print(
    {
        "title": "صفحة المقرر" in html,
        "wide1400": "container-1400" in html,
        "overview": "نظرة المقرر" in html,
        "outcomes": "ربط المخرجات" in html,
        "weekly": "الخطة الأسبوعية" in html,
        "assess": "التقييم والمراجع" in html,
        "materials": "المواد والمحاضرات" in html,
        "comm": "تواصل الطلبة" in html,
        "kpi": "cpStat" in html or "cp-kpi" in html,
    }
)

with get_connection() as conn:
    cur = conn.cursor()
    # find a course with page content
    tables = cur.execute(
        """
        SELECT table_name FROM information_schema.tables
        WHERE table_schema='public' AND table_name LIKE '%course_page%'
        ORDER BY 1
        """
    ).fetchall()
    print("TABLES", [t["table_name"] if hasattr(t, "keys") else t[0] for t in tables])

# try known courses from delivery
for q in (
    "/course_page?course_name=%D8%AA%D8%B5%D9%85%D9%8A%D9%85%20%D8%A7%D9%84%D8%A2%D9%84%D8%A7%D8%AA%20II",
    "/course_page?course_name=%D9%83%D8%AA%D8%A7%D8%A8%D8%A9%20%D8%AA%D9%82%D8%A7%D8%B1%D9%8A%D8%B1%20%D9%81%D9%86%D9%8A%D8%A9",
    "/course_page?teaching_group_id=12",
):
    r = c.get(q)
    print("GET", q[:60], r.status_code, "redirect" if r.status_code in (301, 302) else len(r.get_data(as_text=True)))

# API candidates
for path in (
    "/course_pages/api/me",
    "/api/course_page",
    "/course_page/api/overview",
):
    r = c.get(path)
    print("API_TRY", path, r.status_code)
