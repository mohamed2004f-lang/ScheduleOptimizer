# -*- coding: utf-8 -*-
import os
import sys

os.chdir("/app")
sys.path.insert(0, "/app")
from backend.services.utilities import get_connection

with get_connection() as conn:
    cur = conn.cursor()
    for role in ("student", "instructor", "supervisor", "head_of_department"):
        row = cur.execute(
            """
            SELECT username, role, COALESCE(student_id,''),
                   COALESCE(CAST(instructor_id AS TEXT),'')
            FROM users WHERE LOWER(COALESCE(role,'')) = ?
            ORDER BY username LIMIT 1
            """,
            (role,),
        ).fetchone()
        print(role, "=>", tuple(row) if row else None)
