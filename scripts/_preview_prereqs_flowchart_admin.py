# -*- coding: utf-8 -*-
"""معاينة حية: خريطة المتطلبات لرئيس القسم والأدوار العليا."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile

os.chdir("/app")
sys.path.insert(0, "/app")


def esc(s: str) -> str:
    return str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def shot(html: str, png: str) -> None:
    html = re.sub(r"<script\b[^>]*>[\s\S]*?</script>", "", html, flags=re.I)
    html = html.replace('href="/static/', 'href="http://127.0.0.1:5000/static/')
    html = html.replace("url(/static/", "url(http://127.0.0.1:5000/static/")
    html = html.replace('src="/courses/', 'src="http://127.0.0.1:5000/courses/')
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".html", prefix="fmap_", encoding="utf-8", mode="w")
    tmp.write(html)
    tmp.close()
    subprocess.run(
        [
            "chromium", "--headless", "--disable-gpu", "--no-sandbox",
            "--window-size=1440,1200", f"--screenshot={png}", f"file://{tmp.name}",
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


def fill_admin_map(html: str, courses: list, prereqs: list, focus: str = "", png_b64: str = "") -> str:
    course_names = {(c.get("course_name") or "").strip() for c in courses if (c.get("course_name") or "").strip()}
    with_pr = {(p.get("course_name") or "").strip() for p in prereqs}
    as_req = {(p.get("required_course_name") or "").strip() for p in prereqs}
    roots = sum(1 for n in course_names if n not in with_pr)
    leaves = sum(1 for n in course_names if n not in as_req)
    html = html.replace('id="statCourses">مقررات: —</span>', f'id="statCourses">مقررات: {len(course_names)}</span>', 1)
    html = html.replace('id="statEdges">علاقات: —</span>', f'id="statEdges">علاقات: {len(prereqs)}</span>', 1)
    html = html.replace('id="statRoots">بدون متطلب: —</span>', f'id="statRoots">بدون متطلب: {roots}</span>', 1)
    html = html.replace('id="statLeaves">بدون لاحق: —</span>', f'id="statLeaves">بدون لاحق: {leaves}</span>', 1)

    opts = ['<option value="">— عرض كامل الخطة —</option>']
    for c in courses[:80]:
        name = (c.get("course_name") or "").strip()
        if not name:
            continue
        code = (c.get("course_code") or "").strip()
        label = f"{name} — {code}" if code else name
        sel = " selected" if focus and focus == name else ""
        opts.append(f'<option value="{esc(name)}"{sel}>{esc(label)}</option>')
    html = re.sub(
        r'<select id="focusCourse" class="form-select form-select-sm">[\s\S]*?</select>',
        '<select id="focusCourse" class="form-select form-select-sm">' + "".join(opts) + "</select>",
        html,
        count=1,
    )

    if focus:
        prereq_names = sorted(
            {
                (p.get("required_course_name") or "").strip()
                for p in prereqs
                if (p.get("course_name") or "").strip() == focus and (p.get("required_course_name") or "").strip()
            }
        )
        dep_names = sorted(
            {
                (p.get("course_name") or "").strip()
                for p in prereqs
                if (p.get("required_course_name") or "").strip() == focus and (p.get("course_name") or "").strip()
            }
        )
        pr_html = (
            "".join(f'<button type="button">{esc(n)}</button>' for n in prereq_names)
            or '<div class="p-2 text-muted small">لا متطلبات مباشرة لهذا المقرر.</div>'
        )
        dep_html = (
            "".join(f'<button type="button">{esc(n)}</button>' for n in dep_names)
            or '<div class="p-2 text-muted small">لا مقررات لاحقة مباشرة.</div>'
        )
        html = html.replace(
            '<div class="flow-edge-list" id="directPrereqs"><div class="p-2 text-muted small">اختر مقرراً لعرض متطلباته.</div></div>',
            f'<div class="flow-edge-list" id="directPrereqs">{pr_html}</div>',
            1,
        )
        html = html.replace(
            '<div class="flow-edge-list" id="directDeps"><div class="p-2 text-muted small">اختر مقرراً لعرض ما يعتمد عليه.</div></div>',
            f'<div class="flow-edge-list" id="directDeps">{dep_html}</div>',
            1,
        )
        html = html.replace('id="graphTitle">الرسم البياني</strong>', f'id="graphTitle">الرسم البياني — {esc(focus)}</strong>', 1)
        q = f"course={focus}&direction=both&depth=2"
    else:
        q = "direction=both&depth=2"

    if png_b64:
        img = f'<img id="flowImg" class="flow-img" alt="خريطة المتطلبات" src="data:image/png;base64,{png_b64}"/>'
    else:
        img = (
            f'<img id="flowImg" class="flow-img" alt="خريطة المتطلبات" '
            f'src="http://127.0.0.1:5000/courses/prereqs/flowchart/png?{q}&cb=1"/>'
        )
    html = html.replace('id="flowLoading" class="flow-loading">جاري بناء الخريطة…</div>', 'id="flowLoading" class="d-none"></div>', 1)
    html = html.replace(
        '<img id="flowImg" class="flow-img d-none" alt="خريطة المتطلبات"/>',
        img,
        1,
    )
    return html


def main() -> None:
    from backend.services.utilities import get_connection

    out = "/tmp/prereqs_flowchart_admin_preview"
    os.makedirs(out, exist_ok=True)
    with get_connection() as conn:
        cur = conn.cursor()
        hod = cur.execute(
            "SELECT username, COALESCE(CAST(instructor_id AS TEXT),'') FROM users WHERE LOWER(COALESCE(role,''))='head_of_department' ORDER BY username LIMIT 1"
        ).fetchone()
        admin = cur.execute(
            "SELECT username FROM users WHERE LOWER(COALESCE(role,'')) IN ('admin_main','admin','system_admin') ORDER BY username LIMIT 1"
        ).fetchone()
        print("hod", hod[0] if hod else None, "admin", admin[0] if admin else None)

    ok = True
    specs = []
    if hod:
        specs.append(("hod", hod[0], "head_of_department", "head", int(hod[1]) if hod[1] else None))
    if admin:
        specs.append(("admin", admin[0], "admin_main", None, None))

    for label, user, role, mode, iid in specs:
        client = client_for(user, role, mode, iid)
        page = client.get("/prereqs_flowchart")
        html = page.get_data(as_text=True)
        courses = client.get("/courses/list").get_json(silent=True) or []
        prereqs = client.get("/courses/prereqs/list").get_json(silent=True) or []
        if not isinstance(courses, list):
            courses = []
        if not isinstance(prereqs, list):
            prereqs = []
        print(label, "status", page.status_code, "manage", "cat-page" in html, "browse", "cat-browse" in html, "courses", len(courses), "prereqs", len(prereqs))
        if page.status_code != 200 or "cat-browse" in html or "flow-stat" not in html:
            ok = False
            print("FAIL template", label)
        if "إدارة المقررات" not in html or "تصدير PDF" not in html:
            ok = False
            print("FAIL admin chrome", label)
        if len(courses) < 1:
            ok = False
            print("FAIL empty courses", label)

        import base64

        png_full = client.get("/courses/prereqs/flowchart/png?direction=both&depth=2")
        print(label, "png_full", png_full.status_code, "bytes", len(png_full.data or b""))
        if png_full.status_code != 200 or not (png_full.data or b"").startswith(b"\x89PNG"):
            ok = False
            print("FAIL png", label)
            b64_full = ""
        else:
            b64_full = base64.b64encode(png_full.data).decode("ascii")

        html_full = fill_admin_map(html, courses, prereqs, "", b64_full)
        shot(html_full, os.path.join(out, f"{label}_full.png"))

        focus = ""
        counts = {}
        for p in prereqs:
            c = (p.get("course_name") or "").strip()
            if c:
                counts[c] = counts.get(c, 0) + 1
        if counts:
            focus = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        q_focus = f"course={focus}&direction=both&depth=2" if focus else "direction=both&depth=2"
        png_focus = client.get(f"/courses/prereqs/flowchart/png?{q_focus}")
        b64_focus = (
            base64.b64encode(png_focus.data).decode("ascii")
            if png_focus.status_code == 200 and (png_focus.data or b"").startswith(b"\x89PNG")
            else b64_full
        )
        html_focus = fill_admin_map(html, courses, prereqs, focus, b64_focus)
        shot(html_focus, os.path.join(out, f"{label}_focus.png"))
        print(label, "focus", focus or "(none)", "png_focus", png_focus.status_code)

    print("FLOW_ADMIN_PREVIEW_OK" if ok else "FLOW_ADMIN_PREVIEW_FAIL")
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
