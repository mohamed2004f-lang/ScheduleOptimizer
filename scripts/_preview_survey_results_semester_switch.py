# -*- coding: utf-8 -*-
"""معاينة حية: تبديل الفصل المعروض إلى ربيع 25-26 والتحقق من ظهور النتائج."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from urllib.parse import quote


def shot(html: str, png: str, width: int = 1440, height: int = 1600) -> None:
    html = re.sub(r"<script\b[^>]*>[\s\S]*?</script>", "", html, flags=re.I)
    html = html.replace('href="/static/', 'href="http://127.0.0.1:5000/static/')
    html = html.replace("url(/static/", "url(http://127.0.0.1:5000/static/")
    tmp = tempfile.NamedTemporaryFile(
        delete=False, suffix=".html", prefix="sr_sem_", encoding="utf-8", mode="w"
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
    )


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")

    from app import app
    from backend.core.auth_constants import SESSION_KEY, SESSION_USER

    out = "/tmp/survey_results_semester_preview"
    os.makedirs(out, exist_ok=True)

    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    with client.session_transaction() as sess:
        sess[SESSION_KEY] = True
        sess[SESSION_USER] = "ADMIN-MECH-ENG"
        sess["username"] = "ADMIN-MECH-ENG"
        sess["user_role"] = "head_of_department"
        sess["role"] = "head_of_department"
        sess["active_mode"] = "head"

    # 1) الصفحة الافتراضية (الفصل الحالي غالباً)
    cur = client.get("/academic_quality/surveys/results")
    cur_html = cur.get_data(as_text=True)
    print(
        "current_page",
        cur.status_code,
        "has_select",
        'id="srSemesterSelect"' in cur_html or 'name="semester"' in cur_html,
        "has_apply",
        'id="srSemesterApply"' in cur_html or "عرض النتائج" in cur_html,
        "has_onchange",
        "this.form.submit()" in cur_html,
        "option_spring",
        "ربيع 25-26" in cur_html,
    )

    # 2) محاكاة اختيار ربيع 25-26 (نفس طلب النموذج)
    spring = "ربيع 25-26"
    spring_page = client.get(f"/academic_quality/surveys/results?semester={quote(spring)}")
    html = spring_page.get_data(as_text=True)
    markers = {
        "status_200": spring_page.status_code == 200,
        "semester_chip": "ربيع 25-26" in html,
        "selected": 'value="ربيع 25-26" selected' in html,
        "services_score": "82.8" in html,
        "course_eval_score": "84.7" in html,
        "section_course": "اقتصاد هندسي" in html,
        "apply_btn": "عرض النتائج" in html,
        "helper": "يتحدّث العرض فور اختيار الفصل" in html,
    }
    print("spring_page", markers)

    shot(cur_html, os.path.join(out, "01_current_term.png"))
    shot(html, os.path.join(out, "02_spring_25_26.png"))

    # لقطة أقرب لمنطقة الفلتر + KPI
    # نحقن مرساة بصرية بسيطة أعلى النموذج
    focus = html
    shot(focus, os.path.join(out, "03_spring_full.png"), width=1440, height=2200)

    ok = all(markers.values()) and cur.status_code == 200 and "ربيع 25-26" in cur_html
    print("SURVEY_SEMESTER_PREVIEW_OK" if ok else "SURVEY_SEMESTER_PREVIEW_FAIL")
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
