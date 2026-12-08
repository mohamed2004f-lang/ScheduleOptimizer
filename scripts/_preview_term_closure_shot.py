# -*- coding: utf-8 -*-
"""معاينة شاملة: لقطة إجبارية + بناء أرشيف + قيد في أرشيف الجودة."""
from __future__ import annotations

import os
import sys
import zipfile
from pathlib import Path


TINY_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
    "0000000c49444154789c63f80f00000101000518d84e0000000049454e44ae426082"
)


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")
    import base64

    from app import app
    from backend.services.utilities import get_connection

    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["user"] = "admin-mohamed"
        sess["username"] = "admin-mohamed"
        sess["user_role"] = "system_admin"
        sess["logged_in"] = True
        sess["authenticated"] = True

    page = client.get("/academic_quality/term_closure")
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "html2canvas" in html and "tcCaptureRoot" in html
    assert "لقطة شاشة" in html

    # vendor file present
    vendor = Path("/app/frontend/static/vendor/html2canvas/html2canvas.min.js")
    assert vendor.is_file() and vendor.stat().st_size > 1000, vendor

    st = client.get("/academic_quality/term_closure/status").get_json() or {}
    sem = st.get("semester") or "خريف-معاينة-لقطة"
    print("SEM", sem, "complete", st.get("operational_complete"), "stages", st.get("stages_closed"))

    # رفض البناء بلا لقطة عندما المراحل مكتملة — أو محاكاة مسار كامل بفصل اختبار
    import uuid
    test_sem = "خريف-معاينة-لقطة-" + uuid.uuid4().hex[:8]
    b64 = "data:image/png;base64," + base64.b64encode(TINY_PNG).decode("ascii")

    # أغلق المراحل عبر API (آخر مرحلة مع لقطة)
    for stage in ("registrations", "schedule", "exams"):
        r = client.post(
            "/academic_quality/term_closure/close_stage",
            json={"semester": test_sem, "stage": stage},
        )
        j = r.get_json(silent=True) or {}
        print("CLOSE", stage, r.status_code, j.get("message") or "ok")
        assert r.status_code == 200, j

    # surveys بدون لقطة يجب أن يفشل لأن البناء سيحصل
    bad = client.post(
        "/academic_quality/term_closure/close_stage",
        json={"semester": test_sem, "stage": "surveys"},
    )
    bj = bad.get_json(silent=True) or {}
    print("CLOSE_SURVEYS_NO_SHOT", bad.status_code, (bj.get("message") or "")[:60])
    assert bad.status_code == 400
    assert "لقطة" in (bj.get("message") or "")

    # مع لقطة
    good = client.post(
        "/academic_quality/term_closure/close_stage",
        json={
            "semester": test_sem,
            "stage": "surveys",
            "screenshot_png_b64": b64,
        },
    )
    gj = good.get_json(silent=True) or {}
    print(
        "CLOSE_SURVEYS_SHOT",
        good.status_code,
        {
            "archive": gj.get("archive_filename"),
            "qa": gj.get("quality_archive"),
            "complete": gj.get("operational_complete"),
        },
    )
    assert good.status_code == 200, gj
    assert gj.get("archive_filename")
    assert gj.get("quality_archive") and gj["quality_archive"].get("screenshot_item")

    from backend.services.term_closure import term_archive_dir

    zpath = os.path.join(term_archive_dir(), gj["archive_filename"])
    assert os.path.isfile(zpath)
    with zipfile.ZipFile(zpath, "r") as zf:
        names = zf.namelist()
        assert "closure_board.png" in names
        assert "meta.json" in names
        png = zf.read("closure_board.png")
        assert png.startswith(b"\x89PNG")

    # أرشيف الكلية (نطاق كلي) يجب أن يحتوي السجل
    shot_id = gj["quality_archive"]["screenshot_item"]["id"]
    with get_connection() as conn:
        cur = conn.cursor()
        row = cur.execute(
            """
            SELECT id, title_ar, tags, cabinet_code, semester, is_active
            FROM college_archive_items WHERE id = ?
            """,
            (int(shot_id),),
        ).fetchone()
    assert row, "college archive item missing"
    print("COLLEGE_ITEM", dict(row) if hasattr(row, "keys") else row)

    # صفحة أرشيف القسم / الكلية تحمل
    dept = client.get("/academic_quality/archive")
    college = client.get("/academic_quality/college-archive")
    print("ARCHIVE_PAGES", dept.status_code, college.status_code)
    assert dept.status_code in (200, 302, 403)  # قد يختلف حسب الدور
    assert college.status_code == 200

    # إعادة بناء تتطلب لقطة أيضاً
    reb = client.post(
        "/academic_quality/term_closure/build_archive",
        json={"semester": test_sem},
    )
    print("REBUILD_NO_SHOT", reb.status_code, ((reb.get_json(silent=True) or {}).get("message") or "")[:60])
    assert reb.status_code == 400

    reb2 = client.post(
        "/academic_quality/term_closure/build_archive",
        json={"semester": test_sem, "screenshot_png_b64": b64},
    )
    r2 = reb2.get_json(silent=True) or {}
    print("REBUILD_OK", reb2.status_code, bool(r2.get("archive_filename")), bool(r2.get("quality_archive")))
    assert reb2.status_code == 200 and r2.get("quality_archive")

    print("OK")


if __name__ == "__main__":
    main()
