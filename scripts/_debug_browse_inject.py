# -*- coding: utf-8 -*-
import os
import re
import subprocess
import sys
import tempfile

os.chdir("/app")
sys.path.insert(0, "/app")

from app import app
from backend.core.auth_constants import SESSION_KEY, SESSION_USER

app.config["WTF_CSRF_ENABLED"] = False
c = app.test_client()
with c.session_transaction() as s:
    s[SESSION_KEY] = True
    s[SESSION_USER] = "AHMED3363"
    s["username"] = "AHMED3363"
    s["user_role"] = "student"
    s["role"] = "student"
html = c.get("/courses_form").get_data(as_text=True)
courses = c.get("/courses/list").get_json() or []
prereqs = c.get("/courses/prereqs/list").get_json() or []
print("n_courses", len(courses), "n_prereqs", len(prereqs))


def esc(s):
    return str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


by = {}
for row in prereqs:
    by.setdefault(row.get("course_name") or "", []).append(row.get("required_course_name") or "")
cards = []
for course in courses[:12]:
    if int(course.get("is_archived") or 0) == 1:
        continue
    name = course.get("course_name") or ""
    code = course.get("course_code") or "—"
    units = course.get("units") or 0
    reqs = [r for r in by.get(name, []) if r][:3]
    req_html = "".join(f'<span class="cat-prereq-chip">{esc(r)}</span>' for r in reqs) or '<span class="text-muted small">لا متطلبات</span>'
    cards.append(
        f'<div class="col-md-4"><article class="cat-course-card"><div class="fw-bold">{esc(name)}</div>'
        f'<div dir="ltr" class="small">{esc(code)}</div><div>{units} وحدة</div><div>{req_html}</div></article></div>'
    )
stats = f'<span class="cat-stat">الإجمالي: {len(courses)}</span>'
html = html.replace(
    '<div class="d-flex flex-wrap gap-1 mt-1" id="coursesStats"></div>',
    f'<div class="d-flex flex-wrap gap-1 mt-1" id="coursesStats">{stats}</div>',
    1,
)
html = html.replace(
    '<div id="coursesGrid" class="row g-3"></div>',
    f'<div id="coursesGrid" class="row g-3">{"".join(cards)}</div>',
    1,
)
html = html.replace('id="coursesEmpty" class="cat-empty d-none"', 'id="coursesEmpty" class="d-none"', 1)
html = re.sub(r"<script\b[^>]*>[\s\S]*?</script>", "", html, flags=re.I)
html = html.replace('href="/static/', 'href="http://127.0.0.1:5000/static/')
print("has_card", "cat-course-card" in html, "has_total", "الإجمالي: 102" in html or "الإجمالي:" in html)
open("/tmp/debug_browse.html", "w", encoding="utf-8").write(html)
png = "/tmp/catalog_live_shots/student_courses_debug.png"
subprocess.run(
    [
        "chromium", "--headless", "--disable-gpu", "--no-sandbox",
        "--window-size=1400,1100", f"--screenshot={png}", f"file:///tmp/debug_browse.html",
    ],
    check=False,
)
print("png", os.path.getsize(png))
