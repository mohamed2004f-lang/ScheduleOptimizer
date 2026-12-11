# -*- coding: utf-8 -*-
"""قياس تسلسلي مقابل متوازي لرفع Shigley داخل الحاوية."""
from __future__ import annotations

import math
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from io import BytesIO

from werkzeug.datastructures import FileStorage


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")

    from app import app
    from backend.core.auth_constants import SESSION_KEY, SESSION_USER
    from backend.services.utilities import get_connection

    raw = open("/tmp/shigley10.pdf", "rb").read()
    chunk = 2 * 1024 * 1024
    total = math.ceil(len(raw) / chunk)
    app.config["WTF_CSRF_ENABLED"] = False
    print("size_mb", round(len(raw) / 1024 / 1024, 2), "chunks", total)

    def sess(c):
        with c.session_transaction() as s:
            s[SESSION_KEY] = True
            s[SESSION_USER] = "ABDULJAWAD ASHOUR"
            s["username"] = "ABDULJAWAD ASHOUR"
            s["user_role"] = "instructor"
            s["role"] = "instructor"
            s["instructor_id"] = 1
            s["active_mode"] = "instructor"

    def post_chunk(client, uid: str, i: int):
        part = raw[i * chunk : (i + 1) * chunk]
        fs = FileStorage(
            stream=BytesIO(part),
            filename=f"c{i}.bin",
            content_type="application/octet-stream",
        )
        return client.post(
            "/course_pages/library/upload/chunk",
            data={
                "upload_id": uid,
                "index": str(i),
                "total_chunks": str(total),
                "chunk": fs,
            },
            content_type="multipart/form-data",
        )

    def run(label: str, workers: int | None):
        c = app.test_client()
        sess(c)
        t0 = time.perf_counter()
        init = c.post(
            "/course_pages/library/upload/init",
            json={"filename": f"bench_{label}.pdf", "size": len(raw)},
        )
        assert init.status_code == 200, init.get_json()
        uid = init.get_json()["upload_id"]
        if not workers:
            for i in range(total):
                r = post_chunk(c, uid, i)
                assert r.status_code == 200, (i, r.get_json())
        else:

            def one(i: int):
                tc = app.test_client()
                sess(tc)
                r = post_chunk(tc, uid, i)
                return i, r.status_code, r.get_json()

            with ThreadPoolExecutor(max_workers=workers) as ex:
                futs = [ex.submit(one, i) for i in range(total)]
                for fut in as_completed(futs):
                    i, st, j = fut.result()
                    assert st == 200, (i, j)

        done = c.post(
            "/course_pages/library/upload/complete",
            json={
                "upload_id": uid,
                "filename": f"bench_{label}.pdf",
                "size": len(raw),
                "total_chunks": total,
                "title": f"bench {label}",
                "file_type": "reference",
                "folder": "bench",
                "tags": ["bench", label],
            },
        )
        assert done.status_code == 200, done.get_json()
        elapsed = time.perf_counter() - t0
        print(label, "sec", round(elapsed, 3), "id", done.get_json()["id"], "mbps", round((len(raw) / 1024 / 1024) / elapsed, 2))
        return elapsed

    run("seq", None)
    for w in (2, 3, 4):
        run(f"par{w}", w)

    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT COUNT(*) AS n,
                   COUNT(DISTINCT instructor_id) AS instructors,
                   COALESCE(SUM(file_size),0) AS bytes
            FROM instructor_library_files
            WHERE COALESCE(is_archived,0)=0
            """
        )
        row = cur.fetchone()
        print("LIVE_ACTIVE", dict(row) if hasattr(row, "keys") else row)
        cur.execute(
            """
            SELECT instructor_id, COUNT(*) AS n, COALESCE(SUM(file_size),0) AS bytes
            FROM instructor_library_files
            WHERE COALESCE(is_archived,0)=0
            GROUP BY instructor_id
            ORDER BY n DESC
            LIMIT 8
            """
        )
        rows = cur.fetchall()
        for r in rows:
            print("BY_INS", dict(r) if hasattr(r, "keys") else r)


if __name__ == "__main__":
    main()
