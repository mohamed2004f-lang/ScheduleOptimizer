# -*- coding: utf-8 -*-
"""فحص حي: مفردات صفحة المقرر مقابل course_syllabus_baselines لتصميم آلات."""
from __future__ import annotations

import json
import os
import sys


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")

    from backend.services.utilities import get_connection
    from backend.services.course_pages import (
        _normalize_course,
        _json_list,
        ensure_course_pages_schema,
        _sync_topics_baseline,
        delivery_source_bundle,
    )
    from backend.services.course_delivery import (
        ensure_course_delivery_schema,
        get_active_baseline,
    )

    with get_connection() as conn:
        ensure_course_pages_schema(conn)
        ensure_course_delivery_schema(conn)
        cur = conn.cursor()

        # teaching group 29
        cur.execute(
            """
            SELECT id, course_name, instructor_id, department_id, semester
            FROM teaching_groups WHERE id = 29
            """
        )
        tg = cur.fetchone()
        print("TG29", dict(tg) if tg and hasattr(tg, "keys") else tg)

        cur.execute(
            """
            SELECT course_name, topics_status, objectives_status, outcomes_status,
                   length(COALESCE(topics_json,'')) AS tj_len,
                   locked_at, locked_by, updated_at
            FROM course_catalog_pages
            WHERE course_name ILIKE '%آلات%' OR course_name ILIKE '%الات%'
               OR course_name ILIKE '%Machine%'
            ORDER BY updated_at DESC NULLS LAST
            LIMIT 20
            """
        )
        rows = cur.fetchall()
        print("CATALOG_MATCHES", len(rows))
        for r in rows:
            d = dict(r) if hasattr(r, "keys") else r
            print("CAT", d)

        # Exact names around تصميم
        cur.execute(
            """
            SELECT DISTINCT course_name FROM course_catalog_pages
            WHERE topics_status = 'locked'
            ORDER BY course_name
            """
        )
        locked = [dict(r)["course_name"] if hasattr(r, "keys") else r[0] for r in cur.fetchall()]
        print("LOCKED_COUNT", len(locked))
        for n in locked:
            if "آلات" in n or "الات" in n or "تصميم" in n:
                print("LOCKED_NAME", repr(n), "norm", repr(_normalize_course(n)))

        cur.execute(
            """
            SELECT id, course_name, version, status, semester_label, created_at, approved_at
            FROM course_syllabus_baselines
            ORDER BY id DESC
            LIMIT 30
            """
        )
        bas = cur.fetchall()
        print("BASELINES", len(bas))
        for r in bas:
            d = dict(r) if hasattr(r, "keys") else r
            print("BL", d)

        # Focus course from TG
        if tg:
            cn = dict(tg)["course_name"] if hasattr(tg, "keys") else tg[1]
            print("TG_COURSE", repr(cn), "norm", repr(_normalize_course(cn)))
            cat = None
            try:
                # get catalog row
                cur.execute(
                    """
                    SELECT * FROM course_catalog_pages
                    WHERE lower(trim(course_name)) = lower(trim(?))
                    """,
                    (cn,),
                )
                cat = cur.fetchone()
                if not cat:
                    cur.execute(
                        """
                        SELECT * FROM course_catalog_pages
                        WHERE lower(trim(course_name)) = lower(trim(?))
                        """,
                        (_normalize_course(cn),),
                    )
                    cat = cur.fetchone()
            except Exception as e:
                print("CAT_ERR", e)
            if cat:
                cd = dict(cat)
                topics = _json_list(cd.get("topics_json"))
                print(
                    "CATALOG_HIT",
                    {
                        "course_name": cd.get("course_name"),
                        "topics_status": cd.get("topics_status"),
                        "topics_n": len(topics),
                        "topics_sample": topics[:3],
                    },
                )
            else:
                print("CATALOG_MISS for", repr(cn))
                # fuzzy
                cur.execute(
                    "SELECT course_name, topics_status FROM course_catalog_pages WHERE course_name ILIKE ?",
                    (f"%{cn[:8]}%",),
                )
                print("FUZZY", [dict(x) if hasattr(x, "keys") else x for x in cur.fetchall()])

            bl = get_active_baseline(conn, cn)
            print("ACTIVE_BL_RAW", bool(bl), (bl or {}).get("id"), (bl or {}).get("status"), len((bl or {}).get("topics") or []))
            bl2 = get_active_baseline(conn, _normalize_course(cn))
            print(
                "ACTIVE_BL_NORM",
                bool(bl2),
                (bl2 or {}).get("id"),
                (bl2 or {}).get("course_name"),
                len((bl2 or {}).get("topics") or []),
            )

            # reproduce sync version query bug
            cur.execute(
                """
                SELECT COALESCE(MAX(version), 0) FROM course_syllabus_baselines
                WHERE lower(trim(course_name)) = lower(trim(?))
                """,
                (_normalize_course(cn),),
            )
            ver_row = cur.fetchone()
            print("VER_ROW", ver_row, type(ver_row), getattr(ver_row, "keys", None) and list(ver_row.keys()))
            try:
                ver = int(
                    ver_row[0]
                    if ver_row and not hasattr(ver_row, "keys")
                    else (ver_row["max"] if ver_row else 0) or 0
                ) + 1
                print("VER_OLD_LOGIC", ver)
            except Exception as e:
                print("VER_OLD_LOGIC_FAIL", type(e).__name__, e)

            # try sync via delivery_source_bundle
            try:
                iid = int(dict(tg)["instructor_id"] if hasattr(tg, "keys") else tg[2] or 0)
            except Exception:
                iid = None
            bundle = delivery_source_bundle(
                conn,
                course_name=cn,
                teaching_group_id=29,
                instructor_id=iid or None,
            )
            print(
                "BUNDLE",
                {
                    "topics_locked": bundle.get("topics_locked"),
                    "topics_n": len(bundle.get("topics") or []),
                    "ready_for_report": bundle.get("ready_for_report"),
                },
            )
            bl3 = get_active_baseline(conn, _normalize_course(cn))
            print(
                "AFTER_BUNDLE_BL",
                bool(bl3),
                (bl3 or {}).get("id"),
                len((bl3 or {}).get("topics") or []),
            )


if __name__ == "__main__":
    main()
