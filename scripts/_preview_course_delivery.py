# -*- coding: utf-8 -*-
"""معاينة وتحقق لتقرير مقرر دراسي."""
from __future__ import annotations

import html
import os
import sys
from pathlib import Path


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")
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

    page = client.get("/course_delivery_page")
    page_html = page.get_data(as_text=True)
    checks = {
        "title": "تقرير مقرر دراسي" in page_html,
        "wide": "container-1400" in page_html,
        "kpi": "cdStatOverall" in page_html,
        "meta": "cdMetaBar" in page_html,
        "sticky": "cd-sticky-actions" in page_html,
        "progress": "cdOverallBar" in page_html,
    }
    print("PAGE", page.status_code, checks)
    assert page.status_code == 200
    assert all(checks.values()), checks

    with get_connection() as conn:
        cur = conn.cursor()
        row = cur.execute(
            """
            SELECT teaching_group_id, course_name, semester, phase, status, overall_pct
            FROM course_delivery_reports
            ORDER BY id DESC LIMIT 1
            """
        ).fetchone()
    if not row:
        print("NO_REPORT")
        return
    tgid = row["teaching_group_id"] if hasattr(row, "keys") else row[0]
    course = row["course_name"] if hasattr(row, "keys") else row[1]
    sem_db = row["semester"] if hasattr(row, "keys") else row[2]
    phase = row["phase"] if hasattr(row, "keys") else row[3]
    print("PICK", tgid, course, sem_db, phase)

    api = client.get(
        f"/course_delivery/report?teaching_group_id={tgid}&phase={phase}"
    ).get_json() or {}
    rep = api.get("report") or {}
    bl = api.get("baseline") or {}
    print(
        "API",
        {
            "semester": api.get("semester"),
            "status": rep.get("status"),
            "overall": rep.get("overall_pct"),
            "items": len(rep.get("items") or []),
            "bl_topics": len(bl.get("topics") or []),
            "bl_status": bl.get("status"),
            "partial_min": api.get("partial_min_pct"),
            "final_min": api.get("final_min_pct"),
            "incomplete_thr": api.get("incomplete_threshold"),
        },
    )
    assert api.get("semester") == sem_db, (api.get("semester"), sem_db)
    assert len(rep.get("items") or []) > 0, "expected report items for group semester"
    assert rep.get("overall_pct") is not None
    assert float(api.get("partial_min_pct") or 0) == 40.0, api.get("partial_min_pct")
    assert float(api.get("final_min_pct") if api.get("final_min_pct") is not None else -1) == 0.0, api.get(
        "final_min_pct"
    )
    assert float(api.get("incomplete_threshold") or 0) == 100.0, api.get("incomplete_threshold")

    page_tg = client.get(f"/course_delivery_page?teaching_group_id={tgid}&phase={phase}")
    ph = page_tg.get_data(as_text=True)
    assert "جميع" in ph or "100%" in ph
    assert "بدون حد" in ph or "دون حد" in ph or "بلا حد" in ph or "40" in ph

    gate = client.get(
        f"/course_delivery/gate_status?teaching_group_id={tgid}&phase={phase}"
    ).get_json() or {}
    print("GATE", {k: gate.get(k) for k in ("unlocked", "reason", "status") if k in gate or True})

    quality = client.get(f"/academic_quality/course_reports/{tgid}")
    qhtml = quality.get_data(as_text=True)
    print("QUALITY", quality.status_code, "len", len(qhtml))
    assert quality.status_code == 200
    assert course[:8] in qhtml or "تقرير" in qhtml

    titles = {
        int(t.get("id")): t.get("topic_title")
        for t in (bl.get("topics") or [])
        if t.get("id") is not None
    }
    rows = []
    for it in rep.get("items") or []:
        tid = int(it.get("topic_id") or 0)
        pct = it.get("completion_pct")
        title = titles.get(tid) or it.get("topic_title") or f"#{tid}"
        rows.append(
            "<tr>"
            f"<td>{html.escape(str(title))}</td>"
            f"<td class='text-center' dir='ltr'><strong>{html.escape(str(pct if pct is not None else '—'))}</strong></td>"
            f"<td>{html.escape(str(it.get('incomplete_reason') or '—'))}</td>"
            "</tr>"
        )

    kpi = f"""
    <div class="row g-2 mb-3">
      <div class="col"><div class="border rounded p-2 text-center small bg-light"><span class="text-muted d-block">نسبة الإنجاز</span><strong>{html.escape(str(rep.get('overall_pct')))}%</strong></div></div>
      <div class="col"><div class="border rounded p-2 text-center small"><span class="text-muted d-block">الحالة</span><strong>{html.escape(str(rep.get('status') or ''))}</strong></div></div>
      <div class="col"><div class="border rounded p-2 text-center small"><span class="text-muted d-block">المفردات</span><strong>{len(rep.get('items') or [])}</strong></div></div>
      <div class="col"><div class="border rounded p-2 text-center small"><span class="text-muted d-block">الفصل</span><strong>{html.escape(str(api.get('semester') or ''))}</strong></div></div>
    </div>
    """

    out = Path("/app/frontend/static/_preview/course_delivery_preview.html")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        "<!doctype html><html lang=ar dir=rtl><head><meta charset=utf-8>"
        f"<title>معاينة تقرير مقرر — {html.escape(str(course))}</title>"
        '<link href="/static/vendor/bootstrap/bootstrap.rtl.min.css" rel="stylesheet">'
        "<style>body{padding:16px}.wrap{max-height:65vh;overflow:auto}"
        "thead th{position:sticky;top:0;background:#f8f9fa}</style></head><body>"
        f"<h1>معاينة تقرير مقرر دراسي</h1>"
        f"<p class='text-muted'>{html.escape(str(course))} · مجموعة #{tgid} · {html.escape(str(phase))} · "
        f"<a href='/course_delivery_page?teaching_group_id={tgid}&phase={phase}'>افتح الصفحة</a> · "
        f"<a href='/academic_quality/course_reports/{tgid}'>معاينة الطباعة</a></p>"
        f"{kpi}"
        '<div class="wrap table-responsive"><table class="table table-sm table-hover">'
        "<thead><tr><th>المفرد</th><th>نسبة %</th><th>السبب</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></div></body></html>",
        encoding="utf-8",
    )
    print("PREVIEW /static/_preview/course_delivery_preview.html")


if __name__ == "__main__":
    main()
