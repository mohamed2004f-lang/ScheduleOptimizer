# -*- coding: utf-8 -*-
"""معاينة حية: مكتبي (نشط/مؤرشف/استعادة/حذف) + صفحة المقرر."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from urllib.parse import quote


OUT = "/tmp/instructor_library_preview"


def shot(html: str, png: str, width: int = 1280, height: int = 1600) -> None:
    html = re.sub(r"<script\b[^>]*>[\s\S]*?</script>", "", html, flags=re.I)
    html = html.replace('href="/static/', 'href="http://127.0.0.1:5000/static/')
    html = html.replace("url(/static/", "url(http://127.0.0.1:5000/static/")
    tmp = tempfile.NamedTemporaryFile(
        delete=False, suffix=".html", prefix="ilib_", encoding="utf-8", mode="w"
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
    from backend.services.utilities import get_connection

    os.makedirs(OUT, exist_ok=True)
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()

    with get_connection() as conn:
        cur = conn.cursor()
        row = cur.execute(
            """
            SELECT username, COALESCE(instructor_id, 0) AS iid, role
            FROM users
            WHERE COALESCE(instructor_id, 0) > 0
              AND lower(COALESCE(role, '')) IN ('instructor', 'head_of_department', 'supervisor')
            ORDER BY
              CASE WHEN lower(COALESCE(role,'')) = 'instructor' THEN 0 ELSE 1 END,
              username
            LIMIT 1
            """
        ).fetchone()
    assert row, "no instructor-linked user"
    d = dict(row) if hasattr(row, "keys") else {}
    user = d.get("username") or (row[0] if not d else None)
    iid = int(d.get("iid") or d.get("instructor_id") or (row[1] if not d else 0) or 0)
    role = (d.get("role") or (row[2] if not d else None) or "instructor")
    print("USER", user, "iid", iid, "role", role)

    with client.session_transaction() as sess:
        sess[SESSION_KEY] = True
        sess[SESSION_USER] = user
        sess["username"] = user
        sess["user_role"] = role
        sess["role"] = role
        sess["instructor_id"] = iid
        sess["is_supervisor"] = 1 if role == "supervisor" else 0
        sess["active_mode"] = "instructor"

    page = client.get("/instructor_library")
    html = page.get_data(as_text=True)
    page_ok = {
        "status": page.status_code == 200,
        "title": "مكتبي" in html,
        "view_active": 'id="viewActive"' in html,
        "view_archived": 'id="viewArchived"' in html,
        "purge_ui": "حذف نهائي" in html or "lib-purge" in html,
    }
    print("LIBRARY_PAGE", page_ok)
    assert all(page_ok.values()), page_ok
    shot(html, os.path.join(OUT, "01_library_page.png"))

    active = client.get("/course_pages/library?view=active")
    aj = active.get_json(silent=True) or {}
    archived = client.get("/course_pages/library?view=archived")
    arj = archived.get_json(silent=True) or {}
    print(
        "LIST",
        {
            "active_status": active.status_code,
            "active_n": len(aj.get("items") or []),
            "archived_n": len(arj.get("items") or []),
            "counts": aj.get("counts") or arj.get("counts"),
            "view_active": aj.get("view"),
            "view_archived": arj.get("view"),
        },
    )
    assert active.status_code == 200 and archived.status_code == 200
    assert aj.get("view") == "active"
    assert arj.get("view") == "archived"

    # عنصر تجريبي مؤقت: أرشفة → استعادة → حذف نهائي
    link = client.post(
        "/course_pages/library/link",
        json={
            "url": "https://example.com/ilib-preview-temp",
            "title": "معاينة-مؤقت-مكتبي",
            "file_type": "other",
        },
    )
    lj = link.get_json(silent=True) or {}
    print("TEMP_LINK", link.status_code, lj)
    assert link.status_code == 200 and lj.get("id")
    fid = int(lj["id"])
    arch = client.delete(f"/course_pages/library/{fid}")
    print("ARCHIVE", arch.status_code, (arch.get_json(silent=True) or {}).get("message"))
    assert arch.status_code == 200
    rest = client.post(f"/course_pages/library/{fid}/restore", json={})
    print("RESTORE", rest.status_code, (rest.get_json(silent=True) or {}).get("message"))
    assert rest.status_code == 200
    purge = client.post(f"/course_pages/library/{fid}/purge", json={})
    pj = purge.get_json(silent=True) or {}
    print("PURGE", purge.status_code, pj.get("message") or pj.get("code"))
    assert purge.status_code == 200, pj

    # صفحة المقرر إن وُجدت مجموعة تدريس لهذا المدرس
    with get_connection() as conn:
        cur = conn.cursor()
        tg = cur.execute(
            """
            SELECT id, course_name FROM teaching_groups
            WHERE instructor_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (iid,),
        ).fetchone()
    if tg:
        tgid = tg["id"] if hasattr(tg, "keys") else tg[0]
        cname = tg["course_name"] if hasattr(tg, "keys") else tg[1]
        cp = client.get(
            f"/course_page?course_name={quote(cname)}&teaching_group_id={tgid}"
        )
        ch = cp.get_data(as_text=True)
        cp_ok = {
            "status": cp.status_code == 200,
            "reload_lib": 'id="btnReloadLib"' in ch,
            "mat_del": "mat-del" in ch,
            "lib_hint": "النشطة فقط" in ch or "مكتبي" in ch,
        }
        print("COURSE_PAGE", cname, cp_ok)
        assert all(cp_ok.values()), cp_ok
        shot(ch, os.path.join(OUT, "02_course_page.png"), height=2000)
    else:
        print("COURSE_PAGE skipped (no teaching_groups for instructor)")

    print("INSTRUCTOR_LIBRARY_PREVIEW_OK")


if __name__ == "__main__":
    main()
