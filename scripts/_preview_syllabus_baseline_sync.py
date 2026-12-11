# -*- coding: utf-8 -*-
"""إصلاح حي + معاينة: مزامنة مفردات تصميم الآلات II إلى قائمة التسليم."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile

OUT = "/tmp/syllabus_baseline_sync_preview"


def shot(html: str, png: str, width: int = 1400, height: int = 1600) -> None:
    html = re.sub(r"<script\b[^>]*>[\s\S]*?</script>", "", html, flags=re.I)
    html = html.replace('href="/static/', 'href="http://127.0.0.1:5000/static/')
    tmp = tempfile.NamedTemporaryFile(
        delete=False, suffix=".html", prefix="sbs_", encoding="utf-8", mode="w"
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
    from backend.services.course_delivery import get_active_baseline
    from backend.services.course_pages import _sync_topics_baseline, _json_list, ensure_course_pages_schema
    from backend.services.utilities import get_connection

    os.makedirs(OUT, exist_ok=True)
    cn = "تصميم الآلات II"

    with get_connection() as conn:
        ensure_course_pages_schema(conn)
        cur = conn.cursor()
        cur.execute(
            "SELECT topics_json, topics_status FROM course_catalog_pages WHERE course_name = ?",
            (cn,),
        )
        row = cur.fetchone()
        assert row, "catalog missing"
        d = dict(row)
        assert (d.get("topics_status") or "") == "locked"
        topics = _json_list(d.get("topics_json"))
        print("BEFORE", {"topics_n": len(topics), "baseline": bool(get_active_baseline(conn, cn))})
        bid = _sync_topics_baseline(conn, cn, topics, 2)
        conn.commit()
        bl = get_active_baseline(conn, cn)
        print(
            "AFTER_SYNC",
            {
                "baseline_id": bid,
                "active_id": (bl or {}).get("id"),
                "status": (bl or {}).get("status"),
                "topics_n": len((bl or {}).get("topics") or []),
            },
        )
        assert bl and len(bl.get("topics") or []) >= 10, bl

    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    with client.session_transaction() as s:
        s[SESSION_KEY] = True
        s[SESSION_USER] = "ADMIN-MECH-ENG"
        s["username"] = "ADMIN-MECH-ENG"
        s["user_role"] = "head_of_department"
        s["role"] = "head_of_department"
        s["instructor_id"] = 2
        s["active_mode"] = "instructor"

    # API baseline
    r = client.get("/course_delivery/baseline?course_name=" + cn)
    j = r.get_json(silent=True) or {}
    print("API_BASELINE", r.status_code, {
        "id": (j.get("baseline") or {}).get("id"),
        "status": (j.get("baseline") or {}).get("status"),
        "topics_n": len((j.get("baseline") or {}).get("topics") or []),
    })
    assert r.status_code == 200 and (j.get("baseline") or {}).get("topics")

    # Page render
    page = client.get("/course_delivery_page?teaching_group_id=29")
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "قائمة مفردات المقرر" in html
    print("PAGE_OK", page.status_code)

    # inject baseline topics into static preview (list loaded via JS)
    topics = (j.get("baseline") or {}).get("topics") or []
    rows = "".join(
        f'<div class="input-group input-group-sm mb-1"><span class="input-group-text">{i+1}</span>'
        f'<input class="form-control" disabled value="{(t.get("topic_title") or "").replace(chr(34), "&quot;")}">'
        f"</div>"
        for i, t in enumerate(topics)
    )
    html2 = html.replace(
        'id="baselineStatus"',
        f'id="baselineStatus">حالة قائمة المفردات: معتمدة (من صفحة المقرر / رئيس القسم) — إصدار {(j.get("baseline") or {}).get("version") or 1}</p><p style="display:none" id="x',
        1,
    )
    html2 = html2.replace('id="topicsEditor"', f'id="topicsEditor">{rows}<div style="display:none" id="te', 1)
    html2 = html2.replace(
        'id="baselineEditBtns"',
        'id="baselineEditBtns" class="d-none"',
        1,
    )
    html2 = html2.replace(
        'id="baselineHint"',
        'id="baselineHint">المفردات مثبتة من صفحة المقرر — عدّلها من هناك إن لزم (رئيس القسم بعد القفل).</p><p style="display:none" id="h',
        1,
    )
    # show main panel
    html2 = html2.replace('id="mainPanel" class="d-none"', 'id="mainPanel"')
    html2 = html2.replace('id="loadMsg"', 'id="loadMsg" class="d-none"')
    p1 = os.path.join(OUT, "01_delivery_topics_synced.png")
    shot(html2, p1)
    print("SHOT", p1)
    print("OK")


if __name__ == "__main__":
    main()
