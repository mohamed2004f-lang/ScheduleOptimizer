# -*- coding: utf-8 -*-
"""معاينة بصرية: رفع متوازي + واجهة مكتبي بعد اكتمال Shigley."""
from __future__ import annotations

import math
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from io import BytesIO

from werkzeug.datastructures import FileStorage

OUT = "/tmp/library_upload_parallel_preview"
PDF = "/tmp/shigley10.pdf"


def shot(html: str, png: str, width: int = 1280, height: int = 1500) -> None:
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
    assert os.path.isfile(PDF), PDF
    raw = open(PDF, "rb").read()
    chunk = 2 * 1024 * 1024
    total = math.ceil(len(raw) / chunk)
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()

    def sess(c):
        with c.session_transaction() as s:
            s[SESSION_KEY] = True
            s[SESSION_USER] = "ABDULJAWAD ASHOUR"
            s["username"] = "ABDULJAWAD ASHOUR"
            s["user_role"] = "instructor"
            s["role"] = "instructor"
            s["instructor_id"] = 1
            s["active_mode"] = "instructor"

    sess(client)
    page = client.get("/instructor_library")
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "متوازي" in html or "uploadFileChunked" in html
    assert "رفع متوازي" in html

    # لقطة 1: لوحة الرفع مفتوحة مع شريط تقدّم وهمي عند ~58% لإظهار النص الجديد
    inject_open = """
    <style>#panelUpload{display:block!important;height:auto!important}</style>
    <script></script>
    """
    fake_progress = """
    <div id="__fakeprog">
    <script>
    </script>
    </div>
    """
    # حقن حالة التقدم داخل البطاقة عبر استبدال wrap المخفي
    html_mid = html.replace(
        'id="upProgressWrap" class="d-none mb-2"',
        'id="upProgressWrap" class="mb-2"',
    ).replace(
        'id="upProgressLabel">جاري الرفع…',
        'id="upProgressLabel">متوازي ×3 — قطعة 7/12 — 13.8 MB / 23.9 MB',
    ).replace(
        'id="upProgressPct" dir="ltr">0%',
        'id="upProgressPct" dir="ltr">58%',
    ).replace(
        'id="upProgressBar" class="progress-bar progress-bar-striped progress-bar-animated" role="progressbar" style="width:0%"',
        'id="upProgressBar" class="progress-bar progress-bar-striped progress-bar-animated" role="progressbar" style="width:58%"',
    ).replace(
        'class="collapse mb-3" id="panelUpload"',
        'class="collapse mb-3 show" id="panelUpload"',
    ).replace(
        'id="dropName" class="ilib-drop-name text-muted mt-1">لم يُختر ملف بعد',
        'id="dropName" class="ilib-drop-name text-muted mt-1">Shigleys_10th-Mechanical_Engineering_Design.pdf — 23.9 MB',
    )
    shot(html_mid, os.path.join(OUT, "01_parallel_progress_ui.png"))
    print("SHOT1", os.path.join(OUT, "01_parallel_progress_ui.png"))

    # رفع متوازي فعلي
    t0 = time.perf_counter()
    init = client.post(
        "/course_pages/library/upload/init",
        json={"filename": "Shigleys_parallel_opt.pdf", "size": len(raw)},
    )
    ij = init.get_json() or {}
    assert init.status_code == 200 and ij.get("parallelism") == 3, ij
    uid = ij["upload_id"]
    parallelism = int(ij["parallelism"])

    def one(i: int):
        tc = app.test_client()
        sess(tc)
        part = raw[i * chunk : (i + 1) * chunk]
        fs = FileStorage(
            stream=BytesIO(part),
            filename=f"c{i}.bin",
            content_type="application/octet-stream",
        )
        r = tc.post(
            "/course_pages/library/upload/chunk",
            data={
                "upload_id": uid,
                "index": str(i),
                "total_chunks": str(total),
                "chunk": fs,
            },
            content_type="multipart/form-data",
        )
        return i, r.status_code, r.get_json()

    with ThreadPoolExecutor(max_workers=parallelism) as ex:
        futs = [ex.submit(one, i) for i in range(total)]
        for fut in as_completed(futs):
            i, st, j = fut.result()
            assert st == 200, (i, j)

    done = client.post(
        "/course_pages/library/upload/complete",
        json={
            "upload_id": uid,
            "filename": "Shigleys_parallel_opt.pdf",
            "size": len(raw),
            "total_chunks": total,
            "title": "Shigley 10th — رفع متوازي",
            "file_type": "reference",
            "folder": "تصميم آلات 2",
            "tags": ["مرجع 1", "متوازي"],
        },
    )
    dj = done.get_json() or {}
    elapsed = time.perf_counter() - t0
    print(
        "UPLOAD",
        done.status_code,
        dj,
        "sec",
        round(elapsed, 3),
        "parallelism",
        parallelism,
    )
    assert done.status_code == 200 and dj.get("id"), dj
    fid = int(dj["id"])

    lst = client.get("/course_pages/library?view=active&q=متوازي")
    items = (lst.get_json() or {}).get("items") or []
    hit = next((x for x in items if int(x.get("id") or 0) == fid), None)
    assert hit and int(hit.get("file_size") or 0) == len(raw), hit

    # لقطة 2: القائمة بعد الرفع
    page2 = client.get("/instructor_library")
    html2 = page2.get_data(as_text=True)
    row = (
        f'<div class="list-group-item list-group-item-action">'
        f'<div class="fw-semibold">#{fid} — {hit.get("title")}</div>'
        f'<div class="small text-muted">{hit.get("folder")} · مرجع · '
        f'{round(int(hit.get("file_size") or 0)/1024/1024,1)} MB · وسوم: مرجع 1، متوازي</div>'
        f'</div>'
    )
    html2 = html2.replace(
        'id="libList"',
        f'id="libList">{row}<div style="display:none"',
        1,
    ) if 'id="libList"' in html2 else (html2 + row)
    shot(html2, os.path.join(OUT, "02_library_after_parallel.png"))
    print("SHOT2", os.path.join(OUT, "02_library_after_parallel.png"))
    print("OK", {"id": fid, "sec": round(elapsed, 3), "parallelism": parallelism})


if __name__ == "__main__":
    main()
