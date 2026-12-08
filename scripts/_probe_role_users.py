# -*- coding: utf-8 -*-
"""Find sample users per role for mobile preview."""
from __future__ import annotations

import os
import sys


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")
    from backend.services.utilities import get_connection

    roles = (
        "student",
        "instructor",
        "head_of_department",
        "supervisor",
        "admin_main",
        "system_admin",
        "college_dean",
        "admin",
    )
    with get_connection() as conn:
        cur = conn.cursor()
        for role in roles:
            row = cur.execute(
                """
                SELECT username, role, COALESCE(student_id,''), COALESCE(CAST(instructor_id AS TEXT),'')
                FROM users
                WHERE LOWER(COALESCE(role,'')) = ?
                ORDER BY username
                LIMIT 1
                """,
                (role,),
            ).fetchone()
            print(role, "=>", tuple(row) if row else None)


if __name__ == "__main__":
    main()
