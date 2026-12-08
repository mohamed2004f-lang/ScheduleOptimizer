# -*- coding: utf-8 -*-
"""معاينة حية: تقرير أداء الطلبة لرئيس القسم."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from collections import Counter

os.chdir("/app")
sys.path.insert(0, "/app")


def esc(s: str) -> str:
    return str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def shot(html: str, png: str) -> None:
    html = re.sub(r"<script\b[^>]*>[\s\S]*?</script>", "", html, flags=re.I)
    html = html.replace('href="/static/', 'href="http://127.0.0.1:5000/static/')
    html = html.replace("url(/static/", "url(http://127.0.0.1:5000/static/")
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".html", prefix="perf_", encoding="utf-8", mode="w")
    tmp.write(html)
    tmp.close()
    subprocess.run(
        [
            "chromium", "--headless", "--disable-gpu", "--no-sandbox",
            "--window-size=1440,1600", f"--screenshot={png}", f"file://{tmp.name}",
        ],
        check=False,
    )


def fmt_gpa(v) -> str:
    try:
        return f"{float(v):.2f}"
    except Exception:
        return "—"


def fill(html: str, payload: dict) -> str:
    students = payload.get("students") or []
    meta = payload.get("meta") or {}
    cum = payload.get("cumulative_top_students") or []
    sem = payload.get("semester_top_students") or []
    depts = payload.get("departments") or []
    active_only = [s for s in students if (s.get("enrollment_status") or "active") not in ("graduated", "withdrawn")]
    c = Counter((s.get("status_code") or "?") for s in students)
    warn = c.get("warning_1", 0) + c.get("warning_2", 0) + c.get("warning_3", 0)
    active_n = sum(1 for s in students if (s.get("enrollment_status") or "active") == "active")

    html = html.replace(
        'id="perfModeChip">تقارير القسم · أداء الطلبة</span>',
        'id="perfModeChip">رئيس القسم · أداء طلبة القسم</span>',
        1,
    )
    html = html.replace(
        'id="perfSubtitle">معدلات الفصول، المعدل التراكمي، الوحدات، وحالة الإنذار الأكاديمي ضمن نطاقك</p>',
        'id="perfSubtitle">متابعة إنذارات القسم (فصلي 4 / تراكمي 3)، المعدلات، والمتفوقين</p>',
        1,
    )
    term = (meta.get("current_term") or "").strip()
    if term:
        html = html.replace(
            'id="perfTermChip" class="perf-chip d-none"',
            f'id="perfTermChip" class="perf-chip">الفصل الحالي: {esc(term)}</span><span class="d-none',
            1,
        )
    if depts:
        name = (depts[0].get("name") or "").strip() or "القسم"
        html = html.replace(
            'id="perfDeptChip" class="perf-chip d-none"',
            f'id="perfDeptChip" class="perf-chip">النطاق: {esc(name)}</span><span class="d-none',
            1,
        )

    stats = f'''
      <span class="perf-stat">الكل: <span class="n">{len(students)}</span></span>
      <span class="perf-stat is-muted">مسجّلون: <span class="n">{active_n}</span></span>
      <span class="perf-stat is-good">سليم: <span class="n">{c.get("good", 0)}</span></span>
      <span class="perf-stat is-warn">إنذارات: <span class="n">{warn}</span></span>
      <span class="perf-stat is-danger">إنذار 1: <span class="n">{c.get("warning_1", 0)}</span></span>
      <span class="perf-stat is-danger">إنذار 2-3: <span class="n">{c.get("warning_2", 0) + c.get("warning_3", 0)}</span></span>
      <span class="perf-stat is-danger">معرّض للفصل: <span class="n">{c.get("dismissal_risk", 0)}</span></span>
      <span class="perf-stat is-muted">خريجون: <span class="n">{c.get("graduated", 0)}</span></span>
    '''
    html = html.replace('<div class="d-flex flex-wrap gap-1 mb-3" id="perfStats" aria-live="polite"></div>',
                        f'<div class="d-flex flex-wrap gap-1 mb-3" id="perfStats" aria-live="polite">{stats}</div>', 1)

    if cum or sem:
        html = html.replace('id="perfTopRow" class="row g-3 mb-3 d-none"', 'id="perfTopRow" class="row g-3 mb-3"', 1)
        html = html.replace('class="row g-3 mb-3 d-none" id="perfTopRow"', 'class="row g-3 mb-3" id="perfTopRow"', 1)

    def top_html(items, semester=False):
        if not items:
            return '<div class="list-group-item text-muted small">لا بيانات</div>'
        out = []
        for i, s in enumerate(items[:10], start=1):
            gpa = fmt_gpa(s.get("semester_gpa") if semester else s.get("cumulative_gpa"))
            units = s.get("semester_units") if semester else s.get("completed_units")
            out.append(
                f'<div class="list-group-item d-flex justify-content-between align-items-center gap-2">'
                f'<span><span class="text-muted ms-1">{i}.</span> {esc(s.get("student_id"))} — {esc(s.get("student_name"))}</span>'
                f'<span class="small" dir="ltr">{gpa} · {esc(units)} و</span></div>'
            )
        return "".join(out)

    html = html.replace('<div class="list-group list-group-flush perf-top-list" id="cumTopList"></div>',
                        f'<div class="list-group list-group-flush perf-top-list" id="cumTopList">{top_html(cum, False)}</div>', 1)
    html = html.replace('<div class="list-group list-group-flush perf-top-list" id="semTopList"></div>',
                        f'<div class="list-group list-group-flush perf-top-list" id="semTopList">{top_html(sem, True)}</div>', 1)

    # table rows: default exclude inactive like page
    rows = active_only[:25]
    body = []
    for r in rows:
        code = r.get("status_code") or ""
        badge = "secondary"
        if code == "good":
            badge = "success"
        elif code == "warning_1":
            badge = "warning"
        elif code in ("warning_2", "dismissal_risk", "suspended"):
            badge = "danger"
        elif code == "warning_3":
            badge = "dark"
        last = r.get("last_semester") or ""
        last_g = fmt_gpa(r.get("last_semester_gpa"))
        prev = r.get("prev_semester") or ""
        prev_g = fmt_gpa(r.get("prev_semester_gpa"))
        sem_n = int(r.get("semester_warning_count") or 0)
        cum_n = int(r.get("cumulative_warning_count") or 0)
        sem_lim = int(r.get("semester_warning_limit") or 4)
        cum_lim = int(r.get("cumulative_warning_limit") or 3)
        count_bits = []
        if sem_n:
            count_bits.append(f"فصلي {sem_n}/{sem_lim}")
        if cum_n:
            count_bits.append(f"تراكمي {cum_n}/{cum_lim}")
        count_html = (
            f'<span class="badge bg-secondary-subtle text-dark border">{esc(" · ".join(count_bits))}</span>'
            if count_bits
            else ""
        )
        body.append(
            "<tr>"
            f'<td class="mono" dir="ltr">{esc(r.get("student_id"))}</td>'
            f"<td>{esc(r.get('student_name'))}</td>"
            f'<td dir="ltr">{esc(r.get("join_year"))}</td>'
            f"<td>مسجّل</td><td>—</td>"
            f"<td>{esc(last)} ({last_g})</td>"
            f"<td>{esc(prev)} ({prev_g})</td>"
            f'<td dir="ltr">{fmt_gpa(r.get("cumulative_gpa"))}</td>'
            f'<td dir="ltr">{esc(r.get("completed_units"))}</td>'
            f'<td><div class="d-flex flex-column gap-1 align-items-start">'
            f'<span class="badge bg-{badge}">{esc(r.get("status_label"))}</span>{count_html}</div></td>'
            "<td></td></tr>"
        )
    html = html.replace("<tbody></tbody>", f"<tbody>{''.join(body)}</tbody>", 1)
    html = html.replace('id="perfTableMeta"></span>', f'id="perfTableMeta">{len(active_only)} من {len(students)} طالب</span>', 1)
    html = html.replace(
        'id="msgBox" class="mb-2"></div>',
        f'id="msgBox" class="mb-2"><div class="alert alert-success py-1 px-2 mb-0">تم تحميل بيانات {len(students)} طالب/ـة ضمن النطاق.</div></div>',
        1,
    )
    return html


def main() -> None:
    from app import app
    from backend.core.auth_constants import SESSION_KEY, SESSION_USER
    from backend.services.utilities import get_connection

    out = "/tmp/performance_hod_preview"
    os.makedirs(out, exist_ok=True)
    with get_connection() as conn:
        cur = conn.cursor()
        hod = cur.execute(
            "SELECT username, COALESCE(CAST(instructor_id AS TEXT),'') FROM users WHERE LOWER(COALESCE(role,''))='head_of_department' ORDER BY username LIMIT 1"
        ).fetchone()
    if not hod:
        print("FAIL no hod")
        raise SystemExit(1)

    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    with client.session_transaction() as sess:
        sess[SESSION_KEY] = True
        sess[SESSION_USER] = hod[0]
        sess["username"] = hod[0]
        sess["user_role"] = "head_of_department"
        sess["role"] = "head_of_department"
        sess["active_mode"] = "head"
        if hod[1]:
            sess["instructor_id"] = int(hod[1])

    page = client.get("/performance_report")
    html = page.get_data(as_text=True)
    data = client.get("/performance/report").get_json(silent=True) or {}
    students = data.get("students") or []
    print(
        "hod",
        hod[0],
        "page",
        page.status_code,
        "students",
        len(students),
        "cum_top",
        len(data.get("cumulative_top_students") or []),
        "has_stats",
        "perfStats" in html,
        "has_top",
        "perfTopRow" in html,
    )
    ok = page.status_code == 200 and "perfStats" in html and "perfTopRow" in html and len(students) > 0
    if not ok:
        print("PERF_HOD_PREVIEW_FAIL")
        raise SystemExit(1)
    html = fill(html, data)
    shot(html, os.path.join(out, "hod_performance_report.png"))
    print("PERF_HOD_PREVIEW_OK")


if __name__ == "__main__":
    main()
