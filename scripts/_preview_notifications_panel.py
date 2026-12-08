# -*- coding: utf-8 -*-
"""معاينة لوحة إشعارات الجرس: فتح عند الضغط + محتوى."""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")
    from app import app
    from backend.core.auth_constants import SESSION_KEY, SESSION_USER
    from backend.database.database import sql_notifications_user_col
    from backend.services.utilities import get_connection

    username = "AHMED3363"
    with get_connection() as conn:
        cur = conn.cursor()
        ucol = sql_notifications_user_col()
        cur.execute(
            f"DELETE FROM notifications WHERE {ucol} = ? AND title LIKE ?",
            (username, "[معاينة]%"),
        )
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        cur.execute(
            f'INSERT INTO notifications ({ucol}, title, body, is_read, created_at) VALUES (?,?,?,?,?)',
            (username, "[معاينة] تنبيه تجريبي", "تم فتح لوحة الإشعارات بنجاح من الشريط العلوي.", 0, now),
        )
        conn.commit()

    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    with client.session_transaction() as sess:
        sess[SESSION_KEY] = True
        sess[SESSION_USER] = username
        sess["username"] = username
        sess["user_role"] = "student"
        sess["student_id"] = "3363"

    page = client.get("/my_portal")
    html = page.get_data(as_text=True)
    checks = {
        "status_200": page.status_code == 200,
        "wrap": 'id="navNotificationsWrap"' in html,
        "toggle_dropdown": 'data-bs-toggle="dropdown"' in html and 'id="navNotificationsTop"' in html,
        "panel": "so-notif-panel" in html,
        "list": 'id="navNotificationsList"' in html,
        "mark_all": 'id="navNotificationsMarkAll"' in html,
        "center_link": 'href="/notifications_center"' in html,
        "js_bump": "nav-auth.js?v=20261208notif" in html,
        "css_bump": "ui-consistency.css?v=20261208notif" in html,
        "not_plain_anchor": 'id="navNotificationsTop" href="/notifications_center"' not in html,
    }
    print("PAGE", {k: v for k, v in checks.items() if not v} or "all_ok")
    assert all(checks.values()), checks

    api = client.get("/notifications/")
    body = api.get_json(silent=True) or {}
    items = body.get("notifications") or []
    assert api.status_code == 200, api.status_code
    assert any(str(i.get("title", "")).startswith("[معاينة]") for i in items), items[:3]
    unread = client.get("/notifications/?unread=1").get_json(silent=True) or {}
    assert any(str(i.get("title", "")).startswith("[معاينة]") for i in (unread.get("notifications") or []))
    print("API notifications ok:", len(items))

    js = client.get("/static/js/nav-auth.js?v=20261208notif").get_data(as_text=True)
    assert "initNotificationsPanel" in js or "navNotificationsList" in js
    assert "show.bs.dropdown" in js
    assert "mark_read" in js
    print("JS panel wiring ok")

    css = client.get("/static/css/ui-consistency.css?v=20261208notif").get_data(as_text=True)
    assert ".so-notif-panel" in css and ".so-notif-item" in css
    print("CSS panel ok")
    print("OK notifications panel preview")


if __name__ == "__main__":
    main()
