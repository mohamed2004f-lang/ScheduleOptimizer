# -*- coding: utf-8 -*-
"""معاينة حية: جدول امتحانات القسم للأستاذ مقابل إدارة رئيس القسم."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile

os.chdir("/app")
sys.path.insert(0, "/app")


def esc(s: str) -> str:
    return str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def shot(html: str, png: str) -> None:
    html = re.sub(r"<script\b[^>]*>[\s\S]*?</script>", "", html, flags=re.I)
    html = html.replace('href="/static/', 'href="http://127.0.0.1:5000/static/')
    html = html.replace("url(/static/", "url(http://127.0.0.1:5000/static/")
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".html", prefix="exb_", encoding="utf-8", mode="w")
    tmp.write(html)
    tmp.close()
    subprocess.run(
        [
            "chromium", "--headless", "--disable-gpu", "--no-sandbox",
            "--window-size=1400,1000", f"--screenshot={png}", f"file://{tmp.name}",
        ],
        check=False,
    )


def client_for(username, role, mode=None, iid=None):
    from app import app
    from backend.core.auth_constants import SESSION_KEY, SESSION_USER

    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    with client.session_transaction() as sess:
        sess[SESSION_KEY] = True
        sess[SESSION_USER] = username
        sess["username"] = username
        sess["user_role"] = role
        sess["role"] = role
        if mode:
            sess["active_mode"] = mode
        if iid is not None:
            sess["instructor_id"] = iid
    return client


def fill_browse(html: str, rows: list) -> str:
    rows = sorted(
        rows,
        key=lambda r: (str(r.get("exam_date") or ""), str(r.get("exam_time") or ""), str(r.get("course_name") or "")),
    )
    days = len({str(r.get("exam_date") or "").strip() for r in rows if r.get("exam_date")})
    stats = f'<span class="exam-stat">امتحانات: {len(rows)}</span><span class="exam-stat">أيام: {days}</span>'
    html = html.replace(
        '<div class="d-flex flex-wrap gap-1" id="examBrowseStats"></div>',
        f'<div class="d-flex flex-wrap gap-1" id="examBrowseStats">{stats}</div>',
        1,
    )
    html = html.replace('id="examBrowseLoading" class="text-muted small py-3"', 'id="examBrowseLoading" class="d-none"', 1)
    if not rows:
        html = html.replace(
            'id="examBrowseEmpty" class="exam-browse-empty d-none"',
            'id="examBrowseEmpty" class="exam-browse-empty"',
            1,
        )
        return html
    body = "".join(
        f"<tr><td><span class=\"exam-date-chip\">{esc(r.get('exam_date'))}</span></td>"
        f"<td dir=\"ltr\">{esc(r.get('exam_time') or '—')}</td>"
        f"<td class=\"fw-semibold\">{esc(r.get('course_name'))}</td>"
        f"<td>{esc(r.get('room') or '—')}</td>"
        f"<td>{esc(r.get('instructor') or '—')}</td></tr>"
        for r in rows[:40]
    )
    html = html.replace('id="examBrowseCard" class="card shadow-sm d-none"', 'id="examBrowseCard" class="card shadow-sm"', 1)
    html = html.replace('class="card shadow-sm d-none" id="examBrowseCard"', 'class="card shadow-sm" id="examBrowseCard"', 1)
    html = html.replace('<tbody id="examBrowseBody"></tbody>', f'<tbody id="examBrowseBody">{body}</tbody>', 1)
    html = html.replace('id="examBrowseCount"></span>', f'id="examBrowseCount">{len(rows)} سجل</span>', 1)
    return html


def main() -> None:
    from backend.services.utilities import get_connection

    out = "/tmp/exams_instructor_preview"
    os.makedirs(out, exist_ok=True)
    with get_connection() as conn:
        cur = conn.cursor()
        instructor = cur.execute(
            "SELECT username, COALESCE(CAST(instructor_id AS TEXT),'') FROM users WHERE LOWER(COALESCE(role,''))='instructor' ORDER BY username LIMIT 1"
        ).fetchone()
        hod = cur.execute(
            "SELECT username, COALESCE(CAST(instructor_id AS TEXT),'') FROM users WHERE LOWER(COALESCE(role,''))='head_of_department' ORDER BY username LIMIT 1"
        ).fetchone()
        mid_n = cur.execute("SELECT COUNT(*) FROM exams WHERE exam_type='midterm'").fetchone()[0]
        fin_n = cur.execute("SELECT COUNT(*) FROM exams WHERE exam_type='final'").fetchone()[0]
        print("db_exams midterm", mid_n, "final", fin_n)

    ok = True
    iid = int(instructor[1]) if instructor and instructor[1] else None
    ic = client_for(instructor[0], "instructor", "instructor", iid)

    # redirects midterms/finals → department
    for kind, path in (("midterm", "/exams/midterms"), ("final", "/exams/finals")):
        r = ic.get(path, follow_redirects=False)
        loc = r.headers.get("Location") or ""
        print("instructor redirect", kind, r.status_code, loc)
        if r.status_code not in (301, 302, 303, 307, 308) or "/exams/department" not in loc:
            ok = False
            print("FAIL expected redirect to /exams/department", kind)

    for kind in ("midterm", "final"):
        path = f"/exams/department?type={kind}"
        r = ic.get(path)
        html = r.get_data(as_text=True)
        rows = ic.get(f"/exams/{kind}/rows").get_json(silent=True) or []
        if not isinstance(rows, list):
            rows = []
        print("instructor", kind, "status", r.status_code, "browse", "exam-browse" in html, "dept_rows", len(rows))
        if r.status_code != 200 or "exam-browse" not in html:
            ok = False
            print("FAIL instructor template", kind)
        if "جدول امتحانات القسم" not in html:
            ok = False
            print("FAIL missing department title", kind)
        if "btnExcel" in html or 'id="examPublishCard"' in html:
            ok = False
            print("FAIL admin chrome leaked", kind)
        # department scope should be broader than a single instructor's 3 courses when data exists
        if kind == "midterm" and len(rows) < 2:
            print("WARN midterm dept rows low", len(rows))
        html = fill_browse(html, rows)
        shot(html, os.path.join(out, f"instructor_{kind}.png"))

    hid = int(hod[1]) if hod and hod[1] else None
    hc = client_for(hod[0], "head_of_department", "head", hid)
    for kind, path in (("midterm", "/exams/midterms"), ("final", "/exams/finals")):
        r = hc.get(path)
        html = r.get_data(as_text=True)
        print(
            "hod",
            kind,
            "status",
            r.status_code,
            "manage",
            "btnExcel" in html or "examType" in html,
            "browse",
            "exam-browse" in html,
        )
        if r.status_code != 200 or "exam-browse" in html:
            ok = False
            print("FAIL hod should be manage", kind)
        shot(html, os.path.join(out, f"hod_{kind}.png"))

    print("EXAMS_PREVIEW_OK" if ok else "EXAMS_PREVIEW_FAIL")
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
