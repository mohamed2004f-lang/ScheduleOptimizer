# -*- coding: utf-8 -*-
"""معاينة حية: رفع مرجع Shigley (~24MB) إلى مكتبي والتحقق بصرياً."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from io import BytesIO

from werkzeug.datastructures import FileStorage


OUT = "/tmp/library_upload_shigley_preview"
PDF_CANDIDATES = (
    "/tmp/shigley10.pdf",
    "/app/backend/uploads/instructor_library/.preview_shigley10.pdf",
)


def shot(html: str, png: str, width: int = 1280, height: int = 1400) -> None:
    html = re.sub(r"<script\b[^>]*>[\s\S]*?</script>", "", html, flags=re.I)
    html = html.replace('href="/static/', 'href="http://127.0.0.1:5000/static/')
    tmp = tempfile.NamedTemporaryFile(
        delete=False, suffix=".html", prefix="ilup_", encoding="utf-8", mode="w"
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
    pdf_path = next((p for p in PDF_CANDIDATES if os.path.isfile(p)), None)
    assert pdf_path, f"missing pdf; tried {PDF_CANDIDATES}"
    raw = open(pdf_path, "rb").read()
    print("PDF", pdf_path, "bytes", len(raw), "mb", round(len(raw) / (1024 * 1024), 2))

    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    with client.session_transaction() as sess:
        sess[SESSION_KEY] = True
        sess[SESSION_USER] = "ABDULJAWAD ASHOUR"
        sess["username"] = "ABDULJAWAD ASHOUR"
        sess["user_role"] = "instructor"
        sess["role"] = "instructor"
        sess["instructor_id"] = 1
        sess["active_mode"] = "instructor"

    page = client.get("/instructor_library")
    html = page.get_data(as_text=True)
    ui = {
        "status": page.status_code == 200,
        "progress": 'id="upProgressWrap"' in html,
        "accept": "application/pdf" in html or ".pdf" in html,
        "limit_hint": "100MB" in html,
    }
    print("UI", ui)
    assert all(ui.values()), ui
    shot(html, os.path.join(OUT, "01_library_upload_ui.png"))

    fs = FileStorage(
        stream=BytesIO(raw),
        filename="Shigleys_10th-Mechanical_Engineering_Design.pdf",
        content_type="application/pdf",
    )
    up = client.post(
        "/course_pages/library/upload",
        data={
            "title": "Shigley's Mechanical Engineering Design 10th",
            "file_type": "reference",
            "folder": "ME405",
            "tags": '["مرجع","تصميم آلات"]',
            "file": fs,
        },
        content_type="multipart/form-data",
    )
    uj = up.get_json(silent=True) or {}
    print("UPLOAD", up.status_code, uj)
    assert up.status_code == 200 and uj.get("id"), uj
    fid = int(uj["id"])

    lst = client.get("/course_pages/library?view=active&q=Shigley")
    lj = lst.get_json(silent=True) or {}
    items = lj.get("items") or []
    hit = next((x for x in items if int(x.get("id") or 0) == fid), None)
    print(
        "LIST_HIT",
        {
            "found": bool(hit),
            "size": (hit or {}).get("file_size"),
            "folder": (hit or {}).get("folder"),
            "download": bool((hit or {}).get("download_url")),
        },
    )
    assert hit and int(hit.get("file_size") or 0) == len(raw)

    # حقن صف مرئي في HTML للقطة (لأن القائمة تُحمَّل بـ JS)
    inject = (
        '<div class="list-group-item"><strong>'
        + (hit.get("title") or "")
        + f'</strong><div class="small">#{fid} · مرجع · ME405 · '
        + f'{round(len(raw)/(1024*1024),1)} MB · نشط</div></div>'
    )
    html2 = html.replace('id="libList"', 'id="libList"')
    html2 = html2.replace(
        '<div id="libList" class="list-group list-group-flush"></div>',
        f'<div id="libList" class="list-group list-group-flush">{inject}</div>',
    )
    shot(html2, os.path.join(OUT, "02_library_after_upload.png"))
    print("LIBRARY_UPLOAD_SHIGLEY_OK", fid)


if __name__ == "__main__":
    main()
