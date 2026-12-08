# -*- coding: utf-8 -*-
"""معاينة وتحقق: خطة البرنامج + لائحة المسار."""
from __future__ import annotations

import html
import os
import sys
from pathlib import Path


def _row_get(row, key, idx=0):
    if hasattr(row, "keys"):
        return row[key]
    return row[idx]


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

    page = client.get("/college_catalog_page")
    page_html = page.get_data(as_text=True)
    checks = {
        "title_clean": "كتالوج الأقسام والخطط" in page_html and "المرحلة 1" not in page_html,
        "plan_search": "pcSearchText" in page_html,
        "plan_kpi": "data-pc-scope-filter" in page_html,
        "pathway_compare": "pathwayComparePanel" in page_html,
        "pathway_mode": "pathwayModeBanner" in page_html,
        "jump_plan": "btnJumpToPlanTab" in page_html,
        "refresh_compare": "btnPathwayRefreshCompare" in page_html,
    }
    print("PAGE", page.status_code, checks)
    assert page.status_code == 200
    assert all(checks.values()), checks

    with get_connection() as conn:
        cur = conn.cursor()
        prog = cur.execute(
            """
            SELECT p.id, p.code, p.name_ar, p.department_id
            FROM programs p
            WHERE COALESCE(p.is_active, 1) = 1
              AND COALESCE(p.track_group, '') = ''
              AND UPPER(COALESCE(p.code, '')) = 'MECH'
            LIMIT 1
            """
        ).fetchone()
    if not prog:
        print("NO_MECH")
        return
    pid = _row_get(prog, "id", 0)
    code = _row_get(prog, "code", 1)
    name = _row_get(prog, "name_ar", 2)
    dept_id = _row_get(prog, "department_id", 3)
    print("PROG", pid, code, name, "dept", dept_id)

    courses = (
        client.get(f"/college/catalog/program_courses?program_id={pid}").get_json() or {}
    ).get("items") or []
    summary = (
        client.get(
            f"/college/catalog/program_courses/classification_summary?program_id={pid}"
        ).get_json()
        or {}
    )
    pathway = (
        client.get(
            f"/college/catalog/pathway_regulations?department_id={dept_id}"
        ).get_json()
        or {}
    )
    meta = client.get("/college/catalog/pathway_meta").get_json() or {}

    print("COURSES", len(courses), "plan_units", summary.get("plan_units_total"))
    print(
        "SUMMARY_OK",
        {
            "gen_ok": summary.get("college_general_units_ok"),
            "plan_vs_grad": summary.get("plan_units_vs_graduation_ok"),
            "reg_grad": summary.get("regulation_graduation_units"),
            "units_in_sync": summary.get("units_in_sync"),
        },
    )
    print(
        "PATHWAY",
        {
            "dept": pathway.get("department_id"),
            "college_items": len(pathway.get("college_items") or []),
            "dept_items": len(pathway.get("items") or []),
            "mode": meta.get("operating_mode"),
        },
    )
    assert courses
    assert pathway.get("college_items")
    assert pathway.get("items")
    assert summary.get("college_general_units_ok") is True
    assert summary.get("plan_units_vs_graduation_ok") is True

    by_level = {}
    for it in courses:
        by_level.setdefault(int(it.get("level_no") or 0), []).append(it)
    course_rows = []
    for lv in sorted(by_level):
        rows_lv = by_level[lv]
        units_sum = sum(int(x.get("display_units") or 0) for x in rows_lv)
        course_rows.append(
            f"<tr class='pc-level-sep'><td colspan='5'>المستوى {lv} — "
            f"{len(rows_lv)} مقرر · {units_sum} وحدة</td></tr>"
        )
        for it in rows_lv:
            scope = html.escape(str(it.get("requirement_scope") or ""))
            course_rows.append(
                "<tr>"
                f"<td dir='ltr'><code>{html.escape(str(it.get('course_code') or ''))}</code></td>"
                f"<td>{html.escape(str(it.get('master_title_ar') or ''))}</td>"
                f"<td dir='ltr' class='text-center'>{html.escape(str(it.get('display_units')))}</td>"
                f"<td>{scope}</td>"
                f"<td class='text-center'>{html.escape(str(it.get('level_no')))}</td>"
                "</tr>"
            )

    def reg_rows(items):
        out = []
        for it in items:
            out.append(
                "<tr>"
                f"<td><div class='fw-semibold'>{html.escape(str(it.get('title') or ''))}</div>"
                f"<code dir='ltr'>{html.escape(str(it.get('rule_key') or ''))}</code></td>"
                f"<td class='text-center' dir='ltr'><strong>{html.escape(str(it.get('value_number') if it.get('value_number') is not None else '—'))}</strong></td>"
                f"<td>{html.escape(str(it.get('category_label') or it.get('category') or ''))}</td>"
                "</tr>"
            )
        return "".join(out)

    by_scope = summary.get("by_scope") or {}
    units_by = summary.get("units_by_scope") or {}
    kpi = f"""
    <div class="row g-2 mb-3">
      <div class="col"><div class="border rounded p-2 text-center small"><span class="text-muted d-block">مقررات</span><strong>{len(courses)}</strong></div></div>
      <div class="col"><div class="border rounded p-2 text-center small bg-warning bg-opacity-10"><span class="text-muted d-block">اتجاه عام</span><strong>{by_scope.get('college_general', 0)}</strong><div class="text-muted">{units_by.get('college_general', 0)} و.</div></div></div>
      <div class="col"><div class="border rounded p-2 text-center small"><span class="text-muted d-block">قبل الشعبة</span><strong>{by_scope.get('pre_track', 0)}</strong><div class="text-muted">{units_by.get('pre_track', 0)} و.</div></div></div>
      <div class="col"><div class="border rounded p-2 text-center small bg-light"><span class="text-muted d-block">مجموع الخطة</span><strong>{summary.get('plan_units_total') or 0}</strong><div class="text-muted">هدف {summary.get('regulation_graduation_units') or '—'}</div></div></div>
      <div class="col"><div class="border rounded p-2 text-center small"><span class="text-muted d-block">مزامنة</span><strong>{"نعم" if summary.get("units_in_sync") else "لا"}</strong></div></div>
    </div>
    """

    out = Path("/app/frontend/static/_preview/catalog_plan_preview.html")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        "<!doctype html><html lang=ar dir=rtl><head><meta charset=utf-8>"
        f"<title>معاينة الخطة واللائحة — {html.escape(str(code))}</title>"
        '<link href="/static/vendor/bootstrap/bootstrap.rtl.min.css" rel="stylesheet">'
        "<style>thead th{position:sticky;top:0;background:#f8f9fa;z-index:2}"
        "body{padding:16px}.wrap{max-height:55vh;overflow:auto}"
        "tr.pc-level-sep td{background:#eef2f6;font-size:.78rem}"
        "code{direction:ltr;unicode-bidi:isolate}</style></head><body>"
        f"<h1>معاينة — {html.escape(str(code))} / {html.escape(str(name))}</h1>"
        "<p class='text-muted'>"
        f"<a href='/college_catalog_page#catalog-plan'>خطة البرنامج</a> · "
        f"<a href='/college_catalog_page#catalog-pathway'>لائحة المسار</a>"
        f" · الوضع: {html.escape(str(meta.get('operating_mode') or ''))}</p>"
        f"{kpi}"
        "<h2 class='h5 mt-3'>مقررات الخطة</h2>"
        '<div class="wrap table-responsive mb-4"><table class="table table-sm table-hover">'
        "<thead><tr><th>الرمز</th><th>اسم المقرر</th><th>الوحدات</th><th>النطاق</th><th>المستوى</th></tr></thead>"
        f"<tbody>{''.join(course_rows)}</tbody></table></div>"
        "<h2 class='h5'>بنود الكلية</h2>"
        '<div class="table-responsive mb-3"><table class="table table-sm table-bordered">'
        "<thead class='table-light'><tr><th>البند</th><th>القيمة</th><th>التصنيف</th></tr></thead>"
        f"<tbody>{reg_rows(pathway.get('college_items') or [])}</tbody></table></div>"
        "<h2 class='h5'>بنود القسم</h2>"
        '<div class="table-responsive"><table class="table table-sm table-bordered">'
        "<thead class='table-light'><tr><th>البند</th><th>القيمة</th><th>التصنيف</th></tr></thead>"
        f"<tbody>{reg_rows(pathway.get('items') or [])}</tbody></table></div>"
        "</body></html>",
        encoding="utf-8",
    )
    print("PREVIEW /static/_preview/catalog_plan_preview.html")


if __name__ == "__main__":
    main()
