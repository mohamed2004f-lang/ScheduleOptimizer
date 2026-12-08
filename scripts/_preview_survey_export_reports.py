# -*- coding: utf-8 -*-
"""معاينة حية لتقارير النتائج المجمّعة (موحّد / مقرر / شعب / فردي)."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from urllib.parse import quote


SEM = "ربيع 25-26"
OUT = "/tmp/survey_export_reports_preview"


def shot(html: str, png: str, width: int = 1200, height: int = 1800) -> None:
    html = re.sub(r"<script\b[^>]*>[\s\S]*?</script>", "", html, flags=re.I)
    html = html.replace('href="/static/', 'href="http://127.0.0.1:5000/static/')
    html = html.replace("url(/static/", "url(http://127.0.0.1:5000/static/")
    html = html.replace('src="/static/', 'src="http://127.0.0.1:5000/static/')
    tmp = tempfile.NamedTemporaryFile(
        delete=False, suffix=".html", prefix="sx_", encoding="utf-8", mode="w"
    )
    tmp.write(html)
    tmp.close()
    subprocess.run(
        [
            "chromium",
            "--headless",
            "--disable-gpu",
            "--no-sandbox",
            f"--window-size={width},{height}",
            f"--screenshot={png}",
            f"file://{tmp.name}",
        ],
        check=False,
        capture_output=True,
    )


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")

    from app import app
    from backend.core.auth_constants import SESSION_KEY, SESSION_USER

    os.makedirs(OUT, exist_ok=True)
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    with client.session_transaction() as sess:
        sess[SESSION_KEY] = True
        sess[SESSION_USER] = "ADMIN-MECH-ENG"
        sess["username"] = "ADMIN-MECH-ENG"
        sess["user_role"] = "head_of_department"
        sess["role"] = "head_of_department"
        sess["active_mode"] = "head"

    q = quote(SEM)
    routes = [
        ("01_package", f"/academic_quality/surveys/export/package?semester={q}"),
        ("02_course_eval_agg", f"/academic_quality/surveys/export/student_course?semester={q}"),
        ("03_sections_summary", f"/academic_quality/surveys/export/course_eval_sections?semester={q}"),
        ("04_services", f"/academic_quality/surveys/export/student_services?semester={q}"),
    ]

    # شعبة حقيقية من الصفحة إن وُجدت
    sec_probe = client.get(f"/academic_quality/surveys/results?semester={q}")
    sec_html = sec_probe.get_data(as_text=True)
    m = re.search(r"/surveys/export/course_eval/section/(\d+)\?", sec_html)
    if m:
        sid = m.group(1)
        routes.append(
            ("05_one_section", f"/academic_quality/surveys/export/course_eval/section/{sid}?semester={q}")
        )
        print("section_id", sid)

    results = {}
    for name, path in routes:
        resp = client.get(path)
        html = resp.get_data(as_text=True)
        markers = {
            "status": resp.status_code,
            "len": len(html),
            "title_h1": bool(re.search(r"<h1[^>]*>.+?</h1>", html, re.S)),
            "semester": SEM in html,
            "cover": "report-cover" in html or "kpi-strip" in html,
            "kpi": "kpi-card" in html,
            "charts_png": "data:image/png;base64," in html,
            "analysis": "تحليل" in html or "analysis" in html.lower(),
            "table": "<table" in html,
            "scoreish": "%" in html or "نتيجة" in html,
        }
        results[name] = markers
        print(name, markers)
        if resp.status_code == 200 and len(html) > 500:
            shot(html, os.path.join(OUT, f"{name}.png"), width=1200, height=2000)
            # لقطة أطول للمحتوى
            shot(html, os.path.join(OUT, f"{name}_tall.png"), width=1200, height=3200)

    ok = all(r.get("status") == 200 for r in results.values()) and len(results) >= 4
    print("EXPORT_REPORTS_PREVIEW_OK" if ok else "EXPORT_REPORTS_PREVIEW_FAIL")
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
