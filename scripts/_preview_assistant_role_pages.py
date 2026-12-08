# -*- coding: utf-8 -*-
"""معاينة دليل صفحات المساعد حسب الدور (أستاذ / رئيس قسم / عميد)."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile


def _login(client, *, role: str, username: str = "ABDULJAWAD ASHOUR") -> None:
    from backend.core.auth_constants import SESSION_KEY, SESSION_USER

    with client.session_transaction() as sess:
        sess[SESSION_KEY] = True
        sess[SESSION_USER] = username
        sess["username"] = username
        sess["user_role"] = role
        if role == "instructor":
            sess["instructor_id"] = 1


def _run_case(client, *, mode: str, notes: str, page_path: str, expect_topic: str) -> dict:
    r = client.post(
        "/academic_quality/api/assistant/run",
        json={
            "mode": mode,
            "intent": "system_help",
            "notes": notes,
            "page_path": page_path,
            "channel": "preview",
        },
    )
    j = r.get_json(silent=True) or {}
    assert r.status_code == 200, (mode, r.status_code, j)
    assert j.get("matched_topic") == expect_topic, (mode, j.get("matched_topic"), j.get("message_ar"))
    blob = "\n".join(str(b) for b in (j.get("bullets") or []))
    assert "دور الصفحة" in blob, blob[:400]
    assert "كيف تستخدمها" in blob or "مشاكل شائعة" in blob, blob[:400]
    return j


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")
    from app import app
    from backend.core.assistant_page_help import page_help_for_mode
    from backend.services.quality_assistant import assistant_bootstrap_payload

    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()

    cases = [
        (
            "instructor",
            "instructor",
            "ما دور صفحة مقرراتي وكيف أستخدمها؟",
            "/my_courses",
            "my_courses",
        ),
        (
            "head_of_department",
            "head_of_department",
            "ما دور هذه الصفحة؟",
            "/registration_requests",
            "registration_requests",
        ),
        (
            "college_dean",
            "college_dean",
            "كيف أستخدم أرشيف الكلية؟",
            "/academic_quality/college-archive",
            "college_archive",
        ),
    ]

    shots: list[tuple[str, str]] = []
    for role, mode, notes, path, topic in cases:
        _login(client, role=role)
        boot = assistant_bootstrap_payload(role=role, active_mode=mode)
        pages = page_help_for_mode(mode)
        topics = (boot.get("catalog") or {}).get("role_page_topics") or []
        print(
            f"MODE {mode}: pages={len(pages)} role_topics={len(topics)} "
            f"active={boot.get('active_mode')}"
        )
        assert len(pages) >= 4, (mode, len(pages))
        assert any(t.get("code") == topic for t in topics) or topic in {
            p.get("code") for p in pages
        }, (mode, topic)

        j = _run_case(
            client,
            mode=mode,
            notes=notes,
            page_path=path,
            expect_topic=topic,
        )
        print("RUN", mode, "->", j.get("matched_topic"), "tag", j.get("knowledge_tag"))

        page = client.get(f"/academic_quality/assistant?mode={mode}")
        assert page.status_code == 200, page.status_code
        html = page.get_data(as_text=True)
        html = html.replace('href="/static/', 'href="http://127.0.0.1:5000/static/')
        html = html.replace("url(/static/", "url(http://127.0.0.1:5000/static/")
        sample_lines = "<br>".join(
            str(b).replace("<", "&lt;") for b in (j.get("bullets") or [])[:14]
        )
        inject = (
            '<div class="chat-row me"><div class="chat-bubble">'
            f'<div class="chat-meta">أنت · معاينة</div><div>{notes}</div></div></div>'
            '<div class="chat-row bot"><div class="chat-bubble">'
            f'<div class="chat-meta">المساعد · {mode}</div>'
            f'<div><strong>{j.get("message_ar") or ""}</strong><br>{sample_lines}</div>'
            "</div></div>"
        )
        html = html.replace(
            '<div class="chat-shell mb-3" id="chatShell" aria-live="polite"></div>',
            f'<div class="chat-shell mb-3" id="chatShell" aria-live="polite">{inject}</div>',
            1,
        )
        tmp = tempfile.NamedTemporaryFile(
            delete=False, suffix=f"_{mode}.html", prefix="qa_role_", encoding="utf-8", mode="w"
        )
        tmp.write(html)
        tmp.close()
        shots.append((mode, tmp.name))

    fab = client.get("/static/js/quality-assistant-fab.js?v=20260328pages").get_data(as_text=True)
    assert "عن هذه الصفحة" in fab and "qaFabAboutPage" in fab and "/my_courses" in fab
    print("FAB role-page buttons ok")

    out_dir = "/tmp/qa_role_preview"
    os.makedirs(out_dir, exist_ok=True)
    for mode, html_path in shots:
        png = os.path.join(out_dir, f"assistant_{mode}.png")
        subprocess.run(
            [
                "chromium",
                "--headless",
                "--disable-gpu",
                "--no-sandbox",
                "--window-size=1280,900",
                f"--screenshot={png}",
                f"file://{html_path}",
            ],
            check=False,
            capture_output=True,
        )
        print("SHOT", mode, png if os.path.exists(png) else "missing")

    print("PREVIEW_OK")


if __name__ == "__main__":
    main()
