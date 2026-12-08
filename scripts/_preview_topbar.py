# -*- coding: utf-8 -*-
"""معاينة الشريط العلوي + موضع التنبيهات التشغيلية."""
from __future__ import annotations

import os
import sys


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")
    from app import app

    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()

    with client.session_transaction() as sess:
        sess["user"] = "AHMED3363"
        sess["username"] = "AHMED3363"
        sess["user_role"] = "student"
        sess["student_id"] = "3363"
        sess["logged_in"] = True
        sess["authenticated"] = True

    page = client.get("/my_portal")
    html = page.get_data(as_text=True)

    brand_idx = html.find('class="app-topbar-inner"')
    alerts_idx = html.find('id="appSystemAlerts"')
    schedule_idx = html.find('id="scheduleChangeBanner"')
    notify_idx = html.find('id="navNotificationsTop"')

    checks = {
        "status_200": page.status_code == 200,
        "topbar_inner": brand_idx > 0,
        "system_alerts_strip": alerts_idx > 0,
        "alerts_after_brand": alerts_idx > brand_idx > 0,
        "schedule_in_alerts": schedule_idx > alerts_idx > 0,
        "bell_in_actions": notify_idx > brand_idx > 0 and (alerts_idx < 0 or notify_idx < alerts_idx),
        "banner_link_id": 'id="scheduleChangeBannerLink"' in html,
        "banner_default_student": 'id="scheduleChangeBannerLink" href="/my_schedule"' in html
            or 'id="scheduleChangeBannerLink" href="/my_schedule"' in html.replace("'", '"'),
        "ui_css_bump": "ui-consistency.css?v=20261208alerts" in html,
        "no_banner_inside_topbar_before_brand": True,
    }
    # تأكد أن لافتة الجدول ليست قبل صف الهوية داخل الهيدر
    topbar_start = html.find('class="app-topbar"')
    topbar_end = html.find("</header>", topbar_start)
    topbar_chunk = html[topbar_start:topbar_end] if topbar_start >= 0 and topbar_end > topbar_start else ""
    checks["no_schedule_inside_header"] = "scheduleChangeBanner" not in topbar_chunk
    checks["no_mfa_inside_header"] = "mfaSoftNagBanner" not in topbar_chunk

    print("PAGE", {k: v for k, v in checks.items() if not v} or "all_ok")
    assert all(checks.values()), checks

    css = client.get("/static/css/ui-consistency.css?v=20261208alerts")
    css_txt = css.get_data(as_text=True)
    css_checks = {
        "css_200": css.status_code == 200,
        "system_alerts": ".app-system-alerts" in css_txt,
        "compact_alert": ".app-system-alert" in css_txt,
        "brand_t1": ".app-brand-title .t1" in css_txt and "#ffffff" in css_txt,
    }
    print("CSS", {k: v for k, v in css_checks.items() if not v} or "all_ok")
    assert all(css_checks.values()), css_checks

    js = client.get("/static/js/nav-auth.js")
    js_txt = js.get_data(as_text=True)
    assert "scheduleChangeBanner" in js_txt
    assert "toLocaleString('ar-LY'" in js_txt or 'toLocaleString("ar-LY"' in js_txt
    print("JS banner wiring: ok")
    print("OK topbar alerts placement preview")


if __name__ == "__main__":
    main()
