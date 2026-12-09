# -*- coding: utf-8 -*-
from __future__ import annotations

import os
import sys


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")
    from backend.database.database import fetch_table_columns
    from backend.services.utilities import get_connection

    with get_connection() as conn:
        cols = fetch_table_columns(conn, "student_supervisor")
        print("ss_cols", cols)
        cur = conn.cursor()
        users = cur.execute(
            """
            SELECT username, role, COALESCE(is_supervisor, 0) AS is_sup,
                   COALESCE(instructor_id, 0) AS instructor_id
            FROM users
            WHERE lower(COALESCE(role, '')) = 'supervisor'
               OR COALESCE(is_supervisor, 0) = 1
            ORDER BY username
            LIMIT 20
            """
        ).fetchall()
        for u in users or []:
            d = dict(u) if hasattr(u, "keys") else {}
            iid = int(d.get("instructor_id") or 0)
            n = 0
            if iid and "instructor_id" in {c.lower() for c in cols}:
                n = cur.execute(
                    "SELECT COUNT(*) AS n FROM student_supervisor WHERE instructor_id = ?",
                    (iid,),
                ).fetchone()["n"]
            print("user", d.get("username"), d.get("role"), "is_sup", d.get("is_sup"), "iid", iid, "advisees", n)

        pend = cur.execute(
            "SELECT COUNT(*) AS n FROM registration_requests WHERE status = 'pending'"
        ).fetchone()["n"]
        print("pending_all", pend)
        sample = cur.execute(
            """
            SELECT id, student_id, action, course_name, term, status
            FROM registration_requests
            WHERE status = 'pending'
            ORDER BY id DESC
            LIMIT 10
            """
        ).fetchall()
        for r in sample or []:
            print("pend", dict(r))


if __name__ == "__main__":
    main()
