# -*- coding: utf-8 -*-
"""معاينة صفحة مقرراتي للأستاذ + لقطة."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")
    from app import app
    from backend.core.auth_constants import SESSION_KEY, SESSION_USER

    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    username = "ABDULJAWAD ASHOUR"
    with client.session_transaction() as sess:
        sess[SESSION_KEY] = True
        sess[SESSION_USER] = username
        sess["username"] = username
        sess["user_role"] = "instructor"
        sess["instructor_id"] = 1

    page = client.get("/my_courses")
    html = page.get_data(as_text=True)
    checks = {
        "status_200": page.status_code == 200,
        "mc_page": "mc-page" in html,
        "stat_pill": "stat-pill" in html,
        "tabs_scroll": "mc-tabs-scroll" in html,
        "skeleton": "mc-skeleton" in html,
        "no_dark_fab": 'id="btnDarkMode"' not in html,
        "api_assigned": "/schedule/my_assigned_sections" in html,
        "ui_ver": "9.1.0" in html,
    }
    print("PAGE", {k: v for k, v in checks.items() if not v} or "all_ok")
    assert all(checks.values()), checks

    assigned = client.get("/schedule/my_assigned_sections")
    data = assigned.get_json(silent=True) or {}
    rows = data.get("rows") or []
    assert assigned.status_code == 200 and rows, (assigned.status_code, data.get("hint"))
    portal = client.get("/schedule/instructor_portal_summary")
    pj = portal.get_json(silent=True) or {}
    assert portal.status_code == 200 and int(pj.get("sections_count") or 0) >= 1
    print("DATA rows", len(rows), "portal_sections", pj.get("sections_count"), "term", pj.get("term_label"))

    # لقطة: احقن حالة محمّلة مرئية (بدون اعتماد على fetch في file://)
    html = html.replace('id="loadState" class="row g-2 mb-2"', 'id="loadState" class="row g-2 mb-2 d-none"')
    html = html.replace('id="emptyState" class="d-none mc-empty-box mb-0"', 'id="emptyState" class="d-none mc-empty-box mb-0"')
    # أخفِ empty دائماً في اللقطة (JS على file:// يفشل fetch فيظهر الخطأ زائفاً)
    html = re.sub(
        r'<div id="emptyState"[^>]*>.*?</div>\s*<div id="sectionsAccordion"',
        '<div id="emptyState" class="d-none"></div><div id="sectionsAccordion"',
        html,
        count=1,
        flags=re.S,
    )
    html = html.replace('id="statsBar" class="row g-2 mb-3 d-none"', 'id="statsBar" class="row g-2 mb-3"')
    html = html.replace('class="row g-2 mb-3 d-none" id="statsBar"', 'class="row g-2 mb-3" id="statsBar"')
    html = re.sub(
        r'(id="statSections"[^>]*>)\s*0\s*(</div>)',
        rf'\g<1>{pj.get("sections_count") or len(rows)}\2',
        html,
        count=1,
    )
    html = re.sub(
        r'(id="statStudents"[^>]*>)\s*0\s*(</div>)',
        rf'\g<1>{pj.get("students_count") or 0}\2',
        html,
        count=1,
    )
    html = html.replace('id="chipTerm" class="mc-chip d-none"', 'id="chipTerm" class="mc-chip"')
    html = html.replace('class="mc-chip d-none" id="chipTerm"', 'class="mc-chip" id="chipTerm"')
    html = re.sub(
        r'(id="termContextLine"[^>]*>)[^<]*(</strong>)',
        rf'\g<1>{pj.get("term_label") or "—"}\2',
        html,
        count=1,
    )
    items = []
    for i, r in enumerate(rows[:4]):
        collapsed = " collapsed" if i else ""
        show = " show" if i == 0 else ""
        g = (r.get("group_code_label") or "").strip()
        badge = f' <span class="badge text-bg-primary section-badge">{g}</span>' if g else ""
        items.append(
            f'<div class="accordion-item">'
            f'<h2 class="accordion-header">'
            f'<button class="accordion-button{collapsed}" type="button">'
            f'<div class="mc-acc-title"><div class="mc-course">{r.get("course_name") or ""}{badge}</div>'
            f'<div class="mc-acc-meta"><span class="mc-slot-chip" dir="ltr">{r.get("day") or ""}</span></div></div>'
            f'<span class="badge bg-success section-badge">{r.get("student_count") or 0} طالب</span>'
            f'</button></h2>'
            f'<div class="accordion-collapse collapse{show}"><div class="accordion-body">'
            f'<div class="mc-zone"><div class="mc-zone-title">جاهزية ونشر المقرر</div>'
            f'<a class="btn btn-sm btn-success" href="/course_page">افتح صفحة المقرر</a></div>'
            f'</div></div></div>'
        )
    seeded = "".join(items)
    html = html.replace(
        'id="sectionsAccordion" class="accordion d-none"',
        'id="sectionsAccordion" class="accordion"',
    )
    html = html.replace(
        '<div id="sectionsAccordion" class="accordion"></div>',
        f'<div id="sectionsAccordion" class="accordion">{seeded}</div>',
    )
    # امنع سكربت الصفحة من إعادة كتابة الـ DOM أثناء لقطة file://
    html = html.replace("<script>\n    // === Utilities ===", "<script>window.__MC_PREVIEW_STATIC__=true;\n    // === Utilities ===")
    html = html.replace("<script>\r\n    // === Utilities ===", "<script>window.__MC_PREVIEW_STATIC__=true;\r\n    // === Utilities ===")
    if "window.__MC_PREVIEW_STATIC__" not in html:
        html = html.replace("<script>", "<script>window.__MC_PREVIEW_STATIC__=true;", 1)
    html = html.replace('href="/static/', 'href="http://127.0.0.1:5000/static/')
    html = html.replace("url(/static/", "url(http://127.0.0.1:5000/static/")

    out_dir = "/app/logs"
    os.makedirs(out_dir, exist_ok=True)
    local_html = os.path.join(out_dir, "my_courses_preview.html")
    out_png = os.path.join(out_dir, "my_courses_preview.png")
    out_mobile = os.path.join(out_dir, "my_courses_preview_mobile.png")
    with open(local_html, "w", encoding="utf-8") as f:
        f.write(html)

    chrome = "/usr/bin/chromium" if os.path.exists("/usr/bin/chromium") else "/usr/bin/chromium-browser"

    def shot(path: str, size: str) -> None:
        profile = tempfile.mkdtemp(prefix="so-chrome-")
        cmd = [
            chrome, "--headless=new", "--no-sandbox", "--disable-gpu",
            f"--window-size={size}", f"--screenshot={path}", f"file://{local_html}",
        ]
        env = os.environ.copy()
        env["HOME"] = profile
        proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=70)
        assert proc.returncode == 0 and os.path.exists(path) and os.path.getsize(path) > 1000, path
        print("SHOT", path, os.path.getsize(path))

    shot(out_png, "1280,900")
    shot(out_mobile, "390,844")
    print("OK my_courses preview")


if __name__ == "__main__":
    main()
