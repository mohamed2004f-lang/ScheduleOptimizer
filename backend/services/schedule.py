import sys
import os
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
from flask import Blueprint, request, jsonify, render_template, session, send_file
from backend.core.auth import (
    login_required,
    role_required,
    current_supervisor_effective,
    get_admin_department_scope_id,
    _normalize_role,
)
from collections import defaultdict
import pandas as pd
import logging
import json
import datetime
import base64
from backend.database.database import is_postgresql, schedule_pk_column, fetch_table_columns, table_exists
from backend.core.exceptions import ValidationError
from backend.core.department_scope_policy import (
    student_matches_department,
    resolve_users_list_scope,
    resolve_effective_department_scope_id,
)
from backend.core.faculty_axes import (
    AUTO_DERIVED_AXIS_KEYS,
    FACULTY_AXIS_KEYS,
    VALID_AXIS_STATUS,
    axis_labels_for_api,
    is_editable_axis_key,
    normalize_instructor_name,
    visible_axis_keys,
)

from .utilities import (
    get_connection,
    SEMESTER_LABEL,
    excel_response_from_df,
    pdf_response_from_html,
    log_activity,
    get_schedule_published_at,
    set_schedule_published_at,
    get_schedule_updated_at,
    touch_schedule_updated_at,
    get_current_term,
    schedule_semester_matches_current_term,
    clear_schedule_published_at,
)
from .students import compute_per_student_conflicts, recompute_conflict_report
from . import teaching_groups as tg_svc

logger = logging.getLogger(__name__)

schedule_bp = Blueprint("schedule", __name__)
SCHEDULE_PK_COL = "id"


def _sync_schedule_pk_col(conn):
    global SCHEDULE_PK_COL
    try:
        SCHEDULE_PK_COL = schedule_pk_column(conn)
    except Exception:
        pass
    return SCHEDULE_PK_COL


def _invalidate_schedule_list_cache() -> None:
    """إبطال كاش قائمة صفوف الجدول بعد إضافة/تعديل/حذف."""
    try:
        from backend.core.cache_setup import invalidate_list_prefix

        invalidate_list_prefix("schedule_rows")
    except Exception:
        pass


def _schedule_row_get(row, *names, index=None, default=None):
    """قراءة حقل من صف PG/SQLite بالاسم أولاً (يتجنّب تصادم COALESCE)."""
    if row is None:
        return default
    if hasattr(row, "keys"):
        keys = row.keys()
        for name in names:
            if name in keys:
                try:
                    val = row[name]
                except Exception:
                    continue
                if val is not None:
                    return val
    if index is not None:
        try:
            return row[index]
        except Exception:
            return default
    return default


def _find_schedule_row_for_write(conn, data: dict, sid: int = 0):
    """إيجاد صف الجدول للحذف/التعديل: بالمعرّف ثم بالاسم+اليوم+الوقت بعد التوحيد."""
    _sync_schedule_pk_col(conn)
    pk = SCHEDULE_PK_COL
    cur = conn.cursor()
    id_expr = pk if is_postgresql() else f"COALESCE({pk}, rowid)"
    select_sql = (
        f"SELECT {id_expr} AS section_id, semester, department_id, course_name, day, time, room "
        f"FROM schedule"
    )

    def _as_found(row):
        if row is None:
            return None, 0
        try:
            found_sid = int(_schedule_row_get(row, "section_id", index=0) or 0)
        except (TypeError, ValueError):
            found_sid = 0
        return row, found_sid

    if sid > 0:
        if is_postgresql():
            row = cur.execute(f"{select_sql} WHERE {pk} = ? LIMIT 1", (int(sid),)).fetchone()
        else:
            row = cur.execute(
                f"{select_sql} WHERE {pk} = ? OR rowid = ? LIMIT 1",
                (int(sid), int(sid)),
            ).fetchone()
        found = _as_found(row)
        if found[0] is not None and found[1] > 0:
            return found

    cname = str((data or {}).get("course_name") or "").strip()
    day_raw = str((data or {}).get("day") or "").strip()
    time_raw = str((data or {}).get("time") or "").strip()
    if not cname:
        return None, 0

    day_c = _canonical_schedule_day_label(day_raw)
    time_c = _canonical_time_slot_label(time_raw)
    rows = cur.execute(
        f"{select_sql} WHERE LOWER(TRIM(course_name)) = LOWER(TRIM(?))",
        (cname,),
    ).fetchall()
    matched = []
    for row in rows or []:
        rday = _canonical_schedule_day_label(str(_schedule_row_get(row, "day") or "").strip())
        rtime = _canonical_time_slot_label(str(_schedule_row_get(row, "time") or "").strip())
        if day_c and rday != day_c:
            continue
        if time_c and rtime != time_c:
            continue
        matched.append(row)
    if len(matched) == 1:
        return _as_found(matched[0])
    if len(matched) > 1 and day_c and time_c:
        return _as_found(matched[0])
    # صف واحد بنفس الاسم في الفصل الحالي يكفي إن لم يُرسل يوم/وقت مطابق
    try:
        from backend.services.term_engine import (
            current_term_match_context,
            schedule_semester_matches_term_context,
        )

        ctx = current_term_match_context(conn)
        current_hits = []
        for row in rows or []:
            sem = str(_schedule_row_get(row, "semester") or "").strip()
            if ctx and schedule_semester_matches_term_context(sem, ctx):
                if (not day_c or _canonical_schedule_day_label(str(_schedule_row_get(row, "day") or "")) == day_c) and (
                    not time_c or _canonical_time_slot_label(str(_schedule_row_get(row, "time") or "")) == time_c
                ):
                    current_hits.append(row)
        if len(current_hits) == 1:
            return _as_found(current_hits[0])
    except Exception:
        pass
    return None, 0


VALID_LECTURE_STATUS = frozenset({"planned", "done", "postponed", "compensated"})
VALID_ANNOUNCEMENT_TYPES = frozenset({"general", "postponement", "makeup", "extra_lecture"})
VALID_FACULTY_ASSIGNMENT_TYPES = frozenset({"course", "committee", "service", "quality", "supervision"})
VALID_FACULTY_LOG_TYPES = frozenset({"communication", "supervision_session", "quality_report"})
VALID_FACULTY_LOG_APPROVAL = frozenset({"draft", "submitted", "approved", "rejected"})


def _tuples_for_current_term(tuples: list, term_label: str) -> list:
    if not term_label:
        return []
    out = []
    for t in tuples or []:
        sem = t[6] if t and len(t) > 6 else ""
        if schedule_semester_matches_current_term(sem, term_label):
            out.append(t)
    return out


def _current_term_label_safe(conn) -> str:
    try:
        from backend.services.term_engine import current_term_match_context

        ctx = current_term_match_context(conn) or {}
        label = (ctx.get("ops_label") or ctx.get("raw_label") or "").strip()
        if label:
            return label
        tname, tyear = get_current_term(conn=conn)
        return f"{(tname or '').strip()} {(tyear or '').strip()}".strip() or SEMESTER_LABEL
    except Exception:
        return SEMESTER_LABEL


def _norm_course_key(name: str) -> str:
    return (name or "").strip().lower()


def _faculty_cycle_lock_key(term_label: str) -> str:
    return f"faculty_cycle_lock::{(term_label or '').strip()}"


def _is_faculty_cycle_locked(conn, term_label: str) -> bool:
    key = _faculty_cycle_lock_key(term_label)
    row = conn.cursor().execute(
        "SELECT COALESCE(value_json,'false') FROM app_settings WHERE key = ? LIMIT 1",
        (key,),
    ).fetchone()
    val = (row[0] if row else "false") or "false"
    return str(val).strip().lower() in ("1", "true", "yes", "on")


def _set_faculty_cycle_locked(conn, term_label: str, locked: bool, actor: str):
    key = _faculty_cycle_lock_key(term_label)
    now = datetime.datetime.utcnow().isoformat()
    conn.cursor().execute(
        """
        INSERT INTO app_settings (key, value_json, updated_at, updated_by)
        VALUES (?, ?, ?, ?)
        ON CONFLICT (key) DO UPDATE SET
            value_json = EXCLUDED.value_json,
            updated_at = EXCLUDED.updated_at,
            updated_by = EXCLUDED.updated_by
        """,
        (key, "true" if locked else "false", now, actor),
    )
    conn.commit()


def _append_governance_audit(conn, actor: str, action: str, scope_type: str, scope_id: str, old_value: str = "", new_value: str = "", reason: str = ""):
    now = datetime.datetime.utcnow().isoformat()
    conn.cursor().execute(
        """
        INSERT INTO governance_audit_logs (ts, actor, action, scope_type, scope_id, old_value, new_value, reason)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (now, actor or "", action or "", scope_type or "", scope_id or "", old_value or "", new_value or "", reason or ""),
    )


def _has_section_evidence(cur, section_id: int, instructor_id: int) -> bool:
    plan = cur.execute(
        """
        SELECT 1 FROM faculty_course_plans
        WHERE section_id = ? AND instructor_id = ?
          AND COALESCE(lecture_status,'planned') IN ('done', 'compensated')
        LIMIT 1
        """,
        (section_id, instructor_id),
    ).fetchone()
    if plan:
        return True
    ann = cur.execute(
        """
        SELECT 1 FROM faculty_course_announcements
        WHERE section_id = ? AND instructor_id = ?
        LIMIT 1
        """,
        (section_id, instructor_id),
    ).fetchone()
    if ann:
        return True
    closure = cur.execute(
        """
        SELECT 1 FROM course_closure_reports
        WHERE section_id = ? AND instructor_id = ?
          AND COALESCE(status,'draft') IN ('submitted', 'approved')
        LIMIT 1
        """,
        (section_id, instructor_id),
    ).fetchone()
    if closure:
        return True
    log_ok = cur.execute(
        """
        SELECT 1
        FROM faculty_assignment_logs l
        JOIN faculty_assignments a ON a.id = l.assignment_id
        WHERE l.instructor_id = ?
          AND COALESCE(l.approval_status,'draft') = 'approved'
          AND (l.section_id = ? OR a.section_id = ?)
        LIMIT 1
        """,
        (instructor_id, section_id, section_id),
    ).fetchone()
    return bool(log_ok)


def _ensure_schedule_version_tables(cur):
    # الجداول تُنشأ عبر Alembic على PostgreSQL؛ DDL الخاص بـ SQLite هنا يفشل (AUTOINCREMENT).
    if is_postgresql():
        return
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS schedule_versions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            semester TEXT NOT NULL,
            version_no INTEGER NOT NULL DEFAULT 1,
            snapshot_json TEXT DEFAULT '',
            generated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            generated_by TEXT DEFAULT '',
            note TEXT DEFAULT '',
            is_published INTEGER NOT NULL DEFAULT 0,
            UNIQUE (semester, version_no)
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS schedule_version_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            schedule_version_id INTEGER NOT NULL,
            event_type TEXT NOT NULL,
            event_time TEXT DEFAULT CURRENT_TIMESTAMP,
            actor TEXT DEFAULT '',
            details TEXT DEFAULT ''
        )
        """
    )


def _create_schedule_version(conn, event_type: str, note: str = "", is_published: bool = False):
    _sync_schedule_pk_col(conn)
    cur = conn.cursor()
    _ensure_schedule_version_tables(cur)
    try:
        tname, tyear = get_current_term(conn=conn)
        semester = f"{(tname or '').strip()} {(tyear or '').strip()}".strip() or SEMESTER_LABEL
    except Exception:
        semester = SEMESTER_LABEL

    # توحيد الأوقات المعكوسة في الجدول الحي قبل التقاط اللقطة
    try:
        _auto_normalize_schedule_times_in_db(conn)
    except Exception:
        logger.exception("auto normalize schedule times before snapshot failed")

    rows = cur.execute(
        f"""
        SELECT {SCHEDULE_PK_COL} AS section_id,
               COALESCE(course_name, '') AS course_name,
               COALESCE(day, '') AS day,
               COALESCE(time, '') AS time,
               COALESCE(room, '') AS room,
               COALESCE(instructor, '') AS instructor,
               COALESCE(semester, '') AS semester,
               COALESCE(instructor_id, 0) AS instructor_id
        FROM schedule
        ORDER BY day, time, course_name, {SCHEDULE_PK_COL}
        """
    ).fetchall()
    items = []
    for r in rows:
        try:
            section_id = int(r["section_id"] or 0)
        except (TypeError, ValueError, KeyError):
            section_id = 0
        try:
            instructor_id = int(r["instructor_id"] or 0)
        except (TypeError, ValueError, KeyError):
            instructor_id = 0
        day = _canonical_schedule_day_label(str(r["day"] or "").strip())
        time = _canonical_time_slot_label(str(r["time"] or "").strip())
        items.append(
            {
                "section_id": section_id,
                "course_name": (r["course_name"] or "").strip(),
                "day": day,
                "time": time,
                "room": (r["room"] or "").strip(),
                "instructor": (r["instructor"] or "").strip(),
                "semester": (r["semester"] or "").strip(),
                "instructor_id": instructor_id if instructor_id > 0 else None,
            }
        )

    try:
        term_key = _current_term_key_suffix(conn)
        cfg = [
            _canonical_time_slot_label(s)
            for s in (_get_time_slots_setting(conn).get("slots") or [])
            if _looks_like_time_slot(_canonical_time_slot_label(s))
        ]
    except Exception:
        term_key = semester
        cfg = []

    # أعمدة اللقطة مستقلة عن إعدادات الفصل الحالية لاحقاً:
    # أوقات الصفوف أولاً، ثم التقسيمات المحفوظة التي لها صفوف، مرتّبة زمنياً.
    row_times = _times_from_snapshot_rows(items)
    row_set = set(row_times)
    time_slots = _sort_time_slots(
        list(dict.fromkeys([t for t in cfg if t in row_set] + row_times))
    )
    if not time_slots:
        time_slots = _sort_time_slots(cfg) or _default_time_slots()

    actor = (session.get("user") or session.get("username") or "").strip() or "system"
    now = datetime.datetime.utcnow().isoformat()
    max_row = cur.execute(
        "SELECT COALESCE(MAX(version_no),0) FROM schedule_versions WHERE semester = ?",
        (semester,),
    ).fetchone()
    version_no = int((max_row[0] if max_row and max_row[0] is not None else 0) or 0) + 1
    snapshot = {
        "schema_version": SCHEDULE_SNAPSHOT_SCHEMA_VERSION,
        "semester": semester,
        "term_key": term_key,
        "time_slots": time_slots,
        "captured_at": now,
        "captured_by": actor,
        "row_count": len(items),
        "rows": items,
    }
    if is_postgresql():
        row_new = cur.execute(
            """
            INSERT INTO schedule_versions
            (semester, version_no, snapshot_json, generated_at, generated_by, note, is_published)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (
                semester,
                version_no,
                json.dumps(snapshot, ensure_ascii=False),
                now,
                actor,
                (note or ""),
                1 if is_published else 0,
            ),
        ).fetchone()
        ver_id = int(row_new[0]) if row_new else 0
    else:
        cur.execute(
            """
            INSERT INTO schedule_versions
            (semester, version_no, snapshot_json, generated_at, generated_by, note, is_published)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                semester,
                version_no,
                json.dumps(snapshot, ensure_ascii=False),
                now,
                actor,
                (note or ""),
                1 if is_published else 0,
            ),
        )
        ver_id = int(cur.lastrowid or 0)
    cur.execute(
        """
        INSERT INTO schedule_version_events
        (schedule_version_id, event_type, event_time, actor, details)
        VALUES (?, ?, ?, ?, ?)
        """,
        (ver_id, (event_type or "manual"), now, actor, (note or "")),
    )
    conn.commit()
    return {"id": ver_id, "semester": semester, "version_no": version_no, "generated_at": now}

def _time_to_minutes_hhmm(s: str):
    try:
        s = (s or "").strip()
        if len(s) != 5 or s[2] != ":":
            return None
        hh = int(s[0:2])
        mm = int(s[3:5])
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return hh * 60 + mm
    except Exception:
        return None
    return None


def _parse_time_range_to_minutes(time_str: str):
    """
    يدعم: 09:00-13:00 ، 13:00-09:00 ، 09:00 - 11:00 ، 09:00/11:00 ...
    يرجع (start_min, end_min) أو (None, None)
    """
    if not time_str:
        return (None, None)
    v = str(time_str).strip()
    for sep in ["-", "–", "—", "/", "\\", " to "]:
        if sep in v:
            parts = [p.strip() for p in v.split(sep, 1)]
            if len(parts) == 2:
                a = _time_to_minutes_hhmm(parts[0])
                b = _time_to_minutes_hhmm(parts[1])
                if a is None or b is None:
                    return (None, None)
                if b < a:
                    a, b = b, a
                return (a, b)
    # single
    a = _time_to_minutes_hhmm(v)
    return (a, a) if a is not None else (None, None)


def _ranges_overlap(a1, a2, b1, b2) -> bool:
    if a1 is None or a2 is None or b1 is None or b2 is None:
        return False
    return max(a1, b1) < min(a2, b2)


def _current_term_key_suffix(conn) -> str:
    name, year = get_current_term(conn=conn)
    label = f"{(name or '').strip()} {(year or '').strip()}".strip()
    return label or "UNKNOWN_TERM"


def _now_iso_z() -> str:
    return datetime.datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


def _setting_key_time_slots(conn, department_id: int | None = None) -> str:
    base = "time_slots::" + _current_term_key_suffix(conn)
    if department_id is not None and int(department_id) > 0:
        return f"{base}::dept:{int(department_id)}"
    return base


def _setting_key_time_slots_by_day(conn, department_id: int | None = None) -> str:
    base = "time_slots_by_day::" + _current_term_key_suffix(conn)
    if department_id is not None and int(department_id) > 0:
        return f"{base}::dept:{int(department_id)}"
    return base


def _resolve_time_slots_department_id(conn) -> int | None:
    """قسم نطاق الفاعل لتقسيمات الوقت (لكل قسم مفتاح مستقل)."""
    try:
        scope = _effective_schedule_department_scope_id(conn)
        if scope is not None and int(scope) > 0:
            return int(scope)
    except Exception:
        pass
    try:
        dep = _resolve_actor_department_id(conn)
        if dep is not None and int(dep) > 0:
            return int(dep)
    except Exception:
        pass
    return None


def _migrate_legacy_time_slots_once(conn, department_id: int, *, by_day: bool = False) -> None:
    """استنساخ المفتاح الكلّي القديم إلى مفتاح القسم عند أول قراءة."""
    if not department_id or int(department_id) <= 0:
        return
    dept_key = (
        _setting_key_time_slots_by_day(conn, department_id)
        if by_day
        else _setting_key_time_slots(conn, department_id)
    )
    legacy_key = (
        _setting_key_time_slots_by_day(conn, None)
        if by_day
        else _setting_key_time_slots(conn, None)
    )
    cur = conn.cursor()
    exists = cur.execute(
        "SELECT 1 FROM app_settings WHERE key = ? LIMIT 1", (dept_key,)
    ).fetchone()
    if exists:
        return
    legacy = cur.execute(
        "SELECT value_json FROM app_settings WHERE key = ? LIMIT 1", (legacy_key,)
    ).fetchone()
    if not legacy:
        return
    raw = (legacy[0] if isinstance(legacy, (list, tuple)) else legacy["value_json"]) or ""
    if not str(raw).strip():
        return
    actor = "system:time_slots_migrate"
    try:
        data = json.loads(raw)
        _save_app_setting_json(conn, dept_key, data if isinstance(data, dict) else {"slots": data}, actor)
        try:
            conn.commit()
        except Exception:
            pass
    except Exception:
        logger.exception("migrate legacy time slots failed key=%s", dept_key)


def _default_time_slots() -> list:
    return [
        "09:00-11:00",
        "11:00-12:00",
        "12:00-13:00",
        "13:00-14:00",
        "14:00-15:00",
        "15:00-16:00",
        "16:00-17:00",
    ]


def _normalize_time_slot_str(s: str) -> str:
    return (s or "").strip()


def _validate_time_slot_format(s: str) -> bool:
    # صيغة بسيطة: HH:MM-HH:MM
    try:
        s = _normalize_time_slot_str(s)
        if not s or "-" not in s:
            return False
        a, b = [p.strip() for p in s.split("-", 1)]
        def ok(p):
            if len(p) != 5 or p[2] != ":":
                return False
            hh = int(p[0:2])
            mm = int(p[3:5])
            return 0 <= hh <= 23 and 0 <= mm <= 59
        return ok(a) and ok(b)
    except Exception:
        return False


def _canonical_time_slot_label(time_str: str) -> str:
    """توحيد HH:MM-HH:MM مع قلب المدى إن كان النهاية قبل البداية (مثل 13:00-09:00)."""
    s = _normalize_time_slot_str(time_str)
    if not s or "-" not in s:
        return s
    try:
        a, b = [p.strip() for p in s.split("-", 1)]

        def pad_part(p: str) -> str:
            if ":" not in p:
                return p
            hh_s, mm_s = p.split(":", 1)
            return f"{int(hh_s):02d}:{int(mm_s[:2]):02d}"

        a_pad = pad_part(a)
        b_pad = pad_part(b)
        try:
            a_min = int(a_pad[0:2]) * 60 + int(a_pad[3:5])
            b_min = int(b_pad[0:2]) * 60 + int(b_pad[3:5])
            if a_min > b_min:
                a_pad, b_pad = b_pad, a_pad
        except Exception:
            pass
        return f"{a_pad}-{b_pad}"
    except Exception:
        return s


def _sort_time_slots(slots: list[str]) -> list[str]:
    def _key(s: str):
        start, _end = _parse_time_range_to_minutes(s)
        return (start if start is not None else 10**9, s)

    return sorted([str(x).strip() for x in (slots or []) if str(x).strip()], key=_key)


def _resolve_matrix_time_column(time: str, columns: list[str]) -> str | None:
    if not time or not columns:
        return None
    cn = _canonical_time_slot_label(time)
    for c in columns:
        if _canonical_time_slot_label(c) == cn:
            return c
    return cn if cn in columns else None


def _auto_normalize_schedule_times_in_db(conn) -> int:
    """يحدّث schedule.time للأوقات المعكوسة/غير الموحّدة. يُرجع عدد الصفوف المحدّثة."""
    cur = conn.cursor()
    rows = cur.execute(
        """
        SELECT DISTINCT COALESCE(time, '') AS time
        FROM schedule
        WHERE COALESCE(time, '') <> ''
        """
    ).fetchall()
    updated = 0
    for r in rows or []:
        try:
            old = str(r["time"] if hasattr(r, "keys") else r[0] or "").strip()
        except Exception:
            old = str(r[0] or "").strip() if r else ""
        new = _canonical_time_slot_label(old)
        if not new or new == old or not _looks_like_time_slot(new):
            continue
        cur.execute("UPDATE schedule SET time = ? WHERE time = ?", (new, old))
        updated += int(cur.rowcount or 0)
    return updated


def _get_time_slots_setting(conn, department_id: int | None = None) -> dict:
    """يرجع {slots, source, key, term_label, department_id}"""
    dept = department_id if department_id is not None else _resolve_time_slots_department_id(conn)
    if dept is not None and int(dept) > 0:
        try:
            _migrate_legacy_time_slots_once(conn, int(dept), by_day=False)
        except Exception:
            pass
    key = _setting_key_time_slots(conn, dept)
    term_label = _current_term_key_suffix(conn)
    cur = conn.cursor()
    row = cur.execute("SELECT value_json FROM app_settings WHERE key = ? LIMIT 1", (key,)).fetchone()
    if (not row or not (row[0] if isinstance(row, (list, tuple)) else row["value_json"])) and dept:
        # توافق: قراءة المفتاح الكلّي إن لم يُنسخ بعد
        legacy_key = _setting_key_time_slots(conn, None)
        row = cur.execute(
            "SELECT value_json FROM app_settings WHERE key = ? LIMIT 1", (legacy_key,)
        ).fetchone()
    if row and (row[0] if isinstance(row, (list, tuple)) else row["value_json"]):
        raw = (row[0] if isinstance(row, (list, tuple)) else row["value_json"]) or ""
        try:
            data = json.loads(raw)
            slots = data.get("slots") if isinstance(data, dict) else data
            if isinstance(slots, list):
                slots = [_normalize_time_slot_str(x) for x in slots]
                slots = [x for x in slots if x]
                return {
                    "slots": slots,
                    "source": "saved",
                    "key": key,
                    "term_label": term_label,
                    "department_id": dept,
                }
        except Exception:
            pass
    return {
        "slots": _default_time_slots(),
        "source": "default",
        "key": key,
        "term_label": term_label,
        "department_id": dept,
    }


def _get_time_slots_by_day_setting(conn, department_id: int | None = None) -> dict:
    """يرجع {by_day: {day: [slots...]}} أو فارغ إن لم يُحفظ."""
    dept = department_id if department_id is not None else _resolve_time_slots_department_id(conn)
    if dept is not None and int(dept) > 0:
        try:
            _migrate_legacy_time_slots_once(conn, int(dept), by_day=True)
        except Exception:
            pass
    key = _setting_key_time_slots_by_day(conn, dept)
    cur = conn.cursor()
    row = cur.execute("SELECT value_json FROM app_settings WHERE key = ? LIMIT 1", (key,)).fetchone()
    if not row and dept:
        legacy_key = _setting_key_time_slots_by_day(conn, None)
        row = cur.execute(
            "SELECT value_json FROM app_settings WHERE key = ? LIMIT 1", (legacy_key,)
        ).fetchone()
    out: dict[str, list[str]] = {}
    if not row:
        return {"by_day": out, "key": key, "source": "none", "department_id": dept}
    raw = (row[0] if isinstance(row, (list, tuple)) else row["value_json"]) or ""
    try:
        data = json.loads(raw)
        src = data.get("by_day") if isinstance(data, dict) else data
        if isinstance(src, dict):
            for day, slots in src.items():
                d = _canonical_schedule_day_label(str(day or "").strip())
                if not d or not isinstance(slots, list):
                    continue
                cleaned = []
                seen = set()
                for s in slots:
                    lab = _canonical_time_slot_label(_normalize_time_slot_str(str(s or "")))
                    if not lab or not _validate_time_slot_format(lab) or lab in seen:
                        continue
                    seen.add(lab)
                    cleaned.append(lab)
                out[d] = _sort_time_slots(cleaned)
    except Exception:
        pass
    return {"by_day": out, "key": key, "source": "saved" if out else "none", "department_id": dept}


def _union_slots_from_by_day(by_day: dict) -> list[str]:
    seen = set()
    merged = []
    for day in _days_ar():
        for s in (by_day or {}).get(day) or []:
            if s not in seen:
                seen.add(s)
                merged.append(s)
    for day, slots in (by_day or {}).items():
        if day in _days_ar():
            continue
        for s in slots or []:
            if s not in seen:
                seen.add(s)
                merged.append(s)
    return _sort_time_slots(merged)


