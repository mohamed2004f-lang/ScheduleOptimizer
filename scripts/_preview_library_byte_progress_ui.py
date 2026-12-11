# -*- coding: utf-8 -*-
"""معاينة بصرية: تقدّم لحظي بالبايت أثناء الرفع المتوازي (لا علوق على 0%)."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile

OUT = "/tmp/library_byte_progress_preview"


def shot(html: str, png: str, width: int = 1280, height: int = 1100) -> None:
    html = re.sub(r"<script\b[^>]*>[\s\S]*?</script>", "", html, flags=re.I)
    html = html.replace('href="/static/', 'href="http://127.0.0.1:5000/static/')
    tmp = tempfile.NamedTemporaryFile(
        delete=False, suffix=".html", prefix="ibp_", encoding="utf-8", mode="w"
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


def inject_progress(html: str, *, pct: int, label: str, filename: str, size_label: str) -> str:
    html = html.replace(
        'class="collapse mb-3" id="panelUpload"',
        'class="collapse mb-3 show" id="panelUpload"',
    )
    html = html.replace(
        'id="upProgressWrap" class="d-none mb-2"',
        'id="upProgressWrap" class="mb-2"',
    )
    html = html.replace(
        'id="upProgressLabel">جاري الرفع…',
        f'id="upProgressLabel">{label}',
    )
    html = html.replace(
        'id="upProgressPct" dir="ltr">0%',
        f'id="upProgressPct" dir="ltr">{pct}%',
    )
    html = html.replace(
        'id="upProgressBar" class="progress-bar progress-bar-striped progress-bar-animated" role="progressbar" style="width:0%"',
        f'id="upProgressBar" class="progress-bar progress-bar-striped progress-bar-animated" role="progressbar" style="width:{pct}%"',
    )
    html = html.replace(
        'id="dropName" class="ilib-drop-name text-muted mt-1">لم يُختر ملف بعد',
        f'id="dropName" class="ilib-drop-name text-muted mt-1">{filename} — {size_label}',
    )
    return html


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")

    from app import app
    from backend.core.auth_constants import SESSION_KEY, SESSION_USER

    os.makedirs(OUT, exist_ok=True)
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    with client.session_transaction() as s:
        s[SESSION_KEY] = True
        s[SESSION_USER] = "ABDULJAWAD ASHOUR"
        s["username"] = "ABDULJAWAD ASHOUR"
        s["user_role"] = "instructor"
        s["role"] = "instructor"
        s["instructor_id"] = 1
        s["active_mode"] = "instructor"

    page = client.get("/instructor_library")
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    # تأكد من وجود منطق التقدّم اللحظي في الصفحة
    assert "visibleLoaded" in html or "phase: 'init'" in html or 'phase: "init"' in html or "تهيئة الرفع" in html
    assert "onUploadProgress" in html
    print("UI_MARKERS_OK")

    fname = "Machine Elements in Mechanical Design Robert L. Mott 6TH.pdf"
    size_label = "34.5 MB"

    # لقطة 1: مرحلة التهيئة (بدل علوق 0%)
    h1 = inject_progress(
        html,
        pct=2,
        label="تهيئة الرفع على الخادم…",
        filename=fname,
        size_label=size_label,
    )
    p1 = os.path.join(OUT, "01_init_phase.png")
    shot(h1, p1)
    print("SHOT1", p1)

    # لقطة 2: تقدّم بايت مبكّر قبل اكتمال أول قطعة (المشكلة السابقة كانت 0% هنا)
    h2 = inject_progress(
        html,
        pct=7,
        label="متوازي ×3 — قطعة 0/18 — 2.4 MB / 34.5 MB",
        filename=fname,
        size_label=size_label,
    )
    p2 = os.path.join(OUT, "02_byte_progress_early.png")
    shot(h2, p2)
    print("SHOT2", p2)

    # لقطة 3: منتصف الرفع
    h3 = inject_progress(
        html,
        pct=48,
        label="متوازي ×3 — قطعة 8/18 — 16.6 MB / 34.5 MB",
        filename=fname,
        size_label=size_label,
    )
    p3 = os.path.join(OUT, "03_byte_progress_mid.png")
    shot(h3, p3)
    print("SHOT3", p3)

    # لقطة 4: تجميع
    h4 = inject_progress(
        html,
        pct=99,
        label="تجميع الملف على الخادم…",
        filename=fname,
        size_label=size_label,
    )
    p4 = os.path.join(OUT, "04_assemble_phase.png")
    shot(h4, p4)
    print("SHOT4", p4)

    # تحقق init سريع (لا ينتظر التنظيف)
    import time

    t0 = time.perf_counter()
    init = client.post(
        "/course_pages/library/upload/init",
        json={"filename": fname, "size": 36175872},
    )
    elapsed = time.perf_counter() - t0
    ij = init.get_json() or {}
    print("INIT_MS", round(elapsed * 1000, 1), ij)
    assert init.status_code == 200 and ij.get("upload_id"), ij
    assert elapsed < 1.5, f"init too slow: {elapsed}s"
    print("OK")


if __name__ == "__main__":
    main()
