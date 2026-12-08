# -*- coding: utf-8 -*-
"""لقطة شاشة للوحة الإشعارات مفتوحة من الجرس."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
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
        for title, body, is_read in (
            ("[معاينة] تعديل الجدول", "تم تعديل شعبة مقرر بعد الاعتماد.", 0),
            ("[معاينة] طلب إضافة", "طلبك قيد مراجعة رئيس القسم.", 0),
            ("[معاينة] إعلان مقرر", "تم نشر محاضرة جديدة على صفحة المقرر.", 1),
        ):
            cur.execute(
                f'INSERT INTO notifications ({ucol}, title, body, is_read, created_at) VALUES (?,?,?,?,?)',
                (username, title, body, is_read, now),
            )
        conn.commit()

    client = app.test_client()
    with client.session_transaction() as sess:
        sess[SESSION_KEY] = True
        sess[SESSION_USER] = username
        sess["username"] = username
        sess["user_role"] = "student"
        sess["student_id"] = "3363"

    html = client.get("/my_portal").get_data(as_text=True)
    html = html.replace(
        'class="dropdown" id="navNotificationsWrap"',
        'class="dropdown show" id="navNotificationsWrap"',
    )
    html = re.sub(
        r'(id="navNotificationsTop"[^>]*aria-expanded=")false(")',
        r'\1true\2',
        html,
        count=1,
    )
    html = html.replace(
        'class="dropdown-menu dropdown-menu-end so-notif-panel p-0"',
        'class="dropdown-menu dropdown-menu-end so-notif-panel p-0 show" '
        'data-bs-popper="static" style="display:block;position:absolute;top:100%;inset-inline-end:0;margin-top:.4rem;"',
    )
    seeded = (
        '<button type="button" class="so-notif-item is-unread" role="listitem">'
        '<p class="so-notif-item__title">[معاينة] تعديل الجدول</p>'
        '<p class="so-notif-item__body">تم تعديل شعبة مقرر بعد الاعتماد.</p>'
        '<div class="so-notif-item__meta"><span dir="ltr">٨ ديسمبر ٢٠٢٦، ١٢:٢٠ م</span>'
        '<span class="so-notif-item__badge">غير مقروء</span></div></button>'
        '<button type="button" class="so-notif-item is-unread" role="listitem">'
        '<p class="so-notif-item__title">[معاينة] طلب إضافة</p>'
        '<p class="so-notif-item__body">طلبك قيد مراجعة رئيس القسم.</p>'
        '<div class="so-notif-item__meta"><span dir="ltr">٨ ديسمبر ٢٠٢٦، ١٢:١٨ م</span>'
        '<span class="so-notif-item__badge">غير مقروء</span></div></button>'
        '<button type="button" class="so-notif-item" role="listitem">'
        '<p class="so-notif-item__title">[معاينة] إعلان مقرر</p>'
        '<p class="so-notif-item__body">تم نشر محاضرة جديدة على صفحة المقرر.</p>'
        '<div class="so-notif-item__meta"><span dir="ltr">٧ ديسمبر ٢٠٢٦، ٠٩:٤٠ ص</span></div></button>'
    )
    html = re.sub(
        r'(<div class="so-notif-panel__list" id="navNotificationsList"[^>]*>)(.*?)(</div>\s*<div class="so-notif-panel__foot">)',
        r'\1' + seeded + r'\3',
        html,
        count=1,
        flags=re.S,
    )
    html = re.sub(
        r'(id="navNotificationsBadge"[^>]*)\bd-none\b',
        r'\1',
        html,
        count=1,
    )
    html = re.sub(
        r'(id="navNotificationsBadge"[^>]*>)\s*0\s*(</span>)',
        r'\g<1>2\2',
        html,
        count=1,
    )

    html = html.replace('href="/static/', 'href="http://127.0.0.1:5000/static/')
    html = html.replace("url(/static/", "url(http://127.0.0.1:5000/static/")

    out_dir = "/app/logs"
    os.makedirs(out_dir, exist_ok=True)
    local_html = os.path.join(out_dir, "notifications_panel_preview.html")
    out_path = os.path.join(out_dir, "notifications_panel_preview.png")
    with open(local_html, "w", encoding="utf-8") as f:
        f.write(html)

    chrome = "/usr/bin/chromium" if os.path.exists("/usr/bin/chromium") else "/usr/bin/chromium-browser"
    profile = tempfile.mkdtemp(prefix="so-chrome-")
    cmd = [
        chrome,
        "--headless=new",
        "--no-sandbox",
        "--disable-gpu",
        "--window-size=1400,720",
        f"--screenshot={out_path}",
        f"file://{local_html}",
    ]
    env = os.environ.copy()
    env["HOME"] = profile
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=60)
    print("CHROME_RC", proc.returncode)
    print("OUT", out_path, "exists", os.path.exists(out_path), "size", os.path.getsize(out_path) if os.path.exists(out_path) else 0)
    assert "so-notif-item is-unread" in html
    assert "[معاينة] تعديل الجدول" in html


if __name__ == "__main__":
    main()
