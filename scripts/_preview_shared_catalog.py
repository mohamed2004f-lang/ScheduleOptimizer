# -*- coding: utf-8 -*-
"""معاينة وتحقق لسجل المقررات المشتركة."""
from __future__ import annotations

import html
import os
import sys
from collections import Counter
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

    page = client.get("/college_shared_catalog_page")
    page_html = page.get_data(as_text=True)
    checks = {
        "title": "سجل المقررات المشتركة بين الأقسام" in page_html,
        "wide": "container-1400" in page_html,
        "search": "scSearchText" in page_html,
        "filter_type": "scFilterType" in page_html,
        "kpi": "scStatTotal" in page_html,
        "sticky": "shared-sticky-table" in page_html,
        "scope_col": ">نطاق الخطة<" in page_html,
        "clear": "btnScClearFilters" in page_html,
    }
    print("PAGE", page.status_code, checks)
    assert page.status_code == 200
    assert all(checks.values()), checks

    data = client.get("/college/catalog/shared_catalog/list?include_inactive=1").get_json() or {}
    items = data.get("items") or []
    deps = (
        client.get("/college/catalog/shared_catalog/departments").get_json() or {}
    ).get("departments") or []
    print("ITEMS", len(items), "DEPS", len(deps))
    assert items, "expected shared catalog entries"
    assert deps, "expected specialty departments"

    types = Counter(str(i.get("share_type") or "") for i in items)
    active_n = sum(1 for i in items if i.get("is_active"))
    missing_name = [i for i in items if not (i.get("canonical_course_name") or "").strip()]
    missing_code = [i for i in items if not (i.get("canonical_course_code") or "").strip()]
    print("TYPES", dict(types), "ACTIVE", active_n)
    print("QUALITY", {"missing_name": len(missing_name), "missing_code": len(missing_code)})
    assert not missing_name
    assert not missing_code

    for it in items[:6]:
        print(
            it.get("id"),
            it.get("share_type"),
            it.get("canonical_course_code"),
            (it.get("canonical_course_name") or "")[:36],
            it.get("units"),
            it.get("department_count"),
            it.get("codes_summary_short"),
        )

    def type_badge(st: str, label: str) -> str:
        cls = {
            "unified": "bg-primary",
            "multi_code": "bg-secondary",
            "subset": "bg-warning text-dark",
        }.get(st, "bg-light text-dark border")
        return f'<span class="badge {cls}">{html.escape(label or st)}</span>'

    rows = []
    for it in items:
        deps_txt = html.escape(str(it.get("department_count_label") or it.get("department_count") or 0))
        if it.get("share_type") != "unified":
            codes = [
                (d.get("department_code") or "")
                for d in (it.get("departments") or [])
                if d.get("is_active") is not False
            ]
            deps_txt = html.escape(" · ".join([c for c in codes if c]) or deps_txt)
        rows.append(
            "<tr>"
            f"<td>{html.escape(str(it.get('canonical_course_name') or ''))}</td>"
            f"<td dir='ltr'><code>{html.escape(str(it.get('codes_summary_short') or it.get('canonical_course_code') or ''))}</code>"
            f"<div class='small text-muted'>{html.escape(str(it.get('codes_summary') or ''))}</div></td>"
            f"<td>{type_badge(str(it.get('share_type') or ''), str(it.get('share_type_label') or ''))}</td>"
            f"<td class='text-center' dir='ltr'>{html.escape(str(it.get('units_summary_short') if it.get('units_summary_short') is not None else it.get('units')))}</td>"
            f"<td>{deps_txt}</td>"
            f"<td>{'نشط' if it.get('is_active') else 'موقوف'}</td>"
            "</tr>"
        )

    kpi = f"""
    <div class="row g-2 mb-3">
      <div class="col"><div class="border rounded p-2 text-center small"><span class="text-muted d-block">الكل</span><strong>{len(items)}</strong></div></div>
      <div class="col"><div class="border rounded p-2 text-center small bg-primary bg-opacity-10"><span class="text-muted d-block">موحّد</span><strong>{types.get('unified', 0)}</strong></div></div>
      <div class="col"><div class="border rounded p-2 text-center small"><span class="text-muted d-block">رموز متعددة</span><strong>{types.get('multi_code', 0)}</strong></div></div>
      <div class="col"><div class="border rounded p-2 text-center small bg-warning bg-opacity-10"><span class="text-muted d-block">مجموعة محددة</span><strong>{types.get('subset', 0)}</strong></div></div>
      <div class="col"><div class="border rounded p-2 text-center small bg-success bg-opacity-10"><span class="text-muted d-block">نشط</span><strong>{active_n}</strong></div></div>
      <div class="col"><div class="border rounded p-2 text-center small bg-light"><span class="text-muted d-block">أقسام تخصص</span><strong>{len(deps)}</strong></div></div>
    </div>
    """

    out = Path("/app/frontend/static/_preview/shared_catalog_preview.html")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        "<!doctype html><html lang=ar dir=rtl><head><meta charset=utf-8>"
        "<title>معاينة سجل المقررات المشتركة</title>"
        '<link href="/static/vendor/bootstrap/bootstrap.rtl.min.css" rel="stylesheet">'
        "<style>thead th{position:sticky;top:0;background:#f8f9fa;z-index:2}"
        "body{padding:16px}.wrap{max-height:70vh;overflow:auto}"
        "code{direction:ltr;unicode-bidi:isolate}</style></head><body>"
        "<h1>معاينة سجل المقررات المشتركة</h1>"
        f"<p class='text-muted'>{len(items)} مقرر · "
        "<a href='/college_shared_catalog_page'>افتح السجل</a> · "
        "<a href='/college_catalog_page#catalog-plan'>خطة البرنامج</a></p>"
        f"{kpi}"
        '<div class="wrap table-responsive"><table class="table table-sm table-hover align-middle">'
        "<thead><tr><th>الاسم الرسمي</th><th>الرمز</th><th>النوع</th>"
        "<th>الوحدات</th><th>أقسام الظهور</th><th>الحالة</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></div></body></html>",
        encoding="utf-8",
    )
    print("PREVIEW /static/_preview/shared_catalog_preview.html")


if __name__ == "__main__":
    main()
