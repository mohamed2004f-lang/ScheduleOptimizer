# -*- coding: utf-8 -*-
"""معاينة وتحقق لأرشيف إغلاق الفصل."""
from __future__ import annotations

import os
import sys
from pathlib import Path


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")
    from app import app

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
    checks = {
        "ok": page.status_code == 200,
        "wide": "container-1400" in html,
        "title": "أرشيف إغلاق الفصل" in html and "page-title" in html,
        "meta": 'id="tcMetaBar"' in html,
        "kpi": 'id="tcKpi"' in html,
        "stages": 'id="tcStagesBody"' in html,
        "recent": 'id="tcRecentBody"' in html,
        "build": 'id="tcBuildArchive"' in html,
        "ops_link": "/term_ops" in html,
        "archive_link": "/academic_quality/archive" in html,
        "picker": "tcTermPicker" in html,
        "html2canvas": "html2canvas" in html,
        "capture_root": 'id="tcCaptureRoot"' in html,
        "shot_hint": "لقطة شاشة" in html,
    }
    print("PAGE", page.status_code, checks)
    assert all(checks.values()), checks

    st = client.get("/academic_quality/term_closure/status")
    sj = st.get_json(silent=True) or {}
    api = {
        "status_ok": st.status_code == 200 and sj.get("status") == "ok",
        "board": isinstance(sj.get("stage_board"), list) and len(sj.get("stage_board") or []) >= 4,
        "keys": all(
            k in sj
            for k in (
                "semester",
                "scope_key",
                "operational_complete",
                "archive_url",
                "grades_policy",
                "stages_closed",
                "stages_required",
                "recent_archives",
            )
        ),
        "recent_list": isinstance(sj.get("recent_archives"), list),
    }
    print(
        "API",
        {
            "semester": sj.get("semester"),
            "scope": sj.get("department_label"),
            "stages": f"{sj.get('stages_closed')}/{sj.get('stages_required')}",
            "complete": sj.get("operational_complete"),
            "archive": sj.get("archive_filename") or None,
            "recent_n": len(sj.get("recent_archives") or []),
            **api,
        },
    )
    assert api["status_ok"] and api["board"] and api["keys"] and api["recent_list"]

    if sj.get("archive_url"):
        dl = client.get(sj["archive_url"])
        print("ARCHIVE_GET", dl.status_code, dl.headers.get("Content-Type", "")[:40])
        assert dl.status_code == 200

    out = Path("/tmp/term_closure_preview.html")
    out.write_text(
        "<!doctype html><html lang=ar dir=rtl><meta charset=utf-8>"
        "<title>معاينة أرشيف إغلاق الفصل</title>"
        f"<h1>{sj.get('semester') or '—'}</h1>"
        f"<p>مراحل: {sj.get('stages_closed')}/{sj.get('stages_required')} · "
        f"مكتمل={sj.get('operational_complete')} · أرشيفات={len(sj.get('recent_archives') or [])}</p>"
        '<p><a href="/academic_quality/term_closure">افتح الصفحة</a></p>',
        encoding="utf-8",
    )
    print("WROTE", out)
    print("OK")


if __name__ == "__main__":
    main()
