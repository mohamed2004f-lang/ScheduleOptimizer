# -*- coding: utf-8 -*-
"""معاينة المساعد الذكي: صفحة كاملة + FAB + تشغيل API."""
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

    page = client.get("/academic_quality/assistant?mode=instructor")
    html = page.get_data(as_text=True)
    checks = {
        "status_200": page.status_code == 200,
        "qa_page": "qa-page" in html,
        "composer": "qa-composer" in html,
        "chat_shell": 'id="chatShell"' in html,
        "mode_cards": "qa-mode-card" in html,
        "more_menu": "حزمة أسلوب" in html,
        "fab_bump": "quality-assistant-fab.js?v=20260328pages" in html,
    }
    print("PAGE", {k: v for k, v in checks.items() if not v} or "all_ok")
    assert all(checks.values()), checks

    boot = client.get("/academic_quality/api/assistant/bootstrap")
    bj = boot.get_json(silent=True) or {}
    assert boot.status_code == 200 and (bj.get("active_mode") or bj.get("allowed_modes")), bj
    print("BOOT mode", bj.get("active_mode"), "modes", len(bj.get("allowed_modes") or []))

    welcome = client.get("/academic_quality/api/assistant/welcome?mode=instructor")
    wj = welcome.get_json(silent=True) or {}
    assert welcome.status_code == 200
    print("WELCOME", (wj.get("greeting_ar") or "")[:60], "tasks", len(wj.get("tasks") or []))

    run = client.post(
        "/academic_quality/api/assistant/run",
        json={
            "mode": "instructor",
            "intent": "system_help",
            "notes": "كيف أفتح مقرراتي؟",
            "channel": "preview",
        },
    )
    rj = run.get_json(silent=True) or {}
    assert run.status_code == 200, (run.status_code, rj)
    assert rj.get("message_ar") or rj.get("bullets"), rj
    print("RUN ok intent", rj.get("intent"), "links", len(rj.get("links") or []))

    fab_js = client.get("/static/js/quality-assistant-fab.js?v=20260328pages").get_data(as_text=True)
    assert "csrfHeaders" in fab_js and "fa-robot" in fab_js and "عن هذه الصفحة" in fab_js
    print("FAB js ok")

    # لقطة سطح مكتب + موبايل
    html = html.replace('href="/static/', 'href="http://127.0.0.1:5000/static/')
    html = html.replace("url(/static/", "url(http://127.0.0.1:5000/static/")
    # احقن محادثة عيّنة مرئية
    sample = (
        '<div class="chat-row me"><div class="chat-bubble">'
        '<div class="chat-meta">أنت · الآن</div>'
        '<div>كيف أفتح مقرراتي؟</div></div></div>'
        '<div class="chat-row bot"><div class="chat-bubble">'
        '<div class="chat-meta">المساعد · الآن</div>'
        '<div>' + (rj.get("message_ar") or "يمكنك فتح مقرراتي من قائمة الأستاذ.")[:280] + '</div>'
        '</div></div>'
    )
    html = re.sub(
        r'(<div class="chat-shell mb-3" id="chatShell"[^>]*>)(.*?)(</div>\s*<div id="assistantLinks")',
        r'\1' + sample + r'\3',
        html,
        count=1,
        flags=re.S,
    )
    # فعّل أول بطاقة وضع إن وُجدت
    html = html.replace("qa-mode-card h-100 ", "qa-mode-card h-100 active ", 1)

    out_dir = "/app/logs"
    os.makedirs(out_dir, exist_ok=True)
    local_html = os.path.join(out_dir, "quality_assistant_preview.html")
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
        assert proc.returncode == 0 and os.path.exists(path) and os.path.getsize(path) > 1000
        print("SHOT", path, os.path.getsize(path))

    shot(os.path.join(out_dir, "quality_assistant_preview.png"), "1280,900")
    shot(os.path.join(out_dir, "quality_assistant_preview_mobile.png"), "390,844")
    print("OK quality assistant preview")


if __name__ == "__main__":
    main()