def _save_app_setting_json(conn, key: str, payload_obj, actor: str) -> None:
    now = _now_iso_z()
    payload = json.dumps(payload_obj, ensure_ascii=False)
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO app_settings (key, value_json, updated_at, updated_by)
        VALUES (?,?,?,?)
        ON CONFLICT (key) DO UPDATE SET
            value_json = EXCLUDED.value_json,
            updated_at = EXCLUDED.updated_at,
            updated_by = EXCLUDED.updated_by
        """,
        (key, payload, now, actor),
    )


def _days_ar() -> list:
    return ['السبت', 'الأحد', 'الإثنين', 'الثلاثاء', 'الأربعاء', 'الخميس']


def _resolve_actor_department_id(conn) -> int | None:
    cur = conn.cursor()
    uname = (session.get("user") or session.get("username") or "").strip()
    if uname:
        try:
            ru = cur.execute(
                "SELECT department_id FROM users WHERE lower(username)=lower(?) LIMIT 1",
                (uname,),
            ).fetchone()
            if ru and ru[0] not in (None, ""):
                return int(ru[0])
        except Exception:
            pass
    try:
        inst_id = int(session.get("instructor_id") or 0)
    except (TypeError, ValueError):
        inst_id = 0
    if inst_id:
        try:
            ri = cur.execute(
                "SELECT department_id FROM instructors WHERE id = ? LIMIT 1",
                (inst_id,),
            ).fetchone()
            if ri and ri[0] not in (None, ""):
                return int(ri[0])
        except Exception:
            pass
    return None


def _effective_schedule_department_scope_id(conn) -> int | None:
    uname = (session.get("user") or session.get("username") or "").strip()
    return resolve_effective_department_scope_id(conn, uname)


def _specialty_blocked_from_general_course(conn, course_name: str | None) -> str | None:
    """
    يمنع رؤساء الأقسام التخصصية من إضافة/تعديل حصص مقررات الاتجاه العام.
    يعيد رسالة خطأ أو None إن مسموح.
    """
    cname = (course_name or "").strip()
    if not cname:
        return None
    try:
        from backend.core.department_scope_policy import (
            course_is_college_general,
            resolve_college_general_department_id,
        )
        from backend.services import schedule_general_overlay as sgo
    except Exception:
        return None
    try:
        if not course_is_college_general(conn, cname):
            return None
    except Exception:
        return None
    role_n = _normalize_role((session.get("user_role") or "").strip())
    if role_n in ("admin", "admin_main", "system_admin"):
        # أدمن بلا نطاق قسم تخصصي: مسموح
        scope = _effective_schedule_department_scope_id(conn)
        if scope is None:
            return None
        gen_id = resolve_college_general_department_id(conn)
        if gen_id and int(scope) == int(gen_id):
            return None
        if not sgo.is_specialty_consumer_department(conn, scope):
            return None
        # أدمن بنطاق تخصصي: نفس القيد
    else:
        scope = _effective_schedule_department_scope_id(conn)
        if scope is None:
            return None
        gen_id = resolve_college_general_department_id(conn)
        if gen_id and int(scope) == int(gen_id):
            return None
        if not sgo.is_specialty_consumer_department(conn, scope):
            return None
    return (
        "مقررات الاتجاه العام تُدار من رئيس قسم الاتجاه العام فقط. "
        "يمكنك متابعة أوقاتها من لوحة الاتجاه العام أو جدول الاتجاه العام الكامل، "
        "ولا تُضاف أو تُعدَّل من جدول قسمك."
    )


def _resolve_schedule_row_department_id(conn, course_name: str | None) -> int | None:
    """قسم صف الجدول: نطاق المنفّذ أولاً، ثم قسم المقرر إن وُجد."""
    uname = (session.get("user") or session.get("username") or "").strip()
    dept_id = resolve_effective_department_scope_id(conn, uname)
    if dept_id is not None:
        return int(dept_id)
    cname = (course_name or "").strip()
    if not cname:
        return None
    try:
        cols = fetch_table_columns(conn, "courses")
    except Exception:
        return None
    if "owning_department_id" not in cols:
        return None
    cur = conn.cursor()
    row = cur.execute(
        """
        SELECT owning_department_id FROM courses
        WHERE LOWER(TRIM(course_name)) = LOWER(TRIM(?))
        LIMIT 1
        """,
        (cname,),
    ).fetchone()
    if not row:
        return None
    raw = row[0] if not hasattr(row, "keys") else row["owning_department_id"]
    if raw in (None, ""):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _teaching_groups_role_ok() -> bool:
    role_n = _normalize_role((session.get("user_role") or "").strip())
    return role_n in ("admin", "admin_main", "head_of_department")


def _teaching_groups_forbidden():
    return jsonify({"status": "error", "message": "غير مصرح"}), 403


def _teaching_groups_scope_department(conn) -> int | None:
    """None = كل الأقسام (أدمن بدون نطاق)، وإلا قسم واحد."""
    return _effective_schedule_department_scope_id(conn)


def _build_schedule_matrix(rows: list, time_slots: list, include_empty: bool) -> dict:
    """
    يبني مصفوفة {day -> {time -> [rows]}} مع تقرير ملحق عن الأوقات الفارغة/غير المطابقة.
    rows: dicts من schedule (day,time,course_name,...)
    """
    # Normalize
    slots_saved = [str(t or "").strip() for t in (time_slots or []) if str(t or "").strip()]
    times_in_data = sorted({str(r.get("time") or "").strip() for r in (rows or []) if str(r.get("time") or "").strip()})

    # أعمدة العرض
    if include_empty:
        columns = list(dict.fromkeys(slots_saved + times_in_data))  # keep order, add nonmatching after
    else:
        # فقط أوقات لديها صفوف + أوقات غير مطابقة لديها صفوف (مضمونة ضمن times_in_data)
        columns = list(times_in_data)
        # نحافظ على ترتيب مقروء: وفق saved slots أولاً ثم باقي الأوقات
        ordered = []
        in_set = set(columns)
        for s in slots_saved:
            if s in in_set and s not in ordered:
                ordered.append(s)
        for t in columns:
            if t not in ordered:
                ordered.append(t)
        columns = ordered

    slot_set = set(slots_saved)
    nonmatching_with_rows = [t for t in times_in_data if t not in slot_set]

    # أوقات محفوظة لكنها فارغة (لا يوجد أي صف بها)
    empty_saved = []
    if slots_saved:
        data_set = set(times_in_data)
        empty_saved = [s for s in slots_saved if s not in data_set]

    # Map day/time -> list of display strings
    matrix = {d: {t: [] for t in columns} for d in _days_ar()}
    for r in rows or []:
        day = str(r.get("day") or "").strip()
        time = str(r.get("time") or "").strip()
        if not day or not time:
            continue
        if day not in matrix:
            # أحياناً قد توجد تسميات مختلفة؛ أنشئها
            if day not in matrix:
                matrix[day] = {t: [] for t in columns}
        if time not in columns:
            # إذا تغيّرت الأعمدة بعد بناء المصفوفة، تجاهل
            continue
        name = (r.get("course_name") or "").strip()
        room = (r.get("room") or "").strip()
        inst = (r.get("instructor") or "").strip()
        extras = []
        if room:
            extras.append(f"ق {room}")
        if inst:
            extras.append(inst)
        suffix = (" — " + " — ".join(extras)) if extras else ""
        matrix[day][time].append(f"{name}{suffix}" if name else suffix.strip(" —"))

    return {
        "columns": columns,
        "matrix": matrix,
        "empty_saved_slots": empty_saved,
        "nonmatching_times": nonmatching_with_rows,
        "times_in_data": times_in_data,
        "saved_slots": slots_saved,
    }


def _load_schedule_rows_for_export(conn) -> list:
    cur = conn.cursor()
    try:
        scols = fetch_table_columns(conn, "schedule")
    except Exception:
        scols = []
    scope = _effective_schedule_department_scope_id(conn)
    role_n = _normalize_role((session.get("user_role") or "").strip())
    dept_sql = ""
    dept_params: tuple = ()
    if (
        scope is not None
        and role_n in ("admin", "admin_main", "head_of_department")
        and "department_id" in scols
    ):
        dept_sql = " AND department_id = ? "
        dept_params = (scope,)
    rows = cur.execute(
        f"""
        SELECT COALESCE(course_name,'') AS course_name,
               COALESCE(day,'') AS day,
               COALESCE(time,'') AS time,
               COALESCE(room,'') AS room,
               COALESCE(instructor,'') AS instructor,
               COALESCE(semester,'') AS semester
        FROM schedule
        WHERE COALESCE(course_name,'') <> ''
          AND COALESCE(day,'') <> ''
          AND COALESCE(time,'') <> ''
          {dept_sql}
        """,
        dept_params,
    ).fetchall()
    return [dict(r) for r in rows] if rows else []


SCHEDULE_SNAPSHOT_SCHEMA_VERSION = 2


def _looks_like_time_slot(value: str) -> bool:
    return _validate_time_slot_format(str(value or "").strip())


def _normalize_snapshot_rows(rows: list | None, *, semester: str = "") -> list[dict]:
    sem_norm = (semester or "").strip().lower()
    out: list[dict] = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        try:
            iid = int(r.get("instructor_id") or 0)
        except (TypeError, ValueError):
            iid = 0
        try:
            sid = int(r.get("section_id") or 0)
        except (TypeError, ValueError):
            sid = 0
        day = _canonical_schedule_day_label(str(r.get("day") or "").strip())
        time_raw = str(r.get("time") or "").strip()
        time = _canonical_time_slot_label(time_raw)
        if time and not _looks_like_time_slot(time):
            if sem_norm and time_raw.strip().lower() == sem_norm:
                time = ""
            elif sem_norm and time.strip().lower() == sem_norm:
                time = ""
        out.append(
            {
                "section_id": sid,
                "course_name": str(r.get("course_name") or "").strip(),
                "day": day,
                "time": time,
                "room": str(r.get("room") or "").strip(),
                "instructor": str(r.get("instructor") or "").strip(),
                "instructor_id": iid if iid > 0 else None,
                "semester": str(r.get("semester") or "").strip(),
            }
        )
    return out


def _snapshot_rows_look_corrupted(rows: list | None) -> bool:
    sample = [r for r in (rows or []) if isinstance(r, dict)][:10]
    if len(sample) < 2:
        return False
    bad = 0
    for r in sample:
        cn = str(r.get("course_name") or "").strip()
        day = str(r.get("day") or "").strip()
        t = str(r.get("time") or "").strip()
        inst = str(r.get("instructor") or "").strip()
        if not cn:
            continue
        if cn == day == t or cn == day == t == inst:
            bad += 1
    return bad >= max(2, len(sample) // 2)


def _times_from_snapshot_rows(rows: list | None) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for r in rows or []:
        t = _canonical_time_slot_label(str((r or {}).get("time") or "").strip())
        if not t or not _looks_like_time_slot(t):
            continue
        if t not in seen:
            seen.add(t)
            ordered.append(t)
    return ordered


def _filter_snapshot_rows_for_matrix(rows: list | None, *, semester: str = "") -> list[dict]:
    """صفوف صالحة للشبكة (توقيت HH:MM-HH:MM)."""
    return [
        r
        for r in _normalize_snapshot_rows(rows, semester=semester)
        if (r.get("time") or "") and _looks_like_time_slot(r.get("time") or "")
    ]


def _time_slots_from_snapshot(conn, snap: dict | None, *, matrix_rows: list | None = None) -> list[str]:
    """
    أعمدة الأرشيف من اللقطة فقط:
    1) time_slots المحفوظة في اللقطة
    2) أوقات الصفوف الصالحة داخل اللقطة
    لا نرجع إلى إعدادات الفصل الحالي حتى لا تتغير معاينة الأرشيف بعد تغيير التقسيمات.
    """
    raw = (snap or {}).get("time_slots")
    if isinstance(raw, list):
        slots = [
            _canonical_time_slot_label(str(s))
            for s in raw
            if str(s).strip() and _looks_like_time_slot(_canonical_time_slot_label(str(s)))
        ]
        slots = list(dict.fromkeys(slots))
        if slots:
            from_rows = _times_from_snapshot_rows(matrix_rows)
            # أضف أي أوقات في البيانات غير موجودة في time_slots المحفوظة
            merged = list(dict.fromkeys(slots + from_rows))
            return _sort_time_slots(merged)
    from_rows = _times_from_snapshot_rows(matrix_rows)
    if from_rows:
        return _sort_time_slots(from_rows)
    return []


def _snapshot_usability(snap: dict | None) -> dict:
    snap = snap if isinstance(snap, dict) else {}
    raw_rows = snap.get("rows") if isinstance(snap.get("rows"), list) else []
    semester = str(snap.get("semester") or "").strip()
    corrupted = _snapshot_rows_look_corrupted(raw_rows)
    matrix_rows = _filter_snapshot_rows_for_matrix(raw_rows, semester=semester)
    usable = (not corrupted) and len(matrix_rows) > 0
    return {
        "usable": usable,
        "corrupted": corrupted,
        "matrix_row_count": len(matrix_rows),
        "row_count": len(raw_rows),
    }


def _build_schedule_version_view(conn, snap: dict, *, include_empty: bool | None = None) -> dict:
    semester = str((snap or {}).get("semester") or "").strip()
    schema_version = int((snap or {}).get("schema_version") or 1)
    raw_rows = (snap or {}).get("rows") if isinstance((snap or {}).get("rows"), list) else []
    usability = _snapshot_usability(snap)
    all_rows = _normalize_snapshot_rows(raw_rows, semester=semester)
    matrix_rows = _filter_snapshot_rows_for_matrix(raw_rows, semester=semester)
    slots = _time_slots_from_snapshot(conn, snap or {}, matrix_rows=matrix_rows)
    if include_empty is None:
        # لا تُظهر أعمدة فارغة من إعدادات قديمة؛ فقط إن وُجدت time_slots في اللقطة وبيانات فعلية
        include_empty = False
    built = _build_schedule_triple_export_matrix(matrix_rows, slots, include_empty=include_empty)
    list_rows = sorted(
        all_rows,
        key=lambda r: (
            r.get("day") or "",
            r.get("time") or "",
            r.get("course_name") or "",
            r.get("instructor") or "",
        ),
    )
    return {
        "columns": built.get("columns") or [],
        "matrix": built.get("matrix") or {},
        "list_rows": list_rows,
        "time_slots": slots,
        "empty_saved_slots": built.get("empty_saved_slots") or [],
        "nonmatching_times": built.get("nonmatching_times") or [],
        "schema_version": schema_version,
        "corrupted": usability["corrupted"],
        "usable": usability["usable"],
        "matrix_row_count": usability["matrix_row_count"],
    }


def _schedule_timetable_html_from_built(built: dict) -> str:
    cols = built.get("columns") or []
    matrix = built.get("matrix") or {}

    def _escape_html(s: str) -> str:
        return (
            str(s or "")
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
        )

    timetable_html = (
        "<table class='timetable timetable--cols3'>"
        "<thead>"
        "<tr>"
        "<th rowspan='2' class='day-header'>اليوم</th>"
        + "".join(f"<th colspan='3' class='time-header'>{_escape_html(c)}</th>" for c in cols)
        + "</tr>"
        "<tr>"
        + "".join(
            "<th class='sub-time-header'>المقرر</th><th class='sub-time-header'>الأستاذ</th><th class='sub-time-header'>القاعة</th>"
            for _ in cols
        )
        + "</tr>"
        "</thead>"
        "<tbody>"
    )
    for day in matrix.keys():
        timetable_html += f"<tr><th class='day-header'>{_escape_html(day)}</th>"
        for c in cols:
            items = matrix[day].get(c) or []
            timetable_html += "<td colspan='3' class='time-slot-cell slot-slot-block'>"
            timetable_html += "<div class='slot-aligned-rows'>"
            if not items:
                timetable_html += "<div class='slot-course-record slot-course-record--empty'>"
                timetable_html += "<div class='slot-cell slot-cell--course'><span class='slot-placeholder'>—</span></div>"
                timetable_html += "<div class='slot-cell slot-cell--inst'><span class='slot-placeholder'>—</span></div>"
                timetable_html += "<div class='slot-cell slot-cell--room'><span class='slot-placeholder'>—</span></div>"
                timetable_html += "</div>"
            else:
                for idx, it in enumerate(items):
                    if idx > 0:
                        timetable_html += "<div class='slot-record-fullsep'></div>"
                    timetable_html += "<div class='slot-course-record'>"
                    timetable_html += f"<div class='slot-cell slot-cell--course'><span class='course-pub-label'>{_escape_html(it.get('course_name') or '')}</span></div>"
                    timetable_html += f"<div class='slot-cell slot-cell--inst'><span class='slot-text'>{_escape_html(it.get('instructor') or '')}</span></div>"
                    timetable_html += f"<div class='slot-cell slot-cell--room'><span class='slot-text'>{_escape_html(it.get('room') or '')}</span></div>"
                    timetable_html += "</div>"
            timetable_html += "</div></td>"
        timetable_html += "</tr>"
    timetable_html += "</tbody></table>"
    return timetable_html


def _schedule_archive_pdf_html(
    *,
    built: dict,
    term_label: str,
    version_no: int,
    generated_at: str,
    generated_by: str,
    is_published: bool,
    note: str = "",
) -> str:
    timetable_html = _schedule_timetable_html_from_built(built)
    now_print = (generated_at or "")[:10] or datetime.datetime.now().strftime("%Y-%m-%d")
    status_ar = "منشور" if is_published else "غير منشور"
    meta_bits = (
        f"الفصل: {term_label or '—'} <span class=\"sep\">|</span> "
        f"التاريخ: {now_print} <span class=\"sep\">|</span> "
        f"النسخة: #{int(version_no or 0)} <span class=\"sep\">|</span> "
        f"الحالة: {status_ar}"
    )
    if generated_by:
        meta_bits += f" <span class=\"sep\">|</span> المنشئ: {generated_by}"
    if note:
        meta_bits += f" <span class=\"sep\">|</span> ملاحظة: {note}"

    appendix_html = ""
    empty_saved = built.get("empty_saved_slots") or []
    nonmatching = built.get("nonmatching_times") or []
    appendix = ""
    if empty_saved:
        appendix += "<p><strong>تقسيمات بدون مقررات:</strong> " + "، ".join(empty_saved) + "</p>"
    if nonmatching:
        appendix += (
            "<p><strong>أوقات في اللقطة خارج التقسيمات المحفوظة:</strong> "
            + "، ".join(nonmatching)
            + "</p>"
        )
    if appendix:
        appendix_html = "<hr/><h3 style='margin:10px 0 6px 0;'>ملحق</h3>" + appendix

    logo_src = "/static/images/mech_logo_small.png"
    try:
        logo_file = os.path.join(
            os.path.dirname(__file__),
            "..",
            "..",
            "frontend",
            "static",
            "images",
            "mech_logo_small.png",
        )
        with open(os.path.abspath(logo_file), "rb") as lf:
            logo_b64 = base64.b64encode(lf.read()).decode("ascii")
            logo_src = f"data:image/png;base64,{logo_b64}"
    except Exception:
        pass

    header_html = f"""
      <div class="hdr official">
        <div class="hdr-col hdr-inst">
          <div class="line">جامعة درنة</div>
          <div class="line">كلية الهندسة</div>
          <div class="line">قسم الهندسة الميكانيكية</div>
        </div>
        <div class="hdr-col hdr-logo">
          <img src="{logo_src}" alt="شعار كلية الهندسة" />
        </div>
        <div class="hdr-col hdr-schedule">
          <div class="line strong">جدول المحاضرات (أرشيف)</div>
          <div class="line">فصل {term_label or '—'}</div>
        </div>
      </div>
      <div class="meta under">{meta_bits}</div>
      <div class="top-rule"></div>
    """

    return f"""
    <html dir="rtl" lang="ar">
    <head>
      <meta charset="utf-8"/>
      <style>
        @page {{ size: A4 landscape; margin: 6mm 6mm 12mm 6mm; }}
        body {{ font-family: Arial, sans-serif; padding-bottom: 10mm; color: #111; }}
        .hdr.official {{
          display: grid;
          grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);
          align-items: start;
          gap: 10px;
          margin-bottom: 1px;
          width: 100%;
          min-height: 95px;
        }}
        .hdr-col {{ line-height: 1.35; font-size: 15px; font-weight: 700; margin-top: 0; padding-top: 0; }}
        .hdr-inst {{ text-align: right; }}
        .hdr-schedule {{ text-align: left; margin-top: 0; padding-top: 0; }}
        .hdr-schedule .line.strong {{ font-size: 17px; }}
        .hdr-logo {{ text-align: center; justify-self: center; margin-top: -2px; }}
        .hdr-logo img {{ width: 82px; height: 82px; object-fit: contain; display: inline-block; vertical-align: top; }}
        .meta {{ color: #444; font-size: 10px; margin-top: 2px; text-align: center; }}
        .meta.under {{ margin-bottom: 1px; }}
        .sep {{ padding: 0 6px; color: #aaa; }}
        .top-rule {{ border-top: 2px solid #000; margin: 1px 0 2px 0; }}
        table.timetable {{ width: 100%; border-collapse: separate; border-spacing: 0; table-layout: fixed; margin-top: 0; border: 1px solid rgba(15,23,42,0.10); border-radius: 8px; }}
        .timetable th, .timetable td {{ border-bottom: 1px solid rgba(15,23,42,0.08); border-left: 1px solid rgba(15,23,42,0.06); padding: 6px 4px; font-size: 9.8px; vertical-align: top; word-wrap: break-word; text-align: center; }}
        .timetable th {{ background: #f8fafc; font-weight: 900; }}
        .timetable th.day-header {{ width: 92px; background: #f1f5f9; }}
        .sub-time-header {{ background: #eef2f7; font-weight: 900; font-size: 9.5px; }}
        .timetable td.time-slot-cell {{ padding: 8px 10px; }}
        .slot-aligned-rows {{ display: flex; flex-direction: column; gap: 0; position: relative; z-index: 2; }}
        .slot-course-record {{ display: grid; grid-template-columns: minmax(0,1.15fr) minmax(0,1fr) minmax(0,0.9fr); gap: 6px 8px; align-items: start; padding: 4px 0; }}
        .slot-course-record--empty {{ opacity: 0.85; }}
        .slot-record-fullsep {{ height: 0; margin: 2px 0 4px; border: 0; border-top: 2px solid rgba(15,23,42,0.16); }}
        .slot-cell {{ min-width: 0; text-align: right; }}
        .slot-text {{ display: block; font-size: 9.8px; font-weight: 700; line-height: 1.25; color: #0f172a; word-break: break-word; }}
        .slot-placeholder {{ color: #94a3b8; font-size: 10px; }}
        .course-pub-label {{ display: block; font-size: 9.8px; font-weight: 700; padding: 3px 4px; border-radius: 6px; background: #e2e8f0; color: #0f172a; line-height: 1.3; }}
        .timetable td.slot-slot-block {{ position: relative; }}
        .timetable td.slot-slot-block::after {{
          content: '';
          position: absolute;
          top: 6px;
          bottom: 6px;
          right: 29.5%;
          border-left: 2px solid rgba(15,23,42,0.65);
          pointer-events: none;
          z-index: 1;
        }}
      </style>
    </head>
    <body>
      {header_html}
      {timetable_html}
      {appendix_html}
    </body>
    </html>
    """


def _build_schedule_triple_export_matrix(rows, time_slots, *, include_empty: bool = False):
    """
    مصفوفة خاصة بالتصدير:
    { day -> { time -> [ {course_name, instructor, room} ] } }
    ليتم عرض التصدير بنفس تنسيق واجهة الجدول (مقرر|أستاذ|قاعة لكل توقيت).
    """
    slots_saved = [str(t or "").strip() for t in (time_slots or []) if str(t or "").strip()]
    times_in_data = sorted({str(r.get("time") or "").strip() for r in (rows or []) if str(r.get("time") or "").strip()})

    if include_empty:
        columns = list(dict.fromkeys(slots_saved + times_in_data))
    else:
        columns = list(times_in_data)
        ordered = []
        in_set = set(columns)
        for s in slots_saved:
            if s in in_set and s not in ordered:
                ordered.append(s)
        for t in columns:
            if t not in ordered:
                ordered.append(t)
        columns = ordered

    slot_set = set(slots_saved)
    nonmatching_with_rows = [t for t in times_in_data if t not in slot_set]

    empty_saved = []
    if slots_saved:
        data_set = set(times_in_data)
        empty_saved = [s for s in slots_saved if s not in data_set]

    matrix = {d: {t: [] for t in columns} for d in _days_ar()}

    ordered_rows = sorted(
        rows or [],
        key=lambda r: (
            str(r.get("day") or "").strip(),
            str(r.get("time") or "").strip(),
            str(r.get("course_name") or "").strip(),
            str(r.get("instructor") or "").strip(),
            str(r.get("room") or "").strip(),
        ),
    )

    for r in ordered_rows:
        day = _canonical_schedule_day_label(str(r.get("day") or "").strip())
        time = _canonical_time_slot_label(str(r.get("time") or "").strip())
        if not day or not time:
            continue
        col = _resolve_matrix_time_column(time, columns)
        if not col:
            continue
        if day not in matrix:
            matrix[day] = {t: [] for t in columns}
        matrix[day][col].append(
            {
                "course_name": str(r.get("course_name") or "").strip(),
                "instructor": str(r.get("instructor") or "").strip(),
                "room": str(r.get("room") or "").strip(),
            }
        )

    return {
        "columns": columns,
        "matrix": matrix,
        "empty_saved_slots": empty_saved,
        "nonmatching_times": nonmatching_with_rows,
        "times_in_data": times_in_data,
        "saved_slots": slots_saved,
    }

# -----------------------------
# عرض/إضافة صفوف الجدول
# -----------------------------

@schedule_bp.route("/rows")
@login_required
def list_schedule_rows():
    from backend.services.term_engine import (
        current_term_match_context,
        schedule_semester_matches_term_context,
    )

    with get_connection() as conn:
        ctx = current_term_match_context(conn)
        term_part = (ctx or {}).get("term_key") or (ctx or {}).get("raw_label") or "none"
        # تسمية التشغيل العربية (خريف …) — مطلوبة لـ teaching_groups / overlay
        ops_label = (
            (ctx or {}).get("ops_label")
            or (ctx or {}).get("raw_label")
            or _current_term_label_safe(conn)
            or ""
        ).strip()
        try:
            from backend.core.cache_setup import cache, list_cache_key

            scope_early = _effective_schedule_department_scope_id(conn)
            dept_cache = int(scope_early) if scope_early is not None else 0
            if cache:
                _ck = list_cache_key(f"schedule_rows:{term_part}:dept:{dept_cache}:v2")
                _hit = cache.get(_ck)
                if isinstance(_hit, list):
                    return jsonify(_hit)
        except Exception:
            pass

        _sync_schedule_pk_col(conn)
        cur = conn.cursor()
        try:
            try:
                scols = fetch_table_columns(conn, "schedule")
            except Exception:
                scols = []
            scope = _effective_schedule_department_scope_id(conn)
            from backend.repositories.schedule_repo import fetch_schedule_rows_with_student_counts

            has_tg = "teaching_group_id" in scols and table_exists(conn, "teaching_groups")
            reg_has_tg = False
            if has_tg:
                reg_cols = {c.lower() for c in fetch_table_columns(conn, "registrations")}
                reg_has_tg = "teaching_group_id" in reg_cols
            dept_id = scope if (scope is not None and "department_id" in scols) else None
            rows = fetch_schedule_rows_with_student_counts(
                cur,
                pk_col=SCHEDULE_PK_COL,
                department_id=dept_id,
                include_teaching_groups=has_tg,
                registrations_has_teaching_group=reg_has_tg,
            )
            result = []
            for r in rows:
                def _cell(key: str, idx: int, default=None):
                    if hasattr(r, "keys"):
                        try:
                            keys = r.keys()
                            if key in keys:
                                return r[key]
                        except Exception:
                            pass
                    try:
                        return r[idx]
                    except Exception:
                        return default

                try:
                    sid_raw = _cell("section_id", 0)
                    if sid_raw in (None, ""):
                        sid_raw = _cell("id", 0)
                    section_id = int(sid_raw) if sid_raw not in (None, "") else 0
                except (TypeError, ValueError):
                    section_id = 0
                item = {
                    "section_id": section_id,
                    "course_name": _cell("course_name", 1, "") or "",
                    "day": _cell("day", 2, "") or "",
                    "time": _cell("time", 3, "") or "",
                    "room": _cell("room", 4, "") or "",
                    "instructor": _cell("instructor", 5, "") or "",
                    "semester": _cell("semester", 6, "") or "",
                    "instructor_id": _cell("instructor_id", 7),
                    "student_count": int(_cell("student_count", 8, 0) or 0),
                }
                if has_tg:
                    gcode = str(
                        _cell("tg_group_code", 11, tg_svc.DEFAULT_GROUP_CODE) or tg_svc.DEFAULT_GROUP_CODE
                    )
                    item["teaching_group_id"] = _cell("teaching_group_id", 9)
                    item["department_id"] = _cell("department_id", 10)
                    item["group_code"] = gcode
                    item["group_code_label"] = tg_svc.group_code_label(gcode)
                    item["teaching_group_label"] = tg_svc.format_teaching_group_label(
                        course_name=str(item.get("course_name") or ""),
                        department_name=str(_cell("tg_department_name", 12, "") or ""),
                        group_code=gcode,
                        instructor_name=str(_cell("tg_instructor_name", 13, "") or item.get("instructor") or ""),
                    )
                    raw_dc = _cell("tg_display_column", 14, None)
                    if raw_dc is not None and raw_dc != "":
                        try:
                            dc_i = int(raw_dc)
                            item["tg_display_column"] = dc_i
                            item["display_column"] = dc_i
                            if 1 <= dc_i <= 3:
                                item["pack_display_column"] = dc_i
                        except (TypeError, ValueError):
                            pass
                if not schedule_semester_matches_term_context(item.get("semester"), ctx):
                    continue
                result.append(item)
            # إثراء فريق التدريس (رئيسي + مساعدون) — الواجهة تعرض المساعد سطراً ثانياً
            try:
                tg_svc.enrich_schedule_rows_instructor_team(conn, result)
            except Exception:
                logger.exception("schedule row instructors enrichment failed")
            try:
                from backend.core.schedule_stage_layout import (
                    enrich_schedule_row_stage_fields,
                    load_course_codes_by_name,
                )

                code_map = load_course_codes_by_name(
                    conn, [str(x.get("course_name") or "") for x in result]
                )
                for item in result:
                    enrich_schedule_row_stage_fields(conn, item, course_code_by_name=code_map)
            except Exception:
                logger.exception("schedule row stage enrichment failed")
            try:
                from backend.core.schedule_stage_layout import (
                    LAYOUT_STAGE_MATRIX,
                    resolve_schedule_layout_mode,
                )
                from backend.services import schedule_display_tracks as sdt

                uname = (session.get("user") or session.get("username") or "").strip()
                layout_mode = resolve_schedule_layout_mode(conn, uname or None)
                # مصفوفة المراحل: لا نُعدّل display_column الآلي لأعمدة الاتجاه العام
                if layout_mode != LAYOUT_STAGE_MATRIX:
                    tracks_n = sdt.DEFAULT_TRACK_COUNT
                    try:
                        from backend.core.department_scope_policy import (
                            actor_manages_college_general_scope,
                            resolve_college_general_department_id,
                        )

                        dept_for_tracks = None
                        if actor_manages_college_general_scope(conn, uname or None):
                            dept_for_tracks = resolve_college_general_department_id(conn)
                        elif dept_id:
                            dept_for_tracks = int(dept_id)
                        if dept_for_tracks:
                            tracks = sdt.list_display_tracks(
                                conn,
                                semester=term_part or None,
                                department_id=int(dept_for_tracks),
                            )
                            tracks_n = len(tracks) or sdt.DEFAULT_TRACK_COUNT
                    except Exception:
                        pass
                    sdt.enrich_schedule_rows_display_columns(conn, result, tracks_n=tracks_n)
            except Exception:
                logger.exception("schedule row display_column enrichment failed")
            try:
                from backend.services import schedule_general_overlay as sgo

                if dept_id:
                    sgo.append_overlay_rows(
                        conn,
                        result,
                        consumer_department_id=int(dept_id),
                        semester=ops_label or None,
                        pk_col=SCHEDULE_PK_COL,
                        term_match_ctx=ctx,
                    )
            except Exception:
                logger.exception("schedule general overlay injection failed")
            try:
                from backend.core.cache_setup import cache, list_cache_key

                if cache:
                    dept_cache = int(dept_id) if dept_id is not None else 0
                    # خزّن القائمة (JSON) لا كائن Response — أضمن عبر العمال/Redis
                    cache.set(
                        list_cache_key(f"schedule_rows:{term_part}:dept:{dept_cache}:v2"),
                        result,
                    )
            except Exception:
                pass
            return jsonify(result)
        except Exception as e:
            logger.error(f"Error in list_schedule_rows: {e}")
            return jsonify([])

# Alias to match frontend calls that use /list_schedule_rows
@schedule_bp.route("/list_schedule_rows")
@login_required
def list_schedule_rows_alias():
    return list_schedule_rows()


# -----------------------------
# مجموعات الاتجاه العام (overlay للأقسام التخصصية)
# -----------------------------

def _general_groups_actor_ok(conn) -> tuple[bool, int | None, bool]:
    """(مسموح, consumer_dept_id, is_force_admin)."""
    from backend.services import schedule_general_overlay as sgo

    role_n = _normalize_role((session.get("user_role") or "").strip())
    is_admin = role_n in ("admin", "admin_main", "system_admin")
    scope = _effective_schedule_department_scope_id(conn)
    if scope is None or not sgo.is_specialty_consumer_department(conn, scope):
        if is_admin:
            return True, scope, True
        return False, scope, False
    if is_admin or role_n in ("head_of_department", "college_dean", "academic_vice_dean"):
        return True, int(scope), is_admin
    return False, scope, False


@schedule_bp.route("/general_groups/options")
@login_required
@role_required(
    "admin",
    "admin_main",
    "system_admin",
    "college_dean",
    "academic_vice_dean",
    "head_of_department",
)
def general_groups_options():
    """خيارات مجموعات GENERAL لمقرر — لرئيس القسم التخصصي."""
    from backend.services import schedule_general_overlay as sgo

    course_name = (request.args.get("course_name") or "").strip()
    semester = (request.args.get("semester") or "").strip() or None
    if not course_name:
        return jsonify({"status": "error", "message": "course_name مطلوب"}), 400
    with get_connection() as conn:
        ok, dept, _force = _general_groups_actor_ok(conn)
        if not ok or not dept:
            return jsonify({"status": "error", "message": "غير متاح لنطاق الاتجاه العام أو بلا قسم"}), 403
        try:
            from backend.services.term_engine import current_term_match_context

            if not semester:
                ctx = current_term_match_context(conn)
                semester = str((ctx or {}).get("raw_label") or (ctx or {}).get("term_key") or "").strip() or None
            payload = sgo.list_general_group_options(
                conn,
                course_name=course_name,
                semester=semester,
                consumer_department_id=int(dept),
            )
            resolved = sgo.resolve_effective_general_groups(
                conn, consumer_department_id=int(dept), semester=semester
            )
            return jsonify(
                {
                    "status": "ok",
                    "department_id": int(dept),
                    **payload,
                    "split_warnings": resolved.get("split_warnings") or [],
                }
            )
        except Exception as e:
            logger.exception("general_groups_options failed")
            return jsonify({"status": "error", "message": str(e)}), 500


@schedule_bp.route("/general_groups/select", methods=["POST"])
@login_required
@role_required(
    "admin",
    "admin_main",
    "system_admin",
    "college_dean",
    "academic_vice_dean",
    "head_of_department",
)
def general_groups_select():
    """متوقف عن النقل الجماعي — يُرجع PER_STUDENT_ONLY ويمسح الربط القسمي القديم."""
    from backend.services import schedule_general_overlay as sgo

    data = request.get_json(silent=True) or {}
    course_name = (data.get("course_name") or "").strip()
    semester = (data.get("semester") or "").strip() or None
    try:
        teaching_group_id = int(data.get("teaching_group_id") or 0)
    except (TypeError, ValueError):
        teaching_group_id = 0
    if not course_name:
        return jsonify({"status": "error", "message": "course_name مطلوب"}), 400

    actor = (session.get("user") or session.get("username") or "").strip()
    with get_connection() as conn:
        ok, dept, force_admin = _general_groups_actor_ok(conn)
        if not ok or not dept:
            return jsonify({"status": "error", "message": "غير مصرح أو نطاق غير تخصصي"}), 403
        try:
            result = sgo.select_general_group_for_department(
                conn,
                course_name=course_name,
                semester=semester,
                teaching_group_id=teaching_group_id,
                consumer_department_id=int(dept),
                actor=actor,
                force_admin=force_admin,
                allow_conflicts=bool(data.get("allow_conflicts")),
            )
            conn.commit()
            try:
                from backend.core.cache_setup import cache

                if cache:
                    cache.clear()
            except Exception:
                pass
            # 409: لم يُنفَّذ نقل — المسار الصحيح هو التعيين الفردي
            status_code = 409 if (result or {}).get("code") == "PER_STUDENT_ONLY" else 200
            return jsonify(result), status_code
        except PermissionError as e:
            return jsonify({"status": "error", "message": str(e), "code": "PUBLISHED_LOCK"}), 403
        except ValueError as e:
            return jsonify({"status": "error", "message": str(e), "code": "VALIDATION"}), 400
        except Exception as e:
            logger.exception("general_groups_select failed")
            try:
                conn.rollback()
            except Exception:
                pass
            return jsonify({"status": "error", "message": str(e)}), 500


@schedule_bp.route("/general_groups/summary")
@login_required
@role_required(
    "admin",
    "admin_main",
    "system_admin",
    "college_dean",
    "academic_vice_dean",
    "head_of_department",
)
def general_groups_summary():
    """اكتشاف مبكر + ملخص مجموعات الاتجاه العام + تنبيهات تغيّر الأوقات."""
    from backend.services import schedule_general_overlay as sgo

    semester = (request.args.get("semester") or "").strip() or None
    with get_connection() as conn:
        ok, dept, _force = _general_groups_actor_ok(conn)
        if not ok or not dept:
            return jsonify(
                {
                    "status": "ok",
                    "applicable": False,
                    "by_course": {},
                    "split_warnings": [],
                    "courses": [],
                    "times_changed_count": 0,
                    "needs_choice_count": 0,
                }
            )
        if not sgo.is_specialty_consumer_department(conn, dept):
            return jsonify(
                {
                    "status": "ok",
                    "applicable": False,
                    "by_course": {},
                    "split_warnings": [],
                    "courses": [],
                    "times_changed_count": 0,
                    "needs_choice_count": 0,
                }
            )
        discovery = sgo.discover_general_courses_for_department(
            conn, consumer_department_id=int(dept), semester=semester
        )
        return jsonify({"status": "ok", **discovery})


@schedule_bp.route("/general_groups/acknowledge", methods=["POST"])
@login_required
@role_required(
    "admin",
    "admin_main",
    "system_admin",
    "college_dean",
    "academic_vice_dean",
    "head_of_department",
)
def general_groups_acknowledge():
    """تأكيد الاطلاع على أوقات مقرر اتجاه عام (إزالة تنبيه التغيّر)."""
    from backend.services import schedule_general_overlay as sgo

    data = request.get_json(silent=True) or {}
    course_name = (data.get("course_name") or "").strip()
    semester = (data.get("semester") or "").strip() or None
    if not course_name:
        return jsonify({"status": "error", "message": "course_name مطلوب"}), 400
    actor = (session.get("user") or session.get("username") or "").strip()
    with get_connection() as conn:
        ok, dept, _force = _general_groups_actor_ok(conn)
        if not ok or not dept:
            return jsonify({"status": "error", "message": "غير مصرح"}), 403
        try:
            result = sgo.acknowledge_general_course_times(
                conn,
                course_name=course_name,
                semester=semester,
                consumer_department_id=int(dept),
                actor=actor,
            )
            conn.commit()
            return jsonify({"status": "ok", **result})
        except ValueError as e:
            return jsonify({"status": "error", "message": str(e)}), 400
        except Exception as e:
            logger.exception("general_groups_acknowledge failed")
            return jsonify({"status": "error", "message": str(e)}), 500


@schedule_bp.route("/general_groups/full_timetable")
@login_required
@role_required(
    "admin",
    "admin_main",
    "system_admin",
    "college_dean",
    "academic_vice_dean",
    "head_of_department",
)
def general_groups_full_timetable():
    """جدول الاتجاه العام بالكامل (عرض مرجعي قابل للطي أسفل جدول القسم)."""
    from backend.services import schedule_general_overlay as sgo

    semester = (request.args.get("semester") or "").strip() or None
    with get_connection() as conn:
        ok, dept, _force = _general_groups_actor_ok(conn)
        # متاح للأقسام التخصصية؛ الأدمن يرى أيضاً
        if not ok:
            return jsonify({"status": "error", "message": "غير مصرح"}), 403
        if dept and not sgo.is_specialty_consumer_department(conn, dept) and not _force:
            return jsonify({"status": "ok", "applicable": False, "rows": [], "count": 0})
        try:
            if not semester:
                semester = _current_term_label_safe(conn)
            payload = sgo.fetch_full_general_timetable(
                conn, semester=semester, pk_col=SCHEDULE_PK_COL
            )
            return jsonify({"status": "ok", "applicable": True, **payload})
        except Exception as e:
            logger.exception("general_groups_full_timetable failed")
            return jsonify({"status": "error", "message": str(e)}), 500


# -----------------------------
# مجموعات التدريس (المرحلة 1)
# -----------------------------

@schedule_bp.route("/teaching_groups")
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def teaching_groups_list():
    semester = (request.args.get("semester") or "").strip() or None
    course_name = (request.args.get("course_name") or "").strip() or None
    with get_connection() as conn:
        scope = _teaching_groups_scope_department(conn)
        groups = tg_svc.list_teaching_groups(
            conn,
            semester=semester,
            department_id=scope,
            course_name=course_name,
        )
    return jsonify({"status": "ok", "groups": groups, "semester": semester})


@schedule_bp.route("/teaching_groups", methods=["POST"])
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def teaching_groups_create():
    data = request.get_json(silent=True) or {}
    with get_connection() as conn:
        scope = _teaching_groups_scope_department(conn)
        dept = int(data.get("department_id") or 0)
        if scope is not None and dept != int(scope):
            return jsonify({"status": "error", "message": "خارج نطاق القسم"}), 403
        try:
            rec = tg_svc.create_teaching_group(
                conn,
                course_name=str(data.get("course_name") or ""),
                semester=str(data.get("semester") or _current_term_label_safe(conn)),
                department_id=dept,
                instructor_id=int(data.get("instructor_id") or 0),
                group_code=str(data.get("group_code") or tg_svc.DEFAULT_GROUP_CODE),
                group_kind=str(data.get("group_kind") or tg_svc.GROUP_KIND_SINGLE),
                capacity_max=data.get("capacity_max"),
                program_course_id=data.get("program_course_id"),
                note=str(data.get("note") or ""),
            )
            section_ids = [int(x) for x in (data.get("section_ids") or []) if int(x) > 0]
            if section_ids and rec.get("id"):
                tg_svc.link_schedule_slots(conn, int(rec["id"]), section_ids)
                rec = tg_svc.get_teaching_group(conn, int(rec["id"])) or rec
        except ValueError as e:
            return jsonify({"status": "error", "message": str(e)}), 400
        except Exception as e:
            logger.error("teaching_groups_create: %s", e)
            return jsonify({"status": "error", "message": "فشل الإنشاء"}), 500
    return jsonify({"status": "ok", "group": rec})


@schedule_bp.route("/teaching_groups/<int:group_id>", methods=["PATCH"])
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def teaching_groups_patch(group_id: int):
    data = request.get_json(silent=True) or {}
    with get_connection() as conn:
        scope = _teaching_groups_scope_department(conn)
        existing = tg_svc.get_teaching_group(conn, int(group_id))
        if not existing:
            return jsonify({"status": "error", "message": "غير موجود"}), 404
        if scope is not None and int(existing.get("department_id") or 0) != int(scope):
            return jsonify({"status": "error", "message": "خارج نطاق القسم"}), 403
        try:
            rec = tg_svc.update_teaching_group(
                conn,
                int(group_id),
                instructor_id=data.get("instructor_id"),
                group_kind=data.get("group_kind"),
                capacity_max=data.get("capacity_max"),
                note=data.get("note"),
                is_active=data.get("is_active"),
            )
            section_ids = data.get("section_ids")
            if section_ids is not None and rec:
                tg_svc.link_schedule_slots(conn, int(group_id), [int(x) for x in section_ids if int(x) > 0])
                rec = tg_svc.get_teaching_group(conn, int(group_id))
        except ValueError as e:
            return jsonify({"status": "error", "message": str(e)}), 400
        except Exception as e:
            logger.error("teaching_groups_patch: %s", e)
            return jsonify({"status": "error", "message": "فشل التحديث"}), 500
    return jsonify({"status": "ok", "group": rec})


@schedule_bp.route("/teaching_groups/<int:group_id>/instructors")
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def teaching_groups_instructors_get(group_id: int):
    with get_connection() as conn:
        scope = _teaching_groups_scope_department(conn)
        existing = tg_svc.get_teaching_group(conn, int(group_id))
        if not existing:
            return jsonify({"status": "error", "message": "غير موجود"}), 404
        if scope is not None and int(existing.get("department_id") or 0) != int(scope):
            return jsonify({"status": "error", "message": "خارج نطاق القسم"}), 403
        tg_svc.backfill_primary_instructors_for_groups(conn)
        team = tg_svc.list_group_instructors(conn, int(group_id))
    return jsonify({
        "status": "ok",
        "teaching_group_id": int(group_id),
        "instructors": team,
        "instructors_display": existing.get("instructors_display")
            or tg_svc.format_instructors_display(
                next((m.get("instructor_name") for m in team if m.get("role") == tg_svc.ROLE_PRIMARY), ""),
                [m.get("instructor_name") for m in team if m.get("role") == tg_svc.ROLE_ASSISTANT],
            ),
    })


@schedule_bp.route("/teaching_groups/<int:group_id>/instructors", methods=["PUT", "POST"])
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def teaching_groups_instructors_put(group_id: int):
    """حفظ فريق المجموعة: { primary_instructor_id, assistant_ids: [] }"""
    data = request.get_json(silent=True) or {}
    with get_connection() as conn:
        scope = _teaching_groups_scope_department(conn)
        existing = tg_svc.get_teaching_group(conn, int(group_id))
        if not existing:
            return jsonify({"status": "error", "message": "غير موجود"}), 404
        if scope is not None and int(existing.get("department_id") or 0) != int(scope):
            return jsonify({"status": "error", "message": "خارج نطاق القسم"}), 403
        primary = int(data.get("primary_instructor_id") or data.get("instructor_id") or 0)
        asst = data.get("assistant_ids") or data.get("assistants") or []
        if isinstance(asst, str):
            asst = [x.strip() for x in asst.split(",") if x.strip()]
        try:
            team = tg_svc.set_group_instructors(
                conn,
                int(group_id),
                primary_instructor_id=primary,
                assistant_ids=[int(x) for x in asst],
            )
            rec = tg_svc.get_teaching_group(conn, int(group_id))
            log_activity(
                "teaching_group_instructors",
                json.dumps(
                    {
                        "teaching_group_id": int(group_id),
                        "primary": primary,
                        "assistants": [int(x) for x in asst],
                    },
                    ensure_ascii=False,
                ),
                actor=session.get("username") or "",
            )
        except ValueError as e:
            return jsonify({"status": "error", "message": str(e)}), 400
        except Exception as e:
            logger.error("teaching_groups_instructors_put: %s", e)
            return jsonify({"status": "error", "message": "فشل حفظ الفريق"}), 500
    return jsonify({"status": "ok", "instructors": team, "group": rec})


@schedule_bp.route("/teaching_groups/setup")
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def teaching_groups_setup_list():
    semester = (request.args.get("semester") or "").strip() or None
    with get_connection() as conn:
        scope = _teaching_groups_scope_department(conn)
        sem = semester or _current_term_label_safe(conn)
        offerings = tg_svc.list_course_offerings_for_setup(
            conn, semester=sem, department_id=scope
        )
        # لا ترحيل كتابة عند كل فتح للصفحة — يبطئ الاستجابة
        audit = tg_svc.audit_teaching_groups(conn, semester=sem, department_id=scope)
        reg_audit = tg_svc.registration_teaching_groups_audit(
            conn, semester=sem, department_id=scope, detail=False
        )
        from backend.core.department_scope_policy import (
            actor_manages_college_general_scope,
            resolve_college_general_department_id,
        )
        from backend.services import schedule_display_tracks as sdt

        uname = (session.get("user") or session.get("username") or "").strip()
        gen_id = resolve_college_general_department_id(conn)
        show_tracks = bool(
            gen_id
            and (
                actor_manages_college_general_scope(conn, uname or None)
                or (scope is not None and int(scope) == int(gen_id))
            )
        )
        tracks_dept = int(gen_id) if show_tracks and gen_id else None
        display_tracks = (
            sdt.list_display_tracks(conn, semester=sem, department_id=tracks_dept)
            if tracks_dept
            else []
        )
        show_pack_columns = False
        try:
            from backend.core.schedule_stage_layout import (
                LAYOUT_STAGE_MATRIX,
                resolve_schedule_layout_mode,
            )

            show_pack_columns = (
                resolve_schedule_layout_mode(conn, uname or None, department_id=scope)
                == LAYOUT_STAGE_MATRIX
            )
        except Exception:
            show_pack_columns = False
    needs_setup = sum(1 for o in offerings if o.get("needs_setup"))
    health = "ok"
    if (audit.get("unlinked_count") or 0) > 0 or (reg_audit.get("unlinked_count") or 0) > 0:
        health = "warn"
    if (audit.get("unlinked_count") or 0) > max(3, int((audit.get("total_slots") or 0) * 0.1)):
        health = "critical"
    # الشاشة تستخدم العدّادات فقط — لا نرسل قوائم كاملة
    return jsonify({
        "status": "ok",
        "semester": sem or "",
        "offerings": offerings,
        "show_display_tracks": show_tracks,
        "show_pack_columns": show_pack_columns,
        "display_tracks_department_id": tracks_dept,
        "display_tracks": display_tracks,
        "audit": {
            "total_slots": audit.get("total_slots"),
            "total_groups": audit.get("total_groups"),
            "unlinked_count": audit.get("unlinked_count"),
            "unlinked_slots": [],
            "slots_without_instructor": audit.get("slots_without_instructor") or [],
            "slots_without_department": audit.get("slots_without_department") or [],
            "empty_groups": audit.get("empty_groups") or [],
            "reg_unlinked_count": reg_audit.get("unlinked_count"),
            "reg_unlinked_registrations": [],
            "needs_setup_count": needs_setup,
            "health": health,
        },
    })


@schedule_bp.route("/teaching_groups/display_tracks", methods=["GET", "PUT"])
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def teaching_groups_display_tracks():
    """قراءة/حفظ أعمدة عرض جدول الاتجاه العام."""
    from backend.core.department_scope_policy import (
        actor_manages_college_general_scope,
        resolve_college_general_department_id,
    )
    from backend.services import schedule_display_tracks as sdt

    with get_connection() as conn:
        uname = (session.get("user") or session.get("username") or "").strip()
        gen_id = resolve_college_general_department_id(conn)
        scope = _teaching_groups_scope_department(conn)
        if not gen_id:
            return jsonify({"status": "error", "message": "قسم الاتجاه العام غير معرّف"}), 400
        allowed = actor_manages_college_general_scope(conn, uname or None) or (
            scope is not None and int(scope) == int(gen_id)
        )
        if not allowed:
            return jsonify({"status": "error", "message": "أعمدة العرض خاصة بالاتجاه العام"}), 403
        sem = (request.args.get("semester") or "").strip()
        if request.method == "PUT":
            data = request.get_json(silent=True) or {}
            sem = str(data.get("semester") or sem or _current_term_label_safe(conn)).strip()
            try:
                saved = sdt.save_display_tracks(
                    conn,
                    semester=sem,
                    department_id=int(gen_id),
                    tracks=list(data.get("tracks") or []),
                )
            except ValueError as e:
                return jsonify({"status": "error", "message": str(e)}), 400
            except Exception as e:
                logger.error("display_tracks_save: %s", e)
                return jsonify({"status": "error", "message": "فشل حفظ أعمدة العرض"}), 500
            return jsonify({
                "status": "ok",
                "semester": sem,
                "department_id": int(gen_id),
                "tracks": saved,
            })
        sem = sem or _current_term_label_safe(conn)
        tracks = sdt.list_display_tracks(conn, semester=sem, department_id=int(gen_id))
        return jsonify({
            "status": "ok",
            "semester": sem or "",
            "department_id": int(gen_id),
            "tracks": tracks,
        })


@schedule_bp.route("/teaching_groups/setup", methods=["POST"])
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def teaching_groups_setup_save():
    data = request.get_json(silent=True) or {}
    with get_connection() as conn:
        scope = _teaching_groups_scope_department(conn)
        dept = int(data.get("department_id") or 0)
        if scope is not None and dept != int(scope):
            return jsonify({"status": "error", "message": "خارج نطاق القسم"}), 403
        try:
            saved = tg_svc.setup_course_offering(
                conn,
                course_name=str(data.get("course_name") or ""),
                semester=str(data.get("semester") or _current_term_label_safe(conn)),
                department_id=dept,
                group_kind=str(data.get("group_kind") or tg_svc.GROUP_KIND_SINGLE),
                groups=list(data.get("groups") or []),
            )
            log_activity(
                "teaching_groups_setup",
                json.dumps(
                    {
                        "course_name": data.get("course_name"),
                        "department_id": dept,
                        "group_kind": data.get("group_kind"),
                        "groups_count": len(saved),
                    },
                    ensure_ascii=False,
                ),
                actor=session.get("username") or "",
            )
        except ValueError as e:
            return jsonify({"status": "error", "message": str(e)}), 400
        except Exception as e:
            logger.error("teaching_groups_setup_save: %s", e)
            return jsonify({"status": "error", "message": "فشل الحفظ"}), 500
    return jsonify({"status": "ok", "groups": saved})


@schedule_bp.route("/teaching_groups/backfill", methods=["POST"])
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def teaching_groups_backfill():
    data = request.get_json(silent=True) or {}
    semester = (data.get("semester") or request.args.get("semester") or "").strip() or None
    with get_connection() as conn:
        scope = _teaching_groups_scope_department(conn)
        sem = semester or _current_term_label_safe(conn)
        stats = tg_svc.backfill_teaching_groups_for_semester(
            conn, semester=sem, department_id=scope
        )
        stats["primary_rows"] = tg_svc.backfill_primary_instructors_for_groups(conn)
    return jsonify({"status": "ok", "semester": sem, "stats": stats})


@schedule_bp.route("/teaching_groups/pipeline", methods=["POST"])
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def teaching_groups_pipeline():
    """ترحيل الفصل دفعة واحدة: حصص + فريق + تسجيلات + تقييمات."""
    data = request.get_json(silent=True) or {}
    semester = (data.get("semester") or request.args.get("semester") or "").strip() or None
    with get_connection() as conn:
        scope = _teaching_groups_scope_department(conn)
        result = tg_svc.run_term_teaching_groups_pipeline(
            conn,
            semester=semester or _current_term_label_safe(conn),
            department_id=scope,
            skip_schedule=bool(data.get("skip_schedule")),
            skip_registrations=bool(data.get("skip_registrations")),
            skip_evaluations=bool(data.get("skip_evaluations")),
        )
        try:
            log_activity(
                "teaching_groups_pipeline",
                json.dumps(
                    {
                        "semester": result.get("semester"),
                        "health": result.get("health"),
                        "audit": result.get("audit"),
                    },
                    ensure_ascii=False,
                ),
                actor=session.get("username") or "",
            )
        except Exception:
            pass
    return jsonify({"status": "ok", **result})


@schedule_bp.route("/teaching_groups/audit")
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def teaching_groups_audit():
    semester = (request.args.get("semester") or "").strip() or None
    with get_connection() as conn:
        scope = _teaching_groups_scope_department(conn)
        sem = semester or _current_term_label_safe(conn)
        audit = tg_svc.audit_teaching_groups(conn, semester=sem, department_id=scope)
    return jsonify({"status": "ok", **audit})


@schedule_bp.route("/teaching_groups/registration_options")
@login_required
def teaching_groups_registration_options():
    """خيارات مجموعات التدريس لتسجيل طالب — لكل مقرر أو مقرر واحد."""
    student_id = (request.args.get("student_id") or "").strip()
    course_name = (request.args.get("course_name") or "").strip() or None
    semester = (request.args.get("semester") or "").strip() or None
    if not student_id:
        return jsonify({"status": "error", "message": "student_id مطلوب"}), 400
    with get_connection() as conn:
        sem = semester or _current_term_label_safe(conn)
        if course_name:
            opts = tg_svc.list_registration_group_options(
                conn, course_name=course_name, semester=sem, student_id=student_id
            )
            return jsonify({
                "status": "ok",
                "semester": sem,
                "course_name": course_name,
                "options": opts,
                "needs_choice": len(opts) > 1,
            })
        courses: set[str] = set()
        # مقررات مرسلة صراحة من واجهة التعديل (تسجيلات حالية + مضافة)
        extra_courses = (request.args.get("courses") or "").strip()
        if extra_courses:
            for part in extra_courses.split(","):
                cn = (part or "").strip()
                if cn:
                    courses.add(cn)
        if table_exists(conn, "registrations"):
            rows = conn.cursor().execute(
                "SELECT DISTINCT course_name FROM registrations WHERE student_id = ?",
                (student_id,),
            ).fetchall()
            courses.update((r[0] or "").strip() for r in rows if (r[0] or "").strip())
        if table_exists(conn, "schedule"):
            sdept = tg_svc.student_department_id(conn, student_id)
            gen_id = 0
            try:
                from backend.core.department_scope_policy import resolve_college_general_department_id

                gen_id = int(resolve_college_general_department_id(conn) or 0)
            except Exception:
                gen_id = 0
            for slot in tg_svc._fetch_schedule_slots_for_semester(conn, sem):
                slot_dept = int(slot.get("department_id") or 0)
                # قسم الطالب أو الاتجاه العام (A/B للمقررات المشتركة/العامة)
                if sdept > 0 and slot_dept not in (0, sdept) and not (gen_id and slot_dept == gen_id):
                    continue
                cn = (slot.get("course_name") or "").strip()
                if cn:
                    courses.add(cn)
        by_course: dict[str, list] = {}
        for cn in sorted(courses):
            opts = tg_svc.list_registration_group_options(
                conn, course_name=cn, semester=sem, student_id=student_id
            )
            if opts:
                by_course[cn] = opts
        return jsonify({
            "status": "ok",
            "semester": sem,
            "options_by_course": by_course,
        })


@schedule_bp.route("/teaching_groups/evaluations/backfill", methods=["POST"])
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def teaching_groups_evaluations_backfill():
    data = request.get_json(silent=True) or {}
    semester = (data.get("semester") or request.args.get("semester") or "").strip() or None
    with get_connection() as conn:
        sem = semester or _current_term_label_safe(conn)
        stats = tg_svc.backfill_course_evaluations_teaching_groups(conn, semester=sem)
    return jsonify({"status": "ok", "semester": sem, "stats": stats})


@schedule_bp.route("/teaching_groups/registrations/backfill", methods=["POST"])
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def teaching_groups_registrations_backfill():
    data = request.get_json(silent=True) or {}
    semester = (data.get("semester") or request.args.get("semester") or "").strip() or None
    with get_connection() as conn:
        scope = _teaching_groups_scope_department(conn)
        sem = semester or _current_term_label_safe(conn)
        stats = tg_svc.backfill_registrations_teaching_groups(
            conn, semester=sem, department_id=scope
        )
    return jsonify({"status": "ok", "semester": sem, "stats": stats})


@schedule_bp.route("/teaching_groups/registrations/audit")
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def teaching_groups_registrations_audit():
    semester = (request.args.get("semester") or "").strip() or None
    with get_connection() as conn:
        scope = _teaching_groups_scope_department(conn)
        sem = semester or _current_term_label_safe(conn)
        audit = tg_svc.registration_teaching_groups_audit(
            conn, semester=sem, department_id=scope
        )
    return jsonify({"status": "ok", **audit})


@schedule_bp.route("/teaching_groups/enrollment_counts")
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def teaching_groups_enrollment_counts():
    semester = (request.args.get("semester") or "").strip() or None
    with get_connection() as conn:
        scope = _teaching_groups_scope_department(conn)
        sem = semester or _current_term_label_safe(conn)
        audit = tg_svc.registration_teaching_groups_audit(
            conn, semester=sem, department_id=scope
        )
    return jsonify({
        "status": "ok",
        "semester": sem,
        "groups": audit.get("group_enrollment_counts") or [],
    })


@schedule_bp.route("/teaching_groups/roster")
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def teaching_groups_roster():
    """روستر توزيع طلبة مقرر على مجموعات التدريس."""
    course_name = (request.args.get("course_name") or "").strip()
    semester = (request.args.get("semester") or "").strip() or None
    dept_raw = (request.args.get("department_id") or "").strip()
    if not course_name:
        return jsonify({"status": "error", "message": "course_name مطلوب"}), 400
    with get_connection() as conn:
        scope = _teaching_groups_scope_department(conn)
        dept = None
        if dept_raw:
            try:
                dept = int(dept_raw)
            except (TypeError, ValueError):
                dept = None
        if scope is not None:
            if dept is None:
                dept = int(scope)
            elif int(dept) != int(scope):
                return jsonify({"status": "error", "message": "خارج نطاق القسم"}), 403
        sem = semester or _current_term_label_safe(conn)
        try:
            roster = tg_svc.list_course_group_roster(
                conn, course_name=course_name, semester=sem, department_id=dept
            )
        except ValueError as e:
            return jsonify({"status": "error", "message": str(e)}), 400
    return jsonify({"status": "ok", **roster})


@schedule_bp.route("/teaching_groups/roster/assign", methods=["POST"])
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def teaching_groups_roster_assign():
    """تعيين أو إزالة طلبة من مجموعة تدريس (دفعي)."""
    data = request.get_json(silent=True) or {}
    try:
        tgid = int(data.get("teaching_group_id") or 0)
    except (TypeError, ValueError):
        tgid = 0
    action = str(data.get("action") or "assign").strip().lower()
    student_ids = data.get("student_ids") or []
    if not isinstance(student_ids, list):
        student_ids = []
    if tgid <= 0:
        return jsonify({"status": "error", "message": "teaching_group_id مطلوب"}), 400
    with get_connection() as conn:
        scope = _teaching_groups_scope_department(conn)
        group = tg_svc.get_teaching_group(conn, tgid)
        if not group:
            return jsonify({"status": "error", "message": "المجموعة غير موجودة"}), 404
        if scope is not None and int(group.get("department_id") or 0) != int(scope):
            return jsonify({"status": "error", "message": "خارج نطاق القسم"}), 403
        try:
            stats = tg_svc.assign_students_to_teaching_group(
                conn,
                teaching_group_id=tgid,
                student_ids=[str(x) for x in student_ids],
                action=action,
            )
        except ValueError as e:
            return jsonify({"status": "error", "message": str(e)}), 400
        except Exception as e:
            logger.error("roster_assign: %s", e)
            return jsonify({"status": "error", "message": "فشل تحديث التوزيع"}), 500
        log_activity(
            "teaching_groups_roster_assign",
            json.dumps(
                {
                    "teaching_group_id": tgid,
                    "action": action,
                    "students": len(student_ids),
                    "stats": stats,
                },
                ensure_ascii=False,
            ),
            actor=session.get("username") or "",
        )
        roster = tg_svc.list_course_group_roster(
            conn,
            course_name=str(group.get("course_name") or ""),
            semester=str(group.get("semester") or ""),
            department_id=int(group.get("department_id") or 0) or None,
        )
    return jsonify({"status": "ok", "stats": stats, "roster": roster})


@schedule_bp.route("/registration_coverage")
@login_required
def registration_coverage():
    """
    مقارنة الجدول الدراسي مقابل التسجيل الفعلي بالمقررات.
    """
    try:
        from backend.services.coverage_insights import (
            coverage_scope_label_ar,
            registered_distinct_course_names,
            schedule_distinct_course_names_for_coverage,
            schedule_other_term_leftover_summary,
        )

        with get_connection() as conn:
            cur = conn.cursor()
            term_label = _current_term_label_safe(conn)
            dep = _effective_schedule_department_scope_id(conn)
            role_cov = _normalize_role((session.get("user_role") or "").strip())
            dept_scoped = (
                dep is not None and role_cov in ("admin", "admin_main", "head_of_department")
            )
            scope_dept = int(dep) if dept_scoped else None
            schedule_names, scope = schedule_distinct_course_names_for_coverage(
                conn,
                cur,
                term_label,
                dept_scope_id=scope_dept,
            )
            # مقررات الاتجاه العام الظاهرة كـ overlay تُعدّ «موجودة في الجدول» للقسم التخصصي
            overlay_covered: list[str] = []
            if scope_dept:
                try:
                    from backend.services import schedule_general_overlay as sgo

                    if sgo.is_specialty_consumer_department(conn, int(scope_dept)):
                        disc = sgo.discover_general_courses_for_department(
                            conn,
                            consumer_department_id=int(scope_dept),
                            semester=term_label,
                        )
                        for c in disc.get("courses") or []:
                            # مغطّى إن ظهرت في overlay أو لها أوقات GENERAL معلنة هذا الفصل
                            if c.get("in_schedule_overlay") or (c.get("slots_preview") or []):
                                nm = str(c.get("course_name") or "").strip()
                                if nm:
                                    overlay_covered.append(nm)
                        # أيضاً صفوف overlay الفعلية
                        for item in sgo.fetch_overlay_schedule_items(
                            conn,
                            consumer_department_id=int(scope_dept),
                            semester=term_label,
                            pk_col=SCHEDULE_PK_COL,
                        ):
                            nm = str(item.get("course_name") or "").strip()
                            if nm:
                                overlay_covered.append(nm)
                except Exception:
                    logger.exception("registration_coverage overlay union failed")
            if overlay_covered:
                schedule_names = list(schedule_names) + overlay_covered
            leftover = schedule_other_term_leftover_summary(
                conn, cur, dept_scope_id=scope_dept
            )
            actor_u = (session.get("user") or session.get("username") or "").strip()
            registered_names = registered_distinct_course_names(cur, conn, actor_username=actor_u)
            sched_keys = {_norm_course_key(n) for n in schedule_names if _norm_course_key(n)}
            reg_keys = {_norm_course_key(n) for n in registered_names if _norm_course_key(n)}

            missing_in_schedule = sorted(
                n for n in registered_names if _norm_course_key(n) and _norm_course_key(n) not in sched_keys
            )
            extra_in_schedule = sorted(
                n for n in schedule_names if _norm_course_key(n) and _norm_course_key(n) not in reg_keys
            )
            scope_ar = coverage_scope_label_ar(scope)
            if dept_scoped:
                if scope == "scoped_no_schedule_course_department_columns":
                    scope_ar = (
                        coverage_scope_label_ar(scope)
                        + " أضف department_id في الجدولة أو owning_department_id في المقررات لقياس الدقة داخل القسم."
                    )
                elif scope_ar:
                    scope_ar = scope_ar + " — الأعداد والقوائم أعلاه تخص مقررات قسم عملك وفق هذا النطاق."
            return jsonify(
                {
                    "term_label": term_label,
                    "schedule_scope": scope,
                    "schedule_scope_ar": scope_ar,
                    "other_term_leftover": leftover,
                    "leftover_warning_ar": leftover.get("warning_ar") or "",
                    "missing_in_schedule": missing_in_schedule,
                    "extra_in_schedule": extra_in_schedule,
                    "counts": {
                        "schedule_distinct": len(sched_keys),
                        "registrations_distinct": len(reg_keys),
                        "other_term_schedule_rows": int(leftover.get("row_count") or 0),
                        "other_term_schedule_courses": int(leftover.get("distinct_courses") or 0),
                    },
                }
            )
    except Exception as exc:
        logger.error("registration_coverage failed: %s", exc, exc_info=True)
        return jsonify({"error": "internal"}), 500


@schedule_bp.route("/instructor_conflicts")
@login_required
def instructor_conflicts():
    """
    تعارضات الأساتذة (Double booking):
    نفس الأستاذ لديه مقرران أو أكثر بنفس اليوم مع تداخل زمني.
    لرئيس القسم: صفوف جدول قسمه فقط (department_id).
    Returns:
      { status:'ok', conflicts:[{instructor, day, start_time, end_time, entries:[{section_id, course_name, time}]}] }
    """
    try:
        with get_connection() as conn:
            _sync_schedule_pk_col(conn)
            cur = conn.cursor()
            scope = _effective_schedule_department_scope_id(conn)
            scols = fetch_table_columns(conn, "schedule")
            dept_sql = ""
            dept_params: list = []
            if scope is not None and "department_id" in (scols or []):
                dept_sql = " AND s.department_id = ? "
                dept_params = [int(scope)]
            try:
                rows = cur.execute(
                    f"""
                    SELECT
                      s.{SCHEDULE_PK_COL} AS section_id,
                      COALESCE(s.course_name,'') AS course_name,
                      COALESCE(s.day,'') AS day,
                      COALESCE(s.time,'') AS time,
                      COALESCE(NULLIF(TRIM(i.name), ''), NULLIF(TRIM(s.instructor), ''), '') AS instructor
                    FROM schedule s
                    LEFT JOIN teaching_group_instructors tgi
                      ON tgi.teaching_group_id = s.teaching_group_id
                    LEFT JOIN instructors i
                      ON i.id = COALESCE(tgi.instructor_id, s.instructor_id)
                    WHERE COALESCE(s.day,'') <> ''
                      AND COALESCE(s.time,'') <> ''
                      AND (
                        COALESCE(NULLIF(TRIM(i.name), ''), NULLIF(TRIM(s.instructor), ''), '') <> ''
                      )
                      {dept_sql}
                    """,
                    tuple(dept_params),
                ).fetchall()
            except Exception:
                rows = cur.execute(
                    f"""
                    SELECT
                      s.{SCHEDULE_PK_COL} AS section_id,
                      COALESCE(s.course_name,'') AS course_name,
                      COALESCE(s.day,'') AS day,
                      COALESCE(s.time,'') AS time,
                      COALESCE(s.instructor,'') AS instructor
                    FROM schedule s
                    WHERE COALESCE(s.instructor,'') <> ''
                      AND COALESCE(s.day,'') <> ''
                      AND COALESCE(s.time,'') <> ''
                      {dept_sql}
                    """,
                    tuple(dept_params),
                ).fetchall()
            # إن لم يوجد جدول الفريق بعد، ارجع للمسار القديم
            if not rows and not table_exists(conn, "teaching_group_instructors"):
                rows = cur.execute(
                    f"""
                    SELECT
                      s.{SCHEDULE_PK_COL} AS section_id,
                      COALESCE(s.course_name,'') AS course_name,
                      COALESCE(s.day,'') AS day,
                      COALESCE(s.time,'') AS time,
                      COALESCE(s.instructor,'') AS instructor
                    FROM schedule s
                    WHERE COALESCE(s.instructor,'') <> ''
                      AND COALESCE(s.day,'') <> ''
                      AND COALESCE(s.time,'') <> ''
                      {dept_sql}
                    """,
                    tuple(dept_params),
                ).fetchall()

        items = []
        for r in rows or []:
            d = dict(r)
            start_min, end_min = _parse_time_range_to_minutes(d.get("time") or "")
            if start_min is None or end_min is None:
                continue
            items.append({
                "section_id": d.get("section_id"),
                "course_name": (d.get("course_name") or "").strip(),
                "day": (d.get("day") or "").strip(),
                "time": (d.get("time") or "").strip(),
                "instructor": (d.get("instructor") or "").strip(),
                "start_min": start_min,
                "end_min": end_min,
            })

        # group by (instructor, day)
        by_key = defaultdict(list)
        for it in items:
            by_key[(it["instructor"], it["day"])].append(it)

        out = []
        for (inst, day), lst in by_key.items():
            # detect overlap groups
            lst = sorted(lst, key=lambda x: (x["start_min"], x["end_min"], x["course_name"]))
            n = len(lst)
            if n < 2:
                continue

            # build graph edges on overlap
            adj = [[] for _ in range(n)]
            for i in range(n):
                for j in range(i + 1, n):
                    if _ranges_overlap(lst[i]["start_min"], lst[i]["end_min"], lst[j]["start_min"], lst[j]["end_min"]):
                        adj[i].append(j)
                        adj[j].append(i)

            seen = set()
            for i in range(n):
                if i in seen or not adj[i]:
                    continue
                # BFS component
                stack = [i]
                comp = []
                seen.add(i)
                while stack:
                    u = stack.pop()
                    comp.append(u)
                    for v in adj[u]:
                        if v not in seen:
                            seen.add(v)
                            stack.append(v)
                if len(comp) < 2:
                    continue
                comp_items = [lst[idx] for idx in comp]
                start_min = min(x["start_min"] for x in comp_items)
                end_min = max(x["end_min"] for x in comp_items)
                out.append({
                    "instructor": inst,
                    "day": day,
                    "start_time": f"{start_min//60:02d}:{start_min%60:02d}",
                    "end_time": f"{end_min//60:02d}:{end_min%60:02d}",
                    "entries": [
                        {"section_id": x["section_id"], "course_name": x["course_name"], "time": x["time"]}
                        for x in sorted(comp_items, key=lambda x: (x["start_min"], x["end_min"], x["course_name"]))
                    ],
                })

        return jsonify({"status": "ok", "conflicts": out}), 200
    except Exception as e:
        logger.error(f"instructor_conflicts failed: {e}", exc_info=True)
        return jsonify({"status": "ok", "conflicts": []}), 200

@schedule_bp.route("/check_conflicts", methods=["POST"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def check_conflicts():
    """
    التحقق من التعارضات قبل إضافة مقرر جديد
    Returns: قائمة بالتعارضات المحتملة
    """
    try:
        data = request.get_json(force=True) or {}
        course_name = data.get("course_name", "").strip()
        day = data.get("day", "").strip()
        time = data.get("time", "").strip()
        
        if not course_name or not day or not time:
            return jsonify({
                "status": "error",
                "message": "بيانات غير كاملة"
            }), 400
        
        # محاكاة إضافة المقرر مؤقتاً للتحقق من التعارضات (بفصل حالي صريح)
        with get_connection() as conn:
            term_name, term_year = get_current_term(conn=conn)
            semester_label = f"{(term_name or '').strip()} {(term_year or '').strip()}".strip()
            if not semester_label:
                return jsonify({"status": "error", "message": "يجب تحديد الفصل الحالي أولاً من الإعدادات"}), 400
            # حفظ حالة الجدول الحالي
            cur = conn.cursor()
            
            # إضافة مؤقتة للجدول
            _iid = data.get("instructor_id")
            try:
                _iid = int(_iid) if _iid is not None and _iid != "" else None
            except (TypeError, ValueError):
                _iid = None
            if is_postgresql():
                row_new = cur.execute(
                    f"""
                    INSERT INTO schedule (course_name, day, time, room, instructor, instructor_id, semester)
                    VALUES (?,?,?,?,?,?,?)
                    RETURNING {SCHEDULE_PK_COL}
                    """,
                    (
                        course_name,
                        day,
                        time,
                        data.get("room", ""),
                        data.get("instructor", ""),
                        _iid,
                        (data.get("semester") or "").strip() or semester_label
                    ),
                ).fetchone()
                try:
                    temp_rowid = int(row_new[0]) if row_new and row_new[0] is not None else 0
                except (TypeError, ValueError):
                    temp_rowid = 0
                if temp_rowid <= 0:
                    row_last = cur.execute(
                        f"""
                        SELECT {SCHEDULE_PK_COL}
                        FROM schedule
                        WHERE LOWER(TRIM(course_name)) = LOWER(TRIM(?))
                          AND day = ?
                          AND time = ?
                          AND COALESCE(semester, '') = ?
                        ORDER BY {SCHEDULE_PK_COL} DESC
                        LIMIT 1
                        """,
                        (
                            course_name,
                            day,
                            time,
                            (data.get("semester") or "").strip() or semester_label,
                        ),
                    ).fetchone()
                    try:
                        temp_rowid = int(row_last[0]) if row_last and row_last[0] is not None else 0
                    except (TypeError, ValueError):
                        temp_rowid = 0
            else:
                cur.execute(
                    """
                    INSERT INTO schedule (course_name, day, time, room, instructor, instructor_id, semester)
                    VALUES (?,?,?,?,?,?,?)
                    """,
                    (
                        course_name,
                        day,
                        time,
                        data.get("room", ""),
                        data.get("instructor", ""),
                        _iid,
                        (data.get("semester") or "").strip() or semester_label
                    ),
                )
                temp_rowid = int(cur.lastrowid or 0)
            
            # حساب التعارضات
            from .students import (
                _get_allowed_student_ids_for_role,
                compute_per_student_conflicts,
                normalize_sid,
            )
            conflicts = compute_per_student_conflicts(conn)
            
            # حذف الإضافة المؤقتة
            if temp_rowid > 0:
                cur.execute(f"DELETE FROM schedule WHERE {SCHEDULE_PK_COL} = ?", (temp_rowid,))
            else:
                # احتياط: تنظيف الصف المؤقت بالحقول الممررة إذا تعذر تحديد المعرّف.
                cur.execute(
                    """
                    DELETE FROM schedule
                    WHERE LOWER(TRIM(course_name)) = LOWER(TRIM(?))
                      AND day = ?
                      AND time = ?
                      AND COALESCE(room, '') = ?
                      AND COALESCE(instructor, '') = ?
                      AND COALESCE(semester, '') = ?
                    """,
                    (
                        course_name,
                        day,
                        time,
                        data.get("room", ""),
                        data.get("instructor", ""),
                        (data.get("semester") or "").strip() or semester_label,
                    ),
                )
            conn.commit()
            
            # تصفية التعارضات المتعلقة بالمقرر الجديد + نطاق القسم/الدور
            allowed_ids = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
            relevant_conflicts = []
            for conflict in conflicts:
                # التحقق إذا كان التعارض يتضمن المقرر الجديد
                conflicting_sections = conflict.get('conflicting_sections', '')
                # لا نعتمد على تطابق نصي للوقت لأن الوقت يُخزّن بأكثر من صيغة (مثلاً 09:00-13:00 مقابل 09:00-11:00).
                # يكفينا تحقق: اليوم + مشاركة المقرر الجديد ضمن المقررات المتعارضة.
                if course_name in conflicting_sections and day == conflict.get('day'):
                    sid = normalize_sid(conflict.get('student_id', ''))
                    if allowed_ids is not None and (not sid or sid not in allowed_ids):
                        continue
                    relevant_conflicts.append({
                        'student_id': conflict.get('student_id', ''),
                        'day': conflict.get('day', ''),
                        'time': time,
                        'conflicting_sections': conflicting_sections
                    })

            # إحضار أسماء الطلبة لتظهر في نافذة التعارضات
            try:
                student_ids = sorted({(c.get("student_id") or "").strip() for c in relevant_conflicts if (c.get("student_id") or "").strip()})
                name_map = {}
                if student_ids:
                    rows2 = cur.execute(
                        "SELECT student_id, COALESCE(student_name,'') as student_name FROM students WHERE student_id IN ({})".format(
                            ",".join("?" for _ in student_ids)
                        ),
                        student_ids,
                    ).fetchall()
                    name_map = {r[0]: (r[1] or "") for r in rows2}

                for c in relevant_conflicts:
                    sid = (c.get("student_id") or "").strip()
                    c["student_name"] = name_map.get(sid, "")
            except Exception:
                # في حال فشل الاستعلام، نترك student_name فارغاً بدون كسر الواجهة
                pass
            
            return jsonify({
                "status": "ok",
                "has_conflicts": len(relevant_conflicts) > 0,
                "conflicts": relevant_conflicts,
                "conflict_count": len(relevant_conflicts)
            }), 200
            
    except Exception as e:
        logger.error(f"Error checking conflicts: {e}", exc_info=True)
        return jsonify({
            "status": "error",
            "message": f"خطأ في التحقق من التعارضات: {str(e)}"
        }), 500

# Original add_row (kept)
def _parse_instructor_id_payload(raw):
    if raw is None or raw == "":
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


@schedule_bp.route("/add_row", methods=["POST"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def add_schedule_row():
    from backend.core.capability_gates import capability_forbidden, session_has_capability

    if not session_has_capability("can_manage_schedule_edit"):
        return capability_forbidden("تعديل الجدول الدراسي غير مسموح لهذا الدور")
    data = request.get_json(force=True)
    required = ["course_name", "day", "time"]
    for k in required:
        if not data.get(k):
            return jsonify({"status": "error", "message": f"{k} مطلوب"}), 400
    try:
        from backend.core.services import ScheduleService
        from backend.services.term_engine import (
            OP_SCHEDULE_WRITE,
            TermOperationError,
            assert_term_operation,
            http_term_blocked,
        )
        from backend.services.term_closure import TermClosedError

        sem = (data.get("semester") or "").strip()
        if not sem:
            with get_connection() as conn:
                sem = _current_term_label_safe(conn)
        if not sem:
            return jsonify({"status": "error", "message": "يجب تحديد الفصل الحالي أولاً من الإعدادات"}), 400

        data["time"] = _canonical_time_slot_label(str(data.get("time") or "").strip())
        data["day"] = _canonical_schedule_day_label(str(data.get("day") or "").strip())
        if not _looks_like_time_slot(data["time"]):
            return jsonify({"status": "error", "message": f"صيغة وقت غير صحيحة: {data.get('time')}"}), 400

        dept_id = None
        with get_connection() as conn:
            blocked = _specialty_blocked_from_general_course(conn, data.get("course_name"))
            if blocked:
                return jsonify(
                    {"status": "error", "message": blocked, "code": "GENERAL_COURSE_LOCKED"}
                ), 403
            dept_id = _resolve_schedule_row_department_id(conn, data.get("course_name"))
            try:
                assert_term_operation(
                    conn,
                    operation=OP_SCHEDULE_WRITE,
                    semester=sem,
                    department_id=dept_id,
                )
            except (TermClosedError, TermOperationError) as exc:
                return http_term_blocked(exc)

        res = ScheduleService.add_schedule_row(
            data.get("course_name"),
            data.get("day"),
            data.get("time"),
            room=data.get("room", ""),
            instructor=data.get("instructor", ""),
            semester=sem,
            instructor_id=_parse_instructor_id_payload(data.get("instructor_id")),
            department_id=dept_id,
        )
        last = res.get("section_id")
        teaching_group_id = None
        try:
            explicit_tg = data.get("teaching_group_id")
            try:
                explicit_tg_i = int(explicit_tg) if explicit_tg not in (None, "") else 0
            except (TypeError, ValueError):
                explicit_tg_i = 0
            gcode_in = (data.get("group_code") or "").strip() or None
            gkind_in = (data.get("group_kind") or "").strip() or None
            with get_connection() as conn:
                touch_schedule_updated_at(conn)
                if last:
                    teaching_group_id = tg_svc.attach_schedule_slot_teaching_group(
                        conn,
                        int(last),
                        teaching_group_id=explicit_tg_i or None,
                        group_code=gcode_in,
                        group_kind=gkind_in,
                    )
                    try:
                        conn.commit()
                    except Exception:
                        pass
        except ValueError as ve:
            return jsonify({"status": "error", "message": str(ve), "code": "TEACHING_GROUP"}), 400
        except Exception:
            logger.exception("attach teaching_group after add_schedule_row failed")
        _invalidate_schedule_list_cache()
    except ValidationError as e:
        return jsonify({"status": "error", "message": str(e)}), 400
    except Exception as e:
        logger.exception("add_schedule_row failed")
        return jsonify({"status": "error", "message": str(e)}), 400

    try:
        log_activity(
            action="add_schedule_row",
            details=f"section_id={last}, course_name={data.get('course_name')}, day={data.get('day')}, time={data.get('time')}, teaching_group_id={teaching_group_id}",
        )
    except Exception:
        pass
    return jsonify({
        "status": "ok",
        "message": "تم إضافة صف إلى الجدول",
        "section_id": last,
        "teaching_group_id": teaching_group_id,
    }), 200

# Alias to match frontend calls that use /add_schedule_row
@schedule_bp.route("/add_schedule_row", methods=["POST"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def add_schedule_row_alias():
    return add_schedule_row()


@schedule_bp.route("/delete_schedule_row", methods=["POST"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def delete_schedule_row():
    from backend.core.capability_gates import capability_forbidden, session_has_capability

    if not session_has_capability("can_manage_schedule_edit"):
        return capability_forbidden("تعديل الجدول الدراسي غير مسموح لهذا الدور")
    """حذف صف من الجدول الدراسي (للأدمن فقط)."""
    data = request.get_json(force=True) or {}
    section_id = data.get("section_id")
    try:
        sid = int(section_id) if section_id not in (None, "") else 0
    except (TypeError, ValueError):
        sid = 0
    try:
        from backend.core.services import ScheduleService
        from backend.services.term_closure import TermClosedError
        from backend.services.term_engine import (
            OP_SCHEDULE_WRITE,
            TermOperationError,
            assert_term_operation,
            http_term_blocked,
        )

        with get_connection() as conn:
            row, sid = _find_schedule_row_for_write(conn, data, sid)
            if row is None or sid <= 0:
                return jsonify(
                    {
                        "status": "error",
                        "message": "الصف غير موجود أو معرّفه غير صالح. حدّث الصفحة ثم أعد المحاولة.",
                    }
                ), 404
            sem = str(_schedule_row_get(row, "semester") or "")
            dept_id = _schedule_row_get(row, "department_id")
            cname = _schedule_row_get(row, "course_name")
            if dept_id is None and cname:
                dept_id = _resolve_schedule_row_department_id(conn, cname)
            # منع حذف صفوف فصل سابق حتى لو ظهر الصف بالخطأ في الواجهة
            try:
                from backend.services.term_engine import (
                    current_term_match_context,
                    schedule_semester_matches_term_context,
                )

                ctx = current_term_match_context(conn)
                if ctx and sem and not schedule_semester_matches_term_context(sem, ctx):
                    label = (ctx.get("ops_label") or ctx.get("raw_label") or "").strip()
                    return jsonify(
                        {
                            "status": "error",
                            "code": "prior_term_row",
                            "message": (
                                "لا يمكن حذف صف من فصل سابق. "
                                f"عدّل جدول الفصل الحالي فقط"
                                + (f" («{label}»)" if label else "")
                                + ". حدّث الصفحة ثم أعد المحاولة."
                            ),
                        }
                    ), 409
            except Exception:
                pass
            try:
                assert_term_operation(
                    conn,
                    operation=OP_SCHEDULE_WRITE,
                    semester=sem or None,
                    department_id=int(dept_id) if dept_id not in (None, "") else None,
                )
            except (TermClosedError, TermOperationError) as exc:
                return http_term_blocked(exc)

        res = ScheduleService.delete_schedule_row(int(sid))
        try:
            with get_connection() as conn:
                touch_schedule_updated_at(conn)
        except Exception:
            pass
        _invalidate_schedule_list_cache()
        try:
            log_activity(action="delete_schedule_row", details=f"section_id={sid}")
        except Exception:
            pass
        return jsonify(res), 200
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 400


@schedule_bp.route("/update_schedule_row", methods=["POST"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def update_schedule_row():
    from backend.core.capability_gates import capability_forbidden, session_has_capability

    if not session_has_capability("can_manage_schedule_edit"):
        return capability_forbidden("تعديل الجدول الدراسي غير مسموح لهذا الدور")
    """تحديث صف في الجدول الدراسي (للأدمن فقط)."""
    data = request.get_json(force=True) or {}
    section_id = data.get("section_id")
    if not section_id:
        return jsonify({"status": "error", "message": "section_id مطلوب"}), 400
    fields = {}
    for k in ("course_name", "day", "time", "room", "instructor", "semester", "instructor_id"):
        if k in data:
            fields[k] = data.get(k)
    if "time" in fields:
        fields["time"] = _canonical_time_slot_label(str(fields.get("time") or "").strip())
        if fields["time"] and not _looks_like_time_slot(fields["time"]):
            return jsonify({"status": "error", "message": f"صيغة وقت غير صحيحة: {fields['time']}"}), 400
    if "day" in fields:
        fields["day"] = _canonical_schedule_day_label(str(fields.get("day") or "").strip())
    try:
        from backend.core.services import ScheduleService
        from backend.services.term_closure import TermClosedError
        from backend.services.term_engine import (
            OP_SCHEDULE_WRITE,
            TermOperationError,
            assert_term_operation,
            http_term_blocked,
        )

        with get_connection() as conn:
            cur = conn.cursor()
            pk = schedule_pk_column(conn)
            row = cur.execute(
                f"SELECT semester, department_id, course_name FROM schedule WHERE {pk} = ? LIMIT 1",
                (int(section_id),),
            ).fetchone()
            sem = (fields.get("semester") or "").strip()
            dept_id = None
            cname = fields.get("course_name")
            if row:
                if hasattr(row, "keys"):
                    if not sem:
                        sem = str(row["semester"] or "")
                    dept_id = row["department_id"]
                    cname = fields.get("course_name") or row["course_name"]
                else:
                    if not sem:
                        sem = str(row[0] or "")
                    dept_id = row[1]
                    cname = fields.get("course_name") or row[2]
                if dept_id is None and cname:
                    dept_id = _resolve_schedule_row_department_id(conn, cname)
            blocked = _specialty_blocked_from_general_course(conn, cname)
            if blocked:
                return jsonify(
                    {"status": "error", "message": blocked, "code": "GENERAL_COURSE_LOCKED"}
                ), 403
            # منع تعديل صفوف فصل سابق
            try:
                from backend.services.term_engine import (
                    current_term_match_context,
                    schedule_semester_matches_term_context,
                )

                ctx = current_term_match_context(conn)
                if ctx and sem and not schedule_semester_matches_term_context(sem, ctx):
                    label = (ctx.get("ops_label") or ctx.get("raw_label") or "").strip()
                    return jsonify(
                        {
                            "status": "error",
                            "code": "prior_term_row",
                            "message": (
                                "لا يمكن تعديل صف من فصل سابق. "
                                f"عدّل جدول الفصل الحالي فقط"
                                + (f" («{label}»)" if label else "")
                                + "."
                            ),
                        }
                    ), 409
            except Exception:
                pass
            try:
                assert_term_operation(
                    conn,
                    operation=OP_SCHEDULE_WRITE,
                    semester=sem or None,
                    department_id=int(dept_id) if dept_id not in (None, "") else None,
                )
            except (TermClosedError, TermOperationError) as exc:
                return http_term_blocked(exc)

        res = ScheduleService.update_schedule_row(int(section_id), **fields)
        teaching_group_id_out = None
        try:
            explicit_tg = data.get("teaching_group_id")
            try:
                explicit_tg_i = int(explicit_tg) if explicit_tg not in (None, "") else 0
            except (TypeError, ValueError):
                explicit_tg_i = 0
            gcode_in = (data.get("group_code") or "").strip() or None
            gkind_in = (data.get("group_kind") or "").strip() or None
            with get_connection() as conn:
                touch_schedule_updated_at(conn)
                try:
                    teaching_group_id_out = tg_svc.attach_schedule_slot_teaching_group(
                        conn,
                        int(section_id),
                        teaching_group_id=explicit_tg_i or None,
                        group_code=gcode_in,
                        group_kind=gkind_in,
                        allow_reassign=True,
                    )
                    try:
                        conn.commit()
                    except Exception:
                        pass
                except ValueError as ve:
                    return jsonify(
                        {"status": "error", "message": str(ve), "code": "TEACHING_GROUP"}
                    ), 400
                # إن تغيّر أستاذ الحصة وكانت مربوطة بمجموعة: حدّث الرئيسي وزامن الحصص
                new_iid = fields.get("instructor_id")
                if new_iid not in (None, ""):
                    try:
                        tgid = int(teaching_group_id_out or 0)
                        if tgid <= 0:
                            pk = schedule_pk_column(conn)
                            row_tg = conn.cursor().execute(
                                f"SELECT teaching_group_id FROM schedule WHERE {pk} = ? LIMIT 1",
                                (int(section_id),),
                            ).fetchone()
                            if row_tg is not None:
                                raw = _schedule_row_get(row_tg, "teaching_group_id", index=0, default=0)
                                tgid = int(raw or 0)
                        if tgid > 0:
                            team = tg_svc.list_group_instructors(conn, tgid)
                            asst = [
                                int(m["instructor_id"])
                                for m in team
                                if m.get("role") != tg_svc.ROLE_PRIMARY
                                and int(m.get("instructor_id") or 0) > 0
                            ]
                            try:
                                tg_svc.set_group_instructors(
                                    conn,
                                    tgid,
                                    primary_instructor_id=int(new_iid),
                                    assistant_ids=asst,
                                )
                            except Exception:
                                tg_svc.ensure_primary_row_for_group(conn, tgid, int(new_iid))
                                tg_svc.sync_schedule_slots_to_primary(conn, tgid)
                    except Exception:
                        logger.exception("sync teaching_group primary after schedule update failed")
        except Exception:
            logger.exception("teaching_group attach after update_schedule_row failed")
        _invalidate_schedule_list_cache()
        try:
            log_activity(
                action="update_schedule_row",
                details=f"section_id={section_id}, teaching_group_id={teaching_group_id_out}",
            )
        except Exception:
            pass
        if isinstance(res, dict):
            res = {**res, "teaching_group_id": teaching_group_id_out}
        return jsonify(res), 200
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 400


# -----------------------------
# أدوات إدارية للأوقات/تفريغ الجدول
# -----------------------------
@schedule_bp.route("/distinct_times")
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def distinct_schedule_times():
    """قائمة الأوقات المخزّنة فعلياً في schedule.time (لأغراض التوحيد/التنظيف)."""
    with get_connection() as conn:
        cur = conn.cursor()
        rows = cur.execute(
            "SELECT DISTINCT COALESCE(time,'') AS time FROM schedule WHERE COALESCE(time,'') <> '' ORDER BY time"
        ).fetchall()
    times = []
    for r in rows or []:
        try:
            times.append((r["time"] if hasattr(r, "keys") else r[0]) or "")
        except Exception:
            pass
    times = [t.strip() for t in times if t and str(t).strip()]
    return jsonify({"status": "ok", "times": times}), 200


@schedule_bp.route("/normalize_times", methods=["POST"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def normalize_schedule_times():
    """
    توحيد/تحويل قيم الوقت المخزّنة في schedule.time.
    body:
      mappings: [{from: "09:00-11:00", to: "09:00-12:00"}, ...]
    """
    data = request.get_json(force=True) or {}
    mappings = data.get("mappings") or []
    if not isinstance(mappings, list) or not mappings:
        return jsonify({"status": "error", "message": "mappings مطلوب (قائمة غير فارغة)"}), 400

    normalized = []
    for m in mappings:
        if not isinstance(m, dict):
            continue
        frm = (m.get("from") or "").strip()
        to = (m.get("to") or "").strip()
        if not frm or not to or frm == to:
            continue
        normalized.append((frm, to))
    if not normalized:
        return jsonify({"status": "error", "message": "لا توجد تحويلات صالحة"}), 400

    updated = 0
    with get_connection() as conn:
        cur = conn.cursor()
        for frm, to in normalized:
            cur.execute("UPDATE schedule SET time = ? WHERE time = ?", (to, frm))
            updated += int(cur.rowcount or 0)
        # تفريغ الجداول المشتقة حتى لا تبقى نتائج قديمة
        try:
            cur.execute("DELETE FROM optimized_schedule")
        except Exception:
            pass
        try:
            cur.execute("DELETE FROM conflict_report")
        except Exception:
            pass
        conn.commit()
        try:
            touch_schedule_updated_at(conn)
        except Exception:
            pass

    try:
        log_activity(action="normalize_schedule_times", details=f"mappings={len(normalized)}, updated_rows={updated}")
    except Exception:
        pass

    return jsonify({"status": "ok", "updated_rows": int(updated), "mappings": [{"from": f, "to": t} for f, t in normalized]}), 200


@schedule_bp.route("/clear_all", methods=["POST"])
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def clear_schedule_all():
    from backend.core.capability_gates import capability_forbidden, session_has_capability

    if not session_has_capability("can_manage_schedule_edit"):
        return capability_forbidden("تعديل الجدول الدراسي غير مسموح لهذا الدور")
    """
    تفريغ صفوف الجدول الدراسي بعد نسخة، مع إلغاء اعتماد الجدول الزمني.
    mode: current (افتراضي) | other (بقايا فصول سابقة) | all
    يتطلب confirm_label = تسمية الفصل الحالي.
    """
    data = request.get_json(silent=True) or {}
    confirm_label = str(data.get("confirm_label") or data.get("confirm") or "").strip()
    mode = str(data.get("mode") or "current").strip().lower()
    if mode not in ("current", "other", "all"):
        mode = "current"
    from backend.services.term_engine import (
        confirm_term_label_matches,
        current_term_match_context,
        schedule_semester_matches_term_context,
    )

    deleted = 0
    remaining_other = 0
    ops_label = ""
    with get_connection() as conn:
        try:
            from backend.core.department_scope_policy import resolve_effective_department_scope_id
            from backend.services.term_closure import TermClosedError
            from backend.services.term_engine import (
                OP_SCHEDULE_WRITE,
                TermOperationError,
                assert_term_operation,
                http_term_blocked,
            )

            actor = (session.get("user") or session.get("username") or "").strip()
            dept_id = resolve_effective_department_scope_id(conn, actor)
            assert_term_operation(conn, operation=OP_SCHEDULE_WRITE, department_id=dept_id)
        except (TermClosedError, TermOperationError) as exc:
            return http_term_blocked(exc)

        ctx = current_term_match_context(conn)
        if not ctx:
            return jsonify({"status": "error", "message": "عيّن الفصل الحالي أولاً."}), 400
        ops_label = ctx.get("ops_label") or ctx.get("raw_label") or ""
        if not confirm_term_label_matches(confirm_label, ctx):
            return jsonify(
                {
                    "status": "error",
                    "message": f"للتأكيد اكتب تسمية الفصل الحالي كما هي: {ops_label}",
                    "code": "confirm_required",
                    "ops_label": ops_label,
                }
            ), 400

        _sync_schedule_pk_col(conn)
        event_map = {
            "current": "clear_current_term",
            "other": "clear_other_terms",
            "all": "clear_all_terms",
        }
        note_map = {
            "current": f"تفريغ الفصل الحالي {ops_label}",
            "other": f"تفريغ بقايا الفصول السابقة — تهيئة للعمل على {ops_label}",
            "all": f"تفريغ كل الجدولة — تهيئة للعمل على {ops_label}",
        }
        try:
            _create_schedule_version(
                conn, event_type=event_map[mode], note=note_map[mode]
            )
        except Exception:
            logger.exception("schedule snapshot before clear failed")
            # لا نمنع التفريغ بسبب فشل الأرشيف — الجدول يجب أن يُفرَّغ

        cur = conn.cursor()
        try:
            scols = fetch_table_columns(conn, "schedule") or []
        except Exception:
            scols = []
        pk = SCHEDULE_PK_COL
        has_dept = "department_id" in scols
        labels = sorted(
            {
                str(x).strip().lower()
                for x in (ctx.get("labels") or set())
                if str(x).strip()
            }
        )
        dept_sql = ""
        dept_params: tuple = ()
        if dept_id is not None and has_dept:
            dept_sql = " AND (department_id IS NULL OR department_id = 0 OR department_id = ?) "
            dept_params = (int(dept_id),)

        deleted = 0
        if mode == "all":
            cur.execute(f"DELETE FROM schedule WHERE 1=1 {dept_sql}", dept_params)
            deleted = int(cur.rowcount or 0)
        elif labels:
            ph = ",".join("?" * len(labels))
            if mode == "current":
                cur.execute(
                    f"""
                    DELETE FROM schedule
                    WHERE lower(trim(coalesce(semester, ''))) IN ({ph})
                    {dept_sql}
                    """,
                    tuple(labels) + dept_params,
                )
            else:
                cur.execute(
                    f"""
                    DELETE FROM schedule
                    WHERE (
                        trim(coalesce(semester, '')) = ''
                        OR lower(trim(coalesce(semester, ''))) NOT IN ({ph})
                    )
                    {dept_sql}
                    """,
                    tuple(labels) + dept_params,
                )
            deleted = int(cur.rowcount or 0)
            if deleted < 0:
                deleted = 0

        # تمريرة إضافية للمطابقة المرنة (خريف 26-27 ≡ خريف 2026/2027) إن بقيت صفوف
        if mode != "all":
            extra_ids = []
            id_expr = pk if is_postgresql() else f"COALESCE({pk}, rowid)"
            if has_dept:
                left_rows = cur.execute(
                    f"""
                    SELECT {id_expr} AS section_id,
                           COALESCE(semester, '') AS semester,
                           COALESCE(department_id, 0) AS department_id
                    FROM schedule
                    """
                ).fetchall()
            else:
                left_rows = cur.execute(
                    f"""
                    SELECT {id_expr} AS section_id,
                           COALESCE(semester, '') AS semester
                    FROM schedule
                    """
                ).fetchall()
            for r in left_rows or []:
                sem = str(_schedule_row_get(r, "semester", index=1) or "").strip()
                is_current = schedule_semester_matches_term_context(sem, ctx)
                if mode == "current" and not is_current:
                    continue
                if mode == "other" and is_current:
                    continue
                if dept_id is not None and has_dept:
                    try:
                        row_dept = int(_schedule_row_get(r, "department_id", index=2) or 0)
                    except (TypeError, ValueError):
                        row_dept = 0
                    if row_dept not in (0, int(dept_id)):
                        continue
                try:
                    sid_i = int(_schedule_row_get(r, "section_id", index=0) or 0)
                except (TypeError, ValueError):
                    continue
                if sid_i > 0:
                    extra_ids.append(sid_i)
            if extra_ids:
                ph = ",".join("?" * len(extra_ids))
                del_sql = pk if is_postgresql() else f"COALESCE({pk}, rowid)"
                cur.execute(f"DELETE FROM schedule WHERE {del_sql} IN ({ph})", tuple(extra_ids))
                extra_n = int(cur.rowcount or 0)
                deleted += extra_n if extra_n > 0 else len(extra_ids)
        try:
            cur.execute("DELETE FROM optimized_schedule")
        except Exception:
            pass
        try:
            cur.execute("DELETE FROM conflict_report")
        except Exception:
            pass
        conn.commit()
        try:
            touch_schedule_updated_at(conn)
        except Exception:
            pass
        try:
            clear_schedule_published_at(conn)
        except Exception:
            pass

        remaining_other = 0
        try:
            from backend.services.coverage_insights import schedule_other_term_leftover_summary

            leftover_after = schedule_other_term_leftover_summary(
                conn, conn.cursor(), dept_scope_id=dept_id
            )
            remaining_other = int(leftover_after.get("row_count") or 0)
        except Exception:
            remaining_other = 0

    try:
        from backend.core.cache_setup import invalidate_list_prefix

        invalidate_list_prefix("schedule_rows")
    except Exception:
        pass

    try:
        log_activity(
            action=f"clear_schedule_{mode}",
            details=f"deleted_rows={deleted}, term={ops_label}, mode={mode}, remaining_other={remaining_other}",
        )
    except Exception:
        pass

    msg_map = {
        "current": f"تم تفريغ جدول الفصل الحالي ({ops_label})",
        "other": f"تم تفريغ بقايا الفصول السابقة — جاهز للعمل على {ops_label}",
        "all": f"تم تفريغ كل صفوف الجدولة — جاهز للعمل على {ops_label}",
    }
    msg = msg_map.get(mode, "تم التفريغ")
    clear_incomplete = bool(mode == "other" and deleted == 0 and remaining_other > 0)
    if clear_incomplete:
        msg = (
            f"لم يُحذف أي صف رغم وجود {remaining_other} بقايا. "
            "تأكد أن الفصل الحالي في الإعدادات هو فصل العمل الجديد، ثم أعد المحاولة."
        )
    elif remaining_other > 0 and mode == "all":
        msg = f"{msg} — تنبيه: ما زال {remaining_other} صفاً ضمن نطاق آخر."
    return jsonify(
        {
            "status": "ok",
            "message": msg,
            "deleted_rows": int(deleted),
            "remaining_other_rows": int(remaining_other),
            "clear_incomplete": clear_incomplete,
            "ops_label": ops_label,
            "mode": mode,
        }
    ), 200


@schedule_bp.route("/time_slots")
@login_required
def get_time_slots():
    """جلب تقسيمات الوقت المعتمدة للفصل الحالي (إعداد محفوظ أو افتراضي).

    يُرجع أيضاً by_day إن وُجد إعداد لكل يوم (حقل إضافي يتجاهله العميل القديم).
    """
    with get_connection() as conn:
        out = _get_time_slots_setting(conn)
        by_day_info = _get_time_slots_by_day_setting(conn)
        out["by_day"] = by_day_info.get("by_day") or {}
        out["by_day_source"] = by_day_info.get("source") or "none"
    return jsonify({"status": "ok", **out}), 200


def _remap_schedule_day_times(
    conn,
    *,
    remaps: list[dict],
    department_id: int | None,
) -> dict[str, int]:
    """
    ينقل صفوف schedule.time حسب قائمة {day, from, to}.
    يقيّد بنطاق القسم إن وُجد، وبالفصل الحالي عند الإمكان.
    """
    if not remaps or not table_exists(conn, "schedule"):
        return {"updated": 0, "skipped": 0, "pairs": 0}
    from backend.services.term_engine import (
        current_term_match_context,
        schedule_semester_matches_term_context,
    )

    ctx = None
    try:
        ctx = current_term_match_context(conn)
    except Exception:
        ctx = None

    cur = conn.cursor()
    updated = 0
    skipped = 0
    pairs = 0
    # تجنّب التعارض عند التبديل: نُنفّذ عبر وسيط نادر إن لزم
    for item in remaps:
        if not isinstance(item, dict):
            skipped += 1
            continue
        day = _canonical_schedule_day_label(str(item.get("day") or "").strip())
        old_t = _canonical_time_slot_label(_normalize_time_slot_str(str(item.get("from") or "")))
        new_t = _canonical_time_slot_label(_normalize_time_slot_str(str(item.get("to") or "")))
        if not day or not old_t or not new_t or old_t == new_t:
            skipped += 1
            continue
        if not _validate_time_slot_format(old_t) or not _validate_time_slot_format(new_t):
            skipped += 1
            continue
        pairs += 1
        params: list = [day, old_t]
        dept_sql = ""
        if department_id is not None and int(department_id) > 0:
            dept_sql = " AND department_id = ? "
            params.append(int(department_id))
        rows = cur.execute(
            f"""
            SELECT {schedule_pk_column(conn)} AS sid, COALESCE(semester, '') AS semester, time
            FROM schedule
            WHERE day = ? AND time = ?
            {dept_sql}
            """,
            tuple(params),
        ).fetchall() or []
        pk = schedule_pk_column(conn)
        pending_no_pk = 0
        for r in rows:
            if hasattr(r, "keys"):
                sid_raw = r["sid"]
                sem = str(r["semester"] or "").strip()
            else:
                sid_raw = r[0]
                sem = str(r[1] or "").strip()
            try:
                sid = int(sid_raw or 0)
            except (TypeError, ValueError):
                sid = 0
            if ctx and sem and not schedule_semester_matches_term_context(sem, ctx):
                skipped += 1
                continue
            if sid <= 0:
                pending_no_pk += 1
                continue
            cur.execute(
                f"UPDATE schedule SET time = ? WHERE {pk} = ?",
                (new_t, sid),
            )
            if cur.rowcount:
                updated += 1
            else:
                skipped += 1
        if pending_no_pk:
            # صفوف بلا مفتاح صالح: دفعة واحدة بمطابقة اليوم+الوقت (+القسم)
            upd_params: list = [new_t, day, old_t]
            upd_sql = "UPDATE schedule SET time = ? WHERE day = ? AND time = ?"
            if department_id is not None and int(department_id) > 0:
                upd_sql += " AND (department_id = ? OR department_id IS NULL)"
                upd_params.append(int(department_id))
            cur.execute(upd_sql, tuple(upd_params))
            n = int(cur.rowcount or 0)
            updated += n
            if n < pending_no_pk:
                skipped += pending_no_pk - n
    return {"updated": updated, "skipped": skipped, "pairs": pairs}


@schedule_bp.route("/time_slots", methods=["POST"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def save_time_slots():
    """
    حفظ تقسيمات الوقت للفصل الحالي في app_settings.
    body:
      - slots: ["09:00-11:00", ...]  (اتحاد — متوافق مع السابق)
      - by_day: {"السبت": ["08:00-10:00", ...], ...}  اختياري — يحدّث الاتحاد أيضاً
      - time_remaps: [{"day":"السبت","from":"09:00-11:00","to":"09:00-12:00"}, ...]
        اختياري — ينقل مقررات الجدول مع إعادة تسمية الفترة
    """
    data = request.get_json(force=True) or {}
    by_day_raw = data.get("by_day")
    slots = data.get("slots") or []
    time_remaps = data.get("time_remaps") if isinstance(data.get("time_remaps"), list) else []

    cleaned_by_day: dict[str, list[str]] = {}
    if isinstance(by_day_raw, dict):
        for day, day_slots in by_day_raw.items():
            d = _canonical_schedule_day_label(str(day or "").strip())
            if not d or not isinstance(day_slots, list):
                continue
            cleaned = []
            seen = set()
            for s in day_slots:
                s = _canonical_time_slot_label(_normalize_time_slot_str(str(s or "")))
                if not s:
                    continue
                if not _validate_time_slot_format(s):
                    return jsonify({"status": "error", "message": f"صيغة وقت غير صحيحة: {s}"}), 400
                if s in seen:
                    continue
                seen.add(s)
                cleaned.append(s)
            cleaned_by_day[d] = _sort_time_slots(cleaned)

    if cleaned_by_day:
        cleaned = _union_slots_from_by_day(cleaned_by_day)
    else:
        if not isinstance(slots, list):
            return jsonify({"status": "error", "message": "slots يجب أن تكون قائمة"}), 400
        cleaned = []
        seen = set()
        for s in slots:
            s = _canonical_time_slot_label(_normalize_time_slot_str(str(s or "")))
            if not s:
                continue
            if not _validate_time_slot_format(s):
                return jsonify({"status": "error", "message": f"صيغة وقت غير صحيحة: {s}"}), 400
            if s in seen:
                continue
            seen.add(s)
            cleaned.append(s)
        cleaned = _sort_time_slots(cleaned)

    if not cleaned:
        return jsonify({"status": "error", "message": "أدخل تقسيمات صالحة (غير فارغة)"}), 400

    actor = (session.get("user") or session.get("username") or "").strip() or "system"
    with get_connection() as conn:
        dept = _resolve_time_slots_department_id(conn)
        remap_stats = {"updated": 0, "skipped": 0, "pairs": 0}
        if time_remaps:
            try:
                remap_stats = _remap_schedule_day_times(
                    conn, remaps=time_remaps, department_id=dept
                )
            except Exception:
                logger.exception("time_remaps failed")
                return jsonify(
                    {"status": "error", "message": "تعذّر نقل مقررات الفترات المعدّلة"}
                ), 500
        key = _setting_key_time_slots(conn, dept)
        _save_app_setting_json(conn, key, {"slots": cleaned}, actor)
        if cleaned_by_day:
            key_day = _setting_key_time_slots_by_day(conn, dept)
            _save_app_setting_json(conn, key_day, {"by_day": cleaned_by_day}, actor)
        try:
            touch_schedule_updated_at(conn)
        except Exception:
            pass
        conn.commit()
        try:
            log_activity(
                action="save_time_slots",
                details=(
                    f"key={key}, dept={dept}, slots={len(cleaned)}, by_day={len(cleaned_by_day)}, "
                    f"remapped={remap_stats.get('updated')}, remap_pairs={remap_stats.get('pairs')}"
                ),
            )
        except Exception:
            pass
        out = _get_time_slots_setting(conn, dept)
        by_day_info = _get_time_slots_by_day_setting(conn, dept)
        out["by_day"] = by_day_info.get("by_day") or {}
        out["by_day_source"] = by_day_info.get("source") or "none"
        out["time_remap"] = remap_stats
        try:
            _invalidate_schedule_list_cache()
        except Exception:
            pass

    return jsonify({"status": "ok", **out}), 200


@schedule_bp.route("/display_layout")
@login_required
def schedule_display_layout():
    """وضع عرض المحرر: مصفوفة مراحل أو أسبوع شخصي + حالة العلم."""
    uname = (session.get("user") or session.get("username") or "").strip()
    dept_raw = (request.args.get("department_id") or "").strip()
    dept_id = None
    if dept_raw:
        try:
            dept_id = int(dept_raw)
        except (TypeError, ValueError):
            dept_id = None
    with get_connection() as conn:
        from backend.core.schedule_stage_layout import build_display_layout_payload
        from backend.core.department_scope_policy import (
            course_is_college_general,
            resolve_college_general_department_id,
        )
        from backend.services import schedule_general_overlay as sgo

        payload = build_display_layout_payload(
            conn, uname or None, department_id=dept_id if dept_id and dept_id > 0 else None
        )
        scope = _effective_schedule_department_scope_id(conn)
        gen_id = resolve_college_general_department_id(conn)
        is_specialty = bool(
            scope and sgo.is_specialty_consumer_department(conn, int(scope))
        )
        general_names: list[str] = []
        if is_specialty and table_exists(conn, "courses"):
            try:
                rows = conn.cursor().execute(
                    "SELECT course_name FROM courses WHERE COALESCE(course_name,'') <> ''"
                ).fetchall() or []
                for r in rows:
                    cn = str(
                        (r["course_name"] if hasattr(r, "keys") else r[0]) or ""
                    ).strip()
                    if cn and course_is_college_general(conn, cn):
                        general_names.append(cn)
            except Exception:
                logger.exception("list college general course names for layout failed")
        payload["is_specialty_consumer"] = is_specialty
        payload["block_add_general_courses"] = is_specialty
        payload["general_department_id"] = int(gen_id) if gen_id else None
        payload["college_general_course_names"] = sorted(set(general_names))
    return jsonify({"status": "ok", **payload}), 200


@schedule_bp.route("/print_preview")
@login_required
def schedule_print_preview():
    """معاينة طباعة HTML بأسلوب الاستبيانات (محتوى = العرض المناسب للدور)."""
    uname = (session.get("user") or session.get("username") or "").strip()
    scope = request.args.get("scope") or "editor"
    raw_style = (request.args.get("style") or "official").strip().lower()
    allowed_styles = {"official", "personal", "onepage"}
    # توافق روابط قديمة: compact/bw → official
    if raw_style in ("compact", "bw"):
        print_style = "official"
    else:
        print_style = raw_style if raw_style in allowed_styles else "official"
    if print_style == "personal":
        scope = "personal"
    with get_connection() as conn:
        from backend.core.schedule_stage_layout import build_display_layout_payload
        from backend.services.term_engine import (
            current_term_match_context,
            schedule_semester_matches_term_context,
        )

        layout = build_display_layout_payload(conn, uname or None)
        ctx = current_term_match_context(conn)
        term_label = ""
        try:
            term_label = str(
                (ctx or {}).get("ops_label")
                or (ctx or {}).get("raw_label")
                or (ctx or {}).get("term_key")
                or ""
            ).strip()
        except Exception:
            term_label = ""
        if not term_label:
            term_label = _current_term_label_safe(conn)

        # صفوف المحرر (نطاق القسم) — نفس مصدر list_schedule_rows تقريباً
        _sync_schedule_pk_col(conn)
        cur = conn.cursor()
        try:
            scols = fetch_table_columns(conn, "schedule")
        except Exception:
            scols = []
        dept_scope = _effective_schedule_department_scope_id(conn)
        from backend.repositories.schedule_repo import fetch_schedule_rows_with_student_counts

        has_tg = "teaching_group_id" in scols and table_exists(conn, "teaching_groups")
        reg_has_tg = False
        if has_tg:
            reg_cols = {c.lower() for c in fetch_table_columns(conn, "registrations")}
            reg_has_tg = "teaching_group_id" in reg_cols
        dept_id = dept_scope if (dept_scope is not None and "department_id" in scols) else None
        rows_raw = fetch_schedule_rows_with_student_counts(
            cur,
            pk_col=SCHEDULE_PK_COL,
            department_id=dept_id,
            include_teaching_groups=has_tg,
            registrations_has_teaching_group=reg_has_tg,
        )
        result = []
        for r in rows_raw:
            def _cell(key: str, idx: int, default=None, _r=r):
                if hasattr(_r, "keys"):
                    try:
                        if key in _r.keys():
                            return _r[key]
                    except Exception:
                        pass
                try:
                    return _r[idx]
                except Exception:
                    return default

            item = {
                "section_id": _cell("section_id", 0) or _cell("id", 0) or 0,
                "course_name": _cell("course_name", 1, "") or "",
                "day": _cell("day", 2, "") or "",
                "time": _cell("time", 3, "") or "",
                "room": _cell("room", 4, "") or "",
                "instructor": _cell("instructor", 5, "") or "",
                "semester": _cell("semester", 6, "") or "",
                "instructor_id": _cell("instructor_id", 7),
                "student_count": int(_cell("student_count", 8, 0) or 0),
            }
            if has_tg:
                gcode = str(
                    _cell("tg_group_code", 11, tg_svc.DEFAULT_GROUP_CODE) or tg_svc.DEFAULT_GROUP_CODE
                )
                item["teaching_group_id"] = _cell("teaching_group_id", 9)
                item["department_id"] = _cell("department_id", 10)
                item["group_code"] = gcode
                item["group_code_label"] = tg_svc.group_code_label(gcode)
                raw_dc = _cell("tg_display_column", 14, None)
                if raw_dc is not None and raw_dc != "":
                    try:
                        dc_i = int(raw_dc)
                        item["tg_display_column"] = dc_i
                        item["display_column"] = dc_i
                        if 1 <= dc_i <= 3:
                            item["pack_display_column"] = dc_i
                    except (TypeError, ValueError):
                        pass
            if not schedule_semester_matches_term_context(item.get("semester"), ctx):
                continue
            result.append(item)
        try:
            tg_svc.enrich_schedule_rows_instructor_team(conn, result)
        except Exception:
            logger.exception("print_preview instructors enrichment failed")
        try:
            from backend.core.schedule_stage_layout import (
                enrich_schedule_row_stage_fields,
                load_course_codes_by_name,
            )

            code_map = load_course_codes_by_name(
                conn, [str(x.get("course_name") or "") for x in result]
            )
            for item in result:
                enrich_schedule_row_stage_fields(conn, item, course_code_by_name=code_map)
        except Exception:
            logger.exception("print_preview stage enrichment failed")
        try:
            from backend.services import schedule_display_tracks as sdt

            # مصفوفة المراحل تعتمد pack_display_column اليدوي — لا تُعاد كتابته بتوزيع المسارات
            if not bool(layout.get("use_stage_matrix")):
                tracks_n = len(layout.get("display_tracks") or []) or sdt.DEFAULT_TRACK_COUNT
                sdt.enrich_schedule_rows_display_columns(conn, result, tracks_n=tracks_n)
        except Exception:
            logger.exception("print_preview display_column enrichment failed")
        try:
            from backend.services import schedule_general_overlay as sgo

            if dept_id:
                sgo.append_overlay_rows(
                    conn,
                    result,
                    consumer_department_id=int(dept_id),
                    semester=term_label or None,
                    pk_col=SCHEDULE_PK_COL,
                    term_match_ctx=ctx,
                )
        except Exception:
            logger.exception("print_preview general overlay injection failed")

        use_stages = bool(layout.get("use_stage_matrix")) and scope != "personal"
        use_display_tracks = bool(layout.get("use_display_tracks")) and not use_stages
        display_tracks = layout.get("display_tracks") or []
        dept_name = ""
        if dept_scope is not None:
            try:
                dr = cur.execute(
                    "SELECT COALESCE(name_ar, code, '') FROM departments WHERE id = ? LIMIT 1",
                    (int(dept_scope),),
                ).fetchone()
                if dr:
                    dept_name = str(dr[0] or "")
            except Exception:
                dept_name = ""
        academic_year = ""
        try:
            academic_year = str(
                (ctx or {}).get("ops_year_label")
                or (ctx or {}).get("academic_year")
                or ""
            ).strip()
        except Exception:
            academic_year = ""
        if not academic_year and term_label:
            from backend.services.term_engine import normalize_academic_year

            academic_year = normalize_academic_year(term_label) or ""

    return render_template(
        "schedule_print_preview.html",
        rows=result,
        layout=layout,
        use_stage_matrix=use_stages,
        use_display_tracks=use_display_tracks,
        display_tracks=display_tracks,
        term_label=term_label,
        academic_year=academic_year,
        department_name=dept_name,
        university_name_ar="جامعة درنة",
        college_name_ar="كلية الهندسة",
        generated_at=datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        print_style=print_style,
    )


@schedule_bp.route("/export/pdf")
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def export_schedule_pdf():
    include_empty = str(request.args.get("include_empty") or "").lower() in ("1", "true", "yes")
    official = str(request.args.get("official") or "").lower() in ("1", "true", "yes")
    include_notes = str(request.args.get("include_notes") or "").lower() in ("1", "true", "yes")
    # الافتراضي: التصدير المختصر يكون "رسمي" بدون ملحق/ملاحظات
    if not include_empty and not (official or include_notes):
        official = True
    with get_connection() as conn:
        slots_info = _get_time_slots_setting(conn)
        rows = _load_schedule_rows_for_export(conn)
        built = _build_schedule_triple_export_matrix(rows, slots_info.get("slots") or [], include_empty=include_empty)
        version_info = None
        # إنشاء نسخة تاريخية عند التصدير الرسمي (غير القالب)
        if not include_empty:
            try:
                ev = "export_pdf_official" if official else "export_pdf"
                version_info = _create_schedule_version(conn, event_type=ev, note="schedule pdf export", is_published=False)
            except Exception:
                logger.exception("failed to create schedule version on pdf export")

    cols = built["columns"]
    matrix = built["matrix"]

    def _escape_html(s: str) -> str:
        return (
            str(s or "")
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
        )

    # جدول التصدير الرسمي بنفس تنسيق العرض الحالي (timetable--cols3)
    timetable_html = (
        "<table class='timetable timetable--cols3'>"
        "<thead>"
        "<tr>"
        "<th rowspan='2' class='day-header'>اليوم</th>"
        + "".join(f"<th colspan='3' class='time-header'>{_escape_html(c)}</th>" for c in cols)
        + "</tr>"
        "<tr>"
        + "".join("<th class='sub-time-header'>المقرر</th><th class='sub-time-header'>الأستاذ</th><th class='sub-time-header'>القاعة</th>" for _ in cols)
        + "</tr>"
        "</thead>"
        "<tbody>"
    )

    for day in matrix.keys():
        timetable_html += f"<tr><th class='day-header'>{_escape_html(day)}</th>"
        for c in cols:
            items = matrix[day].get(c) or []
            timetable_html += "<td colspan='3' class='time-slot-cell slot-slot-block'>"
            timetable_html += "<div class='slot-aligned-rows'>"
            if not items:
                timetable_html += "<div class='slot-course-record slot-course-record--empty'>"
                timetable_html += "<div class='slot-cell slot-cell--course'><span class='slot-placeholder'>—</span></div>"
                timetable_html += "<div class='slot-cell slot-cell--inst'><span class='slot-placeholder'>—</span></div>"
                timetable_html += "<div class='slot-cell slot-cell--room'><span class='slot-placeholder'>—</span></div>"
                timetable_html += "</div>"
            else:
                for idx, it in enumerate(items):
                    if idx > 0:
                        timetable_html += "<div class='slot-record-fullsep'></div>"
                    timetable_html += "<div class='slot-course-record'>"
                    timetable_html += f"<div class='slot-cell slot-cell--course'><span class='course-pub-label'>{_escape_html(it.get('course_name') or '')}</span></div>"
                    timetable_html += f"<div class='slot-cell slot-cell--inst'><span class='slot-text'>{_escape_html(it.get('instructor') or '')}</span></div>"
                    timetable_html += f"<div class='slot-cell slot-cell--room'><span class='slot-text'>{_escape_html(it.get('room') or '')}</span></div>"
                    timetable_html += "</div>"
            timetable_html += "</div></td>"
        timetable_html += "</tr>"
    timetable_html += "</tbody></table>"

    term_label = slots_info.get("term_label") or ""

    appendix_html = ""
    if include_notes and (not official):
        empty_saved = built.get("empty_saved_slots") or []
        nonmatching = built.get("nonmatching_times") or []
        appendix = ""
        if empty_saved:
            appendix += "<p><strong>تقسيمات بدون مقررات:</strong> " + "، ".join(empty_saved) + "</p>"
        if nonmatching:
            appendix += "<p><strong>أوقات موجودة في البيانات لكنها غير ضمن التقسيمات:</strong> " + "، ".join(nonmatching) + "</p>"
        if appendix:
            appendix_html = "<hr/><h3 style='margin:10px 0 6px 0;'>ملحق</h3>" + appendix

    # قالب رسمي أفقي: يملأ الصفحة مع هوامش ضيقة
    now_print = datetime.datetime.now().strftime("%Y-%m-%d")
    signature_block = ""
    if official and not include_empty:
        signature_block = """
        <div class="sign-wrap">
          <div class="sign-name">محمد فرج الحاسي</div>
          <div class="sign-title">رئيس قسم الهندسة الميكانيكية</div>
        </div>
        """

    meta_bits = f"الفصل: {term_label or '—'} <span class=\"sep\">|</span> التاريخ: {now_print}"
    if version_info:
        meta_bits += f" <span class=\"sep\">|</span> النسخة: #{int(version_info.get('version_no') or 0)}"
    if include_empty:
        meta_bits += " <span class=\"sep\">|</span> النوع: قالب"

    logo_src = "/static/images/mech_logo_small.png"
    try:
        logo_file = os.path.join(
            os.path.dirname(__file__),
            "..",
            "..",
            "frontend",
            "static",
            "images",
            "mech_logo_small.png",
        )
        with open(os.path.abspath(logo_file), "rb") as lf:
            logo_b64 = base64.b64encode(lf.read()).decode("ascii")
            logo_src = f"data:image/png;base64,{logo_b64}"
    except Exception:
        # fallback to relative static URL if file read fails
        pass

    header_html = f"""
      <div class="hdr official">
        <div class="hdr-col hdr-inst">
          <div class="line">جامعة درنة</div>
          <div class="line">كلية الهندسة</div>
          <div class="line">قسم الهندسة الميكانيكية</div>
        </div>
        <div class="hdr-col hdr-logo">
          <img src="{logo_src}" alt="شعار كلية الهندسة" />
        </div>
        <div class="hdr-col hdr-schedule">
          <div class="line strong">جدول المحاضرات</div>
          <div class="line">فصل {term_label or '—'}</div>
          <div class="line">العام الجامعي 2025 / 2026 م</div>
        </div>
      </div>
      <div class="meta under">{meta_bits}</div>
      <div class="top-rule"></div>
    """

    html = f"""
    <html dir="rtl" lang="ar">
    <head>
      <meta charset="utf-8"/>
      <style>
        /* هوامش ضيقة جداً ومساحة سفلية بسيطة للتوقيع */
        @page {{ size: A4 landscape; margin: 6mm 6mm 12mm 6mm; }}
        body {{ font-family: Arial, sans-serif; padding-bottom: 10mm; color: #111; }}
        /* RTL: العمود الأول يمين الصفحة (الجهة)، الوسط شعار، الأخير يسار (جدول المحاضرات) */
        .hdr.official {{
          display: grid;
          grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);
          align-items: start;
          gap: 10px;
          margin-bottom: 1px;
          width: 100%;
          min-height: 95px;
        }}
        .hdr-col {{ line-height: 1.35; font-size: 15px; font-weight: 700; margin-top: 0; padding-top: 0; }}
        .hdr-inst {{ text-align: right; }}
        .hdr-schedule {{ text-align: left; margin-top: 0; padding-top: 0; }}
        .hdr-schedule .line.strong {{ font-size: 17px; }}
        .hdr-logo {{ text-align: center; justify-self: center; margin-top: -2px; }}
        .hdr-logo img {{ width: 82px; height: 82px; object-fit: contain; display: inline-block; vertical-align: top; }}
        .meta {{ color: #444; font-size: 10px; margin-top: 2px; text-align: center; }}
        .meta.under {{ margin-bottom: 1px; }}
        .sep {{ padding: 0 6px; color: #aaa; }}
        .top-rule {{ border-top: 2px solid #000; margin: 1px 0 2px 0; }}
        table.timetable {{ width: 100%; border-collapse: separate; border-spacing: 0; table-layout: fixed; margin-top: 0; border: 1px solid rgba(15,23,42,0.10); border-radius: 8px; }}
        .timetable th, .timetable td {{ border-bottom: 1px solid rgba(15,23,42,0.08); border-left: 1px solid rgba(15,23,42,0.06); padding: 6px 4px; font-size: 9.8px; vertical-align: top; word-wrap: break-word; text-align: center; }}
        .timetable th {{ background: #f8fafc; font-weight: 900; }}
        .timetable th.day-header {{ width: 92px; background: #f1f5f9; }}
        .sub-time-header {{ background: #eef2f7; font-weight: 900; font-size: 9.5px; }}
        .timetable td.time-slot-cell {{ padding: 8px 10px; }}

        .slot-aligned-rows {{ display: flex; flex-direction: column; gap: 0; position: relative; z-index: 2; }}
        .slot-course-record {{ display: grid; grid-template-columns: minmax(0,1.15fr) minmax(0,1fr) minmax(0,0.9fr); gap: 6px 8px; align-items: start; padding: 4px 0; }}
        .slot-course-record--empty {{ opacity: 0.85; }}
        .slot-record-fullsep {{ height: 0; margin: 2px 0 4px; border: 0; border-top: 2px solid rgba(15,23,42,0.16); }}
        .slot-cell {{ min-width: 0; text-align: right; }}
        .slot-text {{ display: block; font-size: 9.8px; font-weight: 700; line-height: 1.25; color: #0f172a; word-break: break-word; }}
        .slot-placeholder {{ color: #94a3b8; font-size: 10px; }}
        .course-pub-label {{ display: block; font-size: 9.8px; font-weight: 700; padding: 3px 4px; border-radius: 6px; background: #e2e8f0; color: #0f172a; line-height: 1.3; }}

        /* الفاصل المطلوب: بين عمود الأستاذ وعمود القاعة */
        .timetable td.slot-slot-block {{ position: relative; }}
        .timetable td.slot-slot-block::after {{
          content: '';
          position: absolute;
          top: 6px;
          bottom: 6px;
          right: 29.5%;
          border-left: 2px solid rgba(15,23,42,0.65);
          pointer-events: none;
          z-index: 1;
        }}
        /* التوقيع أسفل الجدول مباشرة */
        .sign-wrap {{
          margin-top: 6px;
          text-align: center;
          line-height: 1.35;
        }}
        .sign-name {{ font-size: 14px; font-weight: 700; }}
        .sign-title {{ font-size: 16px; font-weight: 800; }}
      </style>
    </head>
    <body>
      {header_html}
      {timetable_html}
      {signature_block}
      {appendix_html}
    </body>
    </html>
    """
    return pdf_response_from_html(html, filename_prefix="schedule")


def _excel_cell_join(values: list[str]) -> str:
    sep_line = "-----"
    vals = [str(v or "").strip() for v in (values or []) if str(v or "").strip()]
    if not vals:
        return "—"
    return f"\n{sep_line}\n".join(vals)


def _excel_course_label(row: dict) -> str:
    name = str(row.get("course_name") or "").strip()
    g = str(row.get("group_code") or row.get("group_code_label") or "").strip()
    if g and g not in ("—", "-", "الكل", "all", "ALL"):
        return f"{name} ({g})" if name else g
    return name or "—"


def _excel_instructor_label(row: dict) -> str:
    return (
        str(
            row.get("instructor_display")
            or row.get("instructor_primary")
            or row.get("instructor")
            or ""
        ).strip()
        or "—"
    )


def _time_slot_sort_key(time_str: str) -> tuple:
    import re

    m = re.match(r"(\d{1,2}):(\d{2})", str(time_str or "").strip())
    if not m:
        return (9999, str(time_str or ""))
    return (int(m.group(1)) * 60 + int(m.group(2)), str(time_str or ""))


def _load_enriched_schedule_rows_for_export(conn) -> dict:
    """صفوف مُثرية مثل معاينة الطباعة (مراحل + مجموعات + overlay)."""
    from backend.core.schedule_stage_layout import build_display_layout_payload
    from backend.services.term_engine import (
        current_term_match_context,
        schedule_semester_matches_term_context,
    )

    uname = (session.get("user") or session.get("username") or "").strip()
    layout = build_display_layout_payload(conn, uname or None)
    ctx = current_term_match_context(conn)
    term_label = str(
        (ctx or {}).get("ops_label")
        or (ctx or {}).get("raw_label")
        or (ctx or {}).get("term_key")
        or ""
    ).strip() or (_current_term_label_safe(conn) or "")

    _sync_schedule_pk_col(conn)
    cur = conn.cursor()
    try:
        scols = fetch_table_columns(conn, "schedule")
    except Exception:
        scols = []
    dept_scope = _effective_schedule_department_scope_id(conn)
    from backend.repositories.schedule_repo import fetch_schedule_rows_with_student_counts

    has_tg = "teaching_group_id" in scols and table_exists(conn, "teaching_groups")
    reg_has_tg = False
    if has_tg:
        reg_cols = {c.lower() for c in fetch_table_columns(conn, "registrations")}
        reg_has_tg = "teaching_group_id" in reg_cols
    dept_id = dept_scope if (dept_scope is not None and "department_id" in scols) else None
    rows_raw = fetch_schedule_rows_with_student_counts(
        cur,
        pk_col=SCHEDULE_PK_COL,
        department_id=dept_id,
        include_teaching_groups=has_tg,
        registrations_has_teaching_group=reg_has_tg,
    )
    result: list[dict] = []
    for r in rows_raw:
        def _cell(key: str, idx: int, default=None, _r=r):
            if hasattr(_r, "keys"):
                try:
                    if key in _r.keys():
                        return _r[key]
                except Exception:
                    pass
            try:
                return _r[idx]
            except Exception:
                return default

        item = {
            "section_id": _cell("section_id", 0) or _cell("id", 0) or 0,
            "course_name": _cell("course_name", 1, "") or "",
            "day": _cell("day", 2, "") or "",
            "time": _cell("time", 3, "") or "",
            "room": _cell("room", 4, "") or "",
            "instructor": _cell("instructor", 5, "") or "",
            "semester": _cell("semester", 6, "") or "",
            "instructor_id": _cell("instructor_id", 7),
        }
        if has_tg:
            gcode = str(
                _cell("tg_group_code", 11, tg_svc.DEFAULT_GROUP_CODE) or tg_svc.DEFAULT_GROUP_CODE
            )
            item["teaching_group_id"] = _cell("teaching_group_id", 9)
            item["department_id"] = _cell("department_id", 10)
            item["group_code"] = gcode
            item["group_code_label"] = tg_svc.group_code_label(gcode)
            raw_dc = _cell("tg_display_column", 14, None)
            if raw_dc is not None and raw_dc != "":
                try:
                    dc_i = int(raw_dc)
                    item["tg_display_column"] = dc_i
                    item["display_column"] = dc_i
                    if 1 <= dc_i <= 3:
                        item["pack_display_column"] = dc_i
                except (TypeError, ValueError):
                    pass
        if not schedule_semester_matches_term_context(item.get("semester"), ctx):
            continue
        result.append(item)
    try:
        tg_svc.enrich_schedule_rows_instructor_team(conn, result)
    except Exception:
        logger.exception("excel export instructors enrichment failed")
    try:
        from backend.core.schedule_stage_layout import (
            enrich_schedule_row_stage_fields,
            load_course_codes_by_name,
        )

        code_map = load_course_codes_by_name(
            conn, [str(x.get("course_name") or "") for x in result]
        )
        for item in result:
            enrich_schedule_row_stage_fields(conn, item, course_code_by_name=code_map)
    except Exception:
        logger.exception("excel export stage enrichment failed")
    try:
        from backend.services import schedule_general_overlay as sgo

        if dept_id:
            sgo.append_overlay_rows(
                conn,
                result,
                consumer_department_id=int(dept_id),
                semester=term_label or None,
                pk_col=SCHEDULE_PK_COL,
                term_match_ctx=ctx,
            )
    except Exception:
        logger.exception("excel export overlay injection failed")

    use_stages = bool(layout.get("use_stage_matrix"))
    dept_name = ""
    if dept_scope is not None:
        try:
            dr = cur.execute(
                "SELECT COALESCE(name_ar, code, '') FROM departments WHERE id = ? LIMIT 1",
                (int(dept_scope),),
            ).fetchone()
            if dr:
                dept_name = str(dr[0] or "")
        except Exception:
            dept_name = ""
    return {
        "rows": result,
        "use_stage_matrix": use_stages,
        "department_name": dept_name,
        "term_label": term_label,
        "layout": layout,
    }


def _build_stage_matrix_excel_bytes(
    rows: list[dict],
    *,
    department_name: str = "",
    term_label: str = "",
) -> bytes:
    """Excel بنفس شبكة الطباعة: يوم|وقت|3×(مقرر|أستاذ|قاعة) وترويسة مقررات دراسية."""
    import io

    import xlsxwriter

    from backend.core.schedule_stage_layout import (
        PACK_COLUMN_LABEL,
        PACK_COLUMNS,
        assign_pack_display_columns,
        build_sticky_pack_map,
    )

    days_order = _days_ar()
    day_rank = {d: i for i, d in enumerate(days_order)}
    # day -> time -> [rows] ثم تعبئة أعمدة متوازنة (تثبيت مقرر → عمود)
    slot_rows: dict[str, dict[str, list]] = {}
    times_seen: set[str] = set()
    normalized_rows: list[dict] = []
    for r in rows or []:
        day = _canonical_schedule_day_label(str(r.get("day") or "").strip())
        time = _canonical_time_slot_label(str(r.get("time") or "").strip())
        if not day or not time:
            continue
        times_seen.add(time)
        slot_rows.setdefault(day, {}).setdefault(time, []).append(r)
        normalized_rows.append(r)
    # ضمان تطابق مفتاح اليوم بين sticky والتعبئة
    sticky_rows: list[dict] = []
    for r in normalized_rows:
        item = dict(r)
        item["day"] = _canonical_schedule_day_label(str(item.get("day") or "").strip())
        item["time"] = _canonical_time_slot_label(str(item.get("time") or "").strip())
        sticky_rows.append(item)
    sticky_map = build_sticky_pack_map(sticky_rows, column_count=len(PACK_COLUMNS))

    times_ordered = sorted(times_seen, key=_time_slot_sort_key)
    data_rows: list[tuple[str, str]] = []
    for day in days_order:
        if day not in slot_rows:
            continue
        for time in times_ordered:
            if time in slot_rows[day]:
                data_rows.append((day, time))
    for day in sorted(slot_rows.keys(), key=lambda d: day_rank.get(d, 999)):
        if day in days_order:
            continue
        for time in times_ordered:
            if time in slot_rows[day]:
                data_rows.append((day, time))

    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True})
    ws = wb.add_worksheet("الجدول الدراسي")
    try:
        ws.right_to_left()
    except Exception:
        pass

    fmt_title = wb.add_format({"bold": True, "font_size": 14, "align": "right"})
    fmt_meta = wb.add_format({"font_size": 10, "align": "right"})
    fmt_block = wb.add_format(
        {
            "bold": True,
            "align": "center",
            "valign": "vcenter",
            "border": 1,
            "bg_color": "#DBEAFE",
        }
    )
    fmt_sub = wb.add_format(
        {
            "bold": True,
            "align": "center",
            "valign": "vcenter",
            "border": 1,
            "bg_color": "#E8EEF4",
        }
    )
    fmt_day = wb.add_format(
        {"bold": True, "align": "center", "valign": "vcenter", "border": 1, "bg_color": "#E2E8F0"}
    )
    fmt_time = wb.add_format(
        {"bold": True, "align": "center", "valign": "vcenter", "border": 1, "bg_color": "#F8FAFC"}
    )
    fmt_cell = wb.add_format(
        {"align": "right", "valign": "top", "border": 1, "text_wrap": True, "font_size": 10}
    )
    fmt_room = wb.add_format(
        {"align": "center", "valign": "top", "border": 1, "text_wrap": True, "font_size": 10}
    )

    dept = (department_name or "").strip() or "—"
    ws.write(0, 0, f"جامعة درنة — كلية الهندسة — {dept}", fmt_title)
    meta_bits = ["جدول دراسي"]
    if term_label:
        meta_bits.append(f"الفصل: {term_label}")
    meta_bits.append(f"تاريخ التصدير: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}")
    ws.write(1, 0, " · ".join(meta_bits), fmt_meta)

    header_r = 3
    ws.merge_range(header_r, 0, header_r + 1, 0, "اليوم", fmt_day)
    ws.merge_range(header_r, 1, header_r + 1, 1, "الوقت", fmt_time)
    for bi, _b in enumerate(PACK_COLUMNS):
        c0 = 2 + bi * 3
        ws.merge_range(header_r, c0, header_r, c0 + 2, PACK_COLUMN_LABEL, fmt_block)
        ws.write(header_r + 1, c0, "المقرر", fmt_sub)
        ws.write(header_r + 1, c0 + 1, "الأستاذ", fmt_sub)
        ws.write(header_r + 1, c0 + 2, "القاعة", fmt_sub)

    ws.set_column(0, 0, 12)
    ws.set_column(1, 1, 14)
    for bi in range(len(PACK_COLUMNS)):
        c0 = 2 + bi * 3
        ws.set_column(c0, c0, 22)
        ws.set_column(c0 + 1, c0 + 1, 18)
        ws.set_column(c0 + 2, c0 + 2, 8)

    r = header_r + 2
    last_day = None
    day_start = r
    for day, time in data_rows:
        packed = assign_pack_display_columns(
            slot_rows.get(day, {}).get(time) or [],
            sticky_map=sticky_map,
            day=day,
        )
        if day != last_day:
            if last_day is not None and r - 1 > day_start:
                try:
                    ws.merge_range(day_start, 0, r - 1, 0, last_day, fmt_day)
                except Exception:
                    pass
            last_day = day
            day_start = r
        ws.write(r, 0, day, fmt_day)
        ws.write(r, 1, time, fmt_time)
        for bi, b in enumerate(PACK_COLUMNS):
            items = packed.get(b) or []
            courses = [_excel_course_label(it) for it in items]
            insts = [_excel_instructor_label(it) for it in items]
            rooms = [str(it.get("room") or "").strip() or "—" for it in items]
            c0 = 2 + bi * 3
            ws.write(r, c0, _excel_cell_join(courses) if items else "", fmt_cell)
            ws.write(r, c0 + 1, _excel_cell_join(insts) if items else "", fmt_cell)
            ws.write(r, c0 + 2, _excel_cell_join(rooms) if items else "", fmt_room)
        max_n = max((len(packed.get(b) or []) for b in PACK_COLUMNS), default=0)
        ws.set_row(r, max(18, 16 + max_n * 14))
        r += 1
    if last_day is not None and r - 1 > day_start:
        try:
            ws.merge_range(day_start, 0, r - 1, 0, last_day, fmt_day)
        except Exception:
            pass

    if not data_rows:
        ws.write(header_r + 2, 0, "لا توجد حصص للتصدير في الفصل الحالي.", fmt_meta)

    wb.close()
    buf.seek(0)
    return buf.getvalue()


@schedule_bp.route("/export/excel")
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def export_schedule_excel():
    include_empty = str(request.args.get("include_empty") or "").lower() in ("1", "true", "yes")
    legacy = str(request.args.get("legacy") or "").lower() in ("1", "true", "yes")
    with get_connection() as conn:
        payload = _load_enriched_schedule_rows_for_export(conn)
        use_stages = bool(payload.get("use_stage_matrix")) and not legacy
        if not include_empty:
            try:
                _create_schedule_version(conn, event_type="export_excel", note="schedule excel export", is_published=False)
            except Exception:
                logger.exception("failed to create schedule version on excel export")

        if use_stages:
            data = _build_stage_matrix_excel_bytes(
                payload.get("rows") or [],
                department_name=str(payload.get("department_name") or ""),
                term_label=str(payload.get("term_label") or ""),
            )
            now = datetime.datetime.utcnow().strftime("%Y%m%d_%H%M%S")
            fname = f"schedule_stages_{now}.xlsx"
            import io

            return send_file(
                io.BytesIO(data),
                mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                as_attachment=True,
                download_name=fname,
            )

        # مسار قديم: أعمدة حسب الوقت (الاتجاه العام / قالب include_empty)
        slots_info = _get_time_slots_setting(conn)
        rows = _load_schedule_rows_for_export(conn)
        built = _build_schedule_triple_export_matrix(
            rows, slots_info.get("slots") or [], include_empty=include_empty
        )

    cols = built["columns"]
    matrix = built["matrix"]

    multi_cols = [("اليوم", "")]
    for t in cols:
        multi_cols.append((t, "المقرر"))
        multi_cols.append((t, "الأستاذ"))
        multi_cols.append((t, "القاعة"))
    multi_cols = pd.MultiIndex.from_tuples(multi_cols)

    out_rows = []
    for day in matrix.keys():
        row_vals = [day]
        for t in cols:
            items = matrix[day].get(t) or []
            courses = [it.get("course_name") or "" for it in items]
            insts = [it.get("instructor") or "" for it in items]
            rooms = [it.get("room") or "" for it in items]
            row_vals.append(_excel_cell_join(courses))
            row_vals.append(_excel_cell_join(insts))
            row_vals.append(_excel_cell_join(rooms))
        out_rows.append(row_vals)

    notes = []
    if built.get("empty_saved_slots"):
        notes.append("تقسيمات بدون مقررات: " + "، ".join(built["empty_saved_slots"]))
    if built.get("nonmatching_times"):
        notes.append("أوقات غير ضمن التقسيمات (موجودة في البيانات): " + "، ".join(built["nonmatching_times"]))
    if notes:
        row_vals = ["ملاحظات"]
        for _ in cols:
            row_vals.extend(["", "", ""])
        if cols:
            row_vals[1] = " | ".join(notes)
        out_rows.append(row_vals)

    df = pd.DataFrame(out_rows, columns=multi_cols)
    return excel_response_from_df(df, filename_prefix="schedule")


@schedule_bp.route("/import/excel", methods=["POST"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def import_schedule_excel():
    from backend.core.capability_gates import capability_forbidden, session_has_capability

    if not session_has_capability("can_manage_schedule_edit"):
        return capability_forbidden("تعديل الجدول الدراسي غير مسموح لهذا الدور")
    """
    استيراد صفوف جدول من Excel — معطّل.
    أضف المقررات يدوياً من واجهة الجدول الدراسي.
    """
    return jsonify({
        "status": "error",
        "code": "IMPORT_DISABLED",
        "message": "استيراد الجدول من Excel لم يعد متاحاً — أضف المقررات يدوياً من صفحة الجدول.",
    }), 410
    from backend.core.department_scope_policy import assert_course_in_actor_scope
    from backend.core.services import ScheduleService

    f = request.files.get("file")
    if not f:
        return jsonify({"status": "error", "message": "file required"}), 400
    try:
        df = pd.read_excel(f)
    except Exception as exc:
        return jsonify({"status": "error", "message": f"فشل قراءة Excel: {exc}"}), 400
    if df.empty:
        return jsonify({"status": "error", "message": "الملف فارغ"}), 400
    df.columns = [str(c).lower().strip() for c in df.columns]
    required = {"course_name", "day", "time"}
    if not required.issubset(set(df.columns)):
        return jsonify({
            "status": "error",
            "message": "الأعمدة المطلوبة: course_name, day, time (واختياري: room, instructor, semester)",
        }), 400

    with get_connection() as conn:
        term_name, term_year = get_current_term(conn=conn)
        default_sem = f"{(term_name or '').strip()} {(term_year or '').strip()}".strip()
        actor = (session.get("user") or session.get("username") or "").strip()
        imported = 0
        skipped = 0

        def _cell_str(val) -> str:
            if val is None:
                return ""
            return str(val).strip()

        for r in df.to_dict(orient="records"):
            cname = (r.get("course_name") or "").strip()
            day = (r.get("day") or "").strip()
            time_val = (r.get("time") or "").strip()
            if not cname or not day or not time_val:
                skipped += 1
                continue
            try:
                assert_course_in_actor_scope(conn, cname, actor)
            except ValueError:
                skipped += 1
                continue
            sem = (r.get("semester") or "").strip() or default_sem
            if not sem:
                return jsonify({"status": "error", "message": "يجب تحديد الفصل الحالي أو عمود semester"}), 400
            dept_id = _resolve_schedule_row_department_id(conn, cname)
            try:
                ScheduleService.add_schedule_row(
                    cname,
                    day,
                    time_val,
                    room=_cell_str(r.get("room")),
                    instructor=_cell_str(r.get("instructor")),
                    semester=sem,
                    instructor_id=None,
                    department_id=dept_id,
                )
                imported += 1
            except ValidationError as e:
                return jsonify({"status": "error", "message": str(e)}), 400
            except Exception as e:
                logger.exception("import_schedule_excel row failed")
                return jsonify({"status": "error", "message": str(e)}), 500
        try:
            touch_schedule_updated_at(conn)
            conn.commit()
        except Exception:
            conn.commit()
    return jsonify({"status": "ok", "imported": imported, "skipped": skipped})


def _sync_optimized_schedule_from_current(conn) -> int:
    """نسخ صفوف schedule الصالحة إلى optimized_schedule. يُرجع عدد الصفوف بعد المزامنة."""
    if not table_exists(conn, "optimized_schedule"):
        raise ValidationError("جدول optimized_schedule غير موجود. شغّل ترحيل قاعدة البيانات.")
    _sync_schedule_pk_col(conn)
    cur = conn.cursor()
    cur.execute("DELETE FROM optimized_schedule")
    cols = {str(c).strip().lower() for c in fetch_table_columns(conn, "schedule")}
    if SCHEDULE_PK_COL == "id" and "id" in cols:
        sid_sel = "COALESCE(id, rowid)"
    elif SCHEDULE_PK_COL == "id":
        sid_sel = "rowid"
    else:
        sid_sel = SCHEDULE_PK_COL
    cur.execute(
        f"""
        INSERT INTO optimized_schedule (section_id, course_name, day, time, room, instructor, semester)
        SELECT {sid_sel}, course_name, day, time, COALESCE(room,''), COALESCE(instructor,''), COALESCE(semester,'')
        FROM schedule
        WHERE course_name IS NOT NULL AND course_name != '' AND day IS NOT NULL AND day != '' AND time IS NOT NULL AND time != ''
        """
    )
    row = cur.execute("SELECT COUNT(*) FROM optimized_schedule").fetchone()
    return int(row[0] if row else 0)


@schedule_bp.route("/run_optimize", methods=["POST"])
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def run_optimize():
    """إنتاج الجدول، اقتراحات نقل المقررات، وحساب تعارضات التسجيل."""
    data = request.get_json(silent=True) or {}
    try:
        from backend.core.validators import validate_optimize_params
        from backend.jobs.optimize_jobs import create_optimize_job, get_optimize_job, should_run_async
        from backend.services.schedule_optimizer import OptimizeParams, _load_sections, optimize_with_move_suggestions

        ok, err, _cleaned = validate_optimize_params(data)
        if not ok:
            return jsonify({"status": "error", "message": err}), 400
        params = OptimizeParams.from_dict(data)

        with get_connection() as conn:
            section_count = len(_load_sections(conn))

        if should_run_async(data, section_count):
            job_id = create_optimize_job(data)
            return jsonify(
                {
                    "status": "accepted",
                    "message": "تم إرسال التحسين للمعالجة في الخلفية",
                    "job_id": job_id,
                    "poll_url": f"/schedule/optimize_job/{job_id}",
                    "async": True,
                }
            ), 202

        with get_connection() as conn:
            stats = optimize_with_move_suggestions(conn, params, sync_optimized=True)
            try:
                touch_schedule_updated_at(conn)
            except Exception:
                pass
        log_activity(
            action="schedule_run_optimize",
            details=(
                f"rows={stats.get('schedule_rows')}, moves={stats.get('proposed_moves_count')}, "
                f"conflicts={stats.get('conflict_count')}, engine={stats.get('optimizer')}"
            ),
        )
        msg = "تم إنتاج الجداول وحساب التعارضات"
        if stats.get("proposed_moves_count"):
            msg += f" ({stats['proposed_moves_count']} اقتراح نقل)"
        if stats.get("optimizer") == "cp_sat":
            msg += " — محرك CP-SAT"
        return jsonify(
            {
                "status": "ok",
                "message": msg,
                **stats,
            }
        ), 200
    except Exception as e:
        logger.error("run_optimize failed: %s", e, exc_info=True)
        return jsonify({"status": "error", "message": str(e)}), 500


@schedule_bp.route("/optimize_job/<job_id>", methods=["GET"])
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def optimize_job_status(job_id: str):
    from backend.jobs.optimize_jobs import get_optimize_job

    job = get_optimize_job(job_id)
    if not job:
        return jsonify({"status": "error", "message": "مهمة غير موجودة"}), 404
    return jsonify({"status": "ok", **job}), 200


@schedule_bp.route("/proposed_moves", methods=["GET"])
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def list_proposed_moves_route():
    try:
        from backend.services.schedule_optimizer import list_proposed_moves

        with get_connection() as conn:
            moves = list_proposed_moves(conn)
        return jsonify({"status": "ok", "moves": moves, "count": len(moves)}), 200
    except Exception as e:
        logger.error("list_proposed_moves failed: %s", e, exc_info=True)
        return jsonify({"status": "error", "message": str(e)}), 500


@schedule_bp.route("/proposed_move/<int:section_id>", methods=["POST"])
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def proposed_move_action(section_id: int):
    """تطبيق اقتراح نقل لمقطع جدول (أرخص اقتراح أو move_id في الجسم)."""
    data = request.get_json(silent=True) or {}
    move_id = data.get("move_id")
    if move_id is not None:
        try:
            move_id = int(move_id)
        except (TypeError, ValueError):
            return jsonify({"status": "error", "message": "move_id غير صالح"}), 400
    try:
        from backend.services.schedule_optimizer import apply_proposed_move
        from backend.services.students import recompute_conflict_report

        with get_connection() as conn:
            result = apply_proposed_move(conn, section_id, move_id=move_id)
            recompute_conflict_report(conn)
            conn.commit()
            try:
                touch_schedule_updated_at(conn)
            except Exception:
                pass
        log_activity(action="proposed_move_apply", details=f"section_id={section_id}, move_id={result.get('move_id')}")
        return jsonify(result), 200
    except ValueError as e:
        return jsonify({"status": "error", "message": str(e)}), 400
    except Exception as e:
        logger.error("proposed_move_action failed: %s", e, exc_info=True)
        return jsonify({"status": "error", "message": str(e)}), 500


@schedule_bp.route("/publish_status")
@login_required
def publish_status():
    """حالة نشر الجدول: هل اعتمد الأدمن الجدول ليظهر للطالب والمشرف."""
    with get_connection() as conn:
        from backend.services.utilities import get_schedule_published_term

        published_at = get_schedule_published_at(conn)
        pub_term = get_schedule_published_term(conn) if published_at else None
        ctx = None
        try:
            from backend.services.term_engine import current_term_match_context

            ctx = current_term_match_context(conn)
        except Exception:
            ctx = None
        term_label = ""
        if ctx:
            term_label = (ctx.get("ops_label") or ctx.get("raw_label") or ctx.get("term_key") or "").strip()
    return jsonify({
        "published": published_at is not None,
        "published_at": published_at,
        "published_term": pub_term,
        "current_term_label": term_label,
    })


@schedule_bp.route("/publish", methods=["POST"])
@login_required
@role_required("admin", "admin_main", "system_admin", "head_of_department")
def publish_schedule():
    """اعتماد/نشر الجدول — رئيس القسم أو الأدمن (لا عميد/وكيل)."""
    try:
        with get_connection() as conn:
            from backend.core.department_scope_policy import resolve_effective_department_scope_id
            from backend.services.term_closure import TermClosedError
            from backend.services.term_engine import (
                OP_SCHEDULE_PUBLISH,
                TermOperationError,
                assert_term_operation,
                http_term_blocked,
            )

            actor = (session.get("user") or session.get("username") or "").strip()
            scope = resolve_effective_department_scope_id(conn, actor)
            try:
                assert_term_operation(
                    conn,
                    operation=OP_SCHEDULE_PUBLISH,
                    department_id=scope,
                )
            except (TermClosedError, TermOperationError) as exc:
                return http_term_blocked(exc)
            _sync_optimized_schedule_from_current(conn)
            conn.commit()
            published_at = set_schedule_published_at(conn)
            # عند النشر، نضبط أيضاً updated_at حتى لا يظهر تحذير فوراً
            try:
                touch_schedule_updated_at(conn)
            except Exception:
                pass
            try:
                recompute_conflict_report(conn)
            except Exception as exc:
                logger.exception("فشل إعادة حساب التعارضات عند نشر الجدول: %s", exc)
            try:
                ver = _create_schedule_version(conn, event_type="publish", note="schedule published", is_published=True)
            except Exception:
                ver = None
                logger.exception("failed to create schedule version on publish")
        log_activity(action="schedule_publish", details=f"published_at={published_at}")
        out = {"status": "ok", "message": "تم اعتماد ونشر الجدول الدراسي", "published_at": published_at}
        if ver:
            out["version"] = {"id": ver.get("id"), "version_no": ver.get("version_no"), "semester": ver.get("semester")}
        return jsonify(out), 200
    except Exception as e:
        logger.error(f"Error publishing schedule: {e}", exc_info=True)
        return jsonify({"status": "error", "message": str(e)}), 500


@schedule_bp.route("/meta")
@login_required
def schedule_meta():
    """معلومات الجدول المعتمد + آخر تعديل، لعرض تنبيه تغيّر الجدول لجميع الأدوار."""
    with get_connection() as conn:
        published_at = get_schedule_published_at(conn)
        updated_at = get_schedule_updated_at(conn)
        pub_term = None
        term_label = ""
        try:
            from backend.services.utilities import get_schedule_published_term
            from backend.services.term_engine import current_term_match_context

            pub_term = get_schedule_published_term(conn) if published_at else None
            ctx = current_term_match_context(conn) or {}
            term_label = (ctx.get("ops_label") or ctx.get("raw_label") or "").strip()
        except Exception:
            pass
    changed_since_publish = False
    if published_at and updated_at:
        # مقارنة نصية ISO بصيغة Z تعمل ترتيبياً
        changed_since_publish = updated_at > published_at
    return jsonify({
        "published": published_at is not None,
        "published_at": published_at,
        "published_term": pub_term,
        "current_term_label": term_label,
        "updated_at": updated_at,
        "changed_since_publish": changed_since_publish,
    })


@schedule_bp.route("/versions")
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def schedule_versions():
    semester = (request.args.get("semester") or "").strip()
    event_type = (request.args.get("event_type") or "").strip()
    try:
        with get_connection() as conn:
            _sync_schedule_pk_col(conn)
            cur = conn.cursor()
            _ensure_schedule_version_tables(cur)
            where = []
            params = []
            if semester:
                where.append("v.semester = ?")
                params.append(semester)
            if event_type:
                where.append("e.event_type = ?")
                params.append(event_type)
            wsql = ("WHERE " + " AND ".join(where)) if where else ""
            rows = cur.execute(
                f"""
                SELECT v.id, v.semester, v.version_no, v.generated_at, v.generated_by, v.note, v.is_published,
                       e.event_type, e.event_time, v.snapshot_json
                FROM schedule_versions v
                LEFT JOIN schedule_version_events e ON e.schedule_version_id = v.id
                {wsql}
                ORDER BY v.generated_at DESC, v.id DESC, e.event_time DESC
                """,
                params,
            ).fetchall()
            items = []
            seen_ids: set[int] = set()
            for r in rows:
                vid = int(r[0])
                if vid in seen_ids:
                    continue
                seen_ids.add(vid)
                try:
                    snap = json.loads(r[9] or "{}")
                except Exception:
                    snap = {}
                usability = _snapshot_usability(snap if isinstance(snap, dict) else {})
                items.append(
                    {
                        "id": vid,
                        "semester": r[1] or "",
                        "version_no": int(r[2] or 0),
                        "generated_at": r[3] or "",
                        "generated_by": r[4] or "",
                        "note": r[5] or "",
                        "is_published": bool(int(r[6] or 0)),
                        "event_type": r[7] or "",
                        "event_time": r[8] or "",
                        "usable": usability["usable"],
                        "corrupted": usability["corrupted"],
                        "matrix_row_count": usability["matrix_row_count"],
                        "row_count": usability["row_count"],
                    }
                )
            return jsonify({"status": "ok", "items": items})
    except Exception:
        logger.exception("schedule_versions list failed")
        return jsonify({"status": "error", "message": "فشل تحميل أرشيف نسخ الجدول"}), 500


@schedule_bp.route("/versions/<int:version_id>", methods=["DELETE"])
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def schedule_version_delete(version_id: int):
    try:
        with get_connection() as conn:
            cur = conn.cursor()
            _ensure_schedule_version_tables(cur)
            row = cur.execute(
                "SELECT id, version_no, semester FROM schedule_versions WHERE id = ? LIMIT 1",
                (int(version_id),),
            ).fetchone()
            if not row:
                return jsonify({"status": "error", "message": "النسخة غير موجودة"}), 404
            cur.execute(
                "DELETE FROM schedule_version_events WHERE schedule_version_id = ?",
                (int(version_id),),
            )
            cur.execute("DELETE FROM schedule_versions WHERE id = ?", (int(version_id),))
            conn.commit()
        try:
            log_activity(
                action="schedule_version_delete",
                details=f"version_id={int(version_id)}, version_no={int(row[1] or 0)}, semester={row[2] or ''}",
            )
        except Exception:
            pass
        return jsonify(
            {
                "status": "ok",
                "message": f"تم حذف النسخة #{int(row[1] or 0)}",
                "id": int(version_id),
            }
        )
    except Exception:
        logger.exception("schedule_version_delete failed")
        return jsonify({"status": "error", "message": "فشل حذف النسخة"}), 500


@schedule_bp.route("/versions/purge_unusable", methods=["POST"])
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def schedule_versions_purge_unusable():
    """حذف النسخ التالفة أو بدون أوقات صالحة (اختياريًا لفصل محدد)."""
    data = request.get_json(silent=True) or {}
    semester = (data.get("semester") or request.args.get("semester") or "").strip()
    try:
        with get_connection() as conn:
            cur = conn.cursor()
            _ensure_schedule_version_tables(cur)
            if semester:
                rows = cur.execute(
                    "SELECT id, version_no, snapshot_json FROM schedule_versions WHERE semester = ?",
                    (semester,),
                ).fetchall()
            else:
                rows = cur.execute(
                    "SELECT id, version_no, snapshot_json FROM schedule_versions"
                ).fetchall()
            deleted = []
            for r in rows or []:
                try:
                    snap = json.loads(r[2] or "{}")
                except Exception:
                    snap = {}
                usability = _snapshot_usability(snap if isinstance(snap, dict) else {})
                if usability["usable"]:
                    continue
                vid = int(r[0])
                cur.execute(
                    "DELETE FROM schedule_version_events WHERE schedule_version_id = ?",
                    (vid,),
                )
                cur.execute("DELETE FROM schedule_versions WHERE id = ?", (vid,))
                deleted.append({"id": vid, "version_no": int(r[1] or 0)})
            conn.commit()
        try:
            log_activity(
                action="schedule_versions_purge_unusable",
                details=f"semester={semester or '*'}, deleted={len(deleted)}",
            )
        except Exception:
            pass
        return jsonify(
            {
                "status": "ok",
                "message": f"تم حذف {len(deleted)} نسخة غير صالحة",
                "deleted": deleted,
                "deleted_count": len(deleted),
            }
        )
    except Exception:
        logger.exception("schedule_versions_purge_unusable failed")
        return jsonify({"status": "error", "message": "فشل تنظيف النسخ غير الصالحة"}), 500


@schedule_bp.route("/versions/<int:version_id>")
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def schedule_version_detail(version_id: int):
    download = str(request.args.get("download") or "").lower() in ("1", "true", "yes")
    format_json = str(request.args.get("format") or "").lower() == "json"
    try:
        with get_connection() as conn:
            cur = conn.cursor()
            _ensure_schedule_version_tables(cur)
            row = cur.execute(
                """
                SELECT id, semester, version_no, snapshot_json, generated_at, generated_by, note, is_published
                FROM schedule_versions
                WHERE id = ?
                LIMIT 1
                """,
                (int(version_id),),
            ).fetchone()
            if not row:
                return jsonify({"status": "error", "message": "النسخة غير موجودة"}), 404
            payload = {
                "id": int(row[0]),
                "semester": row[1] or "",
                "version_no": int(row[2] or 0),
                "generated_at": row[4] or "",
                "generated_by": row[5] or "",
                "note": row[6] or "",
                "is_published": bool(int(row[7] or 0)),
                "snapshot": json.loads(row[3] or "{}"),
            }
            if download or format_json:
                return jsonify(payload)
            snap = payload["snapshot"] if isinstance(payload["snapshot"], dict) else {}
            rows = snap.get("rows") if isinstance(snap.get("rows"), list) else []
            built = _build_schedule_version_view(conn, snap)
            payload["row_count"] = int(snap.get("row_count") or len(rows))
            return render_template(
                "schedule_version_preview.html",
                item=payload,
                built=built,
                columns=built.get("columns") or [],
                matrix=built.get("matrix") or {},
                list_rows=built.get("list_rows") or [],
            )
    except Exception:
        logger.exception("schedule_version_detail failed")
        return jsonify({"status": "error", "message": "فشل قراءة نسخة الجدول"}), 500


@schedule_bp.route("/versions/<int:version_id>/pdf")
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def schedule_version_pdf(version_id: int):
    try:
        with get_connection() as conn:
            cur = conn.cursor()
            _ensure_schedule_version_tables(cur)
            row = cur.execute(
                """
                SELECT id, semester, version_no, snapshot_json, generated_at, generated_by, note, is_published
                FROM schedule_versions
                WHERE id = ?
                LIMIT 1
                """,
                (int(version_id),),
            ).fetchone()
            if not row:
                return jsonify({"status": "error", "message": "النسخة غير موجودة"}), 404
            try:
                snap = json.loads(row[3] or "{}")
            except Exception:
                snap = {}
            if not isinstance(snap, dict):
                snap = {}
            built = _build_schedule_version_view(conn, snap)
            html = _schedule_archive_pdf_html(
                built=built,
                term_label=(row[1] or snap.get("semester") or "").strip(),
                version_no=int(row[2] or 0),
                generated_at=row[4] or "",
                generated_by=row[5] or "",
                is_published=bool(int(row[7] or 0)),
                note=row[6] or "",
            )
            return pdf_response_from_html(
                html,
                filename_prefix=f"schedule_archive_v{int(row[2] or 0)}",
            )
    except Exception:
        logger.exception("schedule_version_pdf failed")
        return jsonify({"status": "error", "message": "فشل تصدير PDF للنسخة"}), 500


@schedule_bp.route("/versions/<int:version_id>/restore_draft", methods=["POST"])
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def schedule_version_restore_draft(version_id: int):
    """
    استعادة نسخة جدول إلى جدول schedule الحالي كمسودة (بدون نشر).
    لا يغيّر optimized_schedule ولا حالة publish مباشرة.
    """
    try:
        with get_connection() as conn:
            cur = conn.cursor()
            _ensure_schedule_version_tables(cur)
            tname, tyear = get_current_term(conn=conn)
            current_label = f"{(tname or '').strip()} {(tyear or '').strip()}".strip()
            row = cur.execute(
                "SELECT semester, version_no, snapshot_json FROM schedule_versions WHERE id = ? LIMIT 1",
                (int(version_id),),
            ).fetchone()
            if not row:
                return jsonify({"status": "error", "message": "النسخة غير موجودة"}), 404

            semester = (row[0] or "").strip()
            if not semester:
                semester = current_label
            if not semester:
                return jsonify({"status": "error", "message": "يجب تحديد الفصل الحالي أولاً من الإعدادات"}), 400
            version_no = int(row[1] or 0)
            try:
                snap = json.loads(row[2] or "{}")
            except Exception:
                snap = {}
            rows = snap.get("rows") if isinstance(snap, dict) else []
            if not isinstance(rows, list):
                rows = []

            # استبدال المسودة الحالية بالكامل بصفوف النسخة
            cur.execute("DELETE FROM schedule")
            restored = 0
            for it in rows:
                if not isinstance(it, dict):
                    continue
                course_name = (it.get("course_name") or "").strip()
                day = (it.get("day") or "").strip()
                time = (it.get("time") or "").strip()
                room = (it.get("room") or "").strip()
                instructor = (it.get("instructor") or "").strip()
                sem = (it.get("semester") or "").strip() or semester
                if not course_name or not day or not time:
                    continue
                cur.execute(
                    """
                    INSERT INTO schedule (course_name, day, time, room, instructor, semester)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (course_name, day, time, room, instructor, sem),
                )
                restored += 1

            try:
                touch_schedule_updated_at(conn)
            except Exception:
                pass

            try:
                _create_schedule_version(
                    conn,
                    event_type="restore_draft",
                    note=f"restored from version_id={int(version_id)} (v{version_no})",
                    is_published=False,
                )
            except Exception:
                logger.exception("failed to log restore_draft version event")
            conn.commit()

        try:
            log_activity(
                action="schedule_restore_draft",
                details=f"version_id={int(version_id)}, version_no={version_no}, restored_rows={restored}",
            )
        except Exception:
            pass

        return jsonify(
            {
                "status": "ok",
                "message": f"تمت استعادة النسخة #{version_no} كمسودة ({restored} صف). يمكنك مراجعتها ثم اعتمادها.",
                "restored_rows": restored,
                "version_no": version_no,
                "semester": semester,
            }
        )
    except Exception:
        logger.exception("schedule_version_restore_draft failed")
        return jsonify({"status": "error", "message": "فشل استعادة النسخة كمسودة"}), 500


@schedule_bp.route("/student_timetable")
@login_required
def student_timetable():
    """
    جدول الطالب الشخصي: يعرض فقط الصفوف المرتبطة بالمقررات المسجل بها.
    الطالب والمشرف يرون الجدول فقط عندما يكون الجدول معتمداً/منشوراً من الأدمن.
    """
    with get_connection() as conn:
        published_at = get_schedule_published_at(conn)
    if published_at is None:
        return jsonify({"rows": [], "published": False})

    user_role = session.get("user_role")
    if user_role == "student":
        sid = session.get("student_id") or session.get("user") or ""
    elif current_supervisor_effective():
        # المشرف يمكنه عرض جدول طلبته المسندين إليه فقط
        sid = (request.args.get("student_id") or "").strip()
        instructor_id = session.get("instructor_id")
        if not instructor_id or not sid:
            return jsonify({"rows": [], "published": True})
        with get_connection() as conn:
            cur = conn.cursor()
            row = cur.execute(
                "SELECT 1 FROM student_supervisor WHERE student_id = ? AND instructor_id = ? LIMIT 1",
                (sid, instructor_id),
            ).fetchone()
            if not row:
                return jsonify({"rows": [], "published": True})
    else:
        sid = (request.args.get("student_id") or "").strip()
    if not sid:
        return jsonify({"rows": [], "published": True})

    with get_connection() as conn:
        # عزل الطالب حسب الدور/النطاق (قسم/مشرف/أستاذ) قبل أي قراءة للجدول.
        from .students import _get_allowed_student_ids_for_role, normalize_sid

        sid_norm = normalize_sid(sid)
        allowed_ids = _get_allowed_student_ids_for_role(conn, user_role)
        if allowed_ids is not None and sid_norm not in allowed_ids:
            return jsonify({"rows": [], "published": True})

        uname = (session.get("user") or session.get("username") or "").strip()
        mode, dep_id = resolve_users_list_scope(conn, uname)
        if mode == "empty" or (mode == "department" and dep_id is None):
            return jsonify({"rows": [], "published": True})
        if mode == "department" and not student_matches_department(conn, sid_norm, int(dep_id)):
            return jsonify({"rows": [], "published": True})

        _sync_schedule_pk_col(conn)
        cur = conn.cursor()
        reg_cols = set(fetch_table_columns(conn, "registrations") or [])
        sch_cols = set(fetch_table_columns(conn, "schedule") or [])
        tg_reg = "r.teaching_group_id" if "teaching_group_id" in reg_cols else "NULL"
        tg_sch = "s.teaching_group_id" if "teaching_group_id" in sch_cols else "NULL"
        q = f"""
        SELECT s.{SCHEDULE_PK_COL} AS section_id,
               s.course_name,
               s.day,
               s.time,
               s.room,
               s.instructor,
               s.semester,
               COALESCE({tg_reg}, {tg_sch}) AS teaching_group_id
        FROM schedule s
        JOIN registrations r ON LOWER(TRIM(r.course_name)) = LOWER(TRIM(s.course_name))
        WHERE r.student_id = ?
        ORDER BY s.day, s.time, s.course_name
        """
        rows = cur.execute(q, (sid,)).fetchall()
        from backend.core.instructor_contact_policy import course_has_visible_contact
        from urllib.parse import urlencode

        out = []
        for r in rows:
            tgid = r[7] if len(r) > 7 else None
            try:
                tgid_i = int(tgid) if tgid not in (None, "") else None
            except (TypeError, ValueError):
                tgid_i = None
            cn = r[1]
            contact_available = course_has_visible_contact(
                conn, course_name=cn or "", teaching_group_id=tgid_i
            )
            page_url = "/my_course_page?" + urlencode(
                {"course_name": cn or "", "teaching_group_id": tgid_i or ""}
            )
            out.append(
                {
                    "section_id": r[0],
                    "course_name": cn,
                    "day": r[2],
                    "time": r[3],
                    "room": r[4],
                    "instructor": r[5],
                    "semester": r[6],
                    "teaching_group_id": tgid_i,
                    "contact_available": contact_available,
                    "course_page_url": page_url,
                }
            )
    return jsonify({"rows": out, "published": True})


@schedule_bp.route("/student_exams")
@login_required
@role_required("student")
def student_exams():
    """امتحانات الطالب (جزئية + نهائية) لمقرراته المسجّلة."""
    from .students import normalize_sid as _norm_sid
    sid = _norm_sid(session.get("student_id") or session.get("user"))
    if not sid:
        return jsonify({"rows": [], "term_label": "", "midterm_count": 0, "final_count": 0})
    with get_connection() as conn:
        term_name, term_year = get_current_term(conn=conn)
        term_label = f"{(term_name or '').strip()} {(term_year or '').strip()}".strip() or SEMESTER_LABEL
        cur = conn.cursor()
        try:
            rows = cur.execute(
                """
                SELECT e.id, e.course_name, e.exam_date, e.exam_time, e.room, e.instructor, e.exam_type
                FROM exams e
                INNER JOIN registrations r ON LOWER(TRIM(r.course_name)) = LOWER(TRIM(e.course_name))
                WHERE r.student_id = ? AND e.exam_type IN ('midterm', 'final')
                ORDER BY e.exam_date, e.exam_time, e.course_name
                """,
                (sid,),
            ).fetchall()
        except Exception:
            rows = []
        out = []
        midterm_count = 0
        final_count = 0
        for r in rows or []:
            et = (r[6] if not hasattr(r, "keys") else r["exam_type"] or "").strip().lower()
            if et == "midterm":
                midterm_count += 1
            elif et == "final":
                final_count += 1
            out.append({
                "exam_id": r[0],
                "course_name": r[1],
                "exam_date": r[2],
                "exam_time": r[3],
                "room": r[4],
                "instructor": r[5],
                "exam_type": et,
            })
    return jsonify({
        "rows": out,
        "term_label": term_label,
        "midterm_count": midterm_count,
        "final_count": final_count,
    })


def _canonical_schedule_day_label(day: str | None) -> str:
    """توحيد تهجئة اليوم مع واجهة الجدول (مثلاً الاثنين → الإثنين)."""
    s = (day or "").strip()
    if not s:
        return s
    aliases = {
        "الاثنين": "الإثنين",
        "إثنين": "الإثنين",
        "الثلاثا": "الثلاثاء",
        "الاربعاء": "الأربعاء",
        "الأربعا": "الأربعاء",
        "اربعاء": "الأربعاء",
    }
    return aliases.get(s, s)


def _assigned_section_rows(cur, instructor_db_id: int, canonical_instructor_name: str):
    """
    صفوف schedule المكلَّف بها الأستاذ:
    - تطابق مباشر على schedule.instructor_id عند تعبئته من الإدارة؛
    - أو مطابقة الاسم النصّي بعد تطبيع الفراغات (الترقية من الجداول القديمة).
    """
    from backend.repositories.schedule_repo import fetch_assigned_section_rows

    _sync_schedule_pk_col(cur.connection)
    return fetch_assigned_section_rows(
        cur,
        instructor_db_id,
        canonical_instructor_name,
        pk_col=SCHEDULE_PK_COL,
        normalize_name=normalize_instructor_name,
    )


def _group_assigned_tuples_by_course(tuples: list[tuple]) -> list[dict]:
    """
    دمج صفوف الجدول لنفس المقرر (محاضرات متعددة) في بطاقة واحدة للأستاذ.
    يحفظ أصغر section_id كمعرّف رئيسي ويعرض كل الأوقات في schedule_slots.
    """
    from backend.repositories.schedule_repo import group_assigned_tuples_by_course

    return group_assigned_tuples_by_course(tuples)


def _merged_axes_for_sections(
    axis_map: dict,
    section_ids: list[int],
    *,
    default_axes: dict[str, str] | None = None,
) -> dict[str, str]:
    """دمج حالات المحاور اليدوية فقط — المحاور التلقائية تبقى pending حتى الاشتقاق."""
    base = dict(default_axes or {k: "pending" for k in FACULTY_AXIS_KEYS})
    for alt_sid in section_ids or []:
        base.update(axis_map.get(int(alt_sid), {}))
    for k in AUTO_DERIVED_AXIS_KEYS:
        base[k] = "pending"
    return base


def _purge_stale_manual_auto_axes(conn, instructor_id: int, section_ids: list[int]) -> None:
    """إزالة حالات يدوية قديمة للمحاور التي أصبحت تلقائية (8.7.4)."""
    sids = [int(x) for x in section_ids if int(x) > 0]
    if not sids or not AUTO_DERIVED_AXIS_KEYS:
        return
    keys = tuple(AUTO_DERIVED_AXIS_KEYS)
    ph_s = ",".join(["?"] * len(sids))
    ph_k = ",".join(["?"] * len(keys))
    cur = conn.cursor()
    cur.execute(
        f"""
        DELETE FROM faculty_section_axis_status
        WHERE instructor_id = ? AND section_id IN ({ph_s}) AND axis_key IN ({ph_k})
        """,
        (int(instructor_id), *sids, *keys),
    )
    conn.commit()


def _axis_status_map_for_sections(cur, instructor_db_id: int, section_ids: list) -> dict:
    """خريطة section_id -> {axis_key: status} — بدون المحاور المشتقة تلقائياً."""
    if not section_ids:
        return {}
    placeholders = ",".join(["?"] * len(section_ids))
    q = f"""
        SELECT section_id, axis_key, status
        FROM faculty_section_axis_status
        WHERE instructor_id = ? AND section_id IN ({placeholders})
    """
    rows = cur.execute(q, (instructor_db_id, *section_ids)).fetchall()
    m: dict = {int(sid): {} for sid in section_ids}
    for sid, ax, st in rows:
        if ax in AUTO_DERIVED_AXIS_KEYS:
            continue
        m.setdefault(int(sid), {})[ax] = st
    return m


def _sql_bool(val) -> bool:
    """تحويل آمن لقيم boolean/int/text من PostgreSQL."""
    if val is None:
        return False
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(int(val))
    s = str(val).strip().lower()
    if s in ("1", "true", "t", "yes"):
        return True
    if s in ("0", "false", "f", "no", ""):
        return False
    return False


def _course_admin_payload(cur, instructor_id: int, section_id: int) -> dict:
    """تحميل بيانات إدارة المقرر (الخطة الأسبوعية + الإعلانات + المفردات) لشعبة واحدة."""
    try:
        cur.execute("SAVEPOINT sp_plan_clo")
        plan_rows = cur.execute(
            """
            SELECT week_no,
                   COALESCE(week_topic,'') AS week_topic,
                   COALESCE(lecture_status,'planned') AS lecture_status,
                   COALESCE(resources_text,'') AS resources_text,
                   COALESCE(linked_clo,'') AS linked_clo
            FROM faculty_course_plans
            WHERE section_id = ? AND instructor_id = ?
            ORDER BY week_no
            """,
            (section_id, instructor_id),
        ).fetchall()
        cur.execute("RELEASE SAVEPOINT sp_plan_clo")
    except Exception:
        try:
            cur.execute("ROLLBACK TO SAVEPOINT sp_plan_clo")
        except Exception:
            pass
        try:
            plan_rows = cur.execute(
                """
                SELECT week_no,
                       COALESCE(week_topic,'') AS week_topic,
                       COALESCE(lecture_status,'planned') AS lecture_status,
                       COALESCE(resources_text,'') AS resources_text
                FROM faculty_course_plans
                WHERE section_id = ? AND instructor_id = ?
                ORDER BY week_no
                """,
                (section_id, instructor_id),
            ).fetchall()
        except Exception:
            plan_rows = []
    ann_rows = cur.execute(
        """
        SELECT id,
               COALESCE(title,'') AS title,
               COALESCE(body,'') AS body,
               COALESCE(announcement_type,'general') AS announcement_type,
               COALESCE(lecture_date,'') AS lecture_date,
               COALESCE(published_to_students,1) AS published_to_students,
               COALESCE(CAST(created_at AS TEXT),'') AS created_at
        FROM faculty_course_announcements
        WHERE section_id = ? AND instructor_id = ?
        ORDER BY id DESC
        LIMIT 20
        """,
        (section_id, instructor_id),
    ).fetchall()
    syl_row = cur.execute(
        """
        SELECT COALESCE(syllabus_text,'')
        FROM faculty_course_syllabi
        WHERE section_id = ? AND instructor_id = ?
        LIMIT 1
        """,
        (section_id, instructor_id),
    ).fetchone()
    closure_row = cur.execute(
        """
        SELECT id,
               COALESCE(implementation_summary,'') AS implementation_summary,
               COALESCE(improvement_notes,'') AS improvement_notes,
               COALESCE(reflection_text,'') AS reflection_text,
               COALESCE(status,'draft') AS status,
               COALESCE(updated_at,'') AS updated_at,
               curriculum_coverage_percent,
               student_success_rate,
               student_failure_rate,
               COALESCE(results_analysis,'') AS results_analysis,
               COALESCE(challenges,'') AS challenges,
               COALESCE(action_plan,'') AS action_plan,
               ilo_achievement_percent
        FROM course_closure_reports
        WHERE section_id = ? AND instructor_id = ?
        ORDER BY id DESC
        LIMIT 1
        """,
        (section_id, instructor_id),
    ).fetchone()
    return {
        "weekly_plan": [
            {
                "week_no": int(r[0] or 0),
                "week_topic": r[1] or "",
                "lecture_status": r[2] or "planned",
                "resources_text": r[3] or "",
                "linked_clo": (r[4] if len(r) > 4 else "") or "",
            }
            for r in (plan_rows or [])
        ],
        "announcements": [
            {
                "id": int(r[0]),
                "title": r[1] or "",
                "body": r[2] or "",
                "announcement_type": r[3] or "general",
                "lecture_date": r[4] or "",
                "published_to_students": _sql_bool(r[5]),
                "created_at": r[6] or "",
            }
            for r in (ann_rows or [])
        ],
        "syllabus_text": (syl_row[0] if syl_row else "") or "",
        "closure_report": {
            "id": (int(closure_row[0]) if closure_row else None),
            "implementation_summary": (closure_row[1] if closure_row else "") or "",
            "improvement_notes": (closure_row[2] if closure_row else "") or "",
            "reflection_text": (closure_row[3] if closure_row else "") or "",
            "status": (closure_row[4] if closure_row else "draft") or "draft",
            "updated_at": (closure_row[5] if closure_row else "") or "",
            "curriculum_coverage_percent": closure_row[6] if closure_row else None,
            "student_success_rate": closure_row[7] if closure_row else None,
            "student_failure_rate": closure_row[8] if closure_row else None,
            "results_analysis": (closure_row[9] if closure_row else "") or "",
            "challenges": (closure_row[10] if closure_row else "") or "",
            "action_plan": (closure_row[11] if closure_row else "") or "",
            "ilo_achievement_percent": closure_row[12] if closure_row else None,
        },
    }


def _instructor_display_name_for_session() -> tuple[str | None, int | None]:
    """
    اسم العرض المطابق لحقل schedule.instructor من جدول instructors، ومعرف السجل.
    يُستخدم لربط حساب المستخدم (instructor_id) بالصفوف المكلَّف بها في الجدول.
    """
    if not _is_instructor_effective_session():
        return None, None
    instructor_id = session.get("instructor_id")
    if not instructor_id:
        return None, None
    try:
        iid = int(instructor_id)
    except (TypeError, ValueError):
        return None, None
    with get_connection() as conn:
        cur = conn.cursor()
        row = cur.execute(
            "SELECT COALESCE(TRIM(name), '') FROM instructors WHERE id = ? LIMIT 1",
            (iid,),
        ).fetchone()
    name = (row[0] if row else "") or ""
    if not name.strip():
        return None, iid
    return normalize_instructor_name(name), iid


def _is_privileged_assignment_viewer() -> bool:
    role = (session.get("user_role") or "").strip()
    return role in (
        "admin",
        "admin_main",
        "system_admin",
        "college_dean",
        "academic_vice_dean",
        "head_of_department",
    )


def _is_instructor_effective_session() -> bool:
    """وضع التدريس الفعّال: instructor أو قيادة كلية/قسم في active_mode=instructor."""
    from backend.core.auth import is_instructor_portal_effective_session

    return is_instructor_portal_effective_session()


def _enrich_rows_delivery_summary(
    conn, rows: list[dict], semester: str, instructor_id: int | None = None
) -> None:
    """إرفاق ملخص تقرير التنفيذ + محاور مشتقة تلقائياً بصفوف مقرراتي."""
    try:
        from backend.services.course_delivery import (
            apply_auto_axes_to_portal_row,
            delivery_summary_for_ui,
        )
    except Exception as exc:
        logger.warning("course delivery enrich unavailable: %s", exc)
        return
    all_sids: list[int] = []
    for row in rows or []:
        for sid in row.get("section_ids") or ([row.get("section_id")] if row.get("section_id") else []):
            try:
                all_sids.append(int(sid))
            except (TypeError, ValueError):
                pass
    if instructor_id and all_sids:
        try:
            _purge_stale_manual_auto_axes(conn, int(instructor_id), list(dict.fromkeys(all_sids)))
        except Exception as exc:
            logger.warning("purge stale manual auto axes failed: %s", exc)
    for row in rows or []:
        tgid = int(row.get("teaching_group_id") or 0) or None
        row["delivery_summary"] = delivery_summary_for_ui(
            conn,
            teaching_group_id=tgid,
            course_name=(row.get("course_name") or "").strip(),
            semester=semester or (row.get("semester") or "").strip(),
        )
        if instructor_id:
            apply_auto_axes_to_portal_row(
                conn,
                row,
                semester=semester or (row.get("semester") or "").strip(),
                instructor_id=int(instructor_id),
            )
    if instructor_id:
        try:
            from backend.services.course_pages import enrich_rows_course_page_readiness

            enrich_rows_course_page_readiness(
                conn, rows, instructor_id=int(instructor_id), semester=semester
            )
        except Exception as exc:
            logger.warning("course page readiness enrich unavailable: %s", exc)


def _count_visible_axes_done(axis_map: dict, section_ids: list[int]) -> tuple[int, int]:
    """(منجز, إجمالي) للمحاور الظاهرة عبر شعب متعددة."""
    keys = visible_axis_keys()
    total = len(keys)
    done = 0
    merged: dict[str, str] = {}
    for sid in section_ids:
        merged.update(axis_map.get(int(sid), {}))
    for k in keys:
        if merged.get(k) in ("done", "na"):
            done += 1
    return done, total


def _can_access_assignment(instructor_id: int) -> bool:
    if _is_privileged_assignment_viewer():
        return True
    if not _is_instructor_effective_session():
        return False
    try:
        sid = int(session.get("instructor_id") or 0)
    except (TypeError, ValueError):
        return False
    return sid == int(instructor_id)


@schedule_bp.route("/my_assigned_sections")
@login_required
def my_assigned_sections():
    """
    الشعب/الصفوف في الجدول الدراسي المكلَّف بها الأستاذ (حسب تطابق الاسم مع schedule.instructor).
    لا يشترط نشر الجدول — يظهر التكليف كما أعدّه رئيس القسم/الإدارة في الجدول الحالي.
    """
    if not _is_instructor_effective_session():
        return jsonify({"status": "error", "message": "غير مصرح"}), 403

    inst_name, instructor_id = _instructor_display_name_for_session()
    published_at = None
    with get_connection() as conn:
        published_at = get_schedule_published_at(conn)

    if not inst_name:
        return jsonify(
            {
                "rows": [],
                "instructor_name": None,
                "instructor_id": instructor_id,
                "schedule_published": published_at is not None,
                "axis_catalog": axis_labels_for_api(),
                "hint": "لا يوجد ربط باسم في دليل هيئة التدريس — راجع المسؤول لربط الحساب بسجل عضو هيئة التدريس.",
            }
        )

    iid = int(instructor_id)
    default_axes = {k: "pending" for k in FACULTY_AXIS_KEYS}
    with get_connection() as conn:
        cur = conn.cursor()
        tname, tyear = get_current_term(conn=conn)
        sem_label = f"{(tname or '').strip()} {(tyear or '').strip()}".strip()
        if sem_label and tg_svc.semester_has_teaching_groups(conn, sem_label):
            tg_rows = tg_svc.list_instructor_assigned_groups(conn, iid, sem_label)
            if tg_rows:
                all_sids = [int(x) for g in tg_rows for x in (g.get("section_ids") or []) if int(x) > 0]
                axis_map = _axis_status_map_for_sections(cur, iid, all_sids)
                out = []
                for item in tg_rows:
                    sid = int(item.get("section_id") or 0)
                    sids = item.get("section_ids") or ([sid] if sid else [])
                    merged_axes = _merged_axes_for_sections(axis_map, sids, default_axes=default_axes)
                    out.append(
                        {
                            "section_id": sid,
                            "section_ids": item.get("section_ids") or ([sid] if sid else []),
                            "teaching_group_id": int(item.get("teaching_group_id") or 0) or None,
                            "course_name": item.get("course_name"),
                            "display_label": item.get("display_label") or item.get("course_name"),
                            "group_code_label": item.get("group_code_label"),
                            "group_kind": item.get("group_kind"),
                            "department_name": item.get("department_name"),
                            "day": item.get("day"),
                            "time": item.get("time"),
                            "room": item.get("room"),
                            "instructor": item.get("instructor"),
                            "semester": item.get("semester"),
                            "schedule_slots": item.get("schedule_slots") or [],
                            "axes": merged_axes,
                            "student_count": int(item.get("student_count") or 0),
                        }
                    )
                _enrich_rows_delivery_summary(conn, out, sem_label, iid)
                return jsonify(
                    {
                        "rows": out,
                        "instructor_name": inst_name,
                        "instructor_id": instructor_id,
                        "schedule_published": published_at is not None,
                        "axis_catalog": axis_labels_for_api(),
                        "assignment_mode": "teaching_groups",
                        "term_label": sem_label,
                    }
                )
            return jsonify(
                {
                    "rows": [],
                    "instructor_name": inst_name,
                    "instructor_id": instructor_id,
                    "schedule_published": published_at is not None,
                    "axis_catalog": axis_labels_for_api(),
                    "assignment_mode": "teaching_groups",
                    "term_label": sem_label,
                    "hint": "لا توجد مجموعات تدريس مسندة إليك في الفصل الحالي.",
                }
            )
        tuples = _tuples_for_current_term(_assigned_section_rows(cur, iid, inst_name), sem_label)
        section_ids = [t[0] for t in tuples]
        axis_map = _axis_status_map_for_sections(cur, iid, section_ids)
        reg_counts: dict[str, int] = {}
        try:
            from backend.repositories.schedule_repo import count_students_grouped_by_course

            course_names = list({(t[1] or "").strip() for t in tuples if (t[1] or "").strip()})
            reg_counts = count_students_grouped_by_course(cur, course_names)
        except Exception:
            reg_counts = {}
        out = []
        for item in _group_assigned_tuples_by_course(tuples):
            sid = int(item["section_id"])
            cn = item["course_name"]
            sids = item.get("section_ids") or [sid]
            merged_axes = _merged_axes_for_sections(axis_map, sids, default_axes=default_axes)
            ck = (cn or "").strip().lower()
            out.append(
                {
                    "section_id": sid,
                    "section_ids": item.get("section_ids") or [sid],
                    "course_name": cn,
                    "day": item.get("day"),
                    "time": item.get("time"),
                    "room": item.get("room"),
                    "instructor": item.get("instructor"),
                    "semester": item.get("semester"),
                    "schedule_slots": item.get("schedule_slots") or [],
                    "axes": merged_axes,
                    "student_count": reg_counts.get(ck, 0),
                }
            )
        _enrich_rows_delivery_summary(conn, out, sem_label, iid)
        empty_hint = ""
        if not out:
            empty_hint = (
                "الفصل الحالي بلا جدول بعد. التسجيل جارٍ من عرض المقررات؛ "
                "ستظهر مقرراتك هنا بعد بناء جدول هذا الفصل."
            )
    return jsonify(
        {
            "rows": out,
            "instructor_name": inst_name,
            "instructor_id": instructor_id,
            "schedule_published": published_at is not None,
            "axis_catalog": axis_labels_for_api(),
            "term_label": sem_label,
            "hint": empty_hint or None,
        }
    )


def _dedupe_portal_action_items(items: list[dict] | None) -> list[dict]:
    """إزالة تكرار مهام البوابة عند تعدد صفوف الجدول لنفس المجموعة/المقرر."""
    out: list[dict] = []
    seen: set[str] = set()
    for raw in items or []:
        if not isinstance(raw, dict):
            continue
        typ = str(raw.get("type") or "").strip()
        course = str(raw.get("course") or raw.get("course_name") or "").strip().lower()
        tgid = raw.get("teaching_group_id")
        msg = str(raw.get("message") or "").strip()
        # إن تميّزت الرسالة بالمجموعة نُبقيها؛ وإلا ندمج على النوع+المقرر+النص
        scope = f"tg:{tgid}" if tgid not in (None, "", 0, "0") else ""
        key = f"{typ}|{course}|{scope}|{msg}"
        if key in seen:
            continue
        seen.add(key)
        out.append(raw)
    return out


def _portal_section_metrics(conn, *, instructor_id: int, tuples: list) -> tuple[int, int, list[dict]]:
    """محاور مدمجة + مهام مقترحة لملخص بوابة الأستاذ."""
    from backend.services.course_workflow import delivery_action_items_for_row, enriched_axis_progress

    axes_done = 0
    axes_total = 0
    action_items: list[dict] = []
    seen_delivery: set[str] = set()
    for t in tuples or []:
        sid, cn = int(t[0]), (t[1] or "").strip()
        enriched = enriched_axis_progress(conn, section_id=sid, instructor_id=int(instructor_id))
        prog = enriched.get("progress") or {}
        axes_done += int(prog.get("done") or 0)
        axes_total += int(prog.get("total") or 0)
        # تجميع حسب المقرر+الشعبة لتقليل تكرار صفوف الوقت لنفس المحتوى
        dkey = f"{cn.lower()}:{sid}"
        if dkey not in seen_delivery:
            seen_delivery.add(dkey)
            row = {
                "section_id": sid,
                "course_name": cn,
                "axes": enriched.get("axes") or {},
                "delivery_summary": enriched.get("delivery_summary") or {},
            }
            action_items.extend(delivery_action_items_for_row(row))
    return axes_done, axes_total, _dedupe_portal_action_items(action_items)


@schedule_bp.route("/my_dashboard_summary", methods=["GET"])
@login_required
def my_dashboard_summary():
    """ملخص المهام والإحصائيات للأستاذ — يغذّي لوحة الإشعارات والإحصائيات."""
    if not _is_instructor_effective_session():
        return jsonify({"status": "error", "message": "غير مصرح"}), 403
    inst_name, instructor_id = _instructor_display_name_for_session()
    if not inst_name or not instructor_id:
        return jsonify({"sections_count": 0, "students_count": 0, "action_items": [], "axes_done": 0, "axes_total": 0, "clo_avg": None})
    iid = int(instructor_id)
    with get_connection() as conn:
        cur = conn.cursor()
        tuples = _tuples_for_current_term(_assigned_section_rows(cur, iid, inst_name), _current_term_label_safe(conn))
        section_ids = [t[0] for t in tuples]
        sections_count = len(section_ids)
        axes_done, axes_total, delivery_items = _portal_section_metrics(conn, instructor_id=iid, tuples=tuples)
        students_count = 0
        try:
            from backend.repositories.schedule_repo import count_distinct_students_for_courses

            course_names = list({t[1] for t in tuples if t[1]})
            students_count = count_distinct_students_for_courses(cur, course_names)
        except Exception:
            pass
        clo_avg = None
        try:
            ph = ",".join(["?"] * len(section_ids))
            row = cur.execute(f"SELECT AVG(achievement_percent) FROM section_clo_assessments WHERE section_id IN ({ph})", tuple(section_ids)).fetchone()
            if row and row[0] is not None:
                clo_avg = round(float(row[0]), 1)
        except Exception:
            pass
        action_items = list(delivery_items)
        for t in tuples:
            sid, cn = t[0], t[1]
            try:
                clo_count = cur.execute("SELECT COUNT(*) FROM section_clo_assessments WHERE section_id = ? AND achievement_percent IS NOT NULL", (sid,)).fetchone()
                if not clo_count or clo_count[0] == 0:
                    action_items.append({"type": "clo_missing", "section_id": sid, "course": cn, "message": f"لم تُقيّم CLOs لشعبة {cn} بعد"})
            except Exception:
                pass
            try:
                closure = cur.execute("SELECT status FROM course_closure_reports WHERE section_id = ? AND instructor_id = ? ORDER BY id DESC LIMIT 1", (sid, iid)).fetchone()
                if not closure or (closure[0] or "").strip().lower() not in ("submitted", "approved", "admin_closed"):
                    action_items.append({"type": "closure_pending", "section_id": sid, "course": cn, "message": f"تقرير إقفال {cn} لم يُرسل بعد"})
            except Exception:
                pass
    return jsonify({
        "sections_count": sections_count,
        "students_count": students_count,
        "axes_done": axes_done,
        "axes_total": axes_total,
        "clo_avg": clo_avg,
        "action_items": _dedupe_portal_action_items(action_items),
    })


@schedule_bp.route("/instructor_portal_summary", methods=["GET"])
@login_required
def instructor_portal_summary():
    """ملخص بوابة الأستاذ: إحصائيات + مهام + مسودات درجات + سياق الفصل والقسم."""
    if not _is_instructor_effective_session():
        return jsonify({"status": "error", "message": "غير مصرح"}), 403
    inst_name, instructor_id = _instructor_display_name_for_session()
    base = {
        "sections_count": 0,
        "students_count": 0,
        "axes_done": 0,
        "axes_total": 0,
        "clo_avg": None,
        "action_items": [],
        "term_label": "",
        "term_name": "",
        "term_year": "",
        "schedule_published": False,
        "department_id": None,
        "department_name": "",
        "grade_drafts_total": 0,
        "grade_drafts_draft": 0,
        "grade_drafts_pending_submit": 0,
        "sections_without_draft": 0,
        "grade_drafts_by_section": {},
        "instructor_name": inst_name,
        "course_pages_ready": 0,
        "course_pages_total": 0,
        "library_files_count": 0,
    }
    if not inst_name or not instructor_id:
        return jsonify(base)
    iid = int(instructor_id)
    with get_connection() as conn:
        cur = conn.cursor()
        term_name, term_year = get_current_term(conn=conn)
        term_label = f"{(term_name or '').strip()} {(term_year or '').strip()}".strip() or SEMESTER_LABEL
        published_at = get_schedule_published_at(conn)
        dept_id = _resolve_actor_department_id(conn)
        dept_name = ""
        if dept_id is not None:
            try:
                dr = cur.execute(
                    "SELECT COALESCE(name_ar, code, '') FROM departments WHERE id = ? LIMIT 1",
                    (int(dept_id),),
                ).fetchone()
                dept_name = (dr[0] if dr else "") or ""
            except Exception:
                dept_name = ""
        tuples = _tuples_for_current_term(_assigned_section_rows(cur, iid, inst_name), term_label)
        section_ids = [t[0] for t in tuples]
        sections_count = len(section_ids)
        axes_done, axes_total, delivery_items = _portal_section_metrics(conn, instructor_id=iid, tuples=tuples)
        students_count = 0
        course_names = list({(t[1] or "").strip() for t in tuples if (t[1] or "").strip()})
        if course_names:
            try:
                from backend.repositories.schedule_repo import count_distinct_students_for_courses

                students_count = count_distinct_students_for_courses(cur, course_names)
            except Exception:
                pass
        clo_avg = None
        if section_ids:
            try:
                ph = ",".join(["?"] * len(section_ids))
                row = cur.execute(
                    f"SELECT AVG(achievement_percent) FROM section_clo_assessments WHERE section_id IN ({ph})",
                    tuple(section_ids),
                ).fetchone()
                if row and row[0] is not None:
                    clo_avg = round(float(row[0]), 1)
            except Exception:
                pass
        action_items = list(delivery_items)
        # جاهزية صفحة المقرر — من مجموعات التدريس إن وُجدت، وإلا من صفوف الجدول
        portal_rows: list[dict] = []
        try:
            if term_label and tg_svc.semester_has_teaching_groups(conn, term_label):
                tg_rows = tg_svc.list_instructor_assigned_groups(conn, iid, term_label) or []
                for item in tg_rows:
                    portal_rows.append(
                        {
                            "section_id": int(item.get("section_id") or 0) or None,
                            "teaching_group_id": int(item.get("teaching_group_id") or 0) or None,
                            "course_name": item.get("course_name"),
                            "group_code_label": item.get("group_code_label"),
                            "semester": item.get("semester") or term_label,
                        }
                    )
            if not portal_rows:
                for item in _group_assigned_tuples_by_course(tuples):
                    portal_rows.append(
                        {
                            "section_id": int(item.get("section_id") or 0) or None,
                            "teaching_group_id": None,
                            "course_name": item.get("course_name"),
                            "semester": item.get("semester") or term_label,
                        }
                    )
            from backend.services.course_pages import course_page_portal_extras

            cp_extras = course_page_portal_extras(
                conn, portal_rows, instructor_id=iid, semester=term_label
            )
            action_items = list(cp_extras.get("action_items") or []) + action_items
            base["course_pages_ready"] = int(cp_extras.get("course_pages_ready") or 0)
            base["course_pages_total"] = int(cp_extras.get("course_pages_total") or 0)
            base["library_files_count"] = int(cp_extras.get("library_files_count") or 0)
        except Exception as exc:
            logger.warning("course page portal extras failed: %s", exc)
        # CLO/إقفال على مستوى مجموعات التدريس (أو مقرر) وليس كل صف وقت في الجدول
        metric_rows = portal_rows or [
            {
                "section_id": int(t[0]),
                "teaching_group_id": None,
                "course_name": t[1],
            }
            for t in tuples
        ]
        seen_metric: set[str] = set()
        for row in metric_rows:
            sid = row.get("section_id")
            cn = (row.get("course_name") or "").strip()
            tgid = row.get("teaching_group_id")
            gcode = (row.get("group_code_label") or "").strip()
            course_label = f"{cn} ({gcode})" if gcode else cn
            mkey = f"{cn.lower()}:tg:{tgid or 0}:sec:{sid or 0}"
            if mkey in seen_metric:
                continue
            seen_metric.add(mkey)
            if not sid:
                continue
            try:
                clo_count = cur.execute(
                    "SELECT COUNT(*) FROM section_clo_assessments WHERE section_id = ? AND achievement_percent IS NOT NULL",
                    (int(sid),),
                ).fetchone()
                if not clo_count or clo_count[0] == 0:
                    action_items.append(
                        {
                            "type": "clo_missing",
                            "section_id": int(sid),
                            "teaching_group_id": tgid,
                            "course": cn,
                            "tab": "sections",
                            "focus": "clo",
                            "message": f"لم تُقيّم CLOs لـ {course_label} بعد",
                        }
                    )
            except Exception:
                pass
            try:
                closure = cur.execute(
                    "SELECT status FROM course_closure_reports WHERE section_id = ? AND instructor_id = ? ORDER BY id DESC LIMIT 1",
                    (int(sid), iid),
                ).fetchone()
                if not closure or (closure[0] or "").strip().lower() not in ("submitted", "approved", "admin_closed"):
                    action_items.append(
                        {
                            "type": "closure_pending",
                            "section_id": int(sid),
                            "teaching_group_id": tgid,
                            "course": cn,
                            "tab": "reports",
                            "focus": "",
                            "message": f"تقرير إقفال {course_label} لم يُرسل بعد",
                        }
                    )
            except Exception:
                pass
        action_items = _dedupe_portal_action_items(action_items)
        grade_drafts_total = 0
        grade_drafts_draft = 0
        grade_drafts_by_section: dict[str, dict] = {}
        sections_with_draft: set[str] = set()
        try:
            gd_rows = cur.execute(
                """
                SELECT id, status, course_name, section_id
                FROM grade_drafts
                WHERE instructor_id = ? AND semester = ?
                """,
                (iid, term_label),
            ).fetchall()
            grade_drafts_total = len(gd_rows)
            for gr in gd_rows:
                st = (gr[1] or "").strip().lower()
                if st in ("draft", ""):
                    grade_drafts_draft += 1
                cn = (gr[2] or "").strip().lower()
                if cn:
                    sections_with_draft.add(cn)
                sid_raw = gr[3] if len(gr) > 3 else None
                if sid_raw not in (None, ""):
                    try:
                        grade_drafts_by_section[str(int(sid_raw))] = {
                            "draft_id": int(gr[0]),
                            "status": (gr[1] or "").strip(),
                            "course_name": (gr[2] or "").strip(),
                        }
                    except (TypeError, ValueError):
                        pass
        except Exception:
            pass
        sections_without_draft = len(
            {(t[1] or "").strip().lower() for t in tuples if (t[1] or "").strip().lower() not in sections_with_draft}
        )
        if sections_without_draft > 0:
            action_items.append(
                {
                    "type": "grade_draft_missing",
                    "section_id": None,
                    "course": "",
                    "tab": "sections",
                    "focus": "grades",
                    "message": f"{sections_without_draft} مقرر(ات) بلا مسودة درجات للفصل الحالي",
                }
            )
    return jsonify(
        {
            **base,
            "sections_count": sections_count,
            "students_count": students_count,
            "axes_done": axes_done,
            "axes_total": axes_total,
            "clo_avg": clo_avg,
            "action_items": action_items,
            "term_label": term_label,
            "term_name": term_name or "",
            "term_year": term_year or "",
            "schedule_published": published_at is not None,
            "department_id": dept_id,
            "department_name": dept_name,
            "grade_drafts_total": grade_drafts_total,
            "grade_drafts_draft": grade_drafts_draft,
            "grade_drafts_pending_submit": max(0, grade_drafts_total - grade_drafts_draft),
            "sections_without_draft": sections_without_draft,
            "grade_drafts_by_section": grade_drafts_by_section,
        }
    )


@schedule_bp.route("/my_courses_bulk", methods=["GET"])
@login_required
def my_courses_bulk():
    """بيانات إدارة المقرر لعدة شُعب في طلب واحد."""
    if not _is_instructor_effective_session():
        return jsonify({"status": "error", "message": "غير مصرح"}), 403
    raw = (request.args.get("section_ids") or "").strip()
    if not raw:
        return jsonify({"status": "ok", "sections": {}})
    try:
        requested = [int(x.strip()) for x in raw.split(",") if x.strip()]
    except ValueError:
        return jsonify({"status": "error", "message": "section_ids غير صالح"}), 400
    inst_name, instructor_id = _instructor_display_name_for_session()
    if not instructor_id:
        return jsonify({"status": "error", "message": "لا يوجد ربط بعضو هيئة التدريس"}), 400
    iid = int(instructor_id)
    with get_connection() as conn:
        cur = conn.cursor()
        tuples = _assigned_section_rows(cur, iid, inst_name or "")
        allowed_ids = {int(t[0]) for t in tuples}
        sections_out = {}
        for sid in requested:
            if sid not in allowed_ids:
                continue
            sections_out[str(sid)] = _course_admin_payload(cur, iid, sid)
    return jsonify({"status": "ok", "sections": sections_out})


@schedule_bp.route("/instructor_department_schedule", methods=["GET"])
@login_required
def instructor_department_schedule():
    """جدول القسم للفصل الحالي — قراءة فقط للأستاذ (شُعبه مميزة)."""
    if not _is_instructor_effective_session():
        return jsonify({"status": "error", "message": "غير مصرح"}), 403
    inst_name, instructor_id = _instructor_display_name_for_session()
    if not instructor_id:
        return jsonify(
            {
                "rows": [],
                "term_label": "",
                "department_name": "",
                "hint": "لا يوجد ربط بعضو هيئة التدريس.",
            }
        )
    iid = int(instructor_id)
    with get_connection() as conn:
        cur = conn.cursor()
        term_name, term_year = get_current_term(conn=conn)
        term_label = f"{(term_name or '').strip()} {(term_year or '').strip()}".strip() or SEMESTER_LABEL
        dept_id = _resolve_actor_department_id(conn)
        dept_name = ""
        if dept_id is not None:
            try:
                dr = cur.execute(
                    "SELECT COALESCE(name_ar, code, '') FROM departments WHERE id = ? LIMIT 1",
                    (int(dept_id),),
                ).fetchone()
                dept_name = (dr[0] if dr else "") or ""
            except Exception:
                pass
        my_tuples = _assigned_section_rows(cur, iid, inst_name or "")
        my_section_ids = {int(t[0]) for t in my_tuples}
        try:
            scols = fetch_table_columns(conn, "schedule")
        except Exception:
            scols = []
        has_dept = "department_id" in scols
        pk = SCHEDULE_PK_COL
        sql = f"""
            SELECT s.{pk}, s.course_name, s.day, s.time, s.room, s.instructor, s.semester, s.instructor_id
            FROM schedule s
            WHERE COALESCE(TRIM(s.course_name), '') <> ''
        """
        params: list = []
        if has_dept and dept_id is not None:
            sql += " AND COALESCE(s.department_id, -1) = ? "
            params.append(int(dept_id))
        sql += f" ORDER BY s.day, s.time, s.course_name"
        rows = cur.execute(sql, tuple(params)).fetchall()
        out = []
        for r in rows:
            sid, cn, day, tim, room, inst_txt, sem, row_iid = (
                r[0],
                r[1],
                r[2],
                r[3],
                r[4],
                r[5],
                r[6],
                r[7] if len(r) > 7 else None,
            )
            if term_label and not schedule_semester_matches_current_term(sem, term_label):
                continue
            is_mine = int(sid) in my_section_ids
            if not is_mine and not has_dept:
                continue
            if not has_dept and not is_mine:
                continue
            out.append(
                {
                    "section_id": sid,
                    "course_name": cn,
                    "day": _canonical_schedule_day_label(day),
                    "time": tim,
                    "room": room,
                    "instructor": inst_txt,
                    "semester": sem,
                    "is_mine": is_mine,
                }
            )
        if not has_dept and not out:
            for t in my_tuples:
                sid, cn, day, tim, room, inst_txt, sem = t
                if term_label and not schedule_semester_matches_current_term(sem, term_label):
                    continue
                out.append(
                    {
                        "section_id": sid,
                        "course_name": cn,
                        "day": _canonical_schedule_day_label(day),
                        "time": tim,
                        "room": room,
                        "instructor": inst_txt,
                        "semester": sem,
                        "is_mine": True,
                    }
                )
            hint = "عرض شُعبك فقط — لم يُحدد قسم في حسابك أو في الجدولة."
        elif not dept_id:
            hint = "عرض شُعبك فقط — لم يُربط حسابك بقسم في النظام."
        else:
            hint = ""
        return jsonify(
            {
                "rows": out,
                "term_label": term_label,
                "department_name": dept_name,
                "department_id": dept_id,
                "hint": hint,
            }
        )


@schedule_bp.route("/faculty_assignments", methods=["GET"])
@login_required
def list_faculty_assignments():
    role = (session.get("user_role") or "").strip()
    if role not in ("admin", "admin_main", "head_of_department", "instructor"):
        return jsonify({"status": "error", "message": "غير مصرح"}), 403

    requested_instructor_id = request.args.get("instructor_id", type=int)
    include_inactive = int(request.args.get("include_inactive", type=int) or 0) == 1
    if _is_privileged_assignment_viewer():
        effective_instructor_id = requested_instructor_id
    else:
        effective_instructor_id = int(session.get("instructor_id") or 0) or None
        if requested_instructor_id and requested_instructor_id != effective_instructor_id:
            return jsonify({"status": "error", "message": "FORBIDDEN"}), 403

    with get_connection() as conn:
        cur = conn.cursor()
        params = []
        q = """
            SELECT a.id,
                   a.instructor_id,
                   COALESCE(i.name,'') AS instructor_name,
                   COALESCE(a.assignment_type,'') AS assignment_type,
                   a.section_id,
                   COALESCE(a.title,'') AS title,
                   COALESCE(a.decision_ref,'') AS decision_ref,
                   COALESCE(a.assignment_date,'') AS assignment_date,
                   COALESCE(a.start_date,'') AS start_date,
                   COALESCE(a.end_date,'') AS end_date,
                   COALESCE(a.is_active,1) AS is_active
            FROM faculty_assignments a
            LEFT JOIN instructors i ON i.id = a.instructor_id
            WHERE 1=1
        """
        if effective_instructor_id:
            q += " AND a.instructor_id = ?"
            params.append(int(effective_instructor_id))
        if not include_inactive:
            q += " AND COALESCE(a.is_active,1) = 1"
        q += " ORDER BY a.assignment_date DESC, a.id DESC"
        rows = cur.execute(q, tuple(params)).fetchall()

    out = []
    for r in rows or []:
        out.append(
            {
                "id": int(r[0]),
                "instructor_id": int(r[1]),
                "instructor_name": r[2] or "",
                "assignment_type": r[3] or "",
                "section_id": (int(r[4]) if r[4] not in (None, "") else None),
                "title": r[5] or "",
                "decision_ref": r[6] or "",
                "assignment_date": r[7] or "",
                "start_date": r[8] or "",
                "end_date": r[9] or "",
                "is_active": bool(int(r[10] or 0)),
            }
        )
    return jsonify({"status": "ok", "items": out})


@schedule_bp.route("/faculty_assignments", methods=["POST"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def create_faculty_assignment():
    data = request.get_json(force=True) or {}
    instructor_id = data.get("instructor_id")
    assignment_type = (data.get("assignment_type") or "").strip().lower()
    title = (data.get("title") or "").strip()
    decision_ref = (data.get("decision_ref") or "").strip()
    assignment_date = (data.get("assignment_date") or "").strip()
    start_date = (data.get("start_date") or "").strip()
    end_date = (data.get("end_date") or "").strip()
    section_id_raw = data.get("section_id")

    try:
        instructor_id = int(instructor_id)
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "instructor_id غير صالح"}), 400
    if assignment_type not in VALID_FACULTY_ASSIGNMENT_TYPES:
        return jsonify({"status": "error", "message": "assignment_type غير صالح"}), 400
    if not title:
        return jsonify({"status": "error", "message": "title مطلوب"}), 400
    if not decision_ref:
        return jsonify({"status": "error", "message": "decision_ref مطلوب"}), 400
    section_id = None
    if section_id_raw not in (None, ""):
        try:
            section_id = int(section_id_raw)
        except (TypeError, ValueError):
            return jsonify({"status": "error", "message": "section_id غير صالح"}), 400

    actor = (session.get("user") or session.get("username") or "").strip() or "system"
    now = datetime.datetime.utcnow().isoformat()
    assignment_date = assignment_date or now
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM instructors WHERE id = ? LIMIT 1", (instructor_id,))
        if not cur.fetchone():
            return jsonify({"status": "error", "message": "instructor_id غير موجود"}), 400
        if is_postgresql():
            row_new = cur.execute(
                """
                INSERT INTO faculty_assignments
                    (instructor_id, assignment_type, section_id, title, decision_ref, assignment_date, start_date, end_date, is_active, created_at, created_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                RETURNING id
                """,
                (instructor_id, assignment_type, section_id, title, decision_ref, assignment_date, start_date, end_date, now, actor),
            ).fetchone()
            aid = int(row_new[0]) if row_new else 0
        else:
            cur.execute(
                """
                INSERT INTO faculty_assignments
                    (instructor_id, assignment_type, section_id, title, decision_ref, assignment_date, start_date, end_date, is_active, created_at, created_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (instructor_id, assignment_type, section_id, title, decision_ref, assignment_date, start_date, end_date, now, actor),
            )
            aid = int(cur.lastrowid or 0)
        conn.commit()
    return jsonify({"status": "ok", "assignment_id": aid}), 200


@schedule_bp.route("/faculty_assignment_logs", methods=["GET"])
@login_required
def list_faculty_assignment_logs():
    role = (session.get("user_role") or "").strip()
    if role not in (
        "admin",
        "admin_main",
        "system_admin",
        "college_dean",
        "academic_vice_dean",
        "head_of_department",
        "instructor",
    ):
        return jsonify({"status": "error", "message": "غير مصرح"}), 403
    assignment_id = request.args.get("assignment_id", type=int)
    if not assignment_id:
        return jsonify({"status": "error", "message": "assignment_id مطلوب"}), 400

    with get_connection() as conn:
        cur = conn.cursor()
        row = cur.execute(
            "SELECT instructor_id FROM faculty_assignments WHERE id = ? LIMIT 1",
            (int(assignment_id),),
        ).fetchone()
        if not row:
            return jsonify({"status": "error", "message": "assignment not found"}), 404
        assignment_instructor = int(row[0])
        if not _can_access_assignment(assignment_instructor):
            return jsonify({"status": "error", "message": "FORBIDDEN"}), 403

        rows = cur.execute(
            """
            SELECT id, assignment_id, instructor_id, section_id, log_type, notes, created_at, created_by,
                   approval_status, approved_at, approved_by
            FROM faculty_assignment_logs
            WHERE assignment_id = ?
            ORDER BY id DESC
            """,
            (int(assignment_id),),
        ).fetchall()
    out = []
    for r in rows or []:
        out.append(
            {
                "id": int(r[0]),
                "assignment_id": int(r[1]),
                "instructor_id": int(r[2]),
                "section_id": (int(r[3]) if r[3] not in (None, "") else None),
                "log_type": r[4] or "",
                "notes": r[5] or "",
                "created_at": r[6] or "",
                "created_by": r[7] or "",
                "approval_status": r[8] or "draft",
                "approved_at": r[9] or "",
                "approved_by": r[10] or "",
            }
        )
    return jsonify({"status": "ok", "items": out})


@schedule_bp.route("/faculty_assignment_logs", methods=["POST"])
@login_required
def create_faculty_assignment_log():
    role = (session.get("user_role") or "").strip()
    if role not in (
        "admin",
        "admin_main",
        "system_admin",
        "college_dean",
        "academic_vice_dean",
        "head_of_department",
        "instructor",
    ):
        return jsonify({"status": "error", "message": "غير مصرح"}), 403
    data = request.get_json(force=True) or {}
    assignment_id = data.get("assignment_id")
    log_type = (data.get("log_type") or "").strip().lower()
    notes = (data.get("notes") or "").strip()
    approval_status = (data.get("approval_status") or "draft").strip().lower()

    try:
        assignment_id = int(assignment_id)
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "assignment_id غير صالح"}), 400
    if log_type not in VALID_FACULTY_LOG_TYPES:
        return jsonify({"status": "error", "message": "log_type غير صالح"}), 400
    if approval_status not in VALID_FACULTY_LOG_APPROVAL:
        return jsonify({"status": "error", "message": "approval_status غير صالح"}), 400
    if not notes:
        return jsonify({"status": "error", "message": "notes مطلوبة"}), 400

    actor = (session.get("user") or session.get("username") or "").strip() or "system"
    now = datetime.datetime.utcnow().isoformat()
    with get_connection() as conn:
        cur = conn.cursor()
        row = cur.execute(
            "SELECT id, instructor_id, section_id FROM faculty_assignments WHERE id = ? LIMIT 1",
            (assignment_id,),
        ).fetchone()
        if not row:
            return jsonify({"status": "error", "message": "assignment not found"}), 404
        assignment_instructor_id = int(row[1])
        section_id = row[2]
        if not _can_access_assignment(assignment_instructor_id):
            return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
        if role == "instructor" and approval_status in ("approved", "rejected"):
            return jsonify({"status": "error", "message": "FORBIDDEN"}), 403

        approved_at = now if approval_status in ("approved", "rejected") else None
        approved_by = actor if approval_status in ("approved", "rejected") else None
        if is_postgresql():
            row_new = cur.execute(
                """
                INSERT INTO faculty_assignment_logs
                    (assignment_id, instructor_id, section_id, log_type, notes, created_at, created_by, approval_status, approved_at, approved_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (
                    assignment_id,
                    assignment_instructor_id,
                    section_id,
                    log_type,
                    notes,
                    now,
                    actor,
                    approval_status,
                    approved_at,
                    approved_by,
                ),
            ).fetchone()
            lid = int(row_new[0]) if row_new else 0
        else:
            cur.execute(
                """
                INSERT INTO faculty_assignment_logs
                    (assignment_id, instructor_id, section_id, log_type, notes, created_at, created_by, approval_status, approved_at, approved_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    assignment_id,
                    assignment_instructor_id,
                    section_id,
                    log_type,
                    notes,
                    now,
                    actor,
                    approval_status,
                    approved_at,
                    approved_by,
                ),
            )
            lid = int(cur.lastrowid or 0)
        conn.commit()
    return jsonify({"status": "ok", "log_id": lid}), 200


@schedule_bp.route("/my_axis_status", methods=["POST"])
@login_required
def save_my_axis_status():
    """تحديث حالة محور واحد لشعبة مكلَّف بها الأستاذ."""
    if not _is_instructor_effective_session():
        return jsonify({"status": "error", "message": "غير مصرح"}), 403
    data = request.get_json(force=True) or {}
    try:
        section_id = int(data.get("section_id"))
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "section_id غير صالح"}), 400
    axis_key = (data.get("axis_key") or "").strip()
    status = (data.get("status") or "pending").strip()
    if axis_key not in FACULTY_AXIS_KEYS or status not in VALID_AXIS_STATUS:
        return jsonify({"status": "error", "message": "axis_key أو status غير صالح"}), 400
    if not is_editable_axis_key(axis_key):
        auto_msgs = {
            "assessment": "محور الدرجات والاختبارات يُحدَّث تلقائياً من تقرير التنفيذ ومسودات الدرجات",
            "course_mgmt": "محور إعداد المقرر يُحدَّث تلقائياً من قائمة المفردات والخطة الأسبوعية",
            "teaching_content": "محور تنفيذ المحتوى يُحدَّث تلقائياً من تقارير الجزئي والنهائي",
            "documentation_quality": "محور التوثيق يُتابع عبر تقرير تنفيذ المقرر وليس يدوياً",
        }
        msg = auto_msgs.get(axis_key, "هذا المحور غير قابل للتعديل اليدوي")
        return jsonify({"status": "error", "message": msg}), 400

    inst_name, instructor_id = _instructor_display_name_for_session()
    if not instructor_id:
        return jsonify({"status": "error", "message": "لا يوجد ربط بعضو هيئة التدريس"}), 400
    iid = int(instructor_id)

    from datetime import datetime, timezone

    ts = datetime.now(timezone.utc).isoformat()

    with get_connection() as conn:
        cur = conn.cursor()
        term_label = _current_term_label_safe(conn)
        if _is_faculty_cycle_locked(conn, term_label):
            return jsonify({"status": "error", "message": "تم إغلاق دورة الفصل الحالي للتعديل"}), 423
        tuples = _assigned_section_rows(cur, iid, inst_name or "")
        allowed_ids = {int(t[0]) for t in tuples}
        if section_id not in allowed_ids:
            return jsonify({"status": "error", "message": "هذه الشعبة غير مكلَّفة لحسابك"}), 403
        if status == "done" and not _has_section_evidence(cur, section_id, iid):
            return jsonify({"status": "error", "message": "لا يمكن إنهاء المحور دون وجود دليل تنفيذ فعلي للشعبة"}), 400

        cur.execute(
            """
            INSERT INTO faculty_section_axis_status (section_id, instructor_id, axis_key, status, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (section_id, instructor_id, axis_key)
            DO UPDATE SET status = EXCLUDED.status, updated_at = EXCLUDED.updated_at
            """,
            (section_id, iid, axis_key, status, ts),
        )
        conn.commit()
    return jsonify({"status": "ok", "section_id": section_id, "axis_key": axis_key, "saved": status})


@schedule_bp.route("/my_course_admin")
@login_required
def my_course_admin():
    """تفاصيل إدارة المقرر لشعبة مكلّف بها الأستاذ."""
    if not _is_instructor_effective_session():
        return jsonify({"status": "error", "message": "غير مصرح"}), 403
    try:
        section_id = int((request.args.get("section_id") or "").strip())
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "section_id غير صالح"}), 400

    inst_name, instructor_id = _instructor_display_name_for_session()
    if not instructor_id:
        return jsonify({"status": "error", "message": "لا يوجد ربط بعضو هيئة التدريس"}), 400
    iid = int(instructor_id)
    with get_connection() as conn:
        cur = conn.cursor()
        tuples = _assigned_section_rows(cur, iid, inst_name or "")
        allowed_ids = {int(t[0]) for t in tuples}
        if section_id not in allowed_ids:
            return jsonify({"status": "error", "message": "هذه الشعبة غير مكلَّفة لحسابك"}), 403
        payload = _course_admin_payload(cur, iid, section_id)
    return jsonify({"status": "ok", "section_id": section_id, **payload})


@schedule_bp.route("/my_course_plan", methods=["POST"])
@login_required
def save_my_course_plan():
    """حفظ أو تحديث عنصر في الخطة الأسبوعية لشعبة مكلّف بها الأستاذ."""
    if not _is_instructor_effective_session():
        return jsonify({"status": "error", "message": "غير مصرح"}), 403
    data = request.get_json(force=True) or {}
    try:
        section_id = int(data.get("section_id"))
        week_no = int(data.get("week_no"))
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "section_id/week_no غير صالح"}), 400
    if week_no < 1 or week_no > 52:
        return jsonify({"status": "error", "message": "week_no يجب أن يكون بين 1 و 52"}), 400
    lecture_status = (data.get("lecture_status") or "planned").strip()
    if lecture_status not in VALID_LECTURE_STATUS:
        return jsonify({"status": "error", "message": "lecture_status غير صالح"}), 400
    week_topic = (data.get("week_topic") or "").strip()
    resources_text = (data.get("resources_text") or "").strip()
    linked_clo = (data.get("linked_clo") or "").strip()

    inst_name, instructor_id = _instructor_display_name_for_session()
    if not instructor_id:
        return jsonify({"status": "error", "message": "لا يوجد ربط بعضو هيئة التدريس"}), 400
    iid = int(instructor_id)
    actor = (session.get("user") or "").strip()
    ts = datetime.datetime.utcnow().isoformat()
    with get_connection() as conn:
        cur = conn.cursor()
        term_label = _current_term_label_safe(conn)
        if _is_faculty_cycle_locked(conn, term_label):
            return jsonify({"status": "error", "message": "تم إغلاق دورة الفصل الحالي للتعديل"}), 423
        tuples = _assigned_section_rows(cur, iid, inst_name or "")
        allowed_ids = {int(t[0]) for t in tuples}
        if section_id not in allowed_ids:
            return jsonify({"status": "error", "message": "هذه الشعبة غير مكلَّفة لحسابك"}), 403
        try:
            cur.execute("ALTER TABLE faculty_course_plans ADD COLUMN linked_clo TEXT DEFAULT ''")
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
        cur.execute(
            """
            INSERT into faculty_course_plans
                (section_id, instructor_id, week_no, week_topic, lecture_status, resources_text, linked_clo, updated_at, updated_by)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (section_id, instructor_id, week_no)
            DO UPDATE SET week_topic = EXCLUDED.week_topic,
                          lecture_status = EXCLUDED.lecture_status,
                          resources_text = EXCLUDED.resources_text,
                          linked_clo = EXCLUDED.linked_clo,
                          updated_at = EXCLUDED.updated_at,
                          updated_by = EXCLUDED.updated_by
            """,
            (section_id, iid, week_no, week_topic, lecture_status, resources_text, linked_clo, ts, actor),
        )
        conn.commit()
        payload = _course_admin_payload(cur, iid, section_id)
    return jsonify({"status": "ok", "section_id": section_id, **payload})


def _delete_my_course_plan_impl(data: dict):
    """تنفيذ حذف عنصر من الخطة الأسبوعية لشعبة مكلّف بها الأستاذ."""
    if not _is_instructor_effective_session():
        return jsonify({"status": "error", "message": "غير مصرح"}), 403
    try:
        section_id = int(data.get("section_id"))
        week_no = int(data.get("week_no"))
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "section_id/week_no غير صالح"}), 400
    if week_no < 1 or week_no > 52:
        return jsonify({"status": "error", "message": "week_no يجب أن يكون بين 1 و 52"}), 400

    inst_name, instructor_id = _instructor_display_name_for_session()
    if not instructor_id:
        return jsonify({"status": "error", "message": "لا يوجد ربط بعضو هيئة التدريس"}), 400
    iid = int(instructor_id)
    with get_connection() as conn:
        cur = conn.cursor()
        term_label = _current_term_label_safe(conn)
        if _is_faculty_cycle_locked(conn, term_label):
            return jsonify({"status": "error", "message": "تم إغلاق دورة الفصل الحالي للتعديل"}), 423
        tuples = _assigned_section_rows(cur, iid, inst_name or "")
        allowed_ids = {int(t[0]) for t in tuples}
        if section_id not in allowed_ids:
            return jsonify({"status": "error", "message": "هذه الشعبة غير مكلَّفة لحسابك"}), 403
        cur.execute(
            """
            DELETE FROM faculty_course_plans
            WHERE section_id = ? AND instructor_id = ? AND week_no = ?
            """,
            (section_id, iid, week_no),
        )
        deleted = int(cur.rowcount or 0)
        conn.commit()
        payload = _course_admin_payload(cur, iid, section_id)
    return jsonify({"status": "ok", "section_id": section_id, "deleted": deleted, **payload})


@schedule_bp.route("/my_course_plan", methods=["DELETE"])
@login_required
def delete_my_course_plan():
    data = request.get_json(force=True) or {}
    return _delete_my_course_plan_impl(data)


@schedule_bp.route("/my_course_plan/delete", methods=["POST"])
@login_required
def delete_my_course_plan_post():
    """مسار بديل لحذف أسبوع من الخطة (للتوافق مع بيئات لا تدعم DELETE جيدًا)."""
    data = request.get_json(force=True) or {}
    return _delete_my_course_plan_impl(data)


@schedule_bp.route("/my_course_syllabus", methods=["POST"])
@login_required
def save_my_course_syllabus():
    """حفظ مفردات المقرر (syllabus) لشعبة مكلّف بها الأستاذ."""
    if not _is_instructor_effective_session():
        return jsonify({"status": "error", "message": "غير مصرح"}), 403
    data = request.get_json(force=True) or {}
    try:
        section_id = int(data.get("section_id"))
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "section_id غير صالح"}), 400
    syllabus_text = (data.get("syllabus_text") or "").strip()
    inst_name, instructor_id = _instructor_display_name_for_session()
    if not instructor_id:
        return jsonify({"status": "error", "message": "لا يوجد ربط بعضو هيئة التدريس"}), 400
    iid = int(instructor_id)
    actor = (session.get("user") or "").strip()
    ts = datetime.datetime.utcnow().isoformat()
    with get_connection() as conn:
        cur = conn.cursor()
        term_label = _current_term_label_safe(conn)
        if _is_faculty_cycle_locked(conn, term_label):
            return jsonify({"status": "error", "message": "تم إغلاق دورة الفصل الحالي للتعديل"}), 423
        tuples = _assigned_section_rows(cur, iid, inst_name or "")
        allowed_ids = {int(t[0]) for t in tuples}
        if section_id not in allowed_ids:
            return jsonify({"status": "error", "message": "هذه الشعبة غير مكلَّفة لحسابك"}), 403
        cur.execute(
            """
            INSERT INTO faculty_course_syllabi (section_id, instructor_id, syllabus_text, updated_at, updated_by)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (section_id, instructor_id)
            DO UPDATE SET syllabus_text = EXCLUDED.syllabus_text,
                          updated_at = EXCLUDED.updated_at,
                          updated_by = EXCLUDED.updated_by
            """,
            (section_id, iid, syllabus_text, ts, actor),
        )
        conn.commit()
        payload = _course_admin_payload(cur, iid, section_id)
    return jsonify({"status": "ok", "section_id": section_id, **payload})


@schedule_bp.route("/my_course_announcement", methods=["POST"])
@login_required
def save_my_course_announcement():
    """إضافة إعلان لشعبة مكلّف بها الأستاذ."""
    if not _is_instructor_effective_session():
        return jsonify({"status": "error", "message": "غير مصرح"}), 403
    data = request.get_json(force=True) or {}
    try:
        section_id = int(data.get("section_id"))
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "section_id غير صالح"}), 400
    body = (data.get("body") or "").strip()
    if not body:
        return jsonify({"status": "error", "message": "نص الإعلان مطلوب"}), 400
    title = (data.get("title") or "").strip()
    announcement_type = (data.get("announcement_type") or "general").strip()
    if announcement_type not in VALID_ANNOUNCEMENT_TYPES:
        return jsonify({"status": "error", "message": "نوع الإعلان غير صالح"}), 400
    lecture_date = (data.get("lecture_date") or "").strip()
    published_to_students = 1 if bool(data.get("published_to_students", True)) else 0

    inst_name, instructor_id = _instructor_display_name_for_session()
    if not instructor_id:
        return jsonify({"status": "error", "message": "لا يوجد ربط بعضو هيئة التدريس"}), 400
    iid = int(instructor_id)
    actor = (session.get("user") or "").strip()
    with get_connection() as conn:
        cur = conn.cursor()
        term_label = _current_term_label_safe(conn)
        if _is_faculty_cycle_locked(conn, term_label):
            return jsonify({"status": "error", "message": "تم إغلاق دورة الفصل الحالي للتعديل"}), 423
        tuples = _assigned_section_rows(cur, iid, inst_name or "")
        allowed_ids = {int(t[0]) for t in tuples}
        if section_id not in allowed_ids:
            return jsonify({"status": "error", "message": "هذه الشعبة غير مكلَّفة لحسابك"}), 403
        cur.execute(
            """
            INSERT INTO faculty_course_announcements
                (section_id, instructor_id, title, body, announcement_type, lecture_date, published_to_students, created_by)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (section_id, iid, title, body, announcement_type, lecture_date, published_to_students, actor),
        )
        conn.commit()
        payload = _course_admin_payload(cur, iid, section_id)
    return jsonify({"status": "ok", "section_id": section_id, **payload})


@schedule_bp.route("/my_course_closure", methods=["POST"])
@login_required
def save_my_course_closure():
    """حفظ/إرسال تقرير إقفال المقرر لشعبة مكلّف بها الأستاذ."""
    if not _is_instructor_effective_session():
        return jsonify({"status": "error", "message": "غير مصرح"}), 403
    data = request.get_json(force=True) or {}
    try:
        section_id = int(data.get("section_id"))
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "section_id غير صالح"}), 400
    status = (data.get("status") or "draft").strip().lower()
    if status not in ("draft", "submitted"):
        return jsonify({"status": "error", "message": "status غير صالح"}), 400
    implementation_summary = (data.get("implementation_summary") or "").strip()
    improvement_notes = (data.get("improvement_notes") or "").strip()
    reflection_text = (data.get("reflection_text") or "").strip()
    results_analysis = (data.get("results_analysis") or "").strip()
    challenges = (data.get("challenges") or "").strip()
    action_plan = (data.get("action_plan") or improvement_notes or "").strip()

    def _opt_int(key):
        v = data.get(key)
        if v in (None, ""):
            return None
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    def _opt_float(key):
        v = data.get(key)
        if v in (None, ""):
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    curriculum_coverage_percent = _opt_int("curriculum_coverage_percent")
    ilo_achievement_percent = _opt_int("ilo_achievement_percent")
    student_success_rate = _opt_float("student_success_rate")
    student_failure_rate = _opt_float("student_failure_rate")

    inst_name, instructor_id = _instructor_display_name_for_session()
    if not instructor_id:
        return jsonify({"status": "error", "message": "لا يوجد ربط بعضو هيئة التدريس"}), 400
    iid = int(instructor_id)
    actor = (session.get("user") or "").strip()
    now = datetime.datetime.utcnow().isoformat()
    with get_connection() as conn:
        cur = conn.cursor()
        term_label = _current_term_label_safe(conn)
        if _is_faculty_cycle_locked(conn, term_label):
            return jsonify({"status": "error", "message": "تم إغلاق دورة الفصل الحالي للتعديل"}), 423
        tuples = _assigned_section_rows(cur, iid, inst_name or "")
        allowed_ids = {int(t[0]) for t in tuples}
        if section_id not in allowed_ids:
            return jsonify({"status": "error", "message": "هذه الشعبة غير مكلَّفة لحسابك"}), 403
        sem_row = next((t for t in tuples if int(t[0]) == section_id), None)
        semester = (sem_row[6] if sem_row else "") or "UNKNOWN_TERM"
        _closure_vals = (
            section_id,
            iid,
            semester,
            implementation_summary,
            improvement_notes,
            reflection_text,
            status,
            curriculum_coverage_percent,
            student_success_rate,
            student_failure_rate,
            results_analysis,
            challenges,
            action_plan,
            ilo_achievement_percent,
            now,
            actor,
            now,
            actor,
        )
        if is_postgresql():
            cur.execute(
                """
                INSERT INTO course_closure_reports
                    (section_id, instructor_id, semester, implementation_summary, improvement_notes, reflection_text,
                     status, curriculum_coverage_percent, student_success_rate, student_failure_rate,
                     results_analysis, challenges, action_plan, ilo_achievement_percent,
                     created_at, created_by, updated_at, updated_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (section_id, instructor_id, semester)
                DO UPDATE SET implementation_summary = EXCLUDED.implementation_summary,
                              improvement_notes = EXCLUDED.improvement_notes,
                              reflection_text = EXCLUDED.reflection_text,
                              status = EXCLUDED.status,
                              curriculum_coverage_percent = EXCLUDED.curriculum_coverage_percent,
                              student_success_rate = EXCLUDED.student_success_rate,
                              student_failure_rate = EXCLUDED.student_failure_rate,
                              results_analysis = EXCLUDED.results_analysis,
                              challenges = EXCLUDED.challenges,
                              action_plan = EXCLUDED.action_plan,
                              ilo_achievement_percent = EXCLUDED.ilo_achievement_percent,
                              updated_at = EXCLUDED.updated_at,
                              updated_by = EXCLUDED.updated_by
                """,
                _closure_vals,
            )
        else:
            row = cur.execute(
                "SELECT id FROM course_closure_reports WHERE section_id=? AND instructor_id=? AND semester=? LIMIT 1",
                (section_id, iid, semester),
            ).fetchone()
            if row:
                cur.execute(
                    """
                    UPDATE course_closure_reports
                    SET implementation_summary=?, improvement_notes=?, reflection_text=?, status=?,
                        curriculum_coverage_percent=?, student_success_rate=?, student_failure_rate=?,
                        results_analysis=?, challenges=?, action_plan=?, ilo_achievement_percent=?,
                        updated_at=?, updated_by=?
                    WHERE id=?
                    """,
                    (
                        implementation_summary,
                        improvement_notes,
                        reflection_text,
                        status,
                        curriculum_coverage_percent,
                        student_success_rate,
                        student_failure_rate,
                        results_analysis,
                        challenges,
                        action_plan,
                        ilo_achievement_percent,
                        now,
                        actor,
                        int(row[0]),
                    ),
                )
            else:
                cur.execute(
                    """
                    INSERT INTO course_closure_reports
                        (section_id, instructor_id, semester, implementation_summary, improvement_notes, reflection_text,
                         status, curriculum_coverage_percent, student_success_rate, student_failure_rate,
                         results_analysis, challenges, action_plan, ilo_achievement_percent,
                         created_at, created_by, updated_at, updated_by)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    _closure_vals,
                )
        try:
            from backend.services.learning_outcomes import sync_closure_ilo_from_assessments

            sync_closure_ilo_from_assessments(conn, section_id, iid, semester)
        except Exception:
            pass
        conn.commit()
        payload = _course_admin_payload(cur, iid, section_id)
    return jsonify({"status": "ok", "section_id": section_id, **payload})


@schedule_bp.route("/course_closure_reports", methods=["GET"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def list_course_closure_reports():
    status = (request.args.get("status") or "").strip().lower()
    with get_connection() as conn:
        _sync_schedule_pk_col(conn)
        cur = conn.cursor()
        q = f"""
            SELECT c.id, c.section_id, c.instructor_id, COALESCE(i.name,'') AS instructor_name,
                   COALESCE(s.course_name,'') AS course_name, COALESCE(c.semester,'') AS semester,
                   COALESCE(c.implementation_summary,'') AS implementation_summary,
                   COALESCE(c.improvement_notes,'') AS improvement_notes,
                   COALESCE(c.reflection_text,'') AS reflection_text,
                   COALESCE(c.status,'draft') AS status,
                   COALESCE(c.updated_at,'') AS updated_at,
                   COALESCE(c.approved_at,'') AS approved_at,
                   COALESCE(c.approved_by,'') AS approved_by,
                   COALESCE(c.review_note,'') AS review_note
            FROM course_closure_reports c
            LEFT JOIN instructors i ON i.id = c.instructor_id
            LEFT JOIN schedule s ON s.{SCHEDULE_PK_COL} = c.section_id
            WHERE 1=1
        """
        params = []
        if status in ("draft", "submitted", "approved", "rejected", "admin_closed"):
            q += " AND c.status = ?"
            params.append(status)
        q += " ORDER BY c.updated_at DESC, c.id DESC"
        rows = cur.execute(q, tuple(params)).fetchall()
    items = [dict(r) for r in (rows or [])]
    return jsonify({"status": "ok", "items": items})


@schedule_bp.route("/course_closure_reports/<int:report_id>/review", methods=["POST"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def review_course_closure_report(report_id: int):
    data = request.get_json(force=True) or {}
    status = (data.get("status") or "").strip().lower()
    if status not in ("approved", "rejected"):
        return jsonify({"status": "error", "message": "status غير صالح"}), 400
    review_note = (data.get("review_note") or "").strip()
    actor = (session.get("user") or "").strip() or "system"
    now = datetime.datetime.utcnow().isoformat()
    with get_connection() as conn:
        cur = conn.cursor()
        row = cur.execute("SELECT id, COALESCE(status,'') FROM course_closure_reports WHERE id = ? LIMIT 1", (int(report_id),)).fetchone()
        if not row:
            return jsonify({"status": "error", "message": "report not found"}), 404
        if (row[1] or "").strip().lower() == "admin_closed":
            return jsonify({"status": "error", "message": "تقرير مقفل إدارياً ولا يُعتمد أكاديمياً"}), 400
        cur.execute(
            """
            UPDATE course_closure_reports
            SET status = ?, review_note = ?, approved_at = ?, approved_by = ?, updated_at = ?, updated_by = ?
            WHERE id = ?
            """,
            (status, review_note, now, actor, now, actor, int(report_id)),
        )
        _append_governance_audit(
            conn=conn,
            actor=actor,
            action="COURSE_CLOSURE_REVIEW",
            scope_type="course_closure_report",
            scope_id=str(int(report_id)),
            old_value="submitted",
            new_value=status,
            reason=review_note,
        )
        conn.commit()
    return jsonify({"status": "ok", "report_id": int(report_id), "reviewed_status": status}), 200


@schedule_bp.route("/course_closure_admin_queue", methods=["GET"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def course_closure_admin_queue():
    """شعب فصل سابق بلا إقفال أكاديمي مكتمل — مرشحة للإقفال الإداري."""
    from backend.services.course_closure_admin import (
        DEFAULT_ADMIN_CLOSE_NOTE,
        current_term_label,
        list_admin_close_queue,
        list_previous_semesters,
    )

    with get_connection() as conn:
        _sync_schedule_pk_col(conn)
        try:
            current = current_term_label(conn)
            prev = list_previous_semesters(conn, current)
        except Exception:
            logger.exception("course_closure_admin_queue: list previous semesters")
            try:
                conn.rollback()
            except Exception:
                pass
            return jsonify({
                "status": "error",
                "message": "تعذر قراءة الفصول من الجدول.",
                "current_term": "",
                "previous_semesters": [],
                "items": [],
            }), 500
        semester = (request.args.get("semester") or "").strip()
        if not semester:
            semester = prev[0] if prev else ""
        if semester and current and schedule_semester_matches_current_term(semester, current):
            return jsonify({
                "status": "error",
                "message": "الإقفال الإداري للفصل السابق فقط، وليس للفصل الحالي.",
                "current_term": current,
                "previous_semesters": prev,
            }), 400
        dept_id = _effective_schedule_department_scope_id(conn)
        items = []
        if semester:
            try:
                items = list_admin_close_queue(
                    conn,
                    semester=semester,
                    department_id=dept_id,
                    pk_col=SCHEDULE_PK_COL,
                )
            except Exception:
                logger.exception("course_closure_admin_queue: list items")
                try:
                    conn.rollback()
                except Exception:
                    pass
                return jsonify({
                    "status": "error",
                    "message": "تعذر تحميل شعب الإقفال الإداري.",
                    "current_term": current,
                    "semester": semester,
                    "previous_semesters": prev,
                    "default_note": DEFAULT_ADMIN_CLOSE_NOTE,
                    "items": [],
                }), 500
        empty_reason = ""
        if not prev:
            empty_reason = (
                f"الفصل الحالي في الإعدادات هو «{current or '—'}»، "
                "وكل صفوف الجدول/مجموعات التدريس بهذا الفصل. "
                "لا يوجد فصل سابق في الجدول يُقفل إدارياً. "
                "إذا انتقل التشغيل إلى الخريف فحدّثوا الفصل الحالي من الإعدادات حتى يظهر الربيع هنا."
            )
    return jsonify({
        "status": "ok",
        "current_term": current,
        "semester": semester,
        "previous_semesters": prev,
        "default_note": DEFAULT_ADMIN_CLOSE_NOTE,
        "items": items,
        "open_count": len(items),
        "empty_reason": empty_reason,
    })


@schedule_bp.route("/course_closure_admin_close", methods=["POST"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def course_closure_admin_close():
    """إقفال إداري استثنائي (تدريب/تطوير) — لا يُحتسب اعتماداً أكاديمياً."""
    from backend.services.course_closure_admin import (
        DEFAULT_ADMIN_CLOSE_NOTE,
        admin_close_sections,
        current_term_label,
        list_admin_close_queue,
    )

    data = request.get_json(force=True) or {}
    semester = (data.get("semester") or "").strip()
    note = (data.get("note") or data.get("review_note") or "").strip()
    if not semester:
        return jsonify({"status": "error", "message": "semester مطلوب"}), 400
    if len(note) < 20:
        return jsonify({
            "status": "error",
            "message": "الملاحظة إلزامية (20 حرفاً على الأقل) وتُسجَّل باسم رئيس القسم.",
        }), 400
    raw_ids = data.get("section_ids")
    actor = (session.get("user") or session.get("username") or "").strip() or "system"
    with get_connection() as conn:
        _sync_schedule_pk_col(conn)
        current = current_term_label(conn)
        if current and schedule_semester_matches_current_term(semester, current):
            return jsonify({
                "status": "error",
                "message": "لا يمكن الإقفال الإداري للفصل الحالي.",
            }), 400
        dept_id = _effective_schedule_department_scope_id(conn)
        queue = list_admin_close_queue(
            conn,
            semester=semester,
            department_id=dept_id,
            pk_col=SCHEDULE_PK_COL,
        )
        if isinstance(raw_ids, list) and raw_ids:
            want = {int(x) for x in raw_ids if str(x).strip().isdigit() or isinstance(x, int)}
            queue = [it for it in queue if int(it.get("section_id") or 0) in want]
        if not queue:
            return jsonify({"status": "ok", "closed": 0, "skipped": 0, "message": "لا توجد شعب مفتوحة في النطاق."})
        result = admin_close_sections(
            conn,
            semester=semester,
            note=note or DEFAULT_ADMIN_CLOSE_NOTE,
            actor=actor,
            items=queue,
        )
        _append_governance_audit(
            conn=conn,
            actor=actor,
            action="COURSE_CLOSURE_ADMIN_CLOSE",
            scope_type="semester",
            scope_id=semester,
            old_value="open",
            new_value="admin_closed",
            reason=note,
        )
        conn.commit()
    return jsonify({"status": "ok", "semester": semester, **result})


def _closure_status_score(status: str) -> float:
    s = (status or "").strip().lower()
    if s == "approved":
        return 1.0
    if s == "submitted":
        return 0.6
    if s == "rejected":
        return 0.1
    if s == "draft":
        return 0.3
    if s == "admin_closed":
        return 0.0
    return 0.0


def _section_scorecard(conn, section_id: int, instructor_id: int, course_name: str, semester: str) -> dict:
    from backend.services.course_workflow import enriched_axis_progress

    cur = conn.cursor()
    plan_rows = cur.execute(
        """
        SELECT COALESCE(lecture_status,'planned')
        FROM faculty_course_plans
        WHERE section_id = ? AND instructor_id = ?
        """,
        (section_id, instructor_id),
    ).fetchall()
    plan_total = len(plan_rows or [])
    plan_done = sum(1 for r in (plan_rows or []) if (r[0] or "") in ("done", "compensated"))
    plan_progress = (float(plan_done) / float(plan_total)) if plan_total else 0.0

    enriched = enriched_axis_progress(conn, section_id=int(section_id), instructor_id=int(instructor_id))
    prog = enriched.get("progress") or {}
    axis_done = int(prog.get("done") or 0)
    axis_total = int(prog.get("total") or 0)
    axis_progress = float(axis_done) / float(axis_total) if axis_total else 0.0
    delivery_pct = float(enriched.get("delivery_pct") or 0) / 100.0

    closure_row = cur.execute(
        """
        SELECT COALESCE(status,'draft')
        FROM course_closure_reports
        WHERE section_id = ? AND instructor_id = ?
        ORDER BY id DESC
        LIMIT 1
        """,
        (section_id, instructor_id),
    ).fetchone()
    closure_status = (closure_row[0] if closure_row else "draft") or "draft"
    closure_score = _closure_status_score(closure_status)

    assignments_row = cur.execute(
        """
        SELECT COUNT(*)
        FROM faculty_assignments
        WHERE instructor_id = ?
          AND COALESCE(is_active,1) = 1
          AND (section_id = ? OR section_id IS NULL)
        """,
        (instructor_id, section_id),
    ).fetchone()
    assignments_count = int((assignments_row[0] if assignments_row else 0) or 0)

    approved_logs_row = cur.execute(
        """
        SELECT COUNT(*)
        FROM faculty_assignment_logs
        WHERE instructor_id = ?
          AND approval_status = 'approved'
          AND (section_id = ? OR section_id IS NULL)
        """,
        (instructor_id, section_id),
    ).fetchone()
    approved_logs = int((approved_logs_row[0] if approved_logs_row else 0) or 0)
    service_score = 1.0 if (approved_logs > 0 or assignments_count > 0) else 0.0

    # وزن المؤشر: الخطة 35% + تقرير التنفيذ 25% + المحاور 20% + الإقفال 15% + التكليفات 5%
    overall_score = round(
        (0.35 * plan_progress + 0.25 * delivery_pct + 0.20 * axis_progress + 0.15 * closure_score + 0.05 * service_score) * 100.0,
        1,
    )
    return {
        "section_id": int(section_id),
        "instructor_id": int(instructor_id),
        "course_name": course_name or "",
        "semester": semester or "",
        "plan_total": int(plan_total),
        "plan_done": int(plan_done),
        "plan_progress": round(plan_progress * 100.0, 1),
        "axis_done": int(axis_done),
        "axis_total": int(axis_total),
        "axis_progress": round(axis_progress * 100.0, 1),
        "delivery_progress": round(delivery_pct * 100.0, 1),
        "closure_status": closure_status,
        "assignments_count": int(assignments_count),
        "approved_assignment_logs": int(approved_logs),
        "overall_score": overall_score,
    }


@schedule_bp.route("/faculty_scorecards", methods=["GET"])
@login_required
def faculty_scorecards():
    role = (session.get("user_role") or "").strip()
    if role not in (
        "admin",
        "admin_main",
        "system_admin",
        "college_dean",
        "academic_vice_dean",
        "head_of_department",
        "instructor",
    ):
        return jsonify({"status": "error", "message": "غير مصرح"}), 403

    requested_instructor_id = request.args.get("instructor_id", type=int)
    with get_connection() as conn:
        _sync_schedule_pk_col(conn)
        cur = conn.cursor()
        tuples = []
        if role == "instructor":
            inst_name, instructor_id = _instructor_display_name_for_session()
            if not instructor_id:
                return jsonify({"status": "ok", "items": []}), 200
            if requested_instructor_id and int(requested_instructor_id) != int(instructor_id):
                return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
            tuples = _assigned_section_rows(cur, int(instructor_id), inst_name or "")
        else:
            params = []
            q = f"""
                SELECT s.{SCHEDULE_PK_COL} AS section_id,
                       COALESCE(s.course_name, '') AS course_name,
                       COALESCE(s.day, '') AS day,
                       COALESCE(s.time, '') AS time,
                       COALESCE(s.room, '') AS room,
                       COALESCE(s.instructor, '') AS instructor,
                       COALESCE(s.semester, '') AS semester,
                       COALESCE(s.instructor_id, 0) AS instructor_id
                FROM schedule s
                WHERE COALESCE(s.instructor_id,0) > 0
            """
            if requested_instructor_id:
                q += " AND s.instructor_id = ?"
                params.append(int(requested_instructor_id))
            q += f" ORDER BY s.semester, s.course_name, s.{SCHEDULE_PK_COL}"
            rows = cur.execute(q, tuple(params)).fetchall()
            tuples = [
                (
                    r["section_id"],
                    r["course_name"],
                    r["day"],
                    r["time"],
                    r["room"],
                    r["instructor"],
                    r["semester"],
                    r["instructor_id"],
                )
                for r in (rows or [])
            ]

        out = []
        for t in tuples or []:
            sid, cn, _day, _tim, _room, _inst, sem = t[0], t[1], t[2], t[3], t[4], t[5], t[6]
            iid = int(t[7]) if len(t) > 7 and t[7] not in (None, "") else int(session.get("instructor_id") or 0)
            if not iid:
                continue
            card = _section_scorecard(conn, int(sid), int(iid), cn or "", sem or "")
            iname_row = cur.execute(
                "SELECT COALESCE(name,'') FROM instructors WHERE id = ? LIMIT 1",
                (int(iid),),
            ).fetchone()
            card["instructor_name"] = (iname_row[0] if iname_row else "") or ""
            out.append(card)
    out.sort(key=lambda x: (x.get("semester") or "", x.get("course_name") or "", int(x.get("section_id") or 0)))
    return jsonify({"status": "ok", "items": out}), 200


@schedule_bp.route("/faculty_cycle_lock", methods=["GET"])
@login_required
def get_faculty_cycle_lock():
    """Return whether the faculty cycle is locked for the current term (readable by any logged-in user)."""
    with get_connection() as conn:
        term_label = _current_term_label_safe(conn)
        locked = _is_faculty_cycle_locked(conn, term_label)
    return jsonify({"status": "ok", "term_label": term_label, "locked": bool(locked)})


@schedule_bp.route("/faculty_cycle_lock", methods=["POST"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def set_faculty_cycle_lock():
    data = request.get_json(force=True) or {}
    locked = bool(data.get("locked", False))
    reason = (data.get("reason") or "").strip()
    actor = (session.get("user") or session.get("username") or "").strip() or "system"
    with get_connection() as conn:
        term_label = _current_term_label_safe(conn)
        old_locked = _is_faculty_cycle_locked(conn, term_label)
        if old_locked and (not locked) and not reason:
            return jsonify({"status": "error", "message": "سبب إعادة فتح الدورة مطلوب"}), 400
        _set_faculty_cycle_locked(conn, term_label, locked, actor)
        _append_governance_audit(
            conn=conn,
            actor=actor,
            action=("FACULTY_CYCLE_LOCKED" if locked else "FACULTY_CYCLE_UNLOCKED"),
            scope_type="term",
            scope_id=term_label,
            old_value=("locked" if old_locked else "open"),
            new_value=("locked" if locked else "open"),
            reason=reason,
        )
        conn.commit()
    return jsonify({"status": "ok", "term_label": term_label, "locked": bool(locked)})


@schedule_bp.route("/governance_audit_logs", methods=["GET"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def governance_audit_logs():
    action = (request.args.get("action") or "").strip().upper()
    with get_connection() as conn:
        cur = conn.cursor()
        q = """
            SELECT id, ts, actor, action, scope_type, scope_id, old_value, new_value, reason
            FROM governance_audit_logs
            WHERE 1=1
        """
        params = []
        if action:
            q += " AND action = ?"
            params.append(action)
        q += " ORDER BY id DESC LIMIT 300"
        rows = cur.execute(q, tuple(params)).fetchall()
    return jsonify({"status": "ok", "items": [dict(r) for r in (rows or [])]})


def _final_dossier_rows(cur, instructor_id: int | None = None) -> list[dict]:
    _sync_schedule_pk_col(cur.connection)
    q = f"""
        SELECT s.{SCHEDULE_PK_COL} AS section_id,
               COALESCE(s.course_name,'') AS course_name,
               COALESCE(s.semester,'') AS semester,
               COALESCE(s.instructor_id,0) AS instructor_id,
               COALESCE(i.name,'') AS instructor_name
        FROM schedule s
        LEFT JOIN instructors i ON i.id = s.instructor_id
        WHERE COALESCE(s.instructor_id,0) > 0
    """
    params = []
    if instructor_id:
        q += " AND s.instructor_id = ?"
        params.append(int(instructor_id))
    q += f" ORDER BY s.semester, s.course_name, s.{SCHEDULE_PK_COL}"
    rows = cur.execute(q, tuple(params)).fetchall()
    out = []
    for r in rows or []:
        sid = int(r[0])
        iid = int(r[3] or 0)
        card = _section_scorecard(conn, sid, iid, r[1] or "", r[2] or "")
        out.append(
            {
                "section_id": sid,
                "course_name": r[1] or "",
                "semester": r[2] or "",
                "instructor_id": iid,
                "instructor_name": r[4] or "",
                "overall_score": card.get("overall_score", 0),
                "plan_progress": card.get("plan_progress", 0),
                "axis_progress": card.get("axis_progress", 0),
                "closure_status": card.get("closure_status", "draft"),
                "assignments_count": card.get("assignments_count", 0),
                "approved_assignment_logs": card.get("approved_assignment_logs", 0),
            }
        )
    return out


@schedule_bp.route("/faculty_final_dossier", methods=["GET"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def faculty_final_dossier():
    instructor_id = request.args.get("instructor_id", type=int)
    with get_connection() as conn:
        cur = conn.cursor()
        rows = _final_dossier_rows(cur, instructor_id=instructor_id)
    return jsonify({"status": "ok", "items": rows})


@schedule_bp.route("/faculty_final_dossier/export", methods=["GET"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def export_faculty_final_dossier():
    fmt = (request.args.get("format") or "excel").strip().lower()
    instructor_id = request.args.get("instructor_id", type=int)
    with get_connection() as conn:
        cur = conn.cursor()
        rows = _final_dossier_rows(cur, instructor_id=instructor_id)

    if not rows:
        rows = [{"section_id": "", "course_name": "", "semester": "", "instructor_name": "", "overall_score": 0}]
    df = pd.DataFrame(rows)
    if fmt == "pdf":
        html = "<h3 style='direction:rtl'>ملف الإنجاز النهائي</h3>" + df.to_html(index=False, border=1)
        return pdf_response_from_html(html, filename_prefix="faculty_final_dossier")
    return excel_response_from_df(df, filename_prefix="faculty_final_dossier")


@schedule_bp.route("/student_my_announcements")
@login_required
def student_my_announcements():
    """إعلانات المقررات للطالب الحالي، فقط من شعب مقرراته المسجلة."""
    if session.get("user_role") != "student":
        return jsonify({"status": "error", "message": "غير مصرح"}), 403
    sid = (session.get("student_id") or session.get("user") or "").strip()
    if not sid:
        return jsonify({"items": []})
    with get_connection() as conn:
        _sync_schedule_pk_col(conn)
        cur = conn.cursor()
        rows = cur.execute(
            f"""
            SELECT a.id,
                   a.section_id,
                   COALESCE(s.course_name,'') AS course_name,
                   COALESCE(a.title,'') AS title,
                   COALESCE(a.body,'') AS body,
                   COALESCE(a.announcement_type,'general') AS announcement_type,
                   COALESCE(a.lecture_date,'') AS lecture_date,
                   COALESCE(CAST(a.created_at AS TEXT),'') AS created_at,
                   COALESCE(s.teaching_group_id, 0) AS teaching_group_id
            FROM faculty_course_announcements a
            JOIN schedule s ON s.{SCHEDULE_PK_COL} = a.section_id
            JOIN registrations r ON LOWER(TRIM(r.course_name)) = LOWER(TRIM(s.course_name))
            WHERE r.student_id = ?
              AND COALESCE(a.published_to_students, 1) = 1
            ORDER BY a.id DESC
            LIMIT 120
            """,
            (sid,),
        ).fetchall()
    seen = set()
    out = []
    for r in rows or []:
        aid = int(r[0])
        if aid in seen:
            continue
        seen.add(aid)
        out.append(
            {
                "id": aid,
                "section_id": int(r[1]),
                "course_name": r[2] or "",
                "title": r[3] or "",
                "body": r[4] or "",
                "announcement_type": r[5] or "general",
                "lecture_date": r[6] or "",
                "created_at": r[7] or "",
                "teaching_group_id": int(r[8] or 0) or None,
            }
        )
        if len(out) >= 50:
            break
    return jsonify({"items": out})


@schedule_bp.route("/instructor_timetable")
@login_required
def instructor_timetable():
    """
    جدول الأستاذ الأسبوعي من schedule (قراءة فقط عند نشر الجدول).
    يطابق اسم الأستاذ في الجدول مع اسم السجل في جدول instructors.
    """
    with get_connection() as conn:
        published_at = get_schedule_published_at(conn)
    if published_at is None:
        return jsonify({"rows": [], "published": False})

    if not _is_instructor_effective_session():
        return jsonify({"rows": [], "published": True})

    instructor_id = session.get("instructor_id")
    if not instructor_id:
        return jsonify({"rows": [], "published": True})

    with get_connection() as conn:
        cur = conn.cursor()
        row = cur.execute(
            "SELECT COALESCE(TRIM(name), '') FROM instructors WHERE id = ? LIMIT 1",
            (instructor_id,),
        ).fetchone()
    inst_name = (row[0] if row else "") or ""
    if not inst_name.strip():
        return jsonify({"rows": [], "published": True})

    canon = normalize_instructor_name(inst_name)
    try:
        iid_int = int(instructor_id)
    except (TypeError, ValueError):
        return jsonify({"rows": [], "published": True})

    with get_connection() as conn:
        cur = conn.cursor()
        term_name, term_year = get_current_term(conn=conn)
        term_label = f"{(term_name or '').strip()} {(term_year or '').strip()}".strip()
        tuples = _assigned_section_rows(cur, iid_int, canon)
        tuples.sort(key=lambda x: ((x[2] or ""), (x[3] or ""), (x[1] or "")))
        out = []
        for t in tuples:
            sid, cn, day, tim, room, inst_txt, sem = t
            if not schedule_semester_matches_current_term(sem, term_label):
                continue
            out.append(
                {
                    "section_id": sid,
                    "course_name": cn,
                    "day": _canonical_schedule_day_label(day),
                    "time": tim,
                    "room": room,
                    "instructor": inst_txt,
                    "semester": sem,
                }
            )
    return jsonify({"rows": out, "published": True})


@schedule_bp.route("/instructor_exams")
@login_required
def instructor_exams():
    """امتحانات (جزئية/نهائية) لمقررات الأستاذ في الفصل الحالي."""
    if not _is_instructor_effective_session():
        return jsonify({"status": "error", "message": "غير مصرح"}), 403
    inst_name, instructor_id = _instructor_display_name_for_session()
    if not inst_name or not instructor_id:
        return jsonify({"rows": [], "term_label": "", "midterm_count": 0, "final_count": 0})
    iid = int(instructor_id)
    with get_connection() as conn:
        cur = conn.cursor()
        term_name, term_year = get_current_term(conn=conn)
        term_label = f"{(term_name or '').strip()} {(term_year or '').strip()}".strip() or SEMESTER_LABEL
        tuples = _assigned_section_rows(cur, iid, inst_name)
        course_keys = {(t[1] or "").strip().lower() for t in tuples if (t[1] or "").strip()}
        if not course_keys:
            return jsonify({"rows": [], "term_label": term_label, "midterm_count": 0, "final_count": 0})
        try:
            exam_rows = cur.execute(
                """
                SELECT id, course_name, exam_date, exam_time, room, instructor, exam_type
                FROM exams
                WHERE exam_type IN ('midterm', 'final')
                ORDER BY exam_date, exam_time, course_name
                """
            ).fetchall()
        except Exception:
            exam_rows = []
        out = []
        midterm_count = 0
        final_count = 0
        for r in exam_rows or []:
            cn = (r[1] or "").strip().lower()
            if cn not in course_keys:
                continue
            et = (r[6] or "").strip().lower()
            if et == "midterm":
                midterm_count += 1
            elif et == "final":
                final_count += 1
            out.append(
                {
                    "exam_id": r[0],
                    "course_name": r[1],
                    "exam_date": r[2],
                    "exam_time": r[3],
                    "room": r[4],
                    "instructor": r[5],
                    "exam_type": et,
                }
            )
    return jsonify(
        {
            "rows": out,
            "term_label": term_label,
            "midterm_count": midterm_count,
            "final_count": final_count,
        }
    )
