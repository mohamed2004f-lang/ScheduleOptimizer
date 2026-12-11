# -*- coding: utf-8 -*-
"""تحقق حي: رفع مجزّأ لملف Shigley (~24MB) عبر init/chunk/complete."""
from __future__ import annotations

import math
import os
import sys
from io import BytesIO

from werkzeug.datastructures import FileStorage


PDF_CANDIDATES = (
    "/tmp/shigley10.pdf",
    "/app/backend/uploads/instructor_library/.preview_shigley10.pdf",
)
CHUNK = 2 * 1024 * 1024


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")

    from app import app
    from backend.core.auth_constants import SESSION_KEY, SESSION_USER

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
    assert page.status_code == 200
    assert "upload/init" in html or "uploadFileChunked" in html or "رفع مجزّأ" in html or "قطعة" in html
    print("UI_CHUNKED", "uploadFileChunked" in html or "/library/upload/init" in html)

    fname = "Shigleys_10th-Mechanical_Engineering_Design.pdf"
    init = client.post(
        "/course_pages/library/upload/init",
        json={"filename": fname, "size": len(raw)},
        content_type="application/json",
    )
    ij = init.get_json(silent=True) or {}
    print("INIT", init.status_code, ij)
    assert init.status_code == 200 and ij.get("upload_id"), ij
    upload_id = ij["upload_id"]
    chunk_size = int(ij.get("chunk_size") or CHUNK)
    total_chunks = int(ij.get("total_chunks") or math.ceil(len(raw) / chunk_size))

    for i in range(total_chunks):
        start = i * chunk_size
        end = min(len(raw), start + chunk_size)
        part = raw[start:end]
        fs = FileStorage(
            stream=BytesIO(part),
            filename=f"chunk-{i}.bin",
            content_type="application/octet-stream",
        )
        ch = client.post(
            "/course_pages/library/upload/chunk",
            data={
                "upload_id": upload_id,
                "index": str(i),
                "total_chunks": str(total_chunks),
                "chunk": fs,
            },
            content_type="multipart/form-data",
        )
        cj = ch.get_json(silent=True) or {}
        if ch.status_code != 200:
            print("CHUNK_FAIL", i, ch.status_code, cj)
            raise SystemExit(2)
        pct = round(100.0 * end / len(raw), 1)
        print(f"CHUNK {i + 1}/{total_chunks} ok bytes={len(part)} progress={pct}%")

    done = client.post(
        "/course_pages/library/upload/complete",
        json={
            "upload_id": upload_id,
            "filename": fname,
            "size": len(raw),
            "total_chunks": total_chunks,
            "title": "Shigley's Mechanical Engineering Design 10th (chunked)",
            "file_type": "reference",
            "folder": "تصميم آلات 2",
            "tags": ["مرجع 1", "chunked"],
        },
        content_type="application/json",
    )
    dj = done.get_json(silent=True) or {}
    print("COMPLETE", done.status_code, dj)
    assert done.status_code == 200 and dj.get("id"), dj
    assert int(dj.get("file_size") or 0) == len(raw)

    fid = int(dj["id"])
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
        },
    )
    assert hit and int(hit.get("file_size") or 0) == len(raw)
    print("OK chunked upload id=", fid)


if __name__ == "__main__":
    main()
