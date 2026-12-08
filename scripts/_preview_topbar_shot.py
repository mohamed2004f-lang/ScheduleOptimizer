# -*- coding: utf-8 -*-
"""لقطة شاشة للشريط العلوي عبر Chromium داخل الحاوية."""
from __future__ import annotations

import os
import sys
import tempfile


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")

    from app import app
    from backend.core.auth_constants import SESSION_COOKIE_NAME, SESSION_KEY, SESSION_USER
    from flask.sessions import SecureCookieSessionInterface

    with app.app_context():
        si = SecureCookieSessionInterface()
        serializer = si.get_signing_serializer(app)
        cookie_val = serializer.dumps(
            {
                SESSION_KEY: True,
                SESSION_USER: "AHMED3363",
                "username": "AHMED3363",
                "user_role": "student",
                "student_id": "3363",
            }
        )

    out_dir = "/app/logs"
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, "topbar_preview.png")

    # Prefer playwright if present; else chromium CLI + cookie file via python selenium-less CDP
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        sync_playwright = None

    if sync_playwright is None:
        # Minimal: hit page with cookie via requests+html2canvas not available.
        # Fall back to rendering HTML snippet + chromium --screenshot of a data URL is awkward.
        # Use pyppeteer-free CDP via subprocess chromium with user-data-dir cookies.
        import json
        import subprocess

        profile = tempfile.mkdtemp(prefix="so-chrome-")
        # Write cookies via Chrome DevTools Protocol after launch is hard without playwright.
        # Instead serve a local static capture: fetch HTML with test client and wrap absolute URLs.
        client = app.test_client()
        with client.session_transaction() as sess:
            sess[SESSION_KEY] = True
            sess[SESSION_USER] = "AHMED3363"
            sess["username"] = "AHMED3363"
            sess["user_role"] = "student"
            sess["student_id"] = "3363"
        html = client.get("/my_portal").get_data(as_text=True)
        # Force banner visible for visual check
        html = html.replace(
            'id="appSystemAlerts" class="app-system-alerts is-empty" hidden',
            'id="appSystemAlerts" class="app-system-alerts"',
        )
        html = html.replace(
            'id="scheduleChangeBanner" class="app-system-alert app-system-alert--schedule d-none"',
            'id="scheduleChangeBanner" class="app-system-alert app-system-alert--schedule"',
        )
        html = html.replace(
            '<span id="scheduleUpdatedAt" dir="ltr">—</span>',
            '<span id="scheduleUpdatedAt" dir="ltr">٢٨ أكتوبر ٢٠٢٦، ١٠:٥١ م</span>',
        )
        html = html.replace('href="/static/', 'href="http://127.0.0.1:5000/static/')
        html = html.replace("url(/static/", "url(http://127.0.0.1:5000/static/")
        local_html = os.path.join(out_dir, "topbar_preview.html")
        with open(local_html, "w", encoding="utf-8") as f:
            f.write(html)

        chrome = "/usr/bin/chromium"
        if not os.path.exists(chrome):
            chrome = "/usr/bin/chromium-browser"
        cmd = [
            chrome,
            "--headless=new",
            "--no-sandbox",
            "--disable-gpu",
            "--window-size=1400,400",
            f"--screenshot={out_path}",
            f"file://{local_html}",
        ]
        env = os.environ.copy()
        env["HOME"] = profile
        proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=60)
        print("CHROME_RC", proc.returncode)
        if proc.stderr:
            print("CHROME_ERR", proc.stderr[-500:])
        print("OUT", out_path, "exists", os.path.exists(out_path), "size", os.path.getsize(out_path) if os.path.exists(out_path) else 0)
        print("COOKIE_NAME", SESSION_COOKIE_NAME, "cookie_len", len(cookie_val))
        return

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
        context = browser.new_context(viewport={"width": 1400, "height": 500})
        context.add_cookies(
            [
                {
                    "name": SESSION_COOKIE_NAME,
                    "value": cookie_val,
                    "domain": "127.0.0.1",
                    "path": "/",
                    "httpOnly": True,
                    "sameSite": "Lax",
                }
            ]
        )
        page = context.new_page()
        page.goto("http://127.0.0.1:5000/my_portal", wait_until="networkidle")
        page.evaluate(
            """() => {
              const b = document.getElementById('scheduleChangeBanner');
              if (b) b.classList.remove('d-none');
              const m = document.getElementById('scheduleChangeBannerMeta');
              if (m && !m.textContent.trim()) {
                m.textContent = 'تاريخ آخر تعديل: ٢٨‏/١٠‏/٢٠٢٦، ١٠:٥١:٠٢ م';
              }
            }"""
        )
        page.locator(".app-topbar").screenshot(path=out_path)
        browser.close()
        print("OUT", out_path, "size", os.path.getsize(out_path))


if __name__ == "__main__":
    main()
