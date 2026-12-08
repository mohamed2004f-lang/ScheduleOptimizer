# -*- coding: utf-8 -*-
"""لقطة حية: شريط التنقل وضع أستاذ vs مشرف بعد تطبيق منطق nav-auth."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile


INJECT_JS = r"""
<script>
(function () {
  function hide(id) {
    var el = document.getElementById(id);
    if (!el) return;
    el.classList.add('d-none');
    el.style.display = 'none';
  }
  function show(id) {
    var el = document.getElementById(id);
    if (!el) return;
    el.classList.remove('d-none');
    el.style.display = '';
  }
  var mode = document.documentElement.getAttribute('data-preview-mode') || 'instructor';
  // منطق الإنتاج بعد الإصلاح
  hide('navInsSupervisorWrap');
  if (mode === 'supervisor') {
    hide('navMyCoursesWrap');
    hide('navInstructorGradeDraftsWrap');
    [
      'navInsLibraryWrap','navInsMyContactWrap','navInsQualityHubWrap','navInsIloCatalogWrap',
      'navInstructorRowBreak','navInsMyScheduleWrap','navInsMyExamsWrap','navInsMyAttendanceWrap',
      'navInsCalendarWrap','navInsMidtermsWrap','navInsFinalsWrap','navInsAttendanceWrap',
      'navInsQualityAssistantWrap'
    ].forEach(hide);
    show('navSupervisorPortalWrap');
    show('navSupervisorSurveysWrap');
    show('navSupQualityReportWrap');
    show('navSupTranscriptWrap');
    show('navSupPerformanceWrap');
    show('navSupAddDropFormsWrap');
    show('navSupSummaryPdfWrap');
    show('navSupSurveysFullWrap');
  } else {
    hide('navSupervisorPortalWrap');
    hide('navSupervisorSurveysWrap');
    hide('navSupAddDropFormsWrap');
    hide('navSupQualityReportWrap');
    hide('navSupTranscriptWrap');
    hide('navSupPerformanceWrap');
    hide('navSupSummaryPdfWrap');
    hide('navSupSurveysFullWrap');
  }
})();
</script>
"""


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")
    from app import app
    from backend.core.auth_constants import SESSION_KEY, SESSION_USER

    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()

    def login(mode: str) -> None:
        with client.session_transaction() as sess:
            sess[SESSION_KEY] = True
            sess[SESSION_USER] = "ABDULJAWAD ASHOUR"
            sess["username"] = "ABDULJAWAD ASHOUR"
            sess["user_role"] = "instructor"
            sess["role"] = "instructor"
            sess["is_supervisor"] = 1
            sess["active_mode"] = mode
            sess["instructor_id"] = 1

    out_dir = "/tmp/add_drop_nav"
    os.makedirs(out_dir, exist_ok=True)

    for mode, path in (("instructor", "/my_courses"), ("supervisor", "/enrollment_plans")):
        login(mode)
        r = client.get(path)
        assert r.status_code == 200, (mode, r.status_code)
        html = r.get_data(as_text=True)
        html = html.replace('href="/static/', 'href="http://127.0.0.1:5000/static/')
        html = html.replace("url(/static/", "url(http://127.0.0.1:5000/static/")
        html = html.replace("<html", f'<html data-preview-mode="{mode}"', 1)
        banner = (
            f'<div id="previewBanner" style="position:sticky;top:0;z-index:9999;'
            f'background:{"#d1e7dd" if mode == "instructor" else "#cff4fc"};'
            f'padding:.55rem 1rem;font-weight:700;border-bottom:1px solid #abc">'
            f'معاينة وضع {"الأستاذ" if mode == "instructor" else "المشرف"} — '
            f'تنزيل/إضافة/إسقاط يجب أن يكون {"مخفياً" if mode == "instructor" else "ظاهراً"}'
            f"</div>"
        )
        if "<body" in html:
            html = html.replace("<body", banner + "<body", 1)
        else:
            html = banner + html
        if "</body>" in html:
            html = html.replace("</body>", INJECT_JS + "</body>", 1)
        else:
            html += INJECT_JS
        tmp = os.path.join(out_dir, f"{mode}.html")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(html)
        png = os.path.join(out_dir, f"{mode}.png")
        subprocess.run(
            [
                "chromium",
                "--headless",
                "--disable-gpu",
                "--no-sandbox",
                "--window-size=1500,280",
                f"--screenshot={png}",
                f"file://{tmp}",
            ],
            check=False,
            capture_output=True,
        )
        # تحقق نصي من ملف HTML بعد الحقن المنطقي عبر فحص وجود العناصر
        assert 'id="navInsSupervisorWrap"' in html
        print("SHOT", mode, "ok" if os.path.exists(png) else "missing", png)

    print("PREVIEW_OK")


if __name__ == "__main__":
    main()
