"""Preview add/drop official forms against live DB (run inside web container)."""
from __future__ import annotations

import os
import re
from pathlib import Path


def main() -> None:
    os.chdir("/app")
    import sys

    if "/app" not in sys.path:
        sys.path.insert(0, "/app")
    from app import app
    from backend.services.utilities import get_connection

    app.config["WTF_CSRF_ENABLED"] = False

    with get_connection() as conn:
        cur = conn.cursor()
        rows = cur.execute(
            """
            SELECT student_id,
                   COALESCE(student_name, '') AS student_name,
                   action,
                   COUNT(*) AS n
            FROM registration_changes_log
            WHERE COALESCE(is_hidden, 0) = 0
            GROUP BY student_id, COALESCE(student_name, ''), action
            ORDER BY n DESC
            LIMIT 40
            """
        ).fetchall()

    by_action: dict[str, list[tuple[str, str]]] = {"add": [], "drop": []}
    for r in rows:
        sid = str(r["student_id"] if hasattr(r, "keys") else r[0])
        name = str(r["student_name"] if hasattr(r, "keys") else r[1] or "")
        action = str(r["action"] if hasattr(r, "keys") else r[2] or "").lower()
        if action in by_action:
            by_action[action].append((sid, name))

    add_ids = {s for s, _ in by_action["add"]}
    drop_ids = {s for s, _ in by_action["drop"]}
    both = sorted(add_ids & drop_ids)
    picks: list[tuple[str, str]] = []
    for sid in both[:2]:
        name = next((n for s, n in by_action["add"] if s == sid), sid)
        picks.append((sid, name))
    if not picks and by_action["add"]:
        picks.append(by_action["add"][0])
    if len(picks) < 2 and by_action["drop"]:
        sid, name = by_action["drop"][0]
        if sid not in {p[0] for p in picks}:
            picks.append((sid, name))

    print("PICKS", picks)
    out_dir = Path("/app/frontend/static/_preview")
    out_dir.mkdir(parents=True, exist_ok=True)

    client = app.test_client()
    with client.session_transaction() as sess:
        sess["user"] = "admin-mohamed"
        sess["username"] = "admin-mohamed"
        sess["user_role"] = "system_admin"
        sess["logged_in"] = True
        sess["authenticated"] = True

    results = []
    for sid, name in picks:
        for form_type in ("add", "drop", "status"):
            r = client.post(
                "/students/registration_changes_report/print_form",
                json={"student_id": sid, "form_type": form_type},
            )
            fname = f"{form_type}_{sid}.html"
            path = out_dir / fname
            text = r.get_data(as_text=True)
            # معاينة ثابتة تحت CSP: base نسبي + إزالة nonce حتى يعمل CSS الخارجي
            if r.status_code == 200:
                text = re.sub(
                    r'<base\s+href=["\'][^"\']*["\']\s*/?>',
                    '<base href="/">',
                    text,
                    count=1,
                    flags=re.I,
                )
                text = re.sub(r'\snonce=["\'][^"\']*["\']', "", text)
                text = re.sub(
                    r'https?://localhost/',
                    "/",
                    text,
                    flags=re.I,
                )
            path.write_text(text, encoding="utf-8")
            nums = re.findall(r'class="num">(\d+)</td>', text)
            results.append(
                {
                    "sid": sid,
                    "name": name,
                    "form_type": form_type,
                    "status": r.status_code,
                    "file": f"/static/_preview/{fname}",
                    "len": len(text),
                    "has_btn": 'id="btnPrintForm"' in text,
                    "has_base": "<base href=" in text,
                    "has_css": "add-drop-form-print.css" in text,
                    "nums": nums,
                    "title_ok": ("نموذج" in text),
                }
            )
            print(results[-1])

    index_lines = [
        "<!doctype html><html lang=ar dir=rtl><head><meta charset=utf-8>",
        "<title>معاينة نماذج إضافة/إسقاط</title>",
        "<style>body{font-family:Tahoma,sans-serif;padding:16px}a{display:block;margin:8px 0;font-size:1.05rem}</style>",
        "</head><body><h1>معاينة النماذج</h1>",
    ]
    for row in results:
        label = f"{row['form_type']} — {row['name']} ({row['sid']}) [{row['status']}]"
        if row["status"] == 200:
            index_lines.append(f"<a href='{row['file']}' target='_blank'>{label}</a>")
        else:
            index_lines.append(f"<p style='color:#b00'>{label}</p><pre>{path.read_text(encoding='utf-8')[:300]}</pre>")
    index_lines.append("</body></html>")
    (out_dir / "index.html").write_text("\n".join(index_lines), encoding="utf-8")
    print("INDEX /static/_preview/index.html")


if __name__ == "__main__":
    main()
