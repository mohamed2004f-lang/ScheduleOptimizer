import sys
import os
import re
import json
from collections import defaultdict, OrderedDict
import datetime
import io
import math
import pandas as pd

# ensure parent package is importable when running modules directly in some environments
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from flask import Blueprint, request, jsonify, Response, send_file, session, current_app
from backend.core.auth import login_required, role_required, current_supervisor_effective
from backend.core.security import rate_limit, rate_limit_prod_enabled
from backend.database.database import is_postgresql, schedule_pk_column, fetch_table_columns
from backend.core.department_scope_policy import (
    ACADEMIC_REPORT_STAFF_ROLES,
    assert_course_in_actor_scope,
    assert_hod_for_course_operation,
    assert_student_in_actor_scope,
    course_in_actor_scope,
    filter_items_for_course_hod_scope,
    resolve_registration_course_scope_sql,
    resolve_scope_sql_for_aliased_student,
    resolve_users_list_scope,
    student_in_actor_scope,
    student_matches_department,
)
from .utilities import (
    get_connection,
    get_current_term,
    schedule_semester_matches_current_term,
    excel_response_from_df,
    pdf_response_from_html,
    log_activity,
)

PASSING_GRADE = 50
DEFAULT_COURSEWORK_WEIGHT = 10.0
DEFAULT_MIDTERM_WEIGHT = 30.0
DEFAULT_FINAL_EXAM_WEIGHT = 60.0
LEGACY_COMBINED_CW_MAX = 40.0
LEGACY_COMBINED_MD_MAX = 20.0
LEGACY_COMBINED_FE_MAX = 40.0

grades_bp = Blueprint("grades", __name__)
_RL_PROD = rate_limit_prod_enabled()
SCHEDULE_PK_COL = "id"


def build_semester_cumulative_gpas(ordered_semesters, transcript: dict | None) -> dict[str, float]:
    """معدل تراكمي جارٍ في نهاية كل فصل (أفضل درجة لكل مقرر حتى ذلك الفصل)."""
    out: dict[str, float] = {}
    if not ordered_semesters:
        return out
    best: dict[str, tuple[float, float]] = {}
    for sem in ordered_semesters:
        for c in (transcript or {}).get(sem) or []:
            name = (c.get("course_name") or "").strip()
            if not name:
                continue
            grade = c.get("grade")
            if grade is None:
                continue
            try:
                g = float(grade)
                u = float(c.get("units") or 0)
            except (TypeError, ValueError):
                continue
            u = max(u, 0.0)
            prev = best.get(name)
            if prev is None or g > prev[0]:
                best[name] = (g, u if u > 0 else (prev[1] if prev else 0.0))
            elif u > (prev[1] or 0):
                best[name] = (prev[0], u)
        if best:
            pts = sum(g * u for g, u in best.values())
            units = sum(u for _, u in best.values())
            out[sem] = round(pts / units, 2) if units else 0.0
        else:
            out[sem] = 0.0
    return out


def _sync_schedule_pk_col(conn) -> str:
    global SCHEDULE_PK_COL
    try:
        SCHEDULE_PK_COL = schedule_pk_column(conn)
    except Exception:
        pass
    return SCHEDULE_PK_COL


def _now_iso_z() -> str:
    return datetime.datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


def _current_user_name() -> str:
    try:
        return (session.get("user") or session.get("username") or "").strip()
    except RuntimeError:
        return ""


def _session_role() -> str:
    try:
        return (session.get("user_role") or "").strip().lower()
    except RuntimeError:
        return ""


def _is_hod_transcript_editor() -> bool:
    """رئيس القسم في وضع الإدارة — صلاحية التصحيح المباشر من السجل بعد النشر."""
    return _session_role() == "head_of_department"


def _is_college_transcript_editor() -> bool:
    """أدمن رئيسي/نظام — تصحيح أي سجل درجات على مستوى الكلية."""
    return _session_role() in ("admin", "admin_main", "system_admin")


def _assert_transcript_edit_student_scope(conn, student_id: str) -> None:
    """
    نطاق التصحيح من السجل:
    - أدمن رئيسي/نظام: كل الطلبة (يتجاهل فلتر القسم المؤقت في الجلسة)
    - غيرهم: نطاق القسم الفعال (رئيس قسم / …)
    """
    if _is_college_transcript_editor():
        return
    assert_student_in_actor_scope(conn, str(student_id or "").strip(), _current_user_name())


def _require_post_publish_reason(reason: str | None, *, required: bool) -> str:
    text = (reason or "").strip()
    if required and len(text) < 5:
        raise ValueError(
            "سبب التصحيح مطلوب (٥ أحرف على الأقل) لتعديل الدرجة من السجل بعد النشر."
        )
    return text


def _audit_changed_by(*, reason: str = "", kind: str = "transcript") -> str:
    actor = _current_user_name() or "system"
    if reason:
        return f"{actor}|{kind}|{reason}"
    return actor


def _parse_audit_changed_by(changed_by: str | None) -> dict[str, str]:
    """تفكيك changed_by بصيغة actor|kind|reason."""
    raw = (changed_by or "").strip()
    if not raw:
        return {"actor": "", "kind": "", "reason": ""}
    parts = raw.split("|", 2)
    return {
        "actor": (parts[0] or "").strip(),
        "kind": (parts[1] or "").strip() if len(parts) > 1 else "",
        "reason": (parts[2] or "").strip() if len(parts) > 2 else "",
    }


_SUPERVISOR_AUDIT_KINDS = frozenset({"supervisor_finalize", "supervisor_delete"})
_LEGACY_HOD_APPLY_KINDS = frozenset({"transcript_correction"})


def _empty_audit_entry() -> dict:
    return {
        "entered_by": "",
        "entered_at": "",
        "entered_kind": "",
        "modified_by": "",
        "modified_at": "",
        "modified_kind": "",
        "supervisor_approved": False,
        "supervisor_by": "",
        "supervisor_at": "",
        "hod_approved": False,
        "hod_by": "",
        "hod_at": "",
    }


def _parse_correction_grades_payload(payload_raw) -> list[dict]:
    try:
        raw = payload_raw
        if isinstance(raw, str):
            raw = json.loads(raw or "[]")
        if isinstance(raw, dict):
            grades = raw.get("grades") if isinstance(raw.get("grades"), list) else []
        elif isinstance(raw, list):
            grades = raw
        else:
            grades = []
    except Exception:
        return []
    out = []
    for g in grades:
        if isinstance(g, dict) and str(g.get("course_name") or "").strip():
            out.append(g)
    return out


def _grade_audit_provenance(conn, student_id: str) -> tuple[dict[tuple[str, str], dict], dict[tuple[str, str], dict]]:
    """
    provenance لكل (semester, course_name):
    - المدخل الحقيقي لطلبات التصحيح = submitted_by (المشرف)، وليس من ضغط اعتماد رئيس القسم.
    - supervisor_finalize → اعتماد مشرف.
    - transcript_correction (قديم) → إدخال مشرف + اعتماد رئيس قسم.
    - حفظ مباشر → أدخل باسم الفاعل فقط.
    """
    out: dict[tuple[str, str], dict] = {}
    rows = []
    try:
        cur = conn.cursor()
        try:
            rows = cur.execute(
                """
                SELECT semester, course_name, changed_by, ts
                FROM grade_audit
                WHERE student_id = ?
                ORDER BY ts ASC, audit_id ASC
                """,
                (student_id,),
            ).fetchall()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            try:
                rows = cur.execute(
                    """
                    SELECT semester, course_name, changed_by, ts
                    FROM grade_audit
                    WHERE student_id = ?
                    ORDER BY ts ASC
                    """,
                    (student_id,),
                ).fetchall()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                rows = []
    except Exception:
        rows = []

    for row in rows or []:
        try:
            sem = (row["semester"] if hasattr(row, "keys") else row[0]) or ""
            cname = (row["course_name"] if hasattr(row, "keys") else row[1]) or ""
            changed_by = row["changed_by"] if hasattr(row, "keys") else row[2]
            ts = row["ts"] if hasattr(row, "keys") else row[3]
        except (KeyError, IndexError, TypeError):
            continue
        key = (str(sem).strip(), str(cname).strip())
        if not key[1]:
            continue
        parsed = _parse_audit_changed_by(changed_by)
        kind = parsed["kind"]
        actor = parsed["actor"]
        is_sup = kind in _SUPERVISOR_AUDIT_KINDS
        is_legacy_hod = kind in _LEGACY_HOD_APPLY_KINDS
        entry = out.get(key)
        if entry is None:
            entry = _empty_audit_entry()
            out[key] = entry
            if is_legacy_hod:
                # الفاعل هنا رئيس القسم طبّق إدخال المشرف — لا يُحسب مدخلاً
                entry["hod_approved"] = True
                entry["hod_by"] = actor
                entry["hod_at"] = ts
                entry["modified_by"] = actor
                entry["modified_at"] = ts
                entry["modified_kind"] = kind
            else:
                entry["entered_by"] = actor
                entry["entered_at"] = ts
                entry["entered_kind"] = kind
                entry["modified_by"] = actor
                entry["modified_at"] = ts
                entry["modified_kind"] = kind
                if is_sup:
                    entry["supervisor_approved"] = True
                    entry["supervisor_by"] = actor
                    entry["supervisor_at"] = ts
        else:
            if is_legacy_hod:
                entry["hod_approved"] = True
                entry["hod_by"] = actor
                entry["hod_at"] = ts
                entry["modified_by"] = actor
                entry["modified_at"] = ts
                entry["modified_kind"] = kind
            else:
                # أول إدخال حقيقي إن كان فارغاً (مثلاً سبقه اعتماد قديم بلا مدخل)
                if not entry.get("entered_by"):
                    entry["entered_by"] = actor
                    entry["entered_at"] = ts
                    entry["entered_kind"] = kind
                entry["modified_by"] = actor
                entry["modified_at"] = ts
                entry["modified_kind"] = kind
                if is_sup:
                    entry["supervisor_approved"] = True
                    entry["supervisor_by"] = actor
                    entry["supervisor_at"] = ts

    # طبقة طلبات التصحيح المعتمدة — مصدر الحقيقة لاسم المدخل (المشرف)
    correction_by_course: dict[tuple[str, str], dict] = {}
    try:
        cur = conn.cursor()
        approved = cur.execute(
            """
            SELECT semester, reviewed_by, reviewed_at, submitted_by, hod_note, payload_json
            FROM transcript_correction_requests
            WHERE student_id = ? AND status = 'approved'
            ORDER BY COALESCE(reviewed_at, submitted_at, created_at) ASC, id ASC
            """,
            (student_id,),
        ).fetchall()
        for arow in approved or []:
            try:
                if hasattr(arow, "keys"):
                    asem = str(arow["semester"] or "").strip()
                    rev_by = str(arow["reviewed_by"] or "").strip()
                    rev_at = arow["reviewed_at"]
                    sub_by = str(arow["submitted_by"] or "").strip()
                    hod_note = str(arow["hod_note"] or "")
                    payload_raw = arow["payload_json"]
                else:
                    asem = str(arow[0] or "").strip()
                    rev_by = str(arow[1] or "").strip()
                    rev_at = arow[2]
                    sub_by = str(arow[3] or "").strip()
                    hod_note = str(arow[4] or "")
                    payload_raw = arow[5]
            except (KeyError, IndexError, TypeError):
                continue
            if not asem or not sub_by:
                continue
            is_supervisor_finalize = (
                "اعتماد تلقائي من المشرف" in hod_note
                or (rev_by and sub_by == rev_by)
            )
            is_legacy_hod_approve = bool(rev_by) and (not is_supervisor_finalize) and (sub_by != rev_by)
            for g in _parse_correction_grades_payload(payload_raw):
                cname = str(g.get("course_name") or "").strip()
                if not cname:
                    continue
                key = (asem, cname)
                correction_by_course[key] = {
                    "entered_by": sub_by,
                    "at": rev_at,
                    "supervisor_finalize": is_supervisor_finalize,
                    "legacy_hod": is_legacy_hod_approve,
                    "hod_by": rev_by if is_legacy_hod_approve else "",
                    "supervisor_by": sub_by if is_supervisor_finalize else "",
                }
    except Exception:
        pass

    for key, info in correction_by_course.items():
        entry = out.get(key)
        if entry is None:
            entry = _empty_audit_entry()
            out[key] = entry
        # المدخل = المشرف مقدّم الطلب دائماً في مسار التصحيح
        entry["entered_by"] = info["entered_by"]
        if not entry.get("entered_at"):
            entry["entered_at"] = info.get("at") or ""
        entry["entered_kind"] = (
            "supervisor_finalize" if info.get("supervisor_finalize") else "supervisor_submit"
        )
        # إن كان التدقيق ينسب التعديل لرئيس القسم فقط بسبب الاعتماد القديم — لا تعتبره تعديلاً بشرياً منفصلاً
        if (
            entry.get("modified_kind") in _LEGACY_HOD_APPLY_KINDS
            and entry.get("modified_by")
            and entry.get("modified_by") != info["entered_by"]
        ):
            entry["modified_by"] = ""
            entry["modified_at"] = ""
            entry["modified_kind"] = ""
        elif entry.get("modified_by") == entry.get("entered_by"):
            entry["modified_by"] = ""
            entry["modified_at"] = ""
            entry["modified_kind"] = ""
        if info.get("supervisor_finalize"):
            entry["supervisor_approved"] = True
            entry["supervisor_by"] = info.get("supervisor_by") or info["entered_by"]
            entry["supervisor_at"] = info.get("at") or entry.get("supervisor_at") or ""
            entry["hod_approved"] = False
            entry["hod_by"] = ""
            entry["hod_at"] = ""
        elif info.get("legacy_hod"):
            entry["hod_approved"] = True
            entry["hod_by"] = info.get("hod_by") or ""
            entry["hod_at"] = info.get("at") or ""
            # اعتماد قديم من رئيس القسم — المدخل هو المشرف وليس اعتماد مشرف
            entry["supervisor_approved"] = False
            entry["supervisor_by"] = ""
            entry["supervisor_at"] = ""

    # احتياطي على مستوى الفصل: إن وُجد طلب تصحيح معتمد واحد/واضح ولم تُطابق أسماء المقررات حرفياً
    by_sem: dict[str, dict] = {}
    for (asem, _cname), info in correction_by_course.items():
        prev = by_sem.get(asem)
        if prev is None:
            by_sem[asem] = dict(info)
        elif prev.get("entered_by") != info.get("entered_by"):
            # أكثر من مشرف لنفس الفصل — لا نفرض إسناداً جماعياً
            by_sem[asem] = {"ambiguous": True}

    for (sem, _cname), entry in list(out.items()):
        info = by_sem.get(sem)
        if not info or info.get("ambiguous"):
            continue
        needs_fix = (
            not entry.get("entered_by")
            or entry.get("entered_kind") in _LEGACY_HOD_APPLY_KINDS
            or (
                entry.get("hod_approved")
                and entry.get("entered_by")
                and entry.get("entered_by") == entry.get("hod_by")
            )
        )
        if not needs_fix:
            continue
        entry["entered_by"] = info.get("entered_by") or entry.get("entered_by") or ""
        if not entry.get("entered_at"):
            entry["entered_at"] = info.get("at") or ""
        entry["entered_kind"] = (
            "supervisor_finalize" if info.get("supervisor_finalize") else "supervisor_submit"
        )
        if info.get("supervisor_finalize"):
            entry["supervisor_approved"] = True
            entry["supervisor_by"] = info.get("supervisor_by") or info.get("entered_by") or ""
            entry["supervisor_at"] = info.get("at") or ""
            entry["hod_approved"] = False
            entry["hod_by"] = ""
            entry["hod_at"] = ""
        elif info.get("legacy_hod"):
            entry["hod_approved"] = True
            entry["hod_by"] = info.get("hod_by") or ""
            entry["hod_at"] = info.get("at") or ""
            entry["supervisor_approved"] = False
            entry["supervisor_by"] = ""
            entry["supervisor_at"] = ""
            if entry.get("modified_kind") in _LEGACY_HOD_APPLY_KINDS:
                entry["modified_by"] = ""
                entry["modified_at"] = ""
                entry["modified_kind"] = ""

    return out, correction_by_course


def _student_in_effective_scope(conn, student_id: str) -> bool:
    mode, dep_id = resolve_users_list_scope(conn, _current_user_name())
    if mode == "none":
        return True
    if mode == "empty" or dep_id is None:
        return False
    return student_matches_department(conn, student_id, int(dep_id))


def _is_supervisor_role() -> bool:
    return current_supervisor_effective()


def _current_semester_label(conn) -> str:
    term_name, term_year = get_current_term(conn=conn)
    return f"{(term_name or '').strip()} {(term_year or '').strip()}".strip()


def _faculty_cycle_lock_key(term_label: str) -> str:
    return f"faculty_cycle_lock::{(term_label or '').strip()}"


def _faculty_cycle_lock_labels(conn) -> list[str]:
    """كل تسميات الفصل المحتملة لمفتاح القفل (ops_label + خريف/سنة)."""
    labels: list[str] = []
    try:
        from backend.services.term_engine import current_term_match_context

        ctx = current_term_match_context(conn) or {}
        for key in ("ops_label", "raw_label"):
            lab = (ctx.get(key) or "").strip()
            if lab and lab not in labels:
                labels.append(lab)
    except Exception:
        pass
    sem = _current_semester_label(conn)
    if sem and sem not in labels:
        labels.append(sem)
    return labels


def _is_faculty_cycle_locked(conn, term_label: str | None = None) -> bool:
    """True إذا وُجد قفل على أي تسمية فصل حالية (توافق schedule.ops_label و grades)."""
    labels = [term_label] if term_label else _faculty_cycle_lock_labels(conn)
    cur = conn.cursor()
    for lab in labels:
        lab = (lab or "").strip()
        if not lab:
            continue
        row = cur.execute(
            "SELECT COALESCE(value_json,'false') FROM app_settings WHERE key = ? LIMIT 1",
            (_faculty_cycle_lock_key(lab),),
        ).fetchone()
        raw = (row[0] if row else "false") or "false"
        if str(raw).strip().lower() in ("1", "true", "yes", "on"):
            return True
    return False


def _instructor_name_for_session(conn) -> str:
    instructor_id = session.get("instructor_id")
    if not instructor_id:
        return ""
    cur = conn.cursor()
    row = cur.execute(
        "SELECT name FROM instructors WHERE id = ? LIMIT 1",
        (int(instructor_id),),
    ).fetchone()
    return (row[0] if row else "") or ""


def _allowed_courses_for_instructor_current_term(conn) -> list:
    """
    يرجع قائمة أسماء المقررات المسندة للأستاذ في الفصل الحالي من جدول schedule.
    """
    sections = _allowed_sections_for_instructor_current_term(conn)
    return sorted({(x.get("course_name") or "").strip() for x in sections if (x.get("course_name") or "").strip()})


def _allowed_sections_for_instructor_current_term(conn) -> list[dict]:
    """
    الشعب/مجموعات التدريس المسندة للأستاذ في الفصل الحالي.
    يفضّل teaching_groups عند توفرها؛ وإلا دمج صفوف الجدول القديم.
    """
    instructor_id = session.get("instructor_id")
    if not instructor_id:
        return []
    instructor_name = _instructor_name_for_session(conn)
    semester_label = _current_semester_label(conn)
    if not semester_label or not (instructor_name or "").strip():
        return []
    try:
        iid = int(instructor_id)
    except (TypeError, ValueError):
        return []

    from backend.services import teaching_groups as tg_svc

    if tg_svc.semester_has_teaching_groups(conn, semester_label):
        tg_rows = tg_svc.list_instructor_assigned_groups(conn, iid, semester_label)
        if tg_rows:
            out = [
                {
                    "section_id": int(item.get("section_id") or 0),
                    "teaching_group_id": int(item.get("teaching_group_id") or 0) or None,
                    "course_name": item.get("course_name"),
                    "display_label": item.get("display_label") or item.get("course_name"),
                    "group_code_label": item.get("group_code_label"),
                }
                for item in tg_rows
            ]
            out.sort(key=lambda x: (x.get("course_name") or "", x.get("group_code_label") or ""))
            return out

    from backend.core.faculty_axes import normalize_instructor_name
    from backend.services.schedule import _assigned_section_rows, _group_assigned_tuples_by_course

    cur = conn.cursor()
    canon = normalize_instructor_name(instructor_name)
    tuples = _assigned_section_rows(cur, iid, canon)
    term_tuples = [
        t for t in tuples if schedule_semester_matches_current_term(t[6], semester_label)
    ]
    out = [
        {"section_id": int(item["section_id"]), "course_name": item["course_name"]}
        for item in _group_assigned_tuples_by_course(term_tuples)
    ]
    out.sort(key=lambda x: (x["course_name"], x["section_id"]))
    return out


def _resolve_assigned_section_for_course(
    conn,
    course_name: str,
    section_id: int | None = None,
    teaching_group_id: int | None = None,
):
    sections = _allowed_sections_for_instructor_current_term(conn)
    if not sections:
        return None
    tgid = int(teaching_group_id or 0)
    if tgid > 0:
        for s in sections:
            if int(s.get("teaching_group_id") or 0) == tgid:
                if str(s["course_name"] or "").strip() != str(course_name or "").strip():
                    return None
                return s
        return None
    if section_id is not None:
        for s in sections:
            if int(s["section_id"]) == int(section_id):
                if str(s["course_name"] or "").strip() != str(course_name or "").strip():
                    return None
                return s
        return None
    for s in sections:
        if str(s["course_name"] or "").strip() == str(course_name or "").strip():
            return s
    return None


def _enrich_drafts_with_group_labels(conn, items: list[dict]) -> None:
    """يضيف group_display_label من teaching_groups عند توفر teaching_group_id."""
    if not items:
        return
    from backend.services import teaching_groups as tg_svc

    cache: dict[int, str] = {}
    for item in items:
        tgid = int(item.get("teaching_group_id") or 0)
        if tgid <= 0:
            item.setdefault("group_display_label", "")
            continue
        if tgid not in cache:
            g = tg_svc.get_teaching_group(conn, tgid)
            if g:
                cache[tgid] = (
                    g.get("display_label")
                    or g.get("group_code_label")
                    or f"مجموعة #{tgid}"
                )
            else:
                cache[tgid] = f"مجموعة #{tgid}"
        item["group_display_label"] = cache[tgid]


def _instructor_can_access_draft(conn, draft_row) -> bool:
    """Own draft: session instructor_id must match draft; allowed for instructor or staff rows linked to same faculty id."""
    role = (session.get("user_role") or "").strip()
    if _is_supervisor_role():
        return False
    if role not in ("instructor", "head_of_department", "admin_main", "admin"):
        return False
    if not session.get("instructor_id"):
        return False
    d = dict(draft_row) if not isinstance(draft_row, dict) else draft_row
    if int(d.get("instructor_id") or 0) != int(session.get("instructor_id") or 0):
        return False
    sid = d.get("section_id")
    course_name = d.get("course_name")
    tgid_raw = d.get("teaching_group_id")
    try:
        sid_int = int(sid) if sid not in (None, "") else None
    except (TypeError, ValueError):
        sid_int = None
    try:
        tgid_int = int(tgid_raw) if tgid_raw not in (None, "") else None
    except (TypeError, ValueError):
        tgid_int = None
    return _resolve_assigned_section_for_course(
        conn, course_name, sid_int, teaching_group_id=tgid_int
    ) is not None


def _can_delete_grade_draft(conn, draft_row) -> bool:
    """
    سياسة الحذف:
    - instructor: يمكن حذف Draft فقط لمسودته.
    - admin/admin_main: يمكن حذف Draft أو Rejected.
    - لا حذف بعد Submitted/Approved.
    """
    status = str((draft_row["status"] if hasattr(draft_row, "keys") else "") or "").strip()
    role = (session.get("user_role") or "").strip()
    if role == "instructor":
        return status == "Draft" and _instructor_can_access_draft(conn, draft_row)
    if role in ("admin", "admin_main"):
        return status in ("Draft", "Rejected")
    return False


def _course_grading_mode(conn, course_name: str) -> str:
    cur = conn.cursor()
    cols = fetch_table_columns(conn, "courses")
    if "grading_mode" not in cols:
        return "partial_final"
    row = cur.execute(
        "SELECT COALESCE(grading_mode,'partial_final') FROM courses WHERE course_name = ? LIMIT 1",
        (course_name,),
    ).fetchone()
    m = (row[0] if row else "partial_final") or "partial_final"
    m = str(m).strip().lower()
    return m if m in ("partial_final", "final_total_only") else "partial_final"


def _normalize_assessment_type(raw: str) -> str:
    v = str(raw or "").strip().lower()
    arabic_map = {
        "نظري": "theoretical",
        "عملي": "practical",
        "تدريب": "training",
    }
    if v in arabic_map:
        return arabic_map[v]
    if v in ("theoretical", "practical", "training"):
        return v
    return "theoretical"


def _assessment_weights_for_type(assessment_type: str) -> tuple[float, float, float]:
    """
    أوزان استرشادية افتراضية:
    - النظري: 10/30/60
    - العملي: 20/20/60
    - التدريب: 40/0/60
    """
    t = _normalize_assessment_type(assessment_type)
    if t == "practical":
        return (20.0, 20.0, 60.0)
    if t == "training":
        return (40.0, 0.0, 60.0)
    return (DEFAULT_COURSEWORK_WEIGHT, DEFAULT_MIDTERM_WEIGHT, DEFAULT_FINAL_EXAM_WEIGHT)


def _safe_weight(v, fallback: float) -> float:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return float(fallback)
    if n < 0 or n > 100:
        return float(fallback)
    return float(n)


def _course_assessment_profile(conn, course_name: str) -> dict:
    """
    ملف تقييم المقرر (استرشادي غير إلزامي):
    - assessment_type: theoretical/practical/training
    - weights: coursework/midterm/final_exam
    """
    cur = conn.cursor()
    try:
        row = cur.execute(
            """
            SELECT
              COALESCE(assessment_type, 'theoretical') AS assessment_type,
              coursework_weight, midterm_weight, final_exam_weight
            FROM courses
            WHERE course_name = ?
            LIMIT 1
            """,
            (course_name,),
        ).fetchone()
    except Exception:
        row = None
    atype = _normalize_assessment_type((row["assessment_type"] if row and hasattr(row, "keys") else "theoretical") if row else "theoretical")
    def_cw, def_md, def_fe = _assessment_weights_for_type(atype)
    cw_raw = (row["coursework_weight"] if row and hasattr(row, "keys") else None) if row else None
    md_raw = (row["midterm_weight"] if row and hasattr(row, "keys") else None) if row else None
    fe_raw = (row["final_exam_weight"] if row and hasattr(row, "keys") else None) if row else None
    return {
        "assessment_type": atype,
        "weights": {
            "coursework": _safe_weight(cw_raw, def_cw),
            "midterm": _safe_weight(md_raw, def_md),
            "final_exam": _safe_weight(fe_raw, def_fe),
        },
        "advisory_only": True,
    }


def _compute_total_for_mode(mode: str, partial, final, total):
    """
    - partial_final: instructor can send partial+final OR total; we compute best available.
    - final_total_only: use total only (100-only course).
    """
    if mode == "final_total_only":
        return total
    # partial_final
    if total is not None:
        return total
    if partial is None and final is None:
        return None
    p = float(partial or 0)
    f = float(final or 0)
    return p + f


def _compute_total_from_components(coursework, midterm, final_exam, fallback_partial, fallback_final, fallback_total):
    """أولوية الحساب: أعمال+جزئي+نهائي، ثم fallback القديم."""
    if coursework is not None or midterm is not None or final_exam is not None:
        c = float(coursework or 0)
        m = float(midterm or 0)
        fe = float(final_exam or 0)
        return c + m + fe
    return _compute_total_for_mode("partial_final", fallback_partial, fallback_final, fallback_total)


def _compute_total_for_phase(
    draft_phase: str,
    coursework,
    midterm,
    final_exam,
    fallback_partial=None,
    fallback_final=None,
    fallback_total=None,
):
    """مجموع الدرجة حسب مرحلة المسودة: جزئي | نهائي | combined."""
    phase = (draft_phase or "combined").strip().lower()
    if phase == "partial":
        if coursework is None and midterm is None:
            return _compute_total_for_mode("partial_final", fallback_partial, fallback_final, fallback_total)
        return float(coursework or 0) + float(midterm or 0)
    if phase == "final":
        if coursework is not None or midterm is not None or final_exam is not None:
            return float(coursework or 0) + float(midterm or 0) + float(final_exam or 0)
        return _compute_total_for_mode("partial_final", fallback_partial, fallback_final, fallback_total)
    return _compute_total_from_components(
        coursework, midterm, final_exam, fallback_partial, fallback_final, fallback_total
    )


def _load_carried_partial_grades(cur, draft_row: dict, student_id: str):
    """جلب أعمال+جزئي المرحّلة لمسودة النهائي من بنود المسودة أو من الجزئي المعتمد."""
    ex = cur.execute(
        "SELECT coursework, midterm, absent_midterm FROM grade_draft_items WHERE draft_id=? AND student_id=?",
        (int(draft_row["id"]), student_id),
    ).fetchone()
    if ex:
        if hasattr(ex, "keys"):
            return ex["coursework"], ex["midterm"], int(ex.get("absent_midterm") or 0)
        return ex[0], ex[1], int(ex[2] or 0)
    tgid = int(draft_row.get("teaching_group_id") or 0)
    semester = (draft_row.get("semester") or "").strip()
    course_name = (draft_row.get("course_name") or "").strip()
    instructor_id = int(draft_row.get("instructor_id") or 0)
    if not (tgid and semester and course_name and instructor_id):
        return None, None, 0
    pd = cur.execute(
        """
        SELECT id FROM grade_drafts
        WHERE teaching_group_id = ? AND semester = ? AND course_name = ?
          AND instructor_id = ? AND draft_phase = 'partial' AND status = 'Approved'
        ORDER BY id DESC LIMIT 1
        """,
        (tgid, semester, course_name, instructor_id),
    ).fetchone()
    if not pd:
        return None, None, 0
    partial_id = int(pd[0] if not hasattr(pd, "keys") else pd["id"])
    pex = cur.execute(
        "SELECT coursework, midterm, absent_midterm FROM grade_draft_items WHERE draft_id=? AND student_id=?",
        (partial_id, student_id),
    ).fetchone()
    if not pex:
        return None, None, 0
    if hasattr(pex, "keys"):
        return pex["coursework"], pex["midterm"], int(pex.get("absent_midterm") or 0)
    return pex[0], pex[1], int(pex[2] or 0)


def _validate_component_value(label: str, value, max_value: float):
    if value is None:
        return True, None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return False, f"{label} يجب أن تكون رقمية"
    if v < 0 or v > max_value:
        return False, f"{label} يجب أن تكون بين 0 و {int(max_value)}"
    return True, v


def _norm_course_code(s: str) -> str:
    """تطبيع رمز المقرر لمقارنة تتجاهل المسافات (مثل ME 301 مقابل ME301)."""
    t = "".join(str(s or "").strip().upper().split())
    for ch in ("\u00a0", "\u2009", "\u2007", "\u202f"):
        t = t.replace(ch, "")
    return t


def _transcript_department_context(conn, student_id: str, semester: str) -> int | None:
    """قسم سياق الكشف: تصنيف الفصل (قسم تخصص) ثم قسم الطالب المنزلي."""
    sid = (student_id or "").strip()
    sem = (semester or "").strip()
    if sid and sem:
        try:
            scope = (_load_semester_scopes(conn, sid) or {}).get(sem) or {}
            if (scope.get("scope_kind") or "") == "department" and scope.get("department_id") not in (None, ""):
                return int(scope["department_id"])
        except (TypeError, ValueError, Exception):
            pass
    if not sid:
        return None
    try:
        row = conn.cursor().execute(
            "SELECT department_id FROM students WHERE student_id = ? LIMIT 1",
            (sid,),
        ).fetchone()
        if not row or row[0] in (None, ""):
            return None
        return int(row[0])
    except (TypeError, ValueError, Exception):
        return None


def _resolve_catalog_course(
    cur,
    course_name: str = "",
    course_code: str = "",
    *,
    department_id: int | None = None,
    conn=None,
):
    """
    Resolve course by code/name from catalog with strict consistency.
    Returns dict {course_name, course_code, units} or raises ValueError.
    عند توفر department_id يُطبَّق رمز/وحدات خطة القسم للمقررات المشتركة.
    """
    cname = (course_name or "").strip()
    ccode = (course_code or "").strip()

    def _norm_name(s: str) -> str:
        s = str(s or "").strip().lower()
        s = s.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
        s = s.replace("ى", "ي").replace("ؤ", "و").replace("ئ", "ي")
        s = s.replace("ـ", "")
        for ch in ("-", "_", "/", "\\", "(", ")", "[", "]", "{", "}", "،", ",", ".", ":", ";"):
            s = s.replace(ch, " ")
        s = " ".join(s.split())
        return s

    def _row_from_courses_by_name(name: str):
        if not name:
            return None
        row = cur.execute(
            "SELECT course_name, COALESCE(course_code,'') AS course_code, COALESCE(units,0) AS units FROM courses WHERE course_name = ? LIMIT 1",
            (name,),
        ).fetchone()
        if row:
            return row
        target_norm = _norm_name(name)
        if not target_norm:
            return None
        all_rows = cur.execute(
            "SELECT course_name, COALESCE(course_code,'') AS course_code, COALESCE(units,0) AS units FROM courses"
        ).fetchall()
        for rr in all_rows or []:
            rr_name = (rr[0] if isinstance(rr, (list, tuple)) else rr["course_name"]) or ""
            if _norm_name(rr_name) == target_norm:
                return rr
        return None

    row_by_code = None
    row_by_name = None
    if ccode:
        row_by_code = cur.execute(
            "SELECT course_name, COALESCE(course_code,'') AS course_code, COALESCE(units,0) AS units FROM courses WHERE course_code = ? LIMIT 1",
            (ccode,),
        ).fetchone()
        if not row_by_code:
            target_c = _norm_course_code(ccode)
            if target_c:
                all_crows = cur.execute(
                    "SELECT course_name, COALESCE(course_code,'') AS course_code, COALESCE(units,0) AS units FROM courses"
                ).fetchall()
                code_matches = []
                for rr in all_crows or []:
                    db_code = (rr[1] if isinstance(rr, (list, tuple)) else rr["course_code"]) or ""
                    if _norm_course_code(db_code) == target_c:
                        code_matches.append(rr)
                if code_matches:
                    if len(code_matches) == 1:
                        row_by_code = code_matches[0]
                    elif cname:
                        tn = _norm_name(cname)
                        named_hits = []
                        for rr in code_matches:
                            rn = (rr[0] if isinstance(rr, (list, tuple)) else rr["course_name"]) or ""
                            if _norm_name(rn) == tn and tn:
                                named_hits.append(rr)
                        if len(named_hits) == 1:
                            row_by_code = named_hits[0]
                        elif len(named_hits) > 1:
                            row_by_code = sorted(
                                named_hits,
                                key=lambda rr: str(
                                    (rr[0] if isinstance(rr, (list, tuple)) else rr["course_name"]) or ""
                                ),
                            )[0]
                        else:
                            raise ValueError(
                                f"الرمز {ccode} يطابق أكثر من مقرر في الدليل، والاسم «{cname}» "
                                f"لا يطابق أيًا منها بعد التطبيع. وحّد الرموز في دليل المقررات أو اختر الاسم المسجّل حرفياً."
                            )
                    else:
                        row_by_code = sorted(
                            code_matches,
                            key=lambda rr: str(
                                (rr[0] if isinstance(rr, (list, tuple)) else rr["course_name"]) or ""
                            ),
                        )[0]
        # رمز خطة قسم لمقرر مشترك (مثل CIEN 319) غير موجود في courses
        if not row_by_code and conn is not None:
            try:
                from backend.core.college_shared_catalog import find_course_name_by_plan_code

                plan_name = find_course_name_by_plan_code(conn, ccode)
            except Exception:
                plan_name = None
            if plan_name:
                if cname and _norm_name(cname) and _norm_name(cname) != _norm_name(plan_name):
                    # اسمح باختلاف بسيط إن كان الاسم المقدَّم هو الرسمي بلا * والرمز خطته
                    bare_c = re.sub(r"[*＊]+$", "", cname).strip()
                    bare_p = re.sub(r"[*＊]+$", "", plan_name).strip()
                    if _norm_name(bare_c) != _norm_name(bare_p):
                        raise ValueError(f"عدم تطابق بين اسم المقرر ({cname}) ورمزه ({ccode})")
                row_by_code = _row_from_courses_by_name(plan_name) or _row_from_courses_by_name(
                    re.sub(r"[*＊]+$", "", plan_name).strip()
                )
                if not cname:
                    cname = plan_name
        if not row_by_code:
            # إن وُجد الاسم ورُمز خطة القسم: لا تفشل؛ سنعتمد الاسم لاحقاً
            if not (cname and conn is not None):
                raise ValueError(f"رمز المقرر غير موجود في دليل المقررات: {ccode}")
            try:
                from backend.core.college_shared_catalog import course_accepts_code

                if not course_accepts_code(conn, cname, ccode):
                    raise ValueError(f"رمز المقرر غير موجود في دليل المقررات: {ccode}")
            except ValueError:
                raise
            except Exception:
                raise ValueError(f"رمز المقرر غير موجود في دليل المقررات: {ccode}")

    if cname:
        row_by_name = _row_from_courses_by_name(cname)
        if not row_by_name:
            # جرّب الاسم الرسمي من سجل المشترك عبر الرمز
            if conn is not None and ccode:
                try:
                    from backend.core.college_shared_catalog import find_course_name_by_plan_code

                    plan_name = find_course_name_by_plan_code(conn, ccode)
                except Exception:
                    plan_name = None
                if plan_name:
                    row_by_name = _row_from_courses_by_name(plan_name)
        if not row_by_name and not row_by_code:
            raise ValueError(f"اسم المقرر غير موجود في دليل المقررات: {cname}")

    if row_by_code and row_by_name:
        name_code = row_by_code[0] if isinstance(row_by_code, (list, tuple)) else row_by_code["course_name"]
        name_name = row_by_name[0] if isinstance(row_by_name, (list, tuple)) else row_by_name["course_name"]
        if str(name_code).strip() != str(name_name).strip():
            # صف مكرر برمز القسم (مثل ميكانيكا الموائع I*) مقابل الاسم الرسمي المشترك
            prefer_name = False
            if conn is not None and ccode:
                try:
                    from backend.core.college_shared_catalog import course_accepts_code

                    prefer_name = course_accepts_code(conn, str(name_name).strip(), ccode) or (
                        cname and course_accepts_code(conn, cname, ccode)
                    )
                except Exception:
                    prefer_name = False
            if prefer_name:
                row_by_code = row_by_name
            else:
                raise ValueError(f"عدم تطابق بين اسم المقرر ({cname}) ورمزه ({ccode})")

    row = row_by_name or row_by_code
    if not row:
        raise ValueError("يجب توفير اسم مقرر أو رمز مقرر صحيح")
    out_name = (row[0] if isinstance(row, (list, tuple)) else row["course_name"]) or ""
    out_code = (row[1] if isinstance(row, (list, tuple)) else row["course_code"]) or ""
    out_units = (row[2] if isinstance(row, (list, tuple)) else row["units"]) or 0
    if not str(out_code).strip():
        raise ValueError(f"المقرر '{out_name}' لا يملك رمزاً معتمداً في دليل المقررات")
    name_key = str(out_name).strip()
    canon = cur.execute(
        """
        SELECT course_name, COALESCE(course_code,'') AS course_code, COALESCE(units,0) AS units
        FROM courses c
        WHERE c.course_name = ? OR trim(c.course_name) = trim(?)
        LIMIT 1
        """,
        (name_key, name_key),
    ).fetchone()
    if not canon and str(out_code).strip():
        code_key = str(out_code).strip()
        canon = cur.execute(
            """
            SELECT course_name, COALESCE(course_code,'') AS course_code, COALESCE(units,0) AS units
            FROM courses c
            WHERE c.course_code = ? OR trim(c.course_code) = trim(?)
            LIMIT 1
            """,
            (code_key, code_key),
        ).fetchone()
    if not canon and str(out_code).strip():
        tc = _norm_course_code(out_code)
        if tc:
            for rr in (
                cur.execute(
                    "SELECT course_name, COALESCE(course_code,'') AS course_code, COALESCE(units,0) AS units FROM courses"
                ).fetchall()
                or []
            ):
                dbc = (rr[1] if isinstance(rr, (list, tuple)) else rr["course_code"]) or ""
                if _norm_course_code(dbc) == tc:
                    canon = rr
                    break
    if not canon:
        raise ValueError(
            f"تعذر التحقق من المقرر في الدليل بعد التحليل (اسم='{out_name}' رمز='{out_code}')."
        )
    out_name = (canon[0] if isinstance(canon, (list, tuple)) else canon["course_name"]) or ""
    out_code = (canon[1] if isinstance(canon, (list, tuple)) else canon["course_code"]) or ""
    out_units = (canon[2] if isinstance(canon, (list, tuple)) else canon["units"]) or 0
    result = {
        "course_name": str(out_name),
        "course_code": str(out_code).strip(),
        "units": int(out_units or 0),
    }
    if department_id is not None and conn is not None:
        try:
            from backend.core.college_shared_catalog import resolve_course_for_department

            overlaid = resolve_course_for_department(
                conn,
                result["course_name"],
                department_id,
                base_code=result["course_code"],
                base_units=result["units"],
            )
            result["course_code"] = str(overlaid.get("course_code") or result["course_code"]).strip()
            result["units"] = int(overlaid.get("units") if overlaid.get("units") is not None else result["units"])
        except Exception:
            pass
    return result


_GRADE_DRAFT_SELF_SERVICE_ROLES = ("instructor", "head_of_department", "admin_main", "admin")


@grades_bp.route("/drafts/courses", methods=["GET"])
@role_required(*_GRADE_DRAFT_SELF_SERVICE_ROLES)
def draft_courses_current_term():
    """
    قائمة مقررات الأستاذ في الفصل الحالي (لإنشاء مسودة).
    """
    with get_connection() as conn:
        sections = _allowed_sections_for_instructor_current_term(conn)
    courses = sorted({(x.get("course_name") or "").strip() for x in sections if (x.get("course_name") or "").strip()})
    return jsonify({"status": "ok", "courses": courses, "sections": sections}), 200


@grades_bp.route("/drafts/mine", methods=["GET"])
@role_required(*_GRADE_DRAFT_SELF_SERVICE_ROLES)
def list_my_grade_drafts():
    """مسودات الأستاذ للفصل الحالي (سجل واحد لكل مقرر حسب القيد الفريد)."""
    if _is_supervisor_role():
        return jsonify({"status": "ok", "drafts": [], "semester": ""}), 200
    instructor_id = session.get("instructor_id")
    if not instructor_id:
        return jsonify({"status": "error", "message": "لا يوجد ربط بين حسابك وعضو هيئة تدريس"}), 403
    with get_connection() as conn:
        semester_label = _current_semester_label(conn)
        if not semester_label:
            return jsonify({"status": "ok", "drafts": [], "semester": ""}), 200
        cur = conn.cursor()
        gd_cols = {c.lower() for c in fetch_table_columns(conn, "grade_drafts")}
        tgid_col = ", teaching_group_id" if "teaching_group_id" in gd_cols else ""
        dp_col = ", draft_phase" if "draft_phase" in gd_cols else ""
        rows = cur.execute(
            f"""
            SELECT id, semester, course_name, section_id{tgid_col}{dp_col}, grading_mode, status,
                   created_at, updated_at, submitted_at, approved_at, approved_by, instructor_id, note
            FROM grade_drafts
            WHERE instructor_id = ? AND semester = ?
            ORDER BY course_name, section_id
            """,
            (int(instructor_id), semester_label),
        ).fetchall()
    drafts = []
    for r in rows or []:
        row_dict = dict(r)
        row_dict["can_delete"] = bool(_can_delete_grade_draft(conn, r))
        drafts.append(row_dict)
    _enrich_drafts_with_group_labels(conn, drafts)
    return jsonify({"status": "ok", "drafts": drafts, "semester": semester_label}), 200


@grades_bp.route("/drafts/roster", methods=["GET"])
@role_required(*_GRADE_DRAFT_SELF_SERVICE_ROLES)
def draft_roster_for_course():
    """الطلاب المسجلون في المقرر (من جدول registrations) بعد التحقق من إسناد المقرر للأستاذ."""
    if _is_supervisor_role():
        return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
    course_name = (request.args.get("course_name") or "").strip()
    section_id = request.args.get("section_id", type=int)
    teaching_group_id = request.args.get("teaching_group_id", type=int)
    if not course_name:
        return jsonify({"status": "error", "message": "course_name مطلوب"}), 400
    with get_connection() as conn:
        _sync_schedule_pk_col(conn)
        section_row = _resolve_assigned_section_for_course(
            conn, course_name, section_id, teaching_group_id=teaching_group_id
        )
        if not section_row:
            return jsonify({"status": "error", "message": "المقرر غير مسند لك في الفصل الحالي"}), 403
        section_id = int(section_row["section_id"])
        tgid = int(section_row.get("teaching_group_id") or teaching_group_id or 0)
        cur = conn.cursor()
        reg_cols = {c.lower() for c in fetch_table_columns(conn, "registrations")}
        if tgid > 0 and "teaching_group_id" in reg_cols:
            rows = cur.execute(
                """
                SELECT DISTINCT r.student_id, COALESCE(s.student_name, '') AS student_name
                FROM registrations r
                LEFT JOIN students s ON s.student_id = r.student_id
                WHERE r.teaching_group_id = ?
                ORDER BY student_name, r.student_id
                """,
                (tgid,),
            ).fetchall()
        else:
            rows = cur.execute(
                f"""
                SELECT DISTINCT r.student_id, COALESCE(s.student_name, '') AS student_name
                FROM registrations r
                JOIN schedule sc ON sc.course_name = r.course_name
                LEFT JOIN students s ON s.student_id = r.student_id
                WHERE r.course_name = ?
                  AND sc.{SCHEDULE_PK_COL} = ?
                ORDER BY student_name, r.student_id
                """,
                (course_name, section_id),
            ).fetchall()
    roster = [{"student_id": r[0], "student_name": r[1] or ""} for r in rows] if rows else []
    payload = {"status": "ok", "roster": roster}
    if tgid > 0:
        payload["teaching_group_id"] = tgid
    return jsonify(payload), 200


@grades_bp.route("/drafts/pending", methods=["GET"])
@role_required("admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def list_pending_grade_drafts():
    """مسودات بانتظار الاعتماد للفصل الحالي. اختياري: instructor_id للتصفية."""
    instructor_filter = request.args.get("instructor_id", type=int)
    with get_connection() as conn:
        semester_label = _current_semester_label(conn)
        cur = conn.cursor()
        if not semester_label:
            return jsonify({"status": "ok", "pending": [], "semester": ""}), 200
        gd_cols = {c.lower() for c in fetch_table_columns(conn, "grade_drafts")}
        tgid_col = ", d.teaching_group_id" if "teaching_group_id" in gd_cols else ""
        dp_col = ", d.draft_phase" if "draft_phase" in gd_cols else ""
        sql = f"""
            SELECT d.id, d.semester, d.course_name, d.section_id{tgid_col}{dp_col}, d.grading_mode, d.status,
                   d.created_at, d.updated_at, d.submitted_at,
                   d.instructor_id, COALESCE(i.name, '') AS instructor_name
            FROM grade_drafts d
            LEFT JOIN instructors i ON i.id = d.instructor_id
            WHERE d.semester = ? AND d.status = 'Submitted'
        """
        params: list = [semester_label]
        if instructor_filter is not None and instructor_filter > 0:
            sql += " AND d.instructor_id = ?"
            params.append(int(instructor_filter))
        sql += " ORDER BY d.submitted_at DESC, d.course_name, d.section_id"
        rows = cur.execute(sql, tuple(params)).fetchall()
        pending = [dict(r) for r in rows] if rows else []
        _enrich_drafts_with_group_labels(conn, pending)
        pending = filter_items_for_course_hod_scope(conn, _current_user_name(), pending)
    return jsonify({"status": "ok", "pending": pending, "semester": semester_label}), 200


@grades_bp.route("/drafts/course_overview", methods=["GET"])
@role_required("admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def grade_drafts_course_overview():
    """
    معاينة قراءة فقط: كل مسودات مقرر في الفصل الحالي عبر مجموعات التدريس.
    query: course_name (مطلوب)، draft_phase اختياري، statuses=Submitted,Approved (افتراضي).
    """
    course_name = (request.args.get("course_name") or "").strip()
    if not course_name:
        return jsonify({"status": "error", "message": "course_name مطلوب"}), 400
    phase_raw = (request.args.get("draft_phase") or "").strip().lower()
    statuses_raw = (request.args.get("statuses") or "Submitted,Approved").strip()
    wanted_statuses = [
        s.strip() for s in statuses_raw.split(",") if s.strip()
    ] or ["Submitted", "Approved"]

    with get_connection() as conn:
        semester_label = _current_semester_label(conn)
        if not semester_label:
            return jsonify({
                "status": "ok",
                "course_name": course_name,
                "semester": "",
                "drafts": [],
                "students": [],
            }), 200

        cur = conn.cursor()
        gd_cols = {c.lower() for c in fetch_table_columns(conn, "grade_drafts")}
        tgid_col = ", d.teaching_group_id" if "teaching_group_id" in gd_cols else ""
        dp_col = ", d.draft_phase" if "draft_phase" in gd_cols else ""
        st_ph = ",".join("?" for _ in wanted_statuses)
        sql = f"""
            SELECT d.id, d.semester, d.course_name, d.section_id{tgid_col}{dp_col},
                   d.grading_mode, d.status, d.submitted_at, d.approved_at,
                   d.instructor_id, COALESCE(i.name, '') AS instructor_name
            FROM grade_drafts d
            LEFT JOIN instructors i ON i.id = d.instructor_id
            WHERE d.semester = ?
              AND lower(trim(d.course_name)) = lower(trim(?))
              AND d.status IN ({st_ph})
        """
        params: list = [semester_label, course_name] + wanted_statuses
        if phase_raw in ("partial", "final", "combined"):
            if "draft_phase" in gd_cols:
                sql += " AND COALESCE(d.draft_phase, 'combined') = ?"
                params.append(phase_raw)
        sql += " ORDER BY d.instructor_id, d.teaching_group_id, d.id"
        rows = cur.execute(sql, tuple(params)).fetchall()
        drafts = [dict(r) for r in rows] if rows else []
        _enrich_drafts_with_group_labels(conn, drafts)
        actor = _current_user_name()
        drafts = filter_items_for_course_hod_scope(conn, actor, drafts)
        if not drafts:
            # تحقق أن المقرر ضمن نطاق الرئيس أصلاً
            from backend.core.department_scope_policy import (
                actor_bypasses_course_department_guard,
                hod_may_operate_on_course,
            )
            if not actor_bypasses_course_department_guard(conn, actor):
                if not hod_may_operate_on_course(conn, actor, course_name, semester=semester_label):
                    return jsonify({"status": "error", "message": "المقرر خارج نطاق قسمك"}), 403
            return jsonify({
                "status": "ok",
                "course_name": course_name,
                "semester": semester_label,
                "drafts": [],
                "students": [],
                "message": "لا مسودات مرسلة/معتمدة لهذا المقرر في الفصل الحالي",
            }), 200

        draft_ids = [int(d["id"]) for d in drafts if d.get("id")]
        draft_meta = {int(d["id"]): d for d in drafts}
        students_out: list[dict] = []
        if draft_ids:
            ph = ",".join("?" for _ in draft_ids)
            item_rows = cur.execute(
                f"""
                SELECT gi.draft_id, gi.student_id,
                       COALESCE(st.student_name, '') AS student_name,
                       gi.coursework, gi.midterm, gi.final_exam,
                       gi.absent_midterm, gi.absent_final_exam,
                       gi.computed_total, gi.partial, gi.final, gi.total
                FROM grade_draft_items gi
                LEFT JOIN students st ON st.student_id = gi.student_id
                WHERE gi.draft_id IN ({ph})
                ORDER BY COALESCE(st.student_name, ''), gi.student_id
                """,
                tuple(draft_ids),
            ).fetchall()
            for row in item_rows or []:
                drow = dict(row) if hasattr(row, "keys") else {
                    "draft_id": row[0],
                    "student_id": row[1],
                    "student_name": row[2],
                    "coursework": row[3],
                    "midterm": row[4],
                    "final_exam": row[5],
                    "absent_midterm": row[6],
                    "absent_final_exam": row[7],
                    "computed_total": row[8],
                    "partial": row[9],
                    "final": row[10],
                    "total": row[11],
                }
                meta = draft_meta.get(int(drow.get("draft_id") or 0)) or {}
                students_out.append({
                    "student_id": (drow.get("student_id") or "").strip(),
                    "student_name": (drow.get("student_name") or "").strip(),
                    "draft_id": int(drow.get("draft_id") or 0),
                    "draft_status": meta.get("status") or "",
                    "draft_phase": meta.get("draft_phase") or "",
                    "instructor_id": meta.get("instructor_id"),
                    "instructor_name": meta.get("instructor_name") or "",
                    "teaching_group_id": meta.get("teaching_group_id"),
                    "group_display_label": meta.get("group_display_label") or "",
                    "coursework": drow.get("coursework"),
                    "midterm": drow.get("midterm"),
                    "final_exam": drow.get("final_exam"),
                    "absent_midterm": drow.get("absent_midterm"),
                    "absent_final_exam": drow.get("absent_final_exam"),
                    "computed_total": drow.get("computed_total"),
                })

        # إحصاء مسودات للواجهة
        for d in drafts:
            did = int(d.get("id") or 0)
            d["item_count"] = sum(1 for s in students_out if int(s.get("draft_id") or 0) == did)

    return jsonify({
        "status": "ok",
        "course_name": course_name,
        "semester": semester_label,
        "drafts": drafts,
        "students": students_out,
        "draft_count": len(drafts),
        "student_count": len(students_out),
    }), 200


@grades_bp.route("/drafts/deletable", methods=["GET"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean")
def list_deletable_grade_drafts():
    """مسودات قابلة للحذف للأدمن في الفصل الحالي (Draft/Rejected)."""
    with get_connection() as conn:
        semester_label = _current_semester_label(conn)
        cur = conn.cursor()
        if not semester_label:
            return jsonify({"status": "ok", "drafts": [], "semester": ""}), 200
        gd_cols = {c.lower() for c in fetch_table_columns(conn, "grade_drafts")}
        tgid_col = ", d.teaching_group_id" if "teaching_group_id" in gd_cols else ""
        rows = cur.execute(
            f"""
            SELECT d.id, d.semester, d.course_name, d.section_id{tgid_col}, d.grading_mode, d.status,
                   d.created_at, d.updated_at, d.submitted_at,
                   d.instructor_id, COALESCE(i.name, '') AS instructor_name
            FROM grade_drafts d
            LEFT JOIN instructors i ON i.id = d.instructor_id
            WHERE d.semester = ? AND d.status IN ('Draft','Rejected')
            ORDER BY d.updated_at DESC, d.course_name, d.section_id
            """,
            (semester_label,),
        ).fetchall()
        drafts = []
        for r in rows or []:
            item = dict(r)
            item["can_delete"] = bool(_can_delete_grade_draft(conn, r))
            drafts.append(item)
        _enrich_drafts_with_group_labels(conn, drafts)
    return jsonify({"status": "ok", "drafts": drafts, "semester": semester_label}), 200


@grades_bp.route("/drafts", methods=["POST"])
@role_required(*_GRADE_DRAFT_SELF_SERVICE_ROLES)
def create_grade_draft():
    """
    إنشاء مسودة درجات لمقرر واحد في الفصل الحالي.
    body:
      - course_name
      - section_id
    """
    if _is_supervisor_role():
        # المشرف لا يستخدم مسار مسودات الأستاذ (لتفادي الالتباس)
        return jsonify({"status": "error", "message": "FORBIDDEN"}), 403

    data = request.get_json(force=True) or {}
    course_name = (data.get("course_name") or "").strip()
    section_id_raw = data.get("section_id")
    section_id = None
    if section_id_raw not in (None, ""):
        try:
            section_id = int(section_id_raw)
        except (TypeError, ValueError):
            return jsonify({"status": "error", "message": "section_id غير صالح"}), 400
    if not course_name:
        return jsonify({"status": "error", "message": "course_name مطلوب"}), 400

    with get_connection() as conn:
        _sync_schedule_pk_col(conn)
        cur = conn.cursor()
        semester_label = _current_semester_label(conn)
        if _is_faculty_cycle_locked(conn):
            return jsonify({"status": "error", "message": "تم إغلاق دورة أعضاء هيئة التدريس لهذا الفصل"}), 423
        tgid_raw = data.get("teaching_group_id")
        teaching_group_id = None
        if tgid_raw not in (None, ""):
            try:
                teaching_group_id = int(tgid_raw)
            except (TypeError, ValueError):
                return jsonify({"status": "error", "message": "teaching_group_id غير صالح"}), 400
        section_row = _resolve_assigned_section_for_course(
            conn, course_name, section_id, teaching_group_id=teaching_group_id
        )
        if not section_row:
            return jsonify({"status": "error", "message": "المقرر غير مسند لك في الفصل الحالي"}), 403
        section_id = int(section_row["section_id"])
        teaching_group_id = int(section_row.get("teaching_group_id") or teaching_group_id or 0) or None
        if not semester_label:
            return jsonify({"status": "error", "message": "لا يمكن تحديد الفصل الحالي"}), 400

        instructor_id = session.get("instructor_id")
        if not instructor_id:
            return jsonify({"status": "error", "message": "لا يوجد ربط بين حسابك وعضو هيئة تدريس"}), 403

        gd_cols = {c.lower() for c in fetch_table_columns(conn, "grade_drafts")}

        draft_phase = (data.get("draft_phase") or "").strip().lower()
        if not draft_phase:
            draft_phase = "partial" if teaching_group_id else "combined"
        if draft_phase not in ("partial", "final", "combined"):
            return jsonify({"status": "error", "message": "draft_phase غير صالح"}), 400

        # مسودة مفتوحة واحدة لكل مجموعة (أو لكل مقرر بلا مجموعة) — لا حظر عالمي لكل الفصل
        open_scope_sql = ""
        open_params: list = [int(instructor_id), semester_label]
        if teaching_group_id and "teaching_group_id" in gd_cols:
            open_scope_sql = " AND COALESCE(teaching_group_id, 0) = ?"
            open_params.append(int(teaching_group_id))
        else:
            open_scope_sql = " AND course_name = ?"
            open_params.append(course_name)
            if "teaching_group_id" in gd_cols:
                open_scope_sql += " AND (teaching_group_id IS NULL OR teaching_group_id = 0)"
        if "draft_phase" in gd_cols:
            open_scope_sql += " AND COALESCE(draft_phase, 'combined') = ?"
            open_params.append(draft_phase)
        row_open = cur.execute(
            f"""
            SELECT id FROM grade_drafts
            WHERE instructor_id = ?
              AND semester = ?
              AND status IN ('Draft','Submitted')
              {open_scope_sql}
            LIMIT 1
            """,
            tuple(open_params),
        ).fetchone()
        if row_open:
            return jsonify({
                "status": "error",
                "message": "لديك مسودة مفتوحة بالفعل لهذه المجموعة/المقرر",
                "draft_id": int(row_open["id"] if hasattr(row_open, "keys") else row_open[0]),
            }), 400

        if teaching_group_id and draft_phase in ("partial", "final"):
            from backend.services import course_delivery as cd

            cd.ensure_course_delivery_schema(conn)
            from backend.services import teaching_groups as tg

            tg_row = tg.get_teaching_group(conn, int(teaching_group_id))
            dept_id = int(tg_row.get("department_id") or 0) if tg_row else None
            gate = cd.grade_draft_gate_status(
                conn,
                teaching_group_id=int(teaching_group_id),
                semester=semester_label,
                course_name=course_name,
                department_id=dept_id,
                phase=draft_phase,
            )
            if not gate.get("unlocked"):
                return jsonify({
                    "status": "error",
                    "message": gate.get("reason") or "بوابة مسودة الدرجات مغلقة",
                    "gate": gate,
                }), 423

        phase_filter = ""
        phase_params: list = []
        if "draft_phase" in gd_cols and draft_phase in ("partial", "final"):
            phase_filter = " AND COALESCE(draft_phase, 'combined') = ?"
            phase_params = [draft_phase]
        tg_filter = ""
        tg_params: list = []
        if "teaching_group_id" in gd_cols:
            if teaching_group_id:
                tg_filter = " AND COALESCE(teaching_group_id, 0) = ?"
                tg_params = [int(teaching_group_id)]
            else:
                tg_filter = " AND (teaching_group_id IS NULL OR teaching_group_id = 0)"

        row_same_course = cur.execute(
            f"""
            SELECT id, status, COALESCE(section_id,0) AS section_id
            FROM grade_drafts
            WHERE instructor_id = ?
              AND semester = ?
              AND course_name = ?
              {tg_filter}
              {phase_filter}
            LIMIT 1
            """,
            (int(instructor_id), semester_label, course_name, *tg_params, *phase_params),
        ).fetchone()
        if row_same_course:
            existing_id = int(row_same_course["id"] if hasattr(row_same_course, "keys") else row_same_course[0])
            existing_status = str((row_same_course["status"] if hasattr(row_same_course, "keys") else row_same_course[1]) or "").strip()
            existing_section = int(row_same_course["section_id"] if hasattr(row_same_course, "keys") else (row_same_course[2] or 0))
            if existing_status == "Approved" and draft_phase != "final":
                return jsonify({
                    "status": "error",
                    "message": "توجد مسودة معتمدة لهذا المقرر في الفصل الحالي ولا يمكن إنشاء مسودة جديدة له",
                    "draft_id": existing_id,
                    "existing_status": existing_status,
                    "section_id": existing_section or None,
                }), 400
            if existing_status == "Approved" and draft_phase == "final":
                return jsonify({
                    "status": "error",
                    "message": "مسودة النهائي معتمدة مسبقاً",
                    "draft_id": existing_id,
                }), 400
            existing_tgid = None
            if "teaching_group_id" in gd_cols:
                row_tg = cur.execute(
                    "SELECT teaching_group_id FROM grade_drafts WHERE id = ? LIMIT 1",
                    (existing_id,),
                ).fetchone()
                if row_tg and row_tg[0]:
                    existing_tgid = int(row_tg[0])
            return jsonify({
                "status": "ok",
                "draft_id": existing_id,
                "grading_mode": _course_grading_mode(conn, course_name),
                "section_id": existing_section or section_id,
                "teaching_group_id": existing_tgid or teaching_group_id,
                "existing": True,
                "existing_status": existing_status,
            }), 200

        grading_mode = _course_grading_mode(conn, course_name)
        now = _now_iso_z()
        has_dp = "draft_phase" in gd_cols
        if teaching_group_id and "teaching_group_id" in gd_cols:
            if has_dp:
                insert_cols = (
                    "semester, course_name, section_id, teaching_group_id, instructor_id, "
                    "grading_mode, draft_phase, status, created_at, updated_at"
                )
                insert_vals = "?,?,?,?,?,?,?, 'Draft', ?, ?"
                insert_params = (
                    semester_label,
                    course_name,
                    section_id,
                    int(teaching_group_id),
                    int(instructor_id),
                    grading_mode,
                    draft_phase,
                    now,
                    now,
                )
            else:
                insert_cols = (
                    "semester, course_name, section_id, teaching_group_id, instructor_id, "
                    "grading_mode, status, created_at, updated_at"
                )
                insert_vals = "?,?,?,?,?,?, 'Draft', ?, ?"
                insert_params = (
                    semester_label,
                    course_name,
                    section_id,
                    int(teaching_group_id),
                    int(instructor_id),
                    grading_mode,
                    now,
                    now,
                )
        else:
            if has_dp:
                insert_cols = (
                    "semester, course_name, section_id, instructor_id, grading_mode, draft_phase, "
                    "status, created_at, updated_at"
                )
                insert_vals = "?,?,?,?,?,?, 'Draft', ?, ?"
                insert_params = (
                    semester_label,
                    course_name,
                    section_id,
                    int(instructor_id),
                    grading_mode,
                    draft_phase,
                    now,
                    now,
                )
            else:
                insert_cols = (
                    "semester, course_name, section_id, instructor_id, grading_mode, status, created_at, updated_at"
                )
                insert_vals = "?,?,?,?,?, 'Draft', ?, ?"
                insert_params = (
                    semester_label,
                    course_name,
                    section_id,
                    int(instructor_id),
                    grading_mode,
                    now,
                    now,
                )
        if is_postgresql():
            row_new = cur.execute(
                f"""
                INSERT INTO grade_drafts ({insert_cols})
                VALUES ({insert_vals})
                RETURNING id
                """,
                insert_params,
            ).fetchone()
            draft_id = int(row_new[0]) if row_new else 0
        else:
            cur.execute(
                f"""
                INSERT INTO grade_drafts ({insert_cols})
                VALUES ({insert_vals})
                """,
                insert_params,
            )
            draft_id = int(cur.lastrowid or 0)
        conn.commit()

    return jsonify({
        "status": "ok",
        "draft_id": int(draft_id),
        "grading_mode": grading_mode,
        "section_id": section_id,
        "teaching_group_id": teaching_group_id,
        "draft_phase": draft_phase,
    }), 200


@grades_bp.route("/drafts/<int:draft_id>", methods=["GET"])
@role_required("instructor", "head_of_department", "admin_main", "admin", "system_admin", "college_dean", "academic_vice_dean")
def get_grade_draft(draft_id: int):
    with get_connection() as conn:
        cur = conn.cursor()
        d = cur.execute(
            "SELECT * FROM grade_drafts WHERE id = ?",
            (int(draft_id),),
        ).fetchone()
        if not d:
            return jsonify({"status": "error", "message": "draft not found"}), 404

        # Scope: instructor (non-supervisor) sees own drafts only;
        # HoD/dean/admin: نفس حارس اعتماد المقرر (يتجاوز للكلية؛ يرفض خارج قسم HOD).
        role = (session.get("user_role") or "").strip()
        if role == "instructor" and not _is_supervisor_role():
            if not _instructor_can_access_draft(conn, d):
                return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
        else:
            drow = dict(d) if hasattr(d, "keys") else {}
            try:
                assert_hod_for_course_operation(
                    conn,
                    _current_user_name(),
                    str(drow.get("course_name") or ""),
                    teaching_group_id=drow.get("teaching_group_id"),
                    section_id=drow.get("section_id"),
                    semester=str(drow.get("semester") or ""),
                )
            except PermissionError:
                return jsonify({"status": "error", "message": "FORBIDDEN_DEPARTMENT_SCOPE"}), 403

        items = cur.execute(
            """
            SELECT student_id, coursework, midterm, final_exam, absent_midterm, absent_final_exam,
                   partial, final, total, computed_total, updated_at
            FROM grade_draft_items
            WHERE draft_id = ?
            ORDER BY student_id
            """,
            (int(draft_id),),
        ).fetchall()
        out_items = [dict(r) for r in items] if items else []
        can_delete = bool(_can_delete_grade_draft(conn, d))
        assessment_profile = _course_assessment_profile(conn, (d["course_name"] or "").strip())

        draft_dict = dict(d)
        draft_dict["can_delete"] = can_delete
        draft_dict["assessment_profile"] = assessment_profile
        _enrich_drafts_with_group_labels(conn, [draft_dict])
    return jsonify({"status": "ok", "draft": draft_dict, "items": out_items}), 200


@grades_bp.route("/drafts/<int:draft_id>", methods=["DELETE"])
@role_required(*_GRADE_DRAFT_SELF_SERVICE_ROLES)
def delete_grade_draft(draft_id: int):
    """حذف مسودة درجات وفق صلاحيات محددة (للتجارب قبل الاعتماد)."""
    with get_connection() as conn:
        cur = conn.cursor()
        d = cur.execute("SELECT * FROM grade_drafts WHERE id = ?", (int(draft_id),)).fetchone()
        if not d:
            return jsonify({"status": "error", "message": "draft not found"}), 404
        if not _can_delete_grade_draft(conn, d):
            return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
        cur.execute("DELETE FROM grade_draft_items WHERE draft_id = ?", (int(draft_id),))
        cur.execute("DELETE FROM grade_drafts WHERE id = ?", (int(draft_id),))
        conn.commit()
    return jsonify({"status": "ok", "deleted": True, "draft_id": int(draft_id)}), 200


@grades_bp.route("/drafts/<int:draft_id>/items", methods=["POST"])
@role_required(*_GRADE_DRAFT_SELF_SERVICE_ROLES)
def save_grade_draft_items(draft_id: int):
    if _is_supervisor_role():
        return jsonify({"status": "error", "message": "FORBIDDEN"}), 403

    data = request.get_json(force=True) or {}
    items = data.get("items") or []
    if not isinstance(items, list):
        return jsonify({"status": "error", "message": "items must be list"}), 400

    with get_connection() as conn:
        cur = conn.cursor()
        d = cur.execute(
            "SELECT * FROM grade_drafts WHERE id = ?",
            (int(draft_id),),
        ).fetchone()
        if not d:
            return jsonify({"status": "error", "message": "draft not found"}), 404
        if not _instructor_can_access_draft(conn, d):
            return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
        if _is_faculty_cycle_locked(conn) or _is_faculty_cycle_locked(conn, (d["semester"] or "").strip()):
            return jsonify({"status": "error", "message": "تم إغلاق دورة أعضاء هيئة التدريس لهذا الفصل"}), 423
        if (d["status"] or "") not in ("Draft", "Rejected"):
            return jsonify({"status": "error", "message": "لا يمكن تعديل مسودة ليست Draft/Rejected"}), 400

        drow = dict(d) if hasattr(d, "keys") else {}
        draft_phase = str(drow.get("draft_phase") or "combined").strip().lower()
        has_tg = bool(drow.get("teaching_group_id"))
        draft_tgid = int(drow.get("teaching_group_id") or 0)
        allowed_sids: set[str] | None = None
        if draft_tgid > 0:
            reg_cols = {c.lower() for c in fetch_table_columns(conn, "registrations")}
            if "teaching_group_id" in reg_cols:
                rows_ok = cur.execute(
                    """
                    SELECT student_id FROM registrations
                    WHERE teaching_group_id = ?
                      AND lower(trim(course_name)) = lower(trim(?))
                    """,
                    (draft_tgid, (drow.get("course_name") or d["course_name"] or "").strip()),
                ).fetchall()
                allowed_sids = {
                    str((r["student_id"] if hasattr(r, "keys") else r[0]) or "").strip()
                    for r in (rows_ok or [])
                    if str((r["student_id"] if hasattr(r, "keys") else r[0]) or "").strip()
                }
        ap = _course_assessment_profile(conn, (d["course_name"] or "").strip())
        weights = ap.get("weights") or {}
        cw_cap = float(weights.get("coursework") or 10)
        md_cap = float(weights.get("midterm") or 30)
        fe_cap = float(weights.get("final_exam") or 60)

        now = _now_iso_z()

        saved = 0
        skipped_not_in_group = 0
        for it in items:
            sid = str((it or {}).get("student_id") or "").strip()
            if not sid:
                continue
            if allowed_sids is not None and sid not in allowed_sids:
                skipped_not_in_group += 1
                continue
            coursework = it.get("coursework", None)
            midterm = it.get("midterm", None)
            final_exam = it.get("final_exam", None)
            absent_midterm = 1 if bool(it.get("absent_midterm", False)) else 0
            absent_final_exam = 1 if bool(it.get("absent_final_exam", False)) else 0
            partial = it.get("partial", None)  # دعم قديم
            final = it.get("final", None)      # دعم قديم
            total = it.get("total", None)      # دعم قديم

            # الطالب الغائب في الاختبار تُقيّد درجته بصفر تلقائياً.
            if absent_midterm:
                midterm = 0
            if absent_final_exam:
                final_exam = 0

            if draft_phase == "partial":
                final_exam = None
                absent_final_exam = 0
                partial = final = total = None
            elif draft_phase == "final":
                partial = final = total = None
                carried_cw, carried_md, carried_abs_md = _load_carried_partial_grades(
                    cur, dict(d), sid
                )
                coursework = carried_cw
                midterm = carried_md
                absent_midterm = carried_abs_md
                if absent_midterm:
                    midterm = 0

            cw_max = cw_cap if draft_phase in ("partial", "final", "combined") else 100.0
            md_max = md_cap if draft_phase in ("partial", "final", "combined") else 100.0
            fe_max = fe_cap if draft_phase in ("final", "combined") else 100.0
            if draft_phase == "combined" and not has_tg:
                cw_max, md_max, fe_max = LEGACY_COMBINED_CW_MAX, LEGACY_COMBINED_MD_MAX, LEGACY_COMBINED_FE_MAX
            if draft_phase == "partial":
                fe_max = 0.0
                if final_exam not in (None, ""):
                    final_exam = None

            ok, cv = _validate_component_value("درجة الأعمال", coursework, cw_max if cw_max > 0 else 100.0)
            if not ok:
                return jsonify({"status": "error", "message": f"{sid}: {cv}"}), 400
            ok, mv = _validate_component_value("درجة الجزئي", midterm, md_max if md_max > 0 else 100.0)
            if not ok:
                return jsonify({"status": "error", "message": f"{sid}: {mv}"}), 400
            ok, fv2 = _validate_component_value("درجة النهائي", final_exam, fe_max if fe_max > 0 else 100.0)
            if not ok:
                return jsonify({"status": "error", "message": f"{sid}: {fv2}"}), 400
            ok, pv = validate_grade_value(partial)
            if not ok:
                return jsonify({"status": "error", "message": f"partial invalid for {sid}: {pv}"}), 400
            ok, fv = validate_grade_value(final)
            if not ok:
                return jsonify({"status": "error", "message": f"final invalid for {sid}: {fv}"}), 400
            ok, tv = validate_grade_value(total)
            if not ok:
                return jsonify({"status": "error", "message": f"total invalid for {sid}: {tv}"}), 400

            computed = _compute_total_for_phase(
                draft_phase, cv, mv, fv2, pv, fv, tv
            )
            ok, computed_checked = validate_grade_value(computed)
            if not ok:
                return jsonify({"status": "error", "message": f"المجموع غير صالح للطالب {sid}"}), 400
            # upsert
            cur.execute(
                """
                INSERT INTO grade_draft_items
                    (draft_id, student_id, coursework, midterm, final_exam, absent_midterm, absent_final_exam, partial, final, total, computed_total, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(draft_id, student_id) DO UPDATE SET
                  coursework=excluded.coursework,
                  midterm=excluded.midterm,
                  final_exam=excluded.final_exam,
                  absent_midterm=excluded.absent_midterm,
                  absent_final_exam=excluded.absent_final_exam,
                  partial=excluded.partial,
                  final=excluded.final,
                  total=excluded.total,
                  computed_total=excluded.computed_total,
                  updated_at=excluded.updated_at
                """,
                (int(draft_id), sid, cv, mv, fv2, absent_midterm, absent_final_exam, pv, fv, tv, computed_checked, now),
            )
            saved += 1

        cur.execute("UPDATE grade_drafts SET updated_at = ? WHERE id = ?", (now, int(draft_id)))
        conn.commit()

    payload = {"status": "ok", "saved": int(saved)}
    if skipped_not_in_group:
        payload["skipped_not_in_group"] = int(skipped_not_in_group)
    return jsonify(payload), 200


@grades_bp.route("/drafts/<int:draft_id>/submit", methods=["POST"])
@role_required(*_GRADE_DRAFT_SELF_SERVICE_ROLES)
def submit_grade_draft(draft_id: int):
    if _is_supervisor_role():
        return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
    with get_connection() as conn:
        cur = conn.cursor()
        d = cur.execute("SELECT * FROM grade_drafts WHERE id = ?", (int(draft_id),)).fetchone()
        if not d:
            return jsonify({"status": "error", "message": "draft not found"}), 404
        if not _instructor_can_access_draft(conn, d):
            return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
        if _is_faculty_cycle_locked(conn) or _is_faculty_cycle_locked(conn, (d["semester"] or "").strip()):
            return jsonify({"status": "error", "message": "تم إغلاق دورة أعضاء هيئة التدريس لهذا الفصل"}), 423
        if (d["status"] or "") not in ("Draft", "Rejected"):
            return jsonify({"status": "error", "message": "لا يمكن الإرسال إلا من Draft/Rejected"}), 400
        now = _now_iso_z()
        cur.execute(
            "UPDATE grade_drafts SET status='Submitted', submitted_at=?, updated_at=? WHERE id=?",
            (now, now, int(draft_id)),
        )
        drow = dict(d)
        conn.commit()
        from backend.services.course_workflow import department_id_for_course, notify_grade_draft_submitted

        notify_grade_draft_submitted(
            conn,
            course_name=str(drow.get("course_name") or ""),
            draft_phase=str(drow.get("draft_phase") or "combined"),
            department_id=department_id_for_course(
                conn,
                str(drow.get("course_name") or ""),
                teaching_group_id=drow.get("teaching_group_id"),
                section_id=drow.get("section_id"),
                semester=str(drow.get("semester") or ""),
            ),
            draft_id=int(draft_id),
        )
    return jsonify({"status": "ok"}), 200


@grades_bp.route("/drafts/<int:draft_id>/approve", methods=["POST"])
@role_required("admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def approve_grade_draft(draft_id: int):
    """
    اعتماد المسودة ونشرها في جدول grades.
    """
    actor = _current_user_name() or "system"
    now = _now_iso_z()
    with get_connection() as conn:
        cur = conn.cursor()
        d = cur.execute("SELECT * FROM grade_drafts WHERE id = ?", (int(draft_id),)).fetchone()
        if not d:
            return jsonify({"status": "error", "message": "draft not found"}), 404
        if (d["status"] or "") not in ("Submitted",):
            return jsonify({"status": "error", "message": "لا يمكن الاعتماد إلا لمسودة Submitted"}), 400
        drow = dict(d)
        try:
            assert_hod_for_course_operation(
                conn,
                actor,
                str(drow.get("course_name") or ""),
                teaching_group_id=drow.get("teaching_group_id"),
                section_id=drow.get("section_id"),
                semester=str(drow.get("semester") or ""),
            )
        except PermissionError:
            return jsonify({"status": "error", "message": "FORBIDDEN_DEPARTMENT_SCOPE"}), 403

        semester = d["semester"]
        course_name = d["course_name"]
        draft_phase = str(dict(d).get("draft_phase") or "combined").strip().lower()
        published = 0

        if draft_phase == "partial":
            from backend.services.course_delivery import sync_partial_grades_to_final

            final_id = sync_partial_grades_to_final(conn, partial_draft_id=int(draft_id))
            cur.execute(
                "UPDATE grade_drafts SET status='Approved', approved_at=?, approved_by=?, updated_at=? WHERE id=?",
                (now, actor, now, int(draft_id)),
            )
            conn.commit()
            from backend.services.course_workflow import notify_grade_draft_reviewed

            notify_grade_draft_reviewed(
                conn,
                course_name=str(course_name or ""),
                draft_phase=draft_phase,
                approved=True,
                instructor_id=int(drow.get("instructor_id") or 0),
            )
            return jsonify({
                "status": "ok",
                "published": 0,
                "draft_phase": "partial",
                "final_draft_id": final_id,
                "message": "تم اعتماد الجزئي ونسخ الدرجات إلى مسودة النهائي",
            }), 200

        # نهائي/مجمّع: اعتماد داخلي لرئيس القسم فقط — النشر للطالب عبر حزمة العميد
        user_role = (session.get("user_role") or "").strip().lower()
        if user_role == "head_of_department":
            from backend.services.grade_publication import hod_approve_final_draft

            result = hod_approve_final_draft(conn, int(draft_id), actor=actor)
            if not result.get("ok"):
                return jsonify({"status": "error", "message": result.get("message")}), int(
                    result.get("code") or 400
                )
            from backend.services.course_workflow import notify_grade_draft_reviewed

            notify_grade_draft_reviewed(
                conn,
                course_name=str(course_name or ""),
                draft_phase=draft_phase,
                approved=True,
                instructor_id=int(drow.get("instructor_id") or 0),
            )
            return jsonify({
                "status": "ok",
                "published": 0,
                "hod_approved": True,
                "draft_phase": draft_phase,
                "message": "تم اعتماد النهائي داخلياً — يُرسل ضمن حزمة القسم للعميد",
            }), 200

        return jsonify({
            "status": "error",
            "message": "النشر النهائي يتم عبر حزمة القسم من لوحة عميد الكلية",
        }), 403


@grades_bp.route("/drafts/<int:draft_id>/reject", methods=["POST"])
@role_required("admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def reject_grade_draft(draft_id: int):
    """إرجاع المسودة للأستاذ لتصحيحها (تغيير الحالة إلى Rejected مع ملاحظة)."""
    data = request.get_json(force=True) or {}
    note = (data.get("note") or "").strip()
    actor = _current_user_name() or "system"
    now = _now_iso_z()
    with get_connection() as conn:
        cur = conn.cursor()
        d = cur.execute("SELECT * FROM grade_drafts WHERE id = ?", (int(draft_id),)).fetchone()
        if not d:
            return jsonify({"status": "error", "message": "draft not found"}), 404
        if (d["status"] or "") not in ("Submitted",):
            return jsonify({"status": "error", "message": "لا يمكن الإرجاع إلا لمسودة Submitted"}), 400
        drow = dict(d)
        try:
            assert_hod_for_course_operation(
                conn,
                actor,
                str(drow.get("course_name") or ""),
                teaching_group_id=drow.get("teaching_group_id"),
                section_id=drow.get("section_id"),
                semester=str(drow.get("semester") or ""),
            )
        except PermissionError:
            return jsonify({"status": "error", "message": "FORBIDDEN_DEPARTMENT_SCOPE"}), 403
        new_note = note or f"Returned by {actor}"
        cur.execute(
            "UPDATE grade_drafts SET status='Rejected', note=?, updated_at=? WHERE id=?",
            (new_note, now, int(draft_id)),
        )
        conn.commit()
        from backend.services.course_workflow import notify_grade_draft_reviewed

        notify_grade_draft_reviewed(
            conn,
            course_name=str(drow.get("course_name") or ""),
            draft_phase=str(drow.get("draft_phase") or "combined"),
            approved=False,
            instructor_id=int(drow.get("instructor_id") or 0),
        )
    return jsonify({"status": "ok", "draft_id": int(draft_id), "returned": True}), 200


@grades_bp.route("/drafts/<int:draft_id>/correction_request", methods=["POST"])
@role_required(*_GRADE_DRAFT_SELF_SERVICE_ROLES)
def request_grade_draft_correction(draft_id: int):
    """
    طلب تصحيح رسمي بعد الاعتماد:
    - يُسمح للأستاذ (غير مشرف) لمسودته المعتمدة فقط.
    - يُسجّل كطلب pending بانتظار قرار رئيس القسم/الإدارة.
    """
    if _is_supervisor_role():
        return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
    data = request.get_json(force=True) or {}
    reason = (data.get("reason") or "").strip()
    if len(reason) < 5:
        return jsonify({"status": "error", "message": "يرجى إدخال سبب واضح لا يقل عن 5 أحرف"}), 400
    actor = _current_user_name() or "system"
    now = _now_iso_z()
    with get_connection() as conn:
        cur = conn.cursor()
        d = cur.execute("SELECT * FROM grade_drafts WHERE id = ?", (int(draft_id),)).fetchone()
        if not d:
            return jsonify({"status": "error", "message": "draft not found"}), 404
        if not _instructor_can_access_draft(conn, d):
            return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
        if str((d["status"] or "")).strip() != "Approved":
            return jsonify({"status": "error", "message": "طلب التصحيح متاح فقط بعد الاعتماد"}), 400
        pending = cur.execute(
            "SELECT id FROM grade_correction_requests WHERE draft_id = ? AND status = 'pending' LIMIT 1",
            (int(draft_id),),
        ).fetchone()
        if pending:
            req_id = int(pending["id"] if hasattr(pending, "keys") else pending[0])
            return jsonify({"status": "ok", "request_id": req_id, "existing": True}), 200
        if is_postgresql():
            row_new = cur.execute(
                """
                INSERT INTO grade_correction_requests
                (semester, draft_id, course_name, section_id, instructor_id, requested_by, reason, status, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,'pending',?,?)
                RETURNING id
                """,
                (
                    (d["semester"] or "").strip(),
                    int(draft_id),
                    (d["course_name"] or "").strip(),
                    d["section_id"],
                    int(d["instructor_id"] or 0),
                    actor,
                    reason,
                    now,
                    now,
                ),
            ).fetchone()
            req_id = int(row_new[0]) if row_new else 0
        else:
            cur.execute(
                """
                INSERT INTO grade_correction_requests
                (semester, draft_id, course_name, section_id, instructor_id, requested_by, reason, status, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,'pending',?,?)
                """,
                (
                    (d["semester"] or "").strip(),
                    int(draft_id),
                    (d["course_name"] or "").strip(),
                    d["section_id"],
                    int(d["instructor_id"] or 0),
                    actor,
                    reason,
                    now,
                    now,
                ),
            )
            req_id = int(cur.lastrowid or 0)
        conn.commit()
    try:
        log_activity(action="grade_correction_request_create", details=f"draft_id={draft_id}, request_id={req_id}")
    except Exception:
        pass
    return jsonify({"status": "ok", "request_id": req_id, "created": True}), 200


@grades_bp.route("/drafts/correction_requests", methods=["GET"])
@role_required("admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def list_grade_correction_requests():
    """طلبات التصحيح الرسمية بعد الاعتماد (للمعتمدين)."""
    status = (request.args.get("status") or "pending").strip().lower()
    allowed_statuses = {"pending", "approved", "rejected", "all"}
    if status not in allowed_statuses:
        status = "pending"
    with get_connection() as conn:
        cur = conn.cursor()
        params = []
        q = """
            SELECT r.id, r.semester, r.draft_id, r.course_name, r.section_id, r.instructor_id,
                   r.requested_by, r.reason, r.status, r.review_note, r.reviewed_by, r.reviewed_at,
                   r.created_at, r.updated_at,
                   COALESCE(i.name, '') AS instructor_name
            FROM grade_correction_requests r
            LEFT JOIN instructors i ON i.id = r.instructor_id
            WHERE 1=1
        """
        if status != "all":
            q += " AND r.status = ?"
            params.append(status)
        q += " ORDER BY CASE WHEN r.status = 'pending' THEN 0 ELSE 1 END, r.created_at DESC"
        rows = cur.execute(q, tuple(params)).fetchall()
        items = [dict(r) for r in (rows or [])]
        items = filter_items_for_course_hod_scope(
            conn,
            _current_user_name(),
            items,
            course_name_key="course_name",
            teaching_group_id_key="teaching_group_id",
            section_id_key="section_id",
            semester_key="semester",
        )
    return jsonify({"status": "ok", "items": items}), 200


@grades_bp.route("/drafts/correction_requests/<int:req_id>/review", methods=["POST"])
@role_required("admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def review_grade_correction_request(req_id: int):
    """
    مراجعة طلب التصحيح:
    - approved: إعادة المسودة المعتمدة إلى Rejected لتعديلها ثم إعادة إرسالها.
    - rejected: إبقاء المسودة المعتمدة كما هي.
    """
    data = request.get_json(force=True) or {}
    new_status = (data.get("status") or "").strip().lower()
    if new_status not in ("approved", "rejected"):
        return jsonify({"status": "error", "message": "status يجب أن يكون approved أو rejected"}), 400
    review_note = (data.get("review_note") or "").strip()
    actor = _current_user_name() or "system"
    now = _now_iso_z()
    with get_connection() as conn:
        cur = conn.cursor()
        req = cur.execute(
            "SELECT * FROM grade_correction_requests WHERE id = ? LIMIT 1",
            (int(req_id),),
        ).fetchone()
        if not req:
            return jsonify({"status": "error", "message": "request not found"}), 404
        if (req["status"] or "") != "pending":
            return jsonify({"status": "error", "message": "تمت مراجعة هذا الطلب مسبقاً"}), 400

        draft_id = int(req["draft_id"] or 0)
        d = cur.execute("SELECT * FROM grade_drafts WHERE id = ? LIMIT 1", (draft_id,)).fetchone()
        if not d:
            return jsonify({"status": "error", "message": "draft not found"}), 404
        drow = dict(d) if hasattr(d, "keys") else {}
        try:
            assert_hod_for_course_operation(
                conn,
                actor,
                str(drow.get("course_name") or req["course_name"] or ""),
                teaching_group_id=drow.get("teaching_group_id"),
                section_id=drow.get("section_id") or req["section_id"],
                semester=str(drow.get("semester") or req["semester"] or ""),
            )
        except PermissionError:
            return jsonify({"status": "error", "message": "FORBIDDEN_DEPARTMENT_SCOPE"}), 403

        cur.execute(
            """
            UPDATE grade_correction_requests
            SET status = ?, review_note = ?, reviewed_by = ?, reviewed_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_status, review_note, actor, now, now, int(req_id)),
        )
        reopened = False
        if new_status == "approved":
            merged_note = (f"[تصحيح بعد الاعتماد] طلب #{req_id} تمت الموافقة عليه"
                           + (f" — {review_note}" if review_note else ""))
            cur.execute(
                "UPDATE grade_drafts SET status='Rejected', note=?, updated_at=? WHERE id=?",
                (merged_note, now, draft_id),
            )
            reopened = True
        conn.commit()
    try:
        log_activity(action="grade_correction_request_review", details=f"request_id={req_id}, status={new_status}")
    except Exception:
        pass
    return jsonify({"status": "ok", "request_id": int(req_id), "reviewed": True, "reopened": reopened}), 200


@grades_bp.route("/special_cases", methods=["GET"])
@login_required
def list_grade_special_cases():
    role = (session.get("user_role") or "").strip()
    if role not in (
        "instructor",
        "admin",
        "admin_main",
        "system_admin",
        "college_dean",
        "academic_vice_dean",
        "head_of_department",
    ):
        return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
    section_id = request.args.get("section_id", type=int)
    status = (request.args.get("status") or "").strip().lower()
    with get_connection() as conn:
        cur = conn.cursor()
        params = []
        q = """
            SELECT id, semester, section_id, course_name, instructor_id, student_id, case_type, reason,
                   status, created_at, created_by, reviewed_at, reviewed_by, review_note
            FROM grade_special_cases
            WHERE 1=1
        """
        instructor_only = (request.args.get("instructor_only") or "").strip().lower() in ("1", "true", "yes")
        if role == "instructor" and not _is_supervisor_role():
            params.append(int(session.get("instructor_id") or 0))
            q += " AND instructor_id = ?"
        elif (
            instructor_only
            and role in ("head_of_department", "admin_main", "admin", "system_admin")
            and session.get("instructor_id")
        ):
            params.append(int(session.get("instructor_id") or 0))
            q += " AND instructor_id = ?"
        if section_id:
            params.append(int(section_id))
            q += " AND section_id = ?"
        if status in ("submitted", "approved", "rejected"):
            params.append(status)
            q += " AND status = ?"
        q += " ORDER BY id DESC"
        rows = cur.execute(q, tuple(params)).fetchall()
        items = [dict(r) for r in (rows or [])]
        if role == "head_of_department":
            items = filter_items_for_course_hod_scope(
                conn,
                _current_user_name(),
                items,
                course_name_key="course_name",
                section_id_key="section_id",
                semester_key="semester",
            )
    return jsonify({"status": "ok", "items": items}), 200


@grades_bp.route("/special_cases", methods=["POST"])
@role_required(*_GRADE_DRAFT_SELF_SERVICE_ROLES)
def create_grade_special_case():
    if _is_supervisor_role():
        return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
    data = request.get_json(force=True) or {}
    course_name = (data.get("course_name") or "").strip()
    student_id = (data.get("student_id") or "").strip()
    reason = (data.get("reason") or "").strip()
    case_type = (data.get("case_type") or "").strip().lower()
    section_id_raw = data.get("section_id")
    if not course_name or not student_id or not reason:
        return jsonify({"status": "error", "message": "course_name/student_id/reason مطلوبة"}), 400
    if case_type not in ("postponed", "deprivation", "cheating"):
        return jsonify({"status": "error", "message": "case_type غير صالح"}), 400
    try:
        section_id = int(section_id_raw)
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "section_id غير صالح"}), 400

    with get_connection() as conn:
        cur = conn.cursor()
        semester = _current_semester_label(conn)
        if _is_faculty_cycle_locked(conn):
            return jsonify({"status": "error", "message": "تم إغلاق دورة أعضاء هيئة التدريس لهذا الفصل"}), 423
        section_row = _resolve_assigned_section_for_course(conn, course_name, section_id)
        if not section_row:
            return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
        # الطالب يجب أن يكون مسجلاً في نفس الشعبة.
        row = cur.execute(
            f"""
            SELECT 1
            FROM registrations r
            JOIN schedule s ON s.course_name = r.course_name
            WHERE r.student_id = ? AND r.course_name = ? AND s.{SCHEDULE_PK_COL} = ?
            LIMIT 1
            """,
            (student_id, course_name, int(section_id)),
        ).fetchone()
        if not row:
            return jsonify({"status": "error", "message": "الطالب غير مسجل في هذه الشعبة"}), 400
        actor = _current_user_name() or "system"
        now = _now_iso_z()
        if is_postgresql():
            row_new = cur.execute(
                """
                INSERT INTO grade_special_cases
                    (semester, section_id, course_name, instructor_id, student_id, case_type, reason, status, created_at, created_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'submitted', ?, ?)
                RETURNING id
                """,
                (
                    semester,
                    int(section_id),
                    course_name,
                    int(session.get("instructor_id") or 0),
                    student_id,
                    case_type,
                    reason,
                    now,
                    actor,
                ),
            ).fetchone()
            case_id = int(row_new[0]) if row_new else 0
        else:
            cur.execute(
                """
                INSERT INTO grade_special_cases
                    (semester, section_id, course_name, instructor_id, student_id, case_type, reason, status, created_at, created_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'submitted', ?, ?)
                """,
                (
                    semester,
                    int(section_id),
                    course_name,
                    int(session.get("instructor_id") or 0),
                    student_id,
                    case_type,
                    reason,
                    now,
                    actor,
                ),
            )
            case_id = int(cur.lastrowid or 0)
        conn.commit()
    return jsonify({"status": "ok", "case_id": case_id}), 200


@grades_bp.route("/special_cases/<int:case_id>/review", methods=["POST"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def review_grade_special_case(case_id: int):
    data = request.get_json(force=True) or {}
    status = (data.get("status") or "").strip().lower()
    review_note = (data.get("review_note") or "").strip()
    if status not in ("approved", "rejected"):
        return jsonify({"status": "error", "message": "status يجب أن يكون approved أو rejected"}), 400
    actor = _current_user_name() or "system"
    now = _now_iso_z()
    with get_connection() as conn:
        cur = conn.cursor()
        row = cur.execute(
            "SELECT id, course_name, section_id, semester FROM grade_special_cases WHERE id = ? LIMIT 1",
            (int(case_id),),
        ).fetchone()
        if not row:
            return jsonify({"status": "error", "message": "case not found"}), 404
        crow = dict(row) if hasattr(row, "keys") else {
            "id": row[0], "course_name": row[1], "section_id": row[2], "semester": row[3]
        }
        try:
            assert_hod_for_course_operation(
                conn,
                actor,
                str(crow.get("course_name") or ""),
                section_id=crow.get("section_id"),
                semester=str(crow.get("semester") or ""),
            )
        except PermissionError:
            return jsonify({"status": "error", "message": "FORBIDDEN_DEPARTMENT_SCOPE"}), 403
        cur.execute(
            """
            UPDATE grade_special_cases
            SET status = ?, review_note = ?, reviewed_at = ?, reviewed_by = ?
            WHERE id = ?
            """,
            (status, review_note, now, actor, int(case_id)),
        )
        conn.commit()
    return jsonify({"status": "ok", "case_id": int(case_id), "reviewed_status": status}), 200


def validate_grade_value(g):
    if g is None:
        return True, None
    try:
        v = float(g)
    except (TypeError, ValueError):
        return False, "grade must be numeric or null"
    if v < 0 or v > 100:
        return False, "grade must be between 0 and 100"
    return True, v


def apply_grades_batch(
    conn,
    sid: str,
    semester: str,
    grades: list,
    changed_by: str,
    *,
    is_equated: bool = False,
    transfer: dict | None = None,
) -> int:
    """
    تطبيق قائمة درجات على جدول grades مع تدقيق grade_audit.
    يُستخدم من الحفظ المباشر واعتماد طلبات المشرف.
    يُرجع عدد الصفوف المُعالجة.
    إن is_equated=True تُوسم المقررات كمعادلة ويُحدَّث مصدر انتقال الطالب عند توفره.
    """
    cur = conn.cursor()
    cols = fetch_table_columns(conn, "grades")
    has_equated = "is_equated" in cols
    equated_flag = 1 if is_equated else None  # None = لا تغيّر العلم إن لم يُطلب وسم معادلة
    dept_ctx = _transcript_department_context(conn, sid, semester)
    count = 0
    for g in grades or []:
        course = (g.get("course_name") or "").strip()
        course_code_in = (g.get("course_code") or "").strip()
        resolved = _resolve_catalog_course(
            cur,
            course_name=course,
            course_code=course_code_in,
            department_id=dept_ctx,
            conn=conn,
        )
        course = resolved["course_name"]
        new_grade_raw = g.get("grade", None)
        ok, val_or_msg = validate_grade_value(new_grade_raw)
        if not ok:
            raise ValueError(f"القيمة للمقرر {course} غير صحيحة: {val_or_msg}")
        new_grade = val_or_msg

        # وسم المقرر من الحمولة إن وُجد، وإلا من مستوى الفصل
        row_equated = g.get("is_equated", None)
        if row_equated is None:
            set_equated = equated_flag
        else:
            set_equated = 1 if row_equated in (True, 1, "1", "true") else 0

        old = cur.execute(
            "SELECT grade FROM grades WHERE student_id = ? AND semester = ? AND course_name = ?",
            (sid, semester, course),
        ).fetchone()
        old_grade = old[0] if old else None

        try:
            cur.execute(
                "INSERT INTO grade_audit (student_id, semester, course_name, old_grade, new_grade, changed_by, ts) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    sid,
                    semester,
                    course,
                    old_grade,
                    (float(new_grade) if new_grade is not None else None),
                    changed_by,
                    datetime.datetime.utcnow().isoformat(),
                ),
            )
        except Exception:
            # بيئات اختبار قديمة بلا جدول grade_audit
            pass

        gval = float(new_grade) if new_grade is not None else None
        uunits = int(resolved["units"] or 0)
        ccd = resolved["course_code"]
        now_ts = datetime.datetime.utcnow().isoformat()
        if has_equated and set_equated is not None:
            cur.execute(
                """
                UPDATE grades SET course_code = ?, units = ?, grade = ?, is_equated = ?, updated_at = ?
                WHERE student_id = ? AND semester = ? AND course_name = ?
                """,
                (ccd, uunits, gval, int(set_equated), now_ts, sid, semester, course),
            )
        else:
            cur.execute(
                """
                UPDATE grades SET course_code = ?, units = ?, grade = ?, updated_at = ?
                WHERE student_id = ? AND semester = ? AND course_name = ?
                """,
                (ccd, uunits, gval, now_ts, sid, semester, course),
            )
        rc = getattr(cur, "rowcount", -1) or 0
        if rc == 0:
            if has_equated:
                cur.execute(
                    """
                    INSERT INTO grades (student_id, semester, course_name, course_code, units, grade, is_equated, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (sid, semester, course, ccd, uunits, gval, int(set_equated or 0), now_ts),
                )
            else:
                cur.execute(
                    """
                    INSERT INTO grades (student_id, semester, course_name, course_code, units, grade, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (sid, semester, course, ccd, uunits, gval, now_ts),
                )
        count += 1

    if is_equated and transfer:
        _apply_student_transfer_meta(conn, sid, transfer)
    return count


def _apply_student_transfer_meta(conn, student_id: str, transfer: dict) -> None:
    """تحديث وسم انتقال الطالب (داخلي/خارجي) عند حفظ فصل معادلة."""
    cols = fetch_table_columns(conn, "students")
    if "transfer_kind" not in cols:
        return
    kind = str((transfer or {}).get("kind") or "").strip().lower()
    if kind not in ("internal", "external"):
        return
    label = str((transfer or {}).get("label") or "").strip()
    dept_id = transfer.get("department_id")
    dep_i = None
    try:
        if dept_id not in (None, ""):
            dep_i = int(dept_id)
    except (TypeError, ValueError):
        dep_i = None
    if kind == "internal" and dep_i is not None and not label:
        row = conn.cursor().execute(
            "SELECT COALESCE(name_ar, code, '') FROM departments WHERE id = ? LIMIT 1",
            (dep_i,),
        ).fetchone()
        if row:
            label = (row[0] or "").strip()
    if kind == "external" and not label:
        raise ValueError("حدّد الجهة المنتقل منها (معادلة خارجية)")
    if kind == "internal" and dep_i is None:
        raise ValueError("اختر القسم المنتقل منه (معادلة داخلية)")
    sets = ["transfer_kind = ?", "transfer_from_label = ?"]
    params: list = [kind, label]
    if "transfer_from_department_id" in cols:
        sets.append("transfer_from_department_id = ?")
        params.append(dep_i if kind == "internal" else None)
    if "updated_at" in cols:
        sets.append("updated_at = ?")
        params.append(datetime.datetime.utcnow().isoformat())
    params.append(student_id)
    conn.cursor().execute(
        f"UPDATE students SET {', '.join(sets)} WHERE student_id = ?",
        tuple(params),
    )


def _student_transfer_payload(conn, student_id: str) -> dict:
    cols = fetch_table_columns(conn, "students")
    if "transfer_kind" not in cols:
        return {"kind": "", "department_id": None, "label": "", "badge": ""}
    sel = "SELECT COALESCE(transfer_kind,'') AS transfer_kind"
    if "transfer_from_department_id" in cols:
        sel += ", transfer_from_department_id"
    if "transfer_from_label" in cols:
        sel += ", COALESCE(transfer_from_label,'') AS transfer_from_label"
    sel += " FROM students WHERE student_id = ? LIMIT 1"
    row = conn.cursor().execute(sel, (student_id,)).fetchone()
    if not row:
        return {"kind": "", "department_id": None, "label": "", "badge": ""}
    kind = (row["transfer_kind"] if hasattr(row, "keys") else row[0] or "") or ""
    kind = str(kind).strip().lower()
    dep_id = None
    label = ""
    if hasattr(row, "keys"):
        if "transfer_from_department_id" in row.keys():
            dep_id = row["transfer_from_department_id"]
        if "transfer_from_label" in row.keys():
            label = (row["transfer_from_label"] or "").strip()
    if kind == "internal" and not label and dep_id not in (None, ""):
        try:
            drow = conn.cursor().execute(
                "SELECT COALESCE(name_ar, code, '') FROM departments WHERE id = ? LIMIT 1",
                (int(dep_id),),
            ).fetchone()
            if drow:
                label = (drow[0] or "").strip()
        except (TypeError, ValueError):
            pass
    badge = ""
    if kind == "internal" and label:
        badge = f"منتقل — من قسم {label}"
    elif kind == "external" and label:
        badge = f"منتقل — من {label}"
    elif kind in ("internal", "external"):
        badge = "منتقل — لديه معادلة"
    try:
        dep_out = int(dep_id) if dep_id not in (None, "") else None
    except (TypeError, ValueError):
        dep_out = None
    return {"kind": kind, "department_id": dep_out, "label": label, "badge": badge}


_SEMESTER_SCOPE_KINDS = frozenset({"college_general", "department"})


def _ensure_student_semester_scope_table(conn) -> None:
    """إنشاء الجدول في SQLite للاختبارات؛ على PostgreSQL يعتمد Alembic."""
    if is_postgresql():
        return
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS student_semester_scope (
            student_id TEXT NOT NULL,
            semester TEXT NOT NULL,
            scope_kind TEXT NOT NULL DEFAULT 'department',
            department_id INTEGER,
            teaching_group_id INTEGER,
            group_code TEXT NOT NULL DEFAULT '',
            department_label TEXT NOT NULL DEFAULT '',
            updated_at TEXT,
            updated_by TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (student_id, semester)
        )
        """
    )


def _normalize_semester_scope_payload(raw: dict | None) -> dict | None:
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("scope_kind") or raw.get("kind") or "").strip().lower()
    if kind in ("general", "college_general", "اتجاه_عام", "اتجاه عام"):
        kind = "college_general"
    elif kind in ("dept", "department", "تخصص", "قسم"):
        kind = "department"
    if kind not in _SEMESTER_SCOPE_KINDS:
        return None
    dept_id = raw.get("department_id")
    try:
        dept_id = int(dept_id) if dept_id not in (None, "") else None
    except (TypeError, ValueError):
        dept_id = None
    tgid = raw.get("teaching_group_id")
    try:
        tgid = int(tgid) if tgid not in (None, "") else None
    except (TypeError, ValueError):
        tgid = None
    return {
        "scope_kind": kind,
        "department_id": dept_id,
        "teaching_group_id": tgid,
        "group_code": str(raw.get("group_code") or "").strip(),
        "department_label": str(raw.get("department_label") or raw.get("label") or "").strip(),
    }


def _semester_scope_badge(scope: dict | None) -> str:
    if not scope:
        return ""
    kind = (scope.get("scope_kind") or "").strip()
    if kind == "college_general":
        return "اتجاه عام"
    label = (scope.get("department_label") or "").strip()
    group = (scope.get("group_code") or "").strip()
    if label and group and group not in ("—", "-"):
        return f"{label} · شعبة {group}"
    if label:
        return label
    if group and group not in ("—", "-"):
        return f"شعبة {group}"
    return "قسم تخصص"


def _load_semester_scopes(conn, student_id: str) -> dict[str, dict]:
    """خريطة semester -> تصنيف الفصل للعرض."""
    out: dict[str, dict] = {}
    try:
        _ensure_student_semester_scope_table(conn)
        rows = conn.cursor().execute(
            """
            SELECT semester, scope_kind, department_id, teaching_group_id,
                   COALESCE(group_code,'') AS group_code,
                   COALESCE(department_label,'') AS department_label
            FROM student_semester_scope
            WHERE student_id = ?
            """,
            (student_id,),
        ).fetchall()
    except Exception:
        return out
    for row in rows or []:
        try:
            if hasattr(row, "keys"):
                sem = str(row["semester"] or "").strip()
                kind = str(row["scope_kind"] or "").strip()
                dept_id = row["department_id"]
                tgid = row["teaching_group_id"]
                gcode = str(row["group_code"] or "").strip()
                label = str(row["department_label"] or "").strip()
            else:
                sem = str(row[0] or "").strip()
                kind = str(row[1] or "").strip()
                dept_id = row[2]
                tgid = row[3]
                gcode = str(row[4] or "").strip()
                label = str(row[5] or "").strip()
        except (KeyError, IndexError, TypeError):
            continue
        if not sem:
            continue
        try:
            dept_id = int(dept_id) if dept_id not in (None, "") else None
        except (TypeError, ValueError):
            dept_id = None
        try:
            tgid = int(tgid) if tgid not in (None, "") else None
        except (TypeError, ValueError):
            tgid = None
        item = {
            "scope_kind": kind if kind in _SEMESTER_SCOPE_KINDS else "department",
            "department_id": dept_id,
            "teaching_group_id": tgid,
            "group_code": gcode,
            "department_label": label,
        }
        item["badge"] = _semester_scope_badge(item)
        out[sem] = item
    return out


def _department_label(conn, department_id: int | None) -> str:
    if not department_id:
        return ""
    try:
        row = conn.cursor().execute(
            """
            SELECT COALESCE(name_ar, '') AS name_ar, COALESCE(code, '') AS code
            FROM departments WHERE id = ? LIMIT 1
            """,
            (int(department_id),),
        ).fetchone()
    except Exception:
        return ""
    if not row:
        return ""
    try:
        name = (row["name_ar"] if hasattr(row, "keys") else row[0] or "").strip()
        code = (row["code"] if hasattr(row, "keys") else row[1] or "").strip()
    except (KeyError, IndexError, TypeError):
        return ""
    return name or code


def _suggest_semester_scope(conn, student_id: str, semester: str) -> dict:
    """اقتراح تصنيف الفصل من مسار الطالب وتسجيلات الشعبة إن وُجدت."""
    from backend.core.academic_pathway import (
        COLLEGE_PATHWAY_STAGES,
        normalize_pathway_stage,
    )

    sid = str(student_id or "").strip()
    sem = str(semester or "").strip()
    # محفوظ مسبقاً؟
    if sid and sem:
        existing = _load_semester_scopes(conn, sid).get(sem)
        if existing:
            return {**existing, "source": "saved"}

    pathway = ""
    dept_id = None
    try:
        cols = fetch_table_columns(conn, "students")
        sel = "SELECT department_id"
        if "pathway_stage" in cols:
            sel += ", COALESCE(pathway_stage,'') AS pathway_stage"
        sel += " FROM students WHERE student_id = ? LIMIT 1"
        row = conn.cursor().execute(sel, (sid,)).fetchone()
        if row:
            if hasattr(row, "keys"):
                dept_id = row["department_id"]
                pathway = (row["pathway_stage"] if "pathway_stage" in row.keys() else "") or ""
            else:
                dept_id = row[0]
                pathway = row[1] if len(row) > 1 else ""
    except Exception:
        pass
    try:
        dept_id = int(dept_id) if dept_id not in (None, "") else None
    except (TypeError, ValueError):
        dept_id = None
    stage = normalize_pathway_stage(pathway) if pathway else ""
    if stage in COLLEGE_PATHWAY_STAGES or stage == "college_general":
        return {
            "scope_kind": "college_general",
            "department_id": None,
            "teaching_group_id": None,
            "group_code": "",
            "department_label": "",
            "badge": "اتجاه عام",
            "source": "pathway",
        }

    group_code = ""
    tgid = None
    # أشهر شعبة من تسجيلات الفصل
    if sid and sem:
        try:
            reg_cols = fetch_table_columns(conn, "registrations")
            if "teaching_group_id" in reg_cols:
                rows = conn.cursor().execute(
                    """
                    SELECT r.teaching_group_id, COUNT(*) AS cnt
                    FROM registrations r
                    WHERE r.student_id = ? AND r.semester = ?
                      AND r.teaching_group_id IS NOT NULL
                    GROUP BY r.teaching_group_id
                    ORDER BY cnt DESC
                    LIMIT 1
                    """,
                    (sid, sem),
                ).fetchall()
                if rows:
                    raw_tg = rows[0]["teaching_group_id"] if hasattr(rows[0], "keys") else rows[0][0]
                    try:
                        tgid = int(raw_tg)
                    except (TypeError, ValueError):
                        tgid = None
                    if tgid:
                        grow = conn.cursor().execute(
                            """
                            SELECT COALESCE(group_code,'') AS group_code,
                                   department_id
                            FROM teaching_groups WHERE id = ? LIMIT 1
                            """,
                            (tgid,),
                        ).fetchone()
                        if grow:
                            group_code = (
                                (grow["group_code"] if hasattr(grow, "keys") else grow[0]) or ""
                            ).strip()
                            if dept_id is None:
                                try:
                                    dept_id = int(
                                        grow["department_id"]
                                        if hasattr(grow, "keys")
                                        else grow[1]
                                    )
                                except (TypeError, ValueError, KeyError, IndexError):
                                    pass
        except Exception:
            pass

    label = _department_label(conn, dept_id)
    item = {
        "scope_kind": "department",
        "department_id": dept_id,
        "teaching_group_id": tgid,
        "group_code": group_code,
        "department_label": label,
        "source": "pathway",
    }
    item["badge"] = _semester_scope_badge(item)
    return item


def _upsert_semester_scope(
    conn,
    student_id: str,
    semester: str,
    scope: dict | None,
    *,
    actor: str = "",
) -> dict | None:
    """حفظ تصنيف الفصل. يُرجع الحمولة المحفوظة أو None إن أُلغيت."""
    payload = _normalize_semester_scope_payload(scope)
    if not payload:
        return None
    sid = str(student_id or "").strip()
    sem = str(semester or "").strip()
    if not sid or not sem:
        return None
    _ensure_student_semester_scope_table(conn)
    if payload["scope_kind"] == "college_general":
        payload["department_id"] = None
        payload["teaching_group_id"] = None
        payload["group_code"] = ""
        payload["department_label"] = ""
    else:
        if not payload.get("department_label") and payload.get("department_id"):
            payload["department_label"] = _department_label(conn, payload["department_id"])
    now = datetime.datetime.utcnow().replace(microsecond=0).isoformat() + "Z"
    who = (actor or _current_user_name() or "").strip()
    cur = conn.cursor()
    if is_postgresql():
        cur.execute(
            """
            INSERT INTO student_semester_scope (
                student_id, semester, scope_kind, department_id, teaching_group_id,
                group_code, department_label, updated_at, updated_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (student_id, semester) DO UPDATE SET
                scope_kind = EXCLUDED.scope_kind,
                department_id = EXCLUDED.department_id,
                teaching_group_id = EXCLUDED.teaching_group_id,
                group_code = EXCLUDED.group_code,
                department_label = EXCLUDED.department_label,
                updated_at = EXCLUDED.updated_at,
                updated_by = EXCLUDED.updated_by
            """,
            (
                sid,
                sem,
                payload["scope_kind"],
                payload["department_id"],
                payload["teaching_group_id"],
                payload["group_code"],
                payload["department_label"],
                now,
                who,
            ),
        )
    else:
        cur.execute(
            """
            INSERT INTO student_semester_scope (
                student_id, semester, scope_kind, department_id, teaching_group_id,
                group_code, department_label, updated_at, updated_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(student_id, semester) DO UPDATE SET
                scope_kind = excluded.scope_kind,
                department_id = excluded.department_id,
                teaching_group_id = excluded.teaching_group_id,
                group_code = excluded.group_code,
                department_label = excluded.department_label,
                updated_at = excluded.updated_at,
                updated_by = excluded.updated_by
            """,
            (
                sid,
                sem,
                payload["scope_kind"],
                payload["department_id"],
                payload["teaching_group_id"],
                payload["group_code"],
                payload["department_label"],
                now,
                who,
            ),
        )
    payload["badge"] = _semester_scope_badge(payload)
    return payload


def _move_student_semester(conn, student_id: str, old_semester: str, new_semester: str) -> dict:
    """
    نقل درجات/تدقيق/تصنيف فصل لطالب واحد فقط (لا يمس باقي الطلبة).
    يرفض عند وجود تعارض مقررات تحت الاسمين.
    """
    sid = (student_id or "").strip()
    old_sem = (old_semester or "").strip()
    new_sem = (new_semester or "").strip()
    if not sid or not old_sem or not new_sem or old_sem == new_sem:
        return {"moved": False, "from": old_sem, "to": new_sem}

    cur = conn.cursor()
    overlaps = cur.execute(
        """
        SELECT g1.course_name
        FROM grades g1
        JOIN grades g2
          ON g2.student_id = g1.student_id
         AND g2.course_name = g1.course_name
        WHERE g1.student_id = ?
          AND g1.semester = ?
          AND g2.semester = ?
        ORDER BY g1.course_name
        """,
        (sid, old_sem, new_sem),
    ).fetchall()
    if overlaps:
        names = []
        for row in overlaps:
            nm = (row[0] if not hasattr(row, "keys") else row["course_name"]) or ""
            if nm:
                names.append(str(nm))
        shown = "، ".join(names[:5])
        more = f" (+{len(names) - 5})" if len(names) > 5 else ""
        raise ValueError(
            f"لا يمكن نقل الفصل إلى «{new_sem}»: مقررات موجودة مسبقاً تحت الاسمين"
            + (f" ({shown}{more})" if shown else "")
        )

    cur.execute(
        "UPDATE grades SET semester = ? WHERE student_id = ? AND semester = ?",
        (new_sem, sid, old_sem),
    )
    try:
        cur.execute(
            "UPDATE grade_audit SET semester = ? WHERE student_id = ? AND semester = ?",
            (new_sem, sid, old_sem),
        )
    except Exception:
        pass
    try:
        _ensure_student_semester_scope_table(conn)
        has_new = cur.execute(
            "SELECT 1 FROM student_semester_scope WHERE student_id = ? AND semester = ? LIMIT 1",
            (sid, new_sem),
        ).fetchone()
        if has_new:
            cur.execute(
                "DELETE FROM student_semester_scope WHERE student_id = ? AND semester = ?",
                (sid, old_sem),
            )
        else:
            cur.execute(
                "UPDATE student_semester_scope SET semester = ? WHERE student_id = ? AND semester = ?",
                (new_sem, sid, old_sem),
            )
    except Exception:
        pass
    return {"moved": True, "from": old_sem, "to": new_sem}


def _scope_summary_label(scope: dict | None) -> str:
    if not scope:
        return ""
    kind = (scope.get("scope_kind") or "").strip()
    if kind == "college_general":
        return "اتجاه عام"
    badge = (scope.get("badge") or "").strip()
    if badge:
        return badge
    label = (scope.get("department_label") or "").strip()
    gcode = (scope.get("group_code") or "").strip()
    if label:
        return label + (f" · شعبة {gcode}" if gcode else "")
    return "قسم تخصص" if kind == "department" else ""


def _build_grades_save_changes(
    conn,
    student_id: str,
    semester: str,
    grades_payload: list,
    *,
    semester_scope: dict | None = None,
    rename_info: dict | None = None,
) -> dict:
    """ملخص ما سيتغيّر قبل apply — مقررات جديدة / درجات / تصنيف / نقل تسمية."""
    sid = (student_id or "").strip()
    sem = (semester or "").strip()
    changes: dict = {
        "semester_renamed": None,
        "scope_changed": None,
        "courses_added": [],
        "grades_changed": [],
    }
    if rename_info and rename_info.get("moved"):
        changes["semester_renamed"] = {
            "from": rename_info.get("from") or "",
            "to": rename_info.get("to") or "",
        }

    existing: dict[str, object] = {}
    if sid and sem:
        rows = conn.cursor().execute(
            """
            SELECT course_name, grade
            FROM grades
            WHERE student_id = ? AND semester = ?
            """,
            (sid, sem),
        ).fetchall()
        for row in rows or []:
            cname = (row[0] if not hasattr(row, "keys") else row["course_name"]) or ""
            cname = str(cname).strip()
            if not cname:
                continue
            gval = row[1] if not hasattr(row, "keys") else row["grade"]
            existing[cname] = gval

    for g in grades_payload or []:
        if not isinstance(g, dict):
            continue
        cname = (g.get("course_name") or "").strip()
        if not cname:
            continue
        new_raw = g.get("grade", None)
        if cname not in existing:
            changes["courses_added"].append(cname)
            continue
        old_raw = existing.get(cname)
        try:
            old_n = None if old_raw is None else float(old_raw)
        except (TypeError, ValueError):
            old_n = old_raw
        try:
            new_n = None if new_raw is None or new_raw == "" else float(new_raw)
        except (TypeError, ValueError):
            new_n = new_raw
        if old_n != new_n:
            changes["grades_changed"].append(
                {
                    "course_name": cname,
                    "old": old_n,
                    "new": new_n,
                }
            )

    if isinstance(semester_scope, dict) and sid and sem:
        old_scope = (_load_semester_scopes(conn, sid) or {}).get(sem) or {}
        old_label = _scope_summary_label(old_scope)
        # تسمية الهدف قبل الحفظ (بدون الاعتماد على upsert)
        kind = (semester_scope.get("scope_kind") or "").strip()
        if kind == "college_general":
            new_label = "اتجاه عام"
        else:
            new_label = (
                (semester_scope.get("department_label") or "").strip()
                or (semester_scope.get("badge") or "").strip()
                or "قسم تخصص"
            )
            gcode = (semester_scope.get("group_code") or "").strip()
            if gcode and "شعبة" not in new_label:
                new_label = f"{new_label} · شعبة {gcode}" if new_label else f"شعبة {gcode}"
        if old_label != new_label:
            changes["scope_changed"] = {"from": old_label or "—", "to": new_label or "—"}

    return changes


@grades_bp.route("/save", methods=["POST"])
@rate_limit(max_requests=60, window_seconds=60, enabled=_RL_PROD, per_user=True)
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def save_grades():
    from backend.core.capability_gates import capability_forbidden, session_has_capability

    if not session_has_capability("can_manage_transcript_admin"):
        return capability_forbidden("إدارة كشف الدرجات غير مسموحة لهذا الدور")
    data = request.get_json(force=True)
    sid = data.get("student_id")
    semester = data.get("semester")
    source_semester = (data.get("source_semester") or "").strip()
    grades = data.get("grades", [])
    reason_raw = data.get("reason")
    is_equated = bool(data.get("is_equated_semester") or data.get("is_equated"))
    transfer = data.get("transfer") if isinstance(data.get("transfer"), dict) else None
    semester_scope = data.get("semester_scope") if isinstance(data.get("semester_scope"), dict) else None
    if not sid or not semester:
        return jsonify({"status": "error", "message": "student_id و semester مطلوبة"}), 400

    with get_connection() as conn:
        try:
            sid_s = str(sid).strip()
            sem_s = str(semester).strip()
            _assert_transcript_edit_student_scope(conn, sid_s)
            reason = _require_post_publish_reason(
                reason_raw, required=_is_hod_transcript_editor()
            )
            changed_by = _audit_changed_by(
                reason=reason,
                kind="post_publish" if reason else "transcript",
            )
            rename_info = {"moved": False, "from": source_semester, "to": sem_s}
            if source_semester and source_semester != sem_s:
                rename_info = _move_student_semester(conn, sid_s, source_semester, sem_s)
            changes = _build_grades_save_changes(
                conn,
                sid_s,
                sem_s,
                grades,
                semester_scope=semester_scope,
                rename_info=rename_info,
            )
            if semester_scope:
                _upsert_semester_scope(
                    conn,
                    sid_s,
                    sem_s,
                    semester_scope,
                )
            n = apply_grades_batch(
                conn,
                sid_s,
                sem_s,
                grades,
                changed_by,
                is_equated=is_equated,
                transfer=transfer,
            )
            conn.commit()
            try:
                log_activity(
                    action="save_grades",
                    details=f"student_id={sid}, semester={semester}, source={source_semester}, count={n}, equated={int(is_equated)}",
                )
            except Exception:
                pass
            return jsonify(
                {
                    "status": "ok",
                    "message": "تم حفظ الدرجات وتسجيل التعديلات",
                    "changes": changes,
                }
            ), 200
        except ValueError as e:
            conn.rollback()
            return jsonify({"status": "error", "message": str(e)}), 400
        except Exception as e:
            conn.rollback()
            try:
                current_app.logger.exception(
                    "grades/save failed student_id=%s semester=%s count=%s",
                    sid,
                    semester,
                    len(grades) if grades is not None else 0,
                )
            except Exception:
                pass
            return jsonify({"status": "error", "message": str(e)}), 500


@grades_bp.route("/transfer_meta", methods=["GET"])
@login_required
def transfer_meta():
    """أقسام الكلية لاختيار مصدر المعادلة الداخلية."""
    with get_connection() as conn:
        cols = fetch_table_columns(conn, "departments")
        where = ""
        if "is_active" in cols:
            where = " WHERE COALESCE(is_active, 1) = 1"
        rows = conn.cursor().execute(
            f"""
            SELECT id, COALESCE(code,'') AS code, COALESCE(name_ar,'') AS name_ar
            FROM departments
            {where}
            ORDER BY name_ar, code, id
            """
        ).fetchall()
    items = []
    for r in rows or []:
        items.append(
            {
                "id": int(r[0]),
                "code": (r[1] or "").strip(),
                "name_ar": (r[2] or "").strip(),
            }
        )
    return jsonify({"status": "ok", "departments": items}), 200

@grades_bp.route("/semester_scope_suggest", methods=["GET"])
@login_required
def semester_scope_suggest():
    """اقتراح تصنيف فصل (اتجاه عام / قسم + شعبة) لطالب."""
    sid = str(request.args.get("student_id") or "").strip()
    semester = str(request.args.get("semester") or "").strip()
    if not sid:
        return jsonify({"status": "error", "message": "student_id مطلوب"}), 400
    with get_connection() as conn:
        try:
            from backend.core.department_scope_policy import assert_student_in_actor_scope

            assert_student_in_actor_scope(conn, sid, _current_user_name())
        except Exception:
            role = (_session_role() or "").strip()
            if role == "student":
                own = str(session.get("student_id") or session.get("username") or "").strip()
                if own != sid:
                    return jsonify({"status": "error", "message": "غير مصرح"}), 403
            elif not current_supervisor_effective():
                return jsonify({"status": "error", "message": "غير مصرح"}), 403
        scope = _suggest_semester_scope(conn, sid, semester)
        cols = fetch_table_columns(conn, "departments")
        where = ""
        if "is_active" in cols:
            where = " WHERE COALESCE(is_active, 1) = 1"
        rows = conn.cursor().execute(
            f"""
            SELECT id, COALESCE(code,'') AS code, COALESCE(name_ar,'') AS name_ar
            FROM departments
            {where}
            ORDER BY name_ar, code, id
            """
        ).fetchall()
    depts = []
    for r in rows or []:
        depts.append(
            {
                "id": int(r[0]),
                "code": (r[1] or "").strip(),
                "name_ar": (r[2] or "").strip(),
            }
        )
    return jsonify({"status": "ok", "scope": scope, "departments": depts}), 200

@grades_bp.route("/template/transcript", methods=["GET"])
@login_required
def download_transcript_template():
    """
    تنزيل قالب Excel فارغ لاستخدامه في استيراد كشف درجات طالب واحد (تنسيق التصدير).
    يحتوي على الأعمدة/الشكل المتوقعين من منطق الاستيراد الحالي.
    """
    # الأعمدة الأساسية في الصف الأول: اسم المقرر، الرمز، الوحدات
    # الصف الثاني: مثال لقيمة الوحدات
    # باقي الصفوف: فارغة ليتم تعبئتها.
    import xlsxwriter

    output = io.BytesIO()
    workbook = xlsxwriter.Workbook(output, {"in_memory": True})
    ws = workbook.add_worksheet("TranscriptTemplate")

    header_fmt = workbook.add_format({"bold": True, "bg_color": "#f0f0f0"})

    headers = ["اسم المقرر", "رمز المقرر", "الوحدات", "الدرجة"]
    for col, title in enumerate(headers):
        ws.write(0, col, title, header_fmt)

    # صف مثال بسيط
    ws.write(1, 0, "رياضيات هندسية I")
    ws.write(1, 1, "MATH101")
    ws.write(1, 2, 4)
    ws.write(1, 3, 85)

    workbook.close()
    output.seek(0)

    now_str = datetime.datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    filename = f"transcript_template_{now_str}.xlsx"
    return send_file(
        output,
        as_attachment=True,
        download_name=filename,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@grades_bp.route("/template/semester", methods=["GET"])
@login_required
def download_semester_template():
    """
    تنزيل قالب Excel فارغ لاستخدامه في استيراد نتيجة فصل كاملة.
    الصف الأول: أسماء المقررات، الصف الثاني: الوحدات، ثم صفوف الطلبة.
    """
    import xlsxwriter

    output = io.BytesIO()
    workbook = xlsxwriter.Workbook(output, {"in_memory": True})
    ws = workbook.add_worksheet("SemesterTemplate")

    header_fmt = workbook.add_format({"bold": True, "bg_color": "#f0f0f0"})

    # الصف الأول: عناوين الأعمدة الثابتة + مثال لمادتين
    ws.write(0, 0, "الاسم الرباعي", header_fmt)
    ws.write(0, 1, "الرقم الدراسي", header_fmt)
    ws.write(0, 2, "رياضيات هندسية I", header_fmt)
    ws.write(0, 3, "فيزياء I", header_fmt)

    # الصف الثاني: وحدات المواد
    ws.write(1, 0, "")
    ws.write(1, 1, "")
    ws.write(1, 2, 4)  # وحدات الرياضيات
    ws.write(1, 3, 3)  # وحدات الفيزياء

    # صف مثال لطالب واحد
    ws.write(2, 0, "أحمد خالد الطشاني")
    ws.write(2, 1, "24379")
    ws.write(2, 2, 90)  # درجة الرياضيات
    ws.write(2, 3, 85)  # درجة الفيزياء

    workbook.close()
    output.seek(0)

    now_str = datetime.datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    filename = f"semester_template_{now_str}.xlsx"
    return send_file(
        output,
        as_attachment=True,
        download_name=filename,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@grades_bp.route("/import/semester", methods=["POST"])
@rate_limit(max_requests=10, window_seconds=300, enabled=_RL_PROD, per_user=True)
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def import_semester_excel():
    """
    استيراد نتيجة فصل كاملة من ملف Excel — معطّل.
    استخدم إدخال/تعديل درجات الفصل من واجهة الكشف.
    """
    return jsonify({
        "status": "error",
        "code": "IMPORT_DISABLED",
        "message": "استيراد نتيجة الفصل لم يعد متاحاً — استخدم إدخال/تعديل درجات الفصل.",
    }), 410
    semester_label = (request.form.get("semester") or "").strip()
    academic_year = (request.form.get("year") or "").strip()
    changed_by = (request.form.get("changed_by") or "semester-import").strip() or "semester-import"
    preview_flag = (request.form.get("preview") or "").strip().lower() in ("1", "true", "yes", "preview")
    file = request.files.get("file")

    if not semester_label and not academic_year:
        return (
            jsonify({"status": "error", "message": "يرجى إدخال الفصل أو السنة"}),
            400,
        )
    if not file:
        return jsonify({"status": "error", "message": "ملف Excel مفقود"}), 400

    semester = semester_label
    if academic_year:
        semester = f"{semester} {academic_year}".strip()
    if not semester:
        return jsonify({"status": "error", "message": "تعذر تحديد اسم الفصل"}), 400

    try:
        df = pd.read_excel(file, header=None)
    except Exception as exc:
        return (
            jsonify({"status": "error", "message": f"فشل قراءة ملف Excel: {exc}"}),
            400,
        )

    if df.shape[0] < 3 or df.shape[1] < 3:
        return (
            jsonify(
                {
                    "status": "error",
                    "message": "ملف الاستيراد يجب أن يحتوي على عناوين ووحدات وبيانات طلبة",
                }
            ),
            400,
        )

    header_row = df.iloc[0].tolist()
    units_row = df.iloc[1].tolist()

    course_columns = []
    for idx, name in enumerate(header_row):
        if idx < 2:
            continue
        if name is None or (isinstance(name, float) and math.isnan(name)):
            continue
        cname = str(name).strip()
        if not cname:
            continue
        units = _parse_units(units_row[idx] if idx < len(units_row) else None)
        course_columns.append((idx, cname, units))

    if not course_columns:
        return (
            jsonify(
                {
                    "status": "error",
                    "message": "لم يتم العثور على عناوين مقررات في الصف الأول",
                }
            ),
            400,
        )

    student_rows = df.iloc[2:]
    if student_rows.empty:
        return (
            jsonify({"status": "error", "message": "لا توجد سجلات طلبة للاستيراد"}),
            400,
        )

    students_data = []
    invalid_grades = []
    for _, row in student_rows.iterrows():
        name_raw = row.iloc[0] if len(row) > 0 else None
        sid_raw = row.iloc[1] if len(row) > 1 else None
        student_name = str(name_raw).strip() if name_raw is not None else ""
        student_id = _normalize_student_id(sid_raw)
        if not student_id and not student_name:
            continue
        if not student_id:
            continue

        grades = []
        for col_idx, cname, units in course_columns:
            value = row.iloc[col_idx] if col_idx < len(row) else None
            grade_val = _parse_grade_value(value)
            grades.append((cname, units, grade_val))

            if grade_val is not None and (grade_val < 0 or grade_val > 100):
                invalid_grades.append(
                    {
                        "student_id": student_id,
                        "student_name": student_name,
                        "course_name": cname,
                        "grade": grade_val,
                    }
                )

        students_data.append((student_id, student_name, grades))

    if not students_data:
        return (
            jsonify(
                {
                    "status": "error",
                    "message": "لم يتم العثور على طلبة صالحين في الملف",
                }
            ),
            400,
        )

    actor = _current_user_name()
    with get_connection() as conn:
        blocked_courses = [
            cname for _idx, cname, _units in course_columns
            if not course_in_actor_scope(conn, cname, actor)
        ]
        if blocked_courses:
            sample = "، ".join(blocked_courses[:5])
            extra = f" (+{len(blocked_courses) - 5})" if len(blocked_courses) > 5 else ""
            return (
                jsonify(
                    {
                        "status": "error",
                        "message": f"مقررات خارج نطاق قسمك: {sample}{extra}",
                    }
                ),
                400,
            )

        scoped_students: list[tuple] = []
        skipped_students: list[str] = []
        for student_id, student_name, grades in students_data:
            try:
                assert_student_in_actor_scope(conn, student_id, actor)
            except ValueError:
                skipped_students.append(student_id)
                continue
            scoped_students.append((student_id, student_name, grades))

    if not scoped_students:
        return (
            jsonify(
                {
                    "status": "error",
                    "message": "لا يوجد طلاب ضمن نطاق قسمك في هذا الملف",
                }
            ),
            400,
        )

    students_data = scoped_students

    # في نمط المعاينة: لا نكتب شيئاً في قاعدة البيانات، نعيد فقط ملخصاً
    if preview_flag:
        total_students = len(students_data)
        total_courses = len(course_columns)
        total_records = sum(len(grades) for _, _, grades in students_data)
        return jsonify(
            {
                "status": "ok",
                "mode": "preview",
                "semester": semester,
                "students": total_students,
                "courses": total_courses,
                "records": total_records,
                "invalid_grades": invalid_grades,
                "skipped_students": skipped_students,
            }
        )

    # تطبيق الاستيراد الفعلي (منطق قريب من النسخة الأصلية)
    with get_connection() as conn:
        cur = conn.cursor()

        existing_rows = cur.execute(
            "SELECT student_id, course_name, grade FROM grades WHERE semester = ?",
            (semester,),
        ).fetchall()
        existing_map = {
            (row["student_id"], row["course_name"]): row["grade"] for row in existing_rows
        }

        # تشديد الربط: المقرر يجب أن يكون موجوداً في الدليل وبرمز معتمد
        for _, cname, _units in course_columns:
            _resolve_catalog_course(cur, course_name=cname, course_code="")

        inserted_records = 0
        affected_students = set()

        now_iso = datetime.datetime.utcnow().isoformat()
        for student_id, student_name, grades in students_data:
            affected_students.add(student_id)
            if student_name:
                cur.execute(
                    """
                    INSERT INTO students (student_id, student_name)
                    VALUES (?, ?)
                    ON CONFLICT(student_id) DO UPDATE SET student_name = excluded.student_name
                    """,
                    (student_id, student_name),
                )
            else:
                cur.execute(
                    """
                    INSERT INTO students (student_id, student_name)
                    VALUES (?, COALESCE((SELECT student_name FROM students WHERE student_id = ?), ''))
                    ON CONFLICT (student_id) DO NOTHING
                    """,
                    (student_id, student_id),
                )

            for cname, units, grade_val in grades:
                if grade_val is not None and (grade_val < 0 or grade_val > 100):
                    conn.rollback()
                    return (
                        jsonify(
                            {
                                "status": "error",
                                "message": f"الدرجة للمقرر {cname} للطالب {student_id} يجب أن تكون بين 0 و 100",
                            }
                        ),
                        400,
                    )

                resolved = _resolve_catalog_course(cur, course_name=cname, course_code="")
                cname_final = resolved["course_name"]
                ccode_final = resolved["course_code"]
                units_final = int(resolved["units"] or units or 0)

                key = (student_id, cname_final)
                old_grade = existing_map.get(key)

                cur.execute(
                    """
                    INSERT INTO grade_audit (student_id, semester, course_name, old_grade, new_grade, changed_by, ts)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        student_id,
                        semester,
                        cname_final,
                        float(old_grade) if old_grade is not None else None,
                        float(grade_val) if grade_val is not None else None,
                        changed_by,
                        now_iso,
                    ),
                )

                cur.execute(
                    """
                    INSERT INTO grades (student_id, semester, course_name, course_code, units, grade)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT (student_id, semester, course_name) DO UPDATE SET
                        course_code = EXCLUDED.course_code,
                        units = EXCLUDED.units,
                        grade = EXCLUDED.grade
                    """,
                    (
                        student_id,
                        semester,
                        cname_final,
                        ccode_final,
                        units_final,
                        float(grade_val) if grade_val is not None else None,
                    ),
                )
                inserted_records += 1

        conn.commit()

    return (
        jsonify(
            {
                "status": "ok",
                "message": f"تم استيراد نتيجة الفصل {semester} لعدد {len(affected_students)} طالب/ة",
                "semester": semester,
                "students": len(affected_students),
                "courses": len(course_columns),
                "records": inserted_records,
            }
        ),
        200,
    )


@grades_bp.route("/migrate_registrations_to_transcript", methods=["POST"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def migrate_registrations_to_transcript():
    from backend.core.capability_gates import capability_forbidden, session_has_capability

    if not session_has_capability("can_migrate_registrations_to_transcript"):
        return capability_forbidden("ترحيل المقررات إلى كشف الدرجات محصور على الأدمن الرئيسي ما لم يُمنَح صراحة")
    data = request.get_json(force=True)
    student_id = data.get("student_id")
    semester = (data.get("semester") or "").strip()
    year = (data.get("year") or "").strip()
    changed_by = data.get("changed_by", "migrate-ui")
    if not student_id:
        return jsonify({"status": "error", "message": "student_id مطلوب"}), 400
    with get_connection() as conn:
        from backend.services.term_engine import parse_ops_term

        try:
            _assert_transcript_edit_student_scope(conn, str(student_id).strip())
        except ValueError as exc:
            return jsonify({"status": "error", "message": str(exc)}), 403

        def_term_name, def_term_year = get_current_term(conn=conn)
        role = _session_role()
        # غير الأدمن الرئيسي: الترحيل دائماً إلى الفصل الجاري فقط
        if role != "admin_main":
            semester = def_term_name
            year = def_term_year
        elif not semester or not year:
            if not semester:
                semester = def_term_name
            if not year:
                year = def_term_year
        parsed = parse_ops_term(semester, year)
        if not parsed:
            return jsonify(
                {
                    "status": "error",
                    "message": "فصل أو عام دراسي غير صالح — استخدم خريف/ربيع و 2025/2026",
                }
            ), 400
        semester_label = parsed["ops_label"]
        cur = conn.cursor()
        # registrations table schema may vary across installs. Try to select course_code/units
        # if present; otherwise select only course_name and look up code/units from `courses`.
        regs = None
        try:
            cols = fetch_table_columns(conn, "registrations")
        except Exception:
            cols = []

        if 'course_code' in cols and 'units' in cols:
            regs = cur.execute(
                "SELECT course_name, course_code, units FROM registrations WHERE student_id = ?",
                (student_id,)
            ).fetchall()
        else:
            # fetch only course_name and enrich from courses table when possible
            simple = cur.execute(
                "SELECT course_name FROM registrations WHERE student_id = ?",
                (student_id,)
            ).fetchall()
            regs = []
            for row in simple:
                # row may be a tuple like (course_name,) or a Row; handle both
                cname = row[0] if isinstance(row, (list, tuple)) else row['course_name'] if 'course_name' in row.keys() else None
                if not cname:
                    continue
                course_row = cur.execute(
                    "SELECT course_code, units FROM courses WHERE course_name = ? LIMIT 1",
                    (cname,)
                ).fetchone()
                if course_row:
                    ccode = course_row[0] if isinstance(course_row, (list, tuple)) else course_row['course_code']
                    units = course_row[1] if isinstance(course_row, (list, tuple)) else course_row['units']
                else:
                    ccode = ""
                    units = 0
                regs.append((cname, ccode or "", int(units or 0)))
        if not regs:
            return jsonify({"status": "error", "message": "لا توجد مقررات مسجلة لهذا الطالب"}), 404

        existing = cur.execute(
            "SELECT course_name FROM grades WHERE student_id = ? AND semester = ?",
            (student_id, semester_label)
        ).fetchall()
        existing_courses = set(row[0] for row in existing)
        inserted = 0
        now_iso = datetime.datetime.utcnow().isoformat()
        for reg in regs:
            cname, ccode, units = reg
            if cname in existing_courses:
                continue
            cur.execute(
                "INSERT INTO grades (student_id, semester, course_name, course_code, units, grade) VALUES (?, ?, ?, ?, ?, NULL)",
                (student_id, semester_label, cname, ccode or "", int(units or 0))
            )
            cur.execute(
                "INSERT INTO grade_audit (student_id, semester, course_name, old_grade, new_grade, changed_by, ts) VALUES (?, ?, ?, NULL, NULL, ?, ?)",
                (student_id, semester_label, cname, changed_by, now_iso)
            )
            inserted += 1

        # بعد الترحيل الناجح إلى جدول grades، نحذف تسجيلات الطالب الفعلية من جدول registrations
        # حتى لا تبقى مكررة بين التسجيلات الحالية وكشف الدرجات.
        cur.execute(
            "DELETE FROM registrations WHERE student_id = ?",
            (student_id,),
        )

        # اختيارياً: أرشفة خطة التسجيل المعتمدة لهذا الفصل إن وجدت (لا يؤثر إذا لم توجد).
        try:
            cur.execute(
                """
                UPDATE enrollment_plans
                SET status = 'Archived', updated_at = ?
                WHERE student_id = ? AND semester = ? AND status = 'Approved'
                """,
                (now_iso, student_id, semester_label),
            )
        except Exception:
            # في حال اختلاف المخطط أو غياب الجدول، نتجاهل الخطأ بصمت حتى لا نفشل عملية الترحيل.
            pass

        conn.commit()
    return jsonify({"status": "ok", "message": f"تم ترحيل {inserted} مقرر للفصل {semester_label}", "semester": semester_label, "inserted": inserted}), 200


# تسميات مثل «خريف 21-22» ثم «ربيع 21-22»: ترتيب زمني وليس أبجدياً.
_SEM_YEAR_TAIL_RE = re.compile(
    r"(?P<y1>\d{2,4})\s*[-/]\s*(?P<y2>\d{2,4})\s*$",
    re.UNICODE,
)
_SEM_YEAR_LEAD_RE = re.compile(
    r"^\s*(?P<y1>\d{2,4})\s*[-/]\s*(?P<y2>\d{2,4})\s+(?P<term>.+)$",
    re.UNICODE,
)


def _widen_two_digit_year(n: int) -> int:
    """للمقارنة فقط: 21 -> 2021، 79 -> 1979."""
    if n >= 100:
        return n
    return 2000 + n if n < 80 else 1900 + n


def _term_rank_for_transcript_sort(term_fragment: str) -> int:
    """
    ترتيب الفصل داخل السنة الدراسية: خريف ثم ربيع ثم صيف ثم شتاء.
    تسميات «فصل أول/ثاني» تُعامل كخريف/ربيع تقريباً.
    """
    t = (term_fragment or "").strip()
    if not t:
        return 99
    if "خريف" in t:
        return 0
    if "ربيع" in t:
        return 1
    if "صيف" in t:
        return 2
    if "شت" in t or "شتا" in t:
        return 3
    compact = re.sub(r"\s+", "", t)
    if "الفصلالاول" in compact or "فصلأول" in compact or "فصلاول" in compact:
        return 0
    if "الفصلالثاني" in compact or "فصلثان" in compact:
        return 1
    if "الفصلالثالث" in compact or "فصلثالث" in compact:
        return 2
    return 50


def _transcript_semester_sort_key(label: str) -> tuple:
    """
    مفتاح ترتيب: (0 ثابت للمطابقة)، سنة البداية، سنة النهاية، رتبة الفصل، النص الأصلي للاستقرار.
    غير المطابقين يُرتبون في النهاية (بادئة 1).
    """
    raw = (label or "").strip()
    if not raw:
        return (1, 10**9, 10**9, 99, raw)

    y1 = y2 = None
    term_part = ""

    m_tail = _SEM_YEAR_TAIL_RE.search(raw)
    if m_tail:
        term_part = raw[: m_tail.start()].strip()
        try:
            y1 = int(m_tail.group("y1"))
            y2 = int(m_tail.group("y2"))
        except ValueError:
            y1 = y2 = None

    if y1 is None:
        m_lead = _SEM_YEAR_LEAD_RE.match(raw)
        if m_lead:
            try:
                y1 = int(m_lead.group("y1"))
                y2 = int(m_lead.group("y2"))
                term_part = (m_lead.group("term") or "").strip()
            except ValueError:
                y1 = y2 = None

    if y1 is None or y2 is None:
        return (1, 10**9, 10**9, 99, raw)

    y1w = _widen_two_digit_year(y1)
    y2w = _widen_two_digit_year(y2) if y2 < 100 else y2
    rank = _term_rank_for_transcript_sort(term_part)
    return (0, y1w, y2w, rank, raw)


def _sort_transcript_semester_labels(semesters: list[str]) -> list[str]:
    return sorted(semesters, key=_transcript_semester_sort_key)


def _reorder_transcript_dict(transcript: OrderedDict | dict) -> OrderedDict:
    keys = _sort_transcript_semester_labels(list(transcript.keys()))
    return OrderedDict((k, transcript[k]) for k in keys)


def _load_transcript_data(student_id: str):
    with get_connection() as conn:
        cur = conn.cursor()
        cols = fetch_table_columns(conn, "students")
        has_plan = "graduation_plan" in cols
        has_join = "join_term" in cols and "join_year" in cols
        sel = "SELECT COALESCE(student_name, '') AS student_name"
        if has_plan:
            sel += ", COALESCE(graduation_plan, '') AS graduation_plan"
        if has_join:
            sel += ", COALESCE(join_term, '') AS join_term, COALESCE(join_year, '') AS join_year"
        sel += " FROM students WHERE student_id = ?"
        student_row = cur.execute(sel, (student_id,)).fetchone()
        student_name = student_row["student_name"] if student_row else ""
        graduation_plan = ""
        join_term = ""
        join_year = ""
        if student_row and has_plan:
            try:
                graduation_plan = (student_row["graduation_plan"] or "").strip()
            except (KeyError, IndexError, TypeError):
                pass
        if student_row and has_join:
            try:
                join_term = (student_row["join_term"] or "").strip()
                join_year = (student_row["join_year"] or "").strip()
            except (KeyError, IndexError, TypeError):
                pass

        grade_cols = fetch_table_columns(conn, "grades")
        has_equated_col = "is_equated" in grade_cols
        if has_equated_col:
            grade_rows = cur.execute(
                """
                SELECT semester, course_name, course_code, units, grade,
                       COALESCE(is_equated, 0) AS is_equated
                FROM grades
                WHERE student_id = ?
                ORDER BY semester, course_name
                """,
                (student_id,),
            ).fetchall()
        else:
            grade_rows = cur.execute(
                """
                SELECT semester, course_name, course_code, units, grade
                FROM grades
                WHERE student_id = ?
                ORDER BY semester, course_name
                """,
                (student_id,),
            ).fetchall()
        transfer_info = _student_transfer_payload(conn, student_id)
        audit_by_course, correction_by_course = _grade_audit_provenance(conn, student_id)
        semester_scopes = _load_semester_scopes(conn, student_id)

        # حالة المقررات الاختيارية بعد 100 وحدة
        try:
            from backend.services.electives import check_electives_requirement
            electives_status = check_electives_requirement(cur, student_id, required_electives=3)
        except Exception:
            electives_status = {"active": False, "ok": True, "waived": False}

        # وحدات المقررات دفعة واحدة (بدل N+1) لاستكمال الوحدات الناقصة في الدرجات
        course_units_from_db = {}
        course_names = {(row["course_name"] or "").strip() for row in grade_rows}
        course_names.discard("")
        if course_names:
            names_list = list(course_names)
            chunk_size = 400
            for i in range(0, len(names_list), chunk_size):
                chunk = names_list[i : i + chunk_size]
                placeholders = ",".join("?" for _ in chunk)
                for cr in cur.execute(
                    f"SELECT course_name, COALESCE(units, 0) AS u FROM courses WHERE course_name IN ({placeholders})",
                    tuple(chunk),
                ).fetchall():
                    u = int(cr["u"] or 0)
                    if u > 0:
                        course_units_from_db[cr["course_name"]] = u

    transcript: OrderedDict = OrderedDict()
    gpa_by_semester = defaultdict(list)
    best_map = {}
    equated_semesters: set[str] = set()

    for row in grade_rows:
        sem = row["semester"] or ""
        course_name = row["course_name"] or ""
        course_code = row["course_code"] or ""
        units = row["units"] or 0
        grade = row["grade"]
        is_eq = False
        try:
            if has_equated_col:
                is_eq = bool(int(row["is_equated"] or 0))
        except (KeyError, TypeError, ValueError):
            is_eq = False
        if is_eq:
            equated_semesters.add(sem)

        key = (str(sem).strip(), str(course_name).strip())
        audit = dict(audit_by_course.get(key) or {})
        # طبقة التصحيح (مطابقة حرفية) — مصدر الحقيقة للمدخل عبر مسار المشرف
        info = correction_by_course.get(key)
        if info:
            audit["entered_by"] = info.get("entered_by") or audit.get("entered_by") or ""
            if not audit.get("entered_at"):
                audit["entered_at"] = info.get("at") or ""
            if info.get("supervisor_finalize"):
                audit["supervisor_approved"] = True
                audit["supervisor_by"] = info.get("supervisor_by") or info.get("entered_by") or ""
                audit["supervisor_at"] = info.get("at") or audit.get("supervisor_at") or ""
                audit["hod_approved"] = False
                audit["hod_by"] = ""
                audit["hod_at"] = ""
            elif info.get("legacy_hod"):
                audit["hod_approved"] = True
                audit["hod_by"] = info.get("hod_by") or ""
                audit["hod_at"] = info.get("at") or ""
                audit["supervisor_approved"] = False
                audit["supervisor_by"] = ""
                audit["supervisor_at"] = ""
        # لا تُظهر «عدّل» إن كان نفس المدخل فقط أو ناتجاً عن اعتماد قديم
        if (
            audit.get("entered_by")
            and audit.get("modified_by")
            and (
                audit.get("entered_by") == audit.get("modified_by")
                or audit.get("modified_kind") in ("transcript_correction",)
            )
        ):
            audit["modified_by"] = ""
            audit["modified_at"] = ""
            audit["modified_kind"] = ""

        transcript.setdefault(sem, []).append(
            {
                "course_name": course_name,
                "course_code": course_code,
                "units": units,
                "grade": grade,
                "is_equated": is_eq,
                "audit": audit,
            }
        )

        if grade is not None:
            gpa_by_semester[sem].append((grade, units))

        if grade is not None:
            if course_name not in best_map or grade > best_map[course_name]["best_grade"]:
                best_map[course_name] = {"best_grade": grade, "units": units}
            else:
                if units and (not best_map[course_name]["units"] or units > best_map[course_name]["units"]):
                    best_map[course_name]["units"] = units

    semester_gpas = {}
    for sem, lst in gpa_by_semester.items():
        total_units_sem = sum(max(u, 0) for _, u in lst)
        semester_gpas[sem] = (
            round(
                sum(grade * (max(units, 0)) for grade, units in lst) / total_units_sem,
                2,
            )
            if total_units_sem
            else 0.0
        )

    # الوحدات المنجزة لكل فصل دراسي (مقررات ناجحة فقط، درجة >= حد النجاح)
    semester_completed_units = {}
    for sem, courses_list in transcript.items():
        sem_completed = 0
        for c in courses_list:
            units = max(c.get("units") or 0, 0)
            if units <= 0 and (c.get("course_name") or "") in course_units_from_db:
                units = course_units_from_db[c["course_name"]]
            grade = c.get("grade")
            if grade is not None and float(grade) >= PASSING_GRADE:
                sem_completed += max(0, units)
        semester_completed_units[sem] = int(sem_completed)

    total_points = 0.0
    total_units = 0.0
    completed_units = 0
    completed_units_breakdown = []  # لمراجعة الوحدات المنجزة: قائمة (مقرر، درجة، وحدات، ناجح؟)
    for course_name, info in best_map.items():
        units = max(info["units"] or 0, 0)
        if units <= 0 and course_name in course_units_from_db:
            units = course_units_from_db[course_name]
        grade_best = info["best_grade"]
        passed = grade_best is not None and grade_best >= PASSING_GRADE
        total_units += units
        total_points += (grade_best * units) if grade_best is not None else 0.0
        if passed:
            completed_units += units
        completed_units_breakdown.append({
            "course_name": course_name,
            "best_grade": grade_best,
            "units_used": units,
            "passed": passed,
        })
    cumulative_gpa = round(total_points / total_units, 2) if total_units else 0.0
    completed_units = int(completed_units)

    transcript = _reorder_transcript_dict(transcript)
    ordered_semesters = list(transcript.keys())
    semester_cumulative_gpas = build_semester_cumulative_gpas(ordered_semesters, transcript)

    graduation_target_units = None
    graduation_plan_label = ""
    try:
        from backend.core.graduation_targets import build_graduation_plan_options

        with get_connection() as conn:
            opts = build_graduation_plan_options(
                conn,
                student_id=student_id,
                current_legacy_plan=graduation_plan,
            )
            graduation_target_units = opts.get("graduation_target_units")
            graduation_plan_label = (opts.get("label_ar") or "").strip()
    except Exception:
        graduation_target_units = None
        graduation_plan_label = ""

    return {
        "student_id": student_id,
        "student_name": student_name,
        "graduation_plan": graduation_plan,
        "graduation_target_units": graduation_target_units,
        "graduation_plan_label": graduation_plan_label,
        "join_term": join_term,
        "join_year": join_year,
        "transfer": transfer_info,
        "equated_semesters": sorted(equated_semesters),
        "semester_scopes": semester_scopes,
        "transcript": transcript,
        "ordered_semesters": ordered_semesters,
        "semester_gpas": semester_gpas,
        "semester_completed_units": semester_completed_units,
        "semester_cumulative_gpas": semester_cumulative_gpas,
        "cumulative_gpa": cumulative_gpa,
        "completed_units": completed_units,
        "completed_units_breakdown": completed_units_breakdown,
        "electives_status": electives_status,
    }


def _load_all_transcripts_bulk(student_ids: list[str] | None = None) -> dict:
    """
    جلب بيانات كشوف الدرجات لجميع الطلاب (أو مجموعة محددة) دفعة واحدة.
    تُرجع dict مفتاحه student_id وقيمته نفس الهيكل الذي تُرجعه _load_transcript_data.
    تحل مشكلة N+1 Queries عند الحاجة لبيانات عدد كبير من الطلاب.
    """
    result: dict = {}

    with get_connection() as conn:
        cur = conn.cursor()

        # --- 1) جلب بيانات الطلاب الأساسية ---
        cols = fetch_table_columns(conn, "students")
        has_plan = "graduation_plan" in cols
        has_join = "join_term" in cols and "join_year" in cols

        has_transfer_kind = "transfer_kind" in cols
        has_transfer_dept = "transfer_from_department_id" in cols
        has_transfer_label = "transfer_from_label" in cols

        sel_parts = ["student_id", "COALESCE(student_name, '') AS student_name"]
        if has_plan:
            sel_parts.append("COALESCE(graduation_plan, '') AS graduation_plan")
        if has_join:
            sel_parts.append("COALESCE(join_term, '') AS join_term")
            sel_parts.append("COALESCE(join_year, '') AS join_year")
        if has_transfer_kind:
            sel_parts.append("COALESCE(transfer_kind, '') AS transfer_kind")
        if has_transfer_dept:
            sel_parts.append("transfer_from_department_id")
        if has_transfer_label:
            sel_parts.append("COALESCE(transfer_from_label, '') AS transfer_from_label")

        if student_ids is not None:
            if len(student_ids) == 0:
                return result
            placeholders = ",".join("?" for _ in student_ids)
            sql = "SELECT " + ", ".join(sel_parts) + f" FROM students WHERE student_id IN ({placeholders})"
            student_rows = cur.execute(sql, tuple(student_ids)).fetchall()
        else:
            sql = "SELECT " + ", ".join(sel_parts) + " FROM students"
            student_rows = cur.execute(sql).fetchall()

        students_map: dict = {}
        for sr in student_rows:
            sid = sr["student_id"]
            transfer_kind = ""
            transfer_dept = None
            transfer_label = ""
            if has_transfer_kind:
                transfer_kind = str((sr["transfer_kind"] if hasattr(sr, "keys") else "") or "").strip().lower()
            if has_transfer_dept:
                transfer_dept = sr["transfer_from_department_id"] if hasattr(sr, "keys") else None
            if has_transfer_label:
                transfer_label = str((sr["transfer_from_label"] if hasattr(sr, "keys") else "") or "").strip()
            students_map[sid] = {
                "student_name": (sr["student_name"] or ""),
                "graduation_plan": ((sr["graduation_plan"] or "").strip() if has_plan else ""),
                "join_term": ((sr["join_term"] or "").strip() if has_join else ""),
                "join_year": ((sr["join_year"] or "").strip() if has_join else ""),
                "transfer_kind": transfer_kind,
                "transfer_from_department_id": transfer_dept,
                "transfer_from_label": transfer_label,
            }

        if not students_map:
            return result

        all_sids = list(students_map.keys())

        # --- 2) جلب جميع الدرجات دفعة واحدة ---
        grade_cols = fetch_table_columns(conn, "grades")
        has_equated_col = "is_equated" in grade_cols
        placeholders = ",".join("?" for _ in all_sids)
        equated_select = ", COALESCE(is_equated, 0) AS is_equated" if has_equated_col else ", 0 AS is_equated"
        grade_rows = cur.execute(
            f"""
            SELECT student_id, semester, course_name, course_code, units, grade{equated_select}
            FROM grades
            WHERE student_id IN ({placeholders})
            ORDER BY student_id, semester, course_name
            """,
            tuple(all_sids),
        ).fetchall()

        # تجميع الدرجات حسب الطالب
        grades_by_student: dict = defaultdict(list)
        for gr in grade_rows:
            grades_by_student[gr["student_id"]].append(gr)

        # --- 3) جلب وحدات المقررات من جدول courses (دفعة واحدة) ---
        all_course_names: set = set()
        for gr in grade_rows:
            cname = gr["course_name"] or ""
            if cname:
                all_course_names.add(cname)

        course_units_from_db: dict = {}
        if all_course_names:
            cnames_list = list(all_course_names)
            placeholders_c = ",".join("?" for _ in cnames_list)
            course_rows = cur.execute(
                f"SELECT course_name, COALESCE(units, 0) AS u FROM courses WHERE course_name IN ({placeholders_c})",
                tuple(cnames_list),
            ).fetchall()
            for cr in course_rows:
                u = int(cr["u"] or 0)
                if u > 0:
                    course_units_from_db[cr["course_name"]] = u

        # --- 4) معالجة بيانات كل طالب ---
        for sid, sinfo in students_map.items():
            student_grade_rows = grades_by_student.get(sid, [])

            transcript = OrderedDict()
            gpa_by_semester: dict = defaultdict(list)
            best_map: dict = {}
            equated_semesters: set[str] = set()

            for row in student_grade_rows:
                sem = row["semester"] or ""
                course_name = row["course_name"] or ""
                course_code = row["course_code"] or ""
                units = row["units"] or 0
                grade = row["grade"]
                is_eq = bool(int(row["is_equated"] or 0)) if has_equated_col else False
                if is_eq and sem:
                    equated_semesters.add(sem)

                transcript.setdefault(sem, []).append({
                    "course_name": course_name,
                    "course_code": course_code,
                    "units": units,
                    "grade": grade,
                    "is_equated": is_eq,
                })

                if grade is not None:
                    gpa_by_semester[sem].append((grade, units))

                if grade is not None:
                    if course_name not in best_map or grade > best_map[course_name]["best_grade"]:
                        best_map[course_name] = {"best_grade": grade, "units": units}
                    else:
                        if units and (not best_map[course_name]["units"] or units > best_map[course_name]["units"]):
                            best_map[course_name]["units"] = units

            semester_gpas: dict = {}
            for sem, lst in gpa_by_semester.items():
                total_units_sem = sum(max(u, 0) for _, u in lst)
                semester_gpas[sem] = (
                    round(
                        sum(g * max(u, 0) for g, u in lst) / total_units_sem,
                        2,
                    )
                    if total_units_sem
                    else 0.0
                )

            # الوحدات المنجزة لكل فصل دراسي
            semester_completed_units: dict = {}
            for sem, courses_list in transcript.items():
                sem_completed = 0
                for c in courses_list:
                    u = max(c.get("units") or 0, 0)
                    if u <= 0 and (c.get("course_name") or "") in course_units_from_db:
                        u = course_units_from_db[c["course_name"]]
                    g = c.get("grade")
                    if g is not None and float(g) >= PASSING_GRADE:
                        sem_completed += max(0, u)
                semester_completed_units[sem] = int(sem_completed)

            total_points = 0.0
            total_units = 0.0
            completed_units = 0
            for course_name, info in best_map.items():
                units = max(info["units"] or 0, 0)
                if units <= 0 and course_name in course_units_from_db:
                    units = course_units_from_db[course_name]
                grade_best = info["best_grade"]
                passed = grade_best is not None and grade_best >= PASSING_GRADE
                total_units += units
                total_points += (grade_best * units) if grade_best is not None else 0.0
                if passed:
                    completed_units += units
            cumulative_gpa = round(total_points / total_units, 2) if total_units else 0.0
            completed_units = int(completed_units)

            transcript = _reorder_transcript_dict(transcript)
            ordered_semesters = list(transcript.keys())
            semester_cumulative_gpas = build_semester_cumulative_gpas(ordered_semesters, transcript)

            transfer_kind = (sinfo.get("transfer_kind") or "").strip().lower()
            transfer_label = (sinfo.get("transfer_from_label") or "").strip()
            transfer_dept = sinfo.get("transfer_from_department_id")
            try:
                transfer_dept_out = int(transfer_dept) if transfer_dept not in (None, "") else None
            except (TypeError, ValueError):
                transfer_dept_out = None
            transfer_badge = ""
            if transfer_kind == "internal" and transfer_label:
                transfer_badge = f"منتقل — من قسم {transfer_label}"
            elif transfer_kind == "external" and transfer_label:
                transfer_badge = f"منتقل — من {transfer_label}"
            elif transfer_kind in ("internal", "external"):
                transfer_badge = "منتقل — لديه معادلة"

            result[sid] = {
                "student_id": sid,
                "student_name": sinfo["student_name"],
                "graduation_plan": sinfo["graduation_plan"],
                "join_term": sinfo["join_term"],
                "join_year": sinfo["join_year"],
                "transcript": transcript,
                "ordered_semesters": ordered_semesters,
                "semester_gpas": semester_gpas,
                "semester_completed_units": semester_completed_units,
                "semester_cumulative_gpas": semester_cumulative_gpas,
                "cumulative_gpa": cumulative_gpa,
                "completed_units": completed_units,
                "equated_semesters": sorted(equated_semesters),
                "transfer": {
                    "kind": transfer_kind,
                    "department_id": transfer_dept_out,
                    "label": transfer_label,
                    "badge": transfer_badge,
                },
            }

    return result


def _normalize_student_id(value):
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    text = str(value).strip()
    if not text:
        return ""
    if text.endswith(".0"):
        text = text[:-2]
    return text


def _parse_units(value):
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return 0
    try:
        if isinstance(value, str):
            cleaned = value.strip()
            if not cleaned:
                return 0
            return max(int(round(float(cleaned.replace(",", ".")))), 0)
        return max(int(round(float(value))), 0)
    except Exception:
        return 0


def _parse_grade_value(value):
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    if isinstance(value, str):
        trimmed = value.strip()
        if not trimmed:
            return None
        if all(ch in {"/", "\\", "-"} for ch in trimmed):
            return None
        trimmed = trimmed.replace(",", ".")
        try:
            return float(trimmed)
        except ValueError:
            return None
    try:
        return float(value)
    except Exception:
        return None


def _cell_to_str(value):
    if value is None:
        return ""
    if isinstance(value, float) and math.isnan(value):
        return ""
    return str(value).strip()


def _parse_export_style_single_student(df):
    matrix = df.where(pd.notnull(df), None).values.tolist()
    if not matrix or not matrix[0]:
        return {"ok": False}

    first_label = _cell_to_str(matrix[0][0])
    if first_label != "اسم الطالب":
        return {"ok": False}

    student_name = _cell_to_str(matrix[0][1]) if len(matrix[0]) > 1 else ""
    student_id = ""
    if len(matrix) > 1 and len(matrix[1]) > 1 and _cell_to_str(matrix[1][0]) == "الرقم الدراسي":
        student_id = _normalize_student_id(matrix[1][1])

    semesters = []
    idx = 0
    total_rows = len(matrix)
    while idx < total_rows:
        row = matrix[idx]
        first = _cell_to_str(row[0]) if row else ""
        if first.startswith("الفصل"):
            sem = first.split(":", 1)[1].strip() if ":" in first else first.replace("الفصل", "", 1).strip()
            idx += 1

            # find header row
            while idx < total_rows:
                header_row = matrix[idx]
                header_label = _cell_to_str(header_row[0]) if header_row else ""
                if header_label == "المقرر":
                    idx += 1
                    break
                idx += 1

            courses = []
            while idx < total_rows:
                course_row = matrix[idx]
                if not course_row or not any(cell is not None for cell in course_row):
                    idx += 1
                    break
                course_name = _cell_to_str(course_row[0])
                if not course_name:
                    idx += 1
                    break
                course_code = _cell_to_str(course_row[1]) if len(course_row) > 1 else ""
                units = _parse_units(course_row[2]) if len(course_row) > 2 else 0
                grade_val = _parse_grade_value(course_row[3]) if len(course_row) > 3 else None
                courses.append({"course_name": course_name, "course_code": course_code, "units": units, "grade": grade_val})
                idx += 1

            semesters.append((sem, courses))
            continue
        idx += 1

    return {"ok": True, "student_name": student_name, "student_id": student_id, "semesters": semesters}


@grades_bp.route("/import/single", methods=["POST"])
@rate_limit(max_requests=10, window_seconds=300, enabled=_RL_PROD, per_user=True)
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def import_single_student():
    return jsonify({
        "status": "error",
        "code": "IMPORT_DISABLED",
        "message": "استيراد كشف الدرجات لم يعد متاحاً — استخدم إدخال/تعديل درجات الفصل.",
    }), 410
    # expects form with file (excel) and optional student_id/semester/year/changed_by
    file = request.files.get("file")
    sid = request.form.get("student_id")
    semester = request.form.get("semester") or ""
    year = request.form.get("year") or ""
    changed_by = request.form.get("changed_by") or "importer"

    if not file:
        return jsonify({"status": "error", "message": "ملف مفقود"}), 400
    try:
        df = pd.read_excel(file, header=None)
    except Exception as exc:
        return jsonify({"status": "error", "message": f"فشل قراءة ملف Excel: {exc}"}), 400

    parsed = _parse_export_style_single_student(df)
    if not parsed.get("ok"):
        return jsonify({"status": "error", "message": "تنسيق الملف غير مدعوم"}), 400

    sem_label = semester
    if year:
        sem_label = f"{semester} {year}".strip()

    return _import_export_style_single_student(parsed, sid, None, sem_label, changed_by)


@grades_bp.route("/import/transcript", methods=["POST"])
@rate_limit(max_requests=10, window_seconds=300, enabled=_RL_PROD, per_user=True)
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def import_transcript():
    """
    Alias لمسار استيراد كشف درجات طالب واحد باستخدام نفس منطق /import/single
    حتى يتوافق مع واجهة transcript.html التي تستدعي /grades/import/transcript.
    """
    return import_single_student()


def _import_export_style_single_student(parsed, student_id_override, student_name_override, provided_semester, changed_by):
    student_id_file = parsed.get("student_id") or ""
    student_name_file = parsed.get("student_name") or ""
    semesters = parsed.get("semesters") or []

    if not semesters:
        return jsonify({"status": "error", "message": "الملف لا يحتوي على فصول دراسية صالحة"}), 400

    if student_id_override and student_id_file and student_id_override != student_id_file:
        return jsonify({"status": "error", "message": "رقم الطالب في الملف لا يطابق الرقم المحدد"}), 400

    student_id = student_id_override or student_id_file
    if not student_id:
        return jsonify({"status": "error", "message": "تعذر تحديد رقم الطالب من الملف أو الحقول"}), 400

    student_name = student_name_override or student_name_file

    normalized_semesters = []
    default_semester = (provided_semester or "").strip()
    for sem_name, courses in semesters:
        sem = (sem_name or "").strip()
        if not sem:
            sem = default_semester
        if not sem:
            return jsonify({"status": "error", "message": "أحد الفصول في الملف يفتقد للاسم ولا يوجد فصل بديل محدد"}), 400
        filtered_courses = [c for c in courses if c.get("course_name")]
        if filtered_courses:
            normalized_semesters.append((sem, filtered_courses))

    if not normalized_semesters:
        return jsonify({"status": "error", "message": "لا توجد مقررات صالحة للاستيراد"}), 400

    with get_connection() as conn:
        cur = conn.cursor()

        if student_name:
            cur.execute(
                """
                INSERT INTO students (student_id, student_name)
                VALUES (?, ?)
                ON CONFLICT(student_id) DO UPDATE SET student_name = excluded.student_name
                """,
                (student_id, student_name),
            )
        else:
            cur.execute(
                """
                INSERT INTO students (student_id, student_name)
                VALUES (?, COALESCE((SELECT student_name FROM students WHERE student_id = ?), ''))
                ON CONFLICT (student_id) DO NOTHING
                """,
                (student_id, student_id),
            )

        inserted_total = 0
        now_iso = datetime.datetime.utcnow().isoformat()

        for sem, courses in normalized_semesters:
            existing_rows = cur.execute(
                "SELECT course_name, grade FROM grades WHERE student_id = ? AND semester = ?",
                (student_id, sem),
            ).fetchall()
            existing_map = {row[0]: row[1] for row in existing_rows}

            for course in courses:
                cname = course.get("course_name") or ""
                if not cname:
                    continue
                ccode_in = (course.get("course_code") or "").strip()
                resolved = _resolve_catalog_course(cur, course_name=cname, course_code=ccode_in)
                cname = resolved["course_name"]
                ccode = resolved["course_code"]
                units = int(resolved["units"] or 0)
                grade_val = course.get("grade")

                if grade_val is not None and (grade_val < 0 or grade_val > 100):
                    conn.rollback()
                    return jsonify({"status": "error", "message": f"الدرجة للمقرر {cname} في الفصل {sem} يجب أن تكون بين 0 و 100"}), 400

                old_grade = existing_map.get(cname)
                new_grade_float = float(grade_val) if grade_val is not None else None
                # إذا كان السجل موجوداً بنفس الدرجة لنفس الطالب/الفصل/المقرر فلا نكرر ولا نحدّث
                if old_grade is not None and new_grade_float is not None:
                    if abs(float(old_grade) - new_grade_float) < 1e-6:
                        continue
                elif old_grade is None and new_grade_float is None:
                    continue

                cur.execute(
                    """
                    INSERT INTO grade_audit (student_id, semester, course_name, old_grade, new_grade, changed_by, ts)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        student_id,
                        sem,
                        cname,
                        float(old_grade) if old_grade is not None else None,
                        new_grade_float,
                        changed_by,
                        now_iso,
                    ),
                )

                cur.execute(
                    """
                    INSERT INTO grades (student_id, semester, course_name, course_code, units, grade)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT (student_id, semester, course_name) DO UPDATE SET
                        course_code = EXCLUDED.course_code,
                        units = EXCLUDED.units,
                        grade = EXCLUDED.grade
                    """,
                    (
                        student_id,
                        sem,
                        cname,
                        ccode,
                        units,
                        new_grade_float,
                    ),
                )
                inserted_total += 1

        conn.commit()

    sem_list = [sem for sem, _ in normalized_semesters]
    return jsonify({"status": "ok", "message": f"تم استيراد {inserted_total} درجة", "student_id": student_id, "semesters": sem_list}), 200


@grades_bp.route("/update", methods=["POST"])
@rate_limit(max_requests=60, window_seconds=60, enabled=_RL_PROD, per_user=True)
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def update_grade():
    from backend.core.capability_gates import capability_forbidden, session_has_capability

    if not session_has_capability("can_manage_transcript_admin"):
        return capability_forbidden("إدارة كشف الدرجات غير مسموحة لهذا الدور")
    data = request.get_json(force=True)
    sid = data.get("student_id")
    semester = data.get("semester")
    course = data.get("course_name")  # الاسم الحالي في جدول grades (لتعريف السطر)
    new_course_name = (data.get("new_course_name") or "").strip()  # الاسم الجديد عند اختيار مقرر من القائمة
    new_grade_raw = data.get("grade")
    new_course_code = (data.get("course_code") or "").strip()
    reason_raw = data.get("reason")

    if not sid or not semester or not course:
        return jsonify({"status": "error", "message": "student_id و semester و course_name مطلوبة"}), 400

    ok, val_or_msg = validate_grade_value(new_grade_raw)
    if not ok:
        return jsonify({"status": "error", "message": val_or_msg}), 400
    new_grade = val_or_msg

    with get_connection() as conn:
        cur = conn.cursor()
        try:
            _assert_transcript_edit_student_scope(conn, str(sid).strip())
            reason = _require_post_publish_reason(
                reason_raw, required=_is_hod_transcript_editor()
            )
        except ValueError as exc:
            return jsonify({"status": "error", "message": str(exc)}), 400
        changed_by = _audit_changed_by(
            reason=reason,
            kind="post_publish" if reason else "transcript",
        )
        # fetch existing grade row to preserve course_code and units if present
        existing = cur.execute(
            "SELECT course_code, units, grade FROM grades WHERE student_id=? AND semester=? AND course_name=?",
            (sid, semester, course),
        ).fetchone()

        old_grade = None
        course_code_to_use = ""
        units_to_use = 0

        if existing:
            try:
                # sqlite Row supports mapping access
                old_grade = existing[2] if len(existing) > 2 else existing['grade']
            except Exception:
                old_grade = (existing['grade'] if 'grade' in existing.keys() else None)

            try:
                course_code_to_use = existing[0] if len(existing) > 0 else (existing['course_code'] if 'course_code' in existing.keys() else "")
            except Exception:
                course_code_to_use = existing['course_code'] if 'course_code' in existing.keys() else ""

            try:
                units_to_use = int(existing[1]) if len(existing) > 1 and existing[1] is not None else (int(existing['units']) if 'units' in existing.keys() and existing['units'] is not None else 0)
            except Exception:
                try:
                    units_to_use = int(existing['units']) if 'units' in existing.keys() and existing['units'] is not None else 0
                except Exception:
                    units_to_use = 0
        # اسم المقرر الذي سنحفظ به بعد التصحيح (قد يختلف عن الاسم القادم من الواجهة)
        course_name_final = course

        if new_course_name:
            course_name_final = new_course_name

        # ربط الاسم/الرمز بدليل المقررات + overlay قسم الطالب/تصنيف الفصل
        catalog_name = (course_name_final or "").strip()
        catalog_code = (new_course_code or course_code_to_use or "").strip()
        dept_ctx = _transcript_department_context(conn, str(sid).strip(), str(semester).strip())
        if catalog_name or catalog_code:
            try:
                resolved = _resolve_catalog_course(
                    cur,
                    course_name=catalog_name,
                    course_code=catalog_code,
                    department_id=dept_ctx,
                    conn=conn,
                )
            except ValueError as first_err:
                if catalog_code and catalog_name:
                    try:
                        resolved = _resolve_catalog_course(
                            cur,
                            course_name=catalog_name,
                            course_code="",
                            department_id=dept_ctx,
                            conn=conn,
                        )
                    except ValueError:
                        return jsonify({"status": "error", "message": str(first_err)}), 400
                else:
                    return jsonify({"status": "error", "message": str(first_err)}), 400
            course_name_final = resolved["course_name"]
            course_code_to_use = resolved["course_code"]
            if resolved.get("units") is not None:
                units_to_use = int(resolved["units"])

        # إذا تغير اسم المقرر النهائي عن الاسم المسجل حالياً، نحذف السطر القديم لتفادي ازدواجية (اسم قديم + اسم صحيح)
        if course_name_final != course:
            cur.execute(
                "DELETE FROM grades WHERE student_id=? AND semester=? AND course_name=?",
                (sid, semester, course),
            )

        try:
            cur.execute(
                "INSERT INTO grade_audit (student_id, semester, course_name, old_grade, new_grade, changed_by, ts) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    sid,
                    semester,
                    course_name_final,
                    old_grade,
                    (float(new_grade) if new_grade is not None else None),
                    changed_by,
                    datetime.datetime.utcnow().isoformat(),
                ),
            )
        except Exception:
            # بيئات اختبار قديمة بلا جدول grade_audit
            pass

        cur.execute(
            """
            INSERT INTO grades (student_id, semester, course_name, course_code, units, grade)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (student_id, semester, course_name) DO UPDATE SET
                course_code = EXCLUDED.course_code,
                units = EXCLUDED.units,
                grade = EXCLUDED.grade
            """,
            (
                sid,
                semester,
                course_name_final,
                course_code_to_use or "",
                int(units_to_use or 0),
                (float(new_grade) if new_grade is not None else None),
            ),
        )
        conn.commit()

    return jsonify({"status": "ok", "message": "تم تعديل الدرجة"}), 200


@grades_bp.route("/course_mapping_issues", methods=["GET"])
@role_required(*ACADEMIC_REPORT_STAFF_ROLES)
def course_mapping_issues():
    """
    يعرض سجلات grades غير المطابقة مع دليل المقررات.
    الحالات:
      - missing_code: لا يوجد رمز مقرر في السجل
      - invalid_code: الرمز غير موجود في دليل المقررات
      - name_code_mismatch: الرمز صحيح لكن الاسم لا يطابق اسم المقرر في الدليل
    """
    semester = (request.args.get("semester") or "").strip()
    sid = (request.args.get("student_id") or "").strip()
    actor = (session.get("user") or session.get("username") or "").strip()
    with get_connection() as conn:
        if sid and not student_in_actor_scope(conn, sid, actor):
            return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
        cur = conn.cursor()
        sql = """
        SELECT g.student_id,
               COALESCE(s.student_name,'') AS student_name,
               g.semester,
               g.course_name,
               COALESCE(g.course_code,'') AS course_code,
               COALESCE(g.units,0) AS units,
               g.grade,
               cc.course_name AS code_course_name,
               COALESCE(cc.course_code,'') AS code_course_code,
               COALESCE(cc.units,0) AS code_units,
               cn.course_name AS name_course_name,
               COALESCE(cn.course_code,'') AS name_course_code,
               COALESCE(cn.units,0) AS name_units
        FROM grades g
        LEFT JOIN students s ON s.student_id = g.student_id
        LEFT JOIN courses cc
          ON LOWER(TRIM(COALESCE(g.course_code,''))) <> ''
         AND LOWER(TRIM(cc.course_code)) = LOWER(TRIM(g.course_code))
        LEFT JOIN courses cn
          ON LOWER(TRIM(cn.course_name)) = LOWER(TRIM(g.course_name))
        WHERE 1=1
        """
        params = []
        st_scope_sql, st_scope_params = resolve_scope_sql_for_aliased_student(conn, actor, "s")
        if st_scope_sql:
            sql += f" AND ({st_scope_sql})"
            params.extend(st_scope_params)
        course_scope_sql, course_scope_params = resolve_registration_course_scope_sql(
            conn, actor, registration_course_col="g.course_name"
        )
        if course_scope_sql:
            sql += course_scope_sql
            params.extend(course_scope_params)
        if semester:
            sql += " AND g.semester = ?"
            params.append(semester)
        if sid:
            sql += " AND g.student_id = ?"
            params.append(sid)
        sql += " ORDER BY g.semester DESC, g.student_id, g.course_name"
        rows = cur.execute(sql, params).fetchall()

    items = []
    stats = {"missing_code": 0, "invalid_code": 0, "name_code_mismatch": 0, "total_issues": 0}
    for r in rows or []:
        d = dict(r)
        code = (d.get("course_code") or "").strip()
        g_name = (d.get("course_name") or "").strip()
        code_name = (d.get("code_course_name") or "").strip()
        issue = None
        if not code:
            issue = "missing_code"
        elif not code_name:
            issue = "invalid_code"
        elif code_name != g_name:
            issue = "name_code_mismatch"
        if not issue:
            continue

        suggested_name = ""
        suggested_code = ""
        suggested_units = 0
        if issue == "missing_code":
            # إن وجد المقرر بالاسم في الدليل، اقترحه
            suggested_name = (d.get("name_course_name") or "").strip()
            suggested_code = (d.get("name_course_code") or "").strip()
            suggested_units = int(d.get("name_units") or 0)
        else:
            suggested_name = code_name
            suggested_code = (d.get("code_course_code") or "").strip()
            suggested_units = int(d.get("code_units") or 0)

        stats[issue] += 1
        stats["total_issues"] += 1
        items.append({
            "student_id": d.get("student_id"),
            "student_name": d.get("student_name") or "",
            "semester": d.get("semester") or "",
            "course_name": g_name,
            "course_code": code,
            "units": int(d.get("units") or 0),
            "grade": d.get("grade"),
            "issue_type": issue,
            "suggested_course_name": suggested_name,
            "suggested_course_code": suggested_code,
            "suggested_units": suggested_units,
        })

    return jsonify({"status": "ok", "items": items, "stats": stats}), 200


@grades_bp.route("/course_mapping_fix", methods=["POST"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def course_mapping_fix():
    """
    تصحيح ربط مقرر في grades عبر اختيار مقرر معتمد من دليل المقررات.
    body:
      - student_id, semester, current_course_name
      - target_course_name (مطلوب)
      - changed_by (اختياري)
    """
    try:
        data = request.get_json(force=True) or {}
        sid = (data.get("student_id") or "").strip()
        semester = (data.get("semester") or "").strip()
        current_name = (data.get("current_course_name") or "").strip()
        target_name = (data.get("target_course_name") or "").strip()
        changed_by = (data.get("changed_by") or session.get("user") or "mapping-fix").strip()
        if not sid or not semester or not current_name or not target_name:
            return jsonify({"status": "error", "message": "student_id و semester و current_course_name و target_course_name مطلوبة"}), 400

        with get_connection() as conn:
            try:
                _assert_transcript_edit_student_scope(conn, sid)
            except ValueError as exc:
                return jsonify({"status": "error", "message": str(exc)}), 403
            cur = conn.cursor()
            row = cur.execute(
                "SELECT grade FROM grades WHERE student_id=? AND semester=? AND course_name=? LIMIT 1",
                (sid, semester, current_name),
            ).fetchone()
            if not row:
                return jsonify({"status": "error", "message": "سجل الدرجة الحالي غير موجود"}), 404
            grade_val = row[0] if isinstance(row, (list, tuple)) else row["grade"]

            resolved = _resolve_catalog_course(cur, course_name=target_name, course_code="")
            target_name_final = resolved["course_name"]
            target_code = resolved["course_code"]
            target_units = int(resolved["units"] or 0)

            if target_name_final != current_name:
                conflict = cur.execute(
                    "SELECT 1 FROM grades WHERE student_id=? AND semester=? AND course_name=? LIMIT 1",
                    (sid, semester, target_name_final),
                ).fetchone()
                if conflict:
                    return jsonify({"status": "error", "message": "يوجد سجل آخر بنفس المقرر الهدف لهذا الطالب/الفصل. يرجى دمجه يدوياً أولاً."}), 409

            cur.execute(
                """
                UPDATE grades
                   SET course_name = ?, course_code = ?, units = ?
                 WHERE student_id = ? AND semester = ? AND course_name = ?
                """,
                (target_name_final, target_code, target_units, sid, semester, current_name),
            )

            def _to_float_or_none(v):
                if v is None:
                    return None
                try:
                    return float(v)
                except Exception:
                    return None

            cur.execute(
                "INSERT INTO grade_audit (student_id, semester, course_name, old_grade, new_grade, changed_by, ts) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    sid,
                    semester,
                    target_name_final,
                    _to_float_or_none(grade_val),
                    _to_float_or_none(grade_val),
                    changed_by,
                    datetime.datetime.utcnow().isoformat(),
                ),
            )
            conn.commit()

        return jsonify({"status": "ok", "message": "تم تصحيح ربط المقرر بنجاح"}), 200
    except ValueError as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400
    except Exception as exc:
        try:
            current_app.logger.exception("course_mapping_fix failed")
        except Exception:
            pass
        return jsonify({"status": "error", "message": f"فشل التصحيح: {exc}"}), 500


@grades_bp.route("/rename_semester", methods=["POST"])
@role_required("admin_main")
def rename_semester():
    """
    تعديل اسم فصل في كشف الدرجات — للأدمن الرئيسي فقط.
    الاسم الجديد يُطبَّع إلى خريف/ربيع + YYYY/YYYY+1.
    """
    data = request.get_json(force=True) or {}
    old_sem = (data.get("old_semester") or "").strip()
    new_sem = (data.get("new_semester") or "").strip()
    term_name = (data.get("term_name") or "").strip()
    term_year = (data.get("term_year") or "").strip()
    if not old_sem:
        return jsonify({"status": "error", "message": "old_semester مطلوب"}), 400
    from backend.services.term_engine import parse_ops_term

    if term_name or term_year:
        parsed = parse_ops_term(term_name or new_sem.split()[0] if new_sem else term_name, term_year or (new_sem.split()[-1] if new_sem else ""))
    else:
        parts = new_sem.split(None, 1)
        parsed = parse_ops_term(parts[0], parts[1]) if len(parts) == 2 else parse_ops_term(new_sem, "")
    if not parsed:
        return jsonify(
            {
                "status": "error",
                "message": "الفصل الجديد غير صالح — اختر خريف/ربيع وعاماً بصيغة 2025/2026",
            }
        ), 400
    new_sem = parsed["ops_label"]
    if old_sem == new_sem:
        return jsonify({"status": "error", "message": "لا يوجد تغيير في اسم الفصل"}), 400

    with get_connection() as conn:
        cur = conn.cursor()
        cnt_row = cur.execute("SELECT COUNT(*) FROM grades WHERE semester = ?", (old_sem,)).fetchone()
        count = cnt_row[0] if cnt_row else 0
        if count == 0:
            return jsonify({"status": "error", "message": "لا توجد درجات تحمل هذا الفصل"}), 404

        cur.execute("UPDATE grades SET semester = ? WHERE semester = ?", (new_sem, old_sem))
        try:
            cur.execute("UPDATE grade_audit SET semester = ? WHERE semester = ?", (new_sem, old_sem))
        except Exception:
            pass
        conn.commit()

        try:
            log_activity(
                action="rename_semester",
                details=f"old={old_sem}, new={new_sem}, rows={count}",
            )
        except Exception:
            pass

    return jsonify({"status": "ok", "message": f"تم تحديث اسم الفصل إلى '{new_sem}' لعدد {count} سجل/سجلات."}), 200


@grades_bp.route("/transcript/<student_id>")
@login_required
def get_transcript(student_id):
    # الطالب لا يمكنه عرض إلا سجله الخاص
    user_role = session.get("user_role")
    if user_role == "student":
        sid_session = session.get("student_id") or session.get("user")
        if sid_session != student_id:
            return jsonify({
                "status": "error",
                "message": "لا يمكنك عرض سجل طالب آخر",
                "code": "FORBIDDEN"
            }), 403
    with get_connection() as conn:
        if not _student_in_effective_scope(conn, str(student_id or "").strip()):
            return jsonify({
                "status": "error",
                "message": "لا يمكن عرض هذا السجل: الطالب خارج نطاق قسمك أو نطاق العمل المعتمد.",
                "code": "FORBIDDEN",
            }), 403
    # المشرف يمكنه عرض سجلات الطلبة المسندين إليه فقط
    sup_eff = current_supervisor_effective()
    if sup_eff:
        instructor_id = session.get("instructor_id")
        if not instructor_id:
            return jsonify({
                "status": "error",
                "message": "لا يوجد ربط بين حسابك وعضو هيئة تدريس",
                "code": "FORBIDDEN"
            }), 403
        with get_connection() as conn:
            cur = conn.cursor()
            row = cur.execute(
                "SELECT 1 FROM student_supervisor WHERE student_id = ? AND instructor_id = ? LIMIT 1",
                (student_id, instructor_id),
            ).fetchone()
            if not row:
                return jsonify({
                    "status": "error",
                    "message": "لا يمكنك عرض سجل طالب غير مُسند إليك",
                    "code": "FORBIDDEN"
                }), 403
    # الأستاذ (غير المشرف) يمكنه عرض سجلات الطلاب المرتبطين بمقرراته في الفصل الحالي فقط
    if user_role == "instructor" and not sup_eff:
        instructor_id = session.get("instructor_id")
        if not instructor_id:
            return jsonify({
                "status": "error",
                "message": "لا يوجد ربط بين حسابك وعضو هيئة تدريس",
                "code": "FORBIDDEN"
            }), 403
        with get_connection() as conn:
            cur = conn.cursor()
            instr_row = cur.execute(
                "SELECT name FROM instructors WHERE id = ? LIMIT 1",
                (instructor_id,),
            ).fetchone()
            if not instr_row:
                return jsonify({
                    "status": "error",
                    "message": "لا يمكن تحديد المدرّس المرتبط بحسابك",
                    "code": "FORBIDDEN"
                }), 403
            instructor_name = instr_row[0]

            term_name, term_year = get_current_term(conn=conn)
            semester_label = f"{(term_name or '').strip()} {(term_year or '').strip()}".strip()
            if not semester_label:
                return jsonify({
                    "status": "error",
                    "message": "لا يمكن تحديد الفصل الحالي",
                    "code": "FORBIDDEN"
                }), 403

            allowed = cur.execute(
                """
                SELECT 1
                FROM registrations r
                JOIN schedule s ON r.course_name = s.course_name
                WHERE r.student_id = ?
                  AND s.semester = ?
                  AND s.instructor = ?
                LIMIT 1
                """,
                (student_id, semester_label, instructor_name),
            ).fetchone()
            if not allowed:
                return jsonify({
                    "status": "error",
                    "message": "لا يمكنك عرض سجل طالب غير مسند إلى مقرراتك في الفصل الحالي",
                    "code": "FORBIDDEN"
                }), 403
    data = _load_transcript_data(student_id)
    user_role = session.get("user_role")
    if user_role == "student":
        with get_connection() as conn:
            from backend.services.grade_publication import (
                filter_transcript_for_student_visibility,
                student_term_grade_details,
            )

            term_name, term_year = get_current_term(conn=conn)
            current_sem = f"{(term_name or '').strip()} {(term_year or '').strip()}".strip()
            data["transcript"] = filter_transcript_for_student_visibility(
                conn,
                student_id,
                data.get("transcript") or {},
                current_semester=current_sem,
            )
            data["term_grade_details"] = student_term_grade_details(conn, student_id, current_sem)
    academic_status = _academic_status_payload_from_transcript(student_id, data)
    payload = {
        "student_id": data["student_id"],
        "student_name": data.get("student_name", ""),
        "graduation_plan": data.get("graduation_plan", ""),
        "graduation_target_units": data.get("graduation_target_units"),
        "graduation_plan_label": data.get("graduation_plan_label", ""),
        "join_term": data.get("join_term", ""),
        "join_year": data.get("join_year", ""),
        "transfer": data.get("transfer") or {"kind": "", "department_id": None, "label": "", "badge": ""},
        "equated_semesters": data.get("equated_semesters") or [],
        "semester_scopes": data.get("semester_scopes") or {},
        "transcript": data["transcript"],
        "semester_completed_units": data.get("semester_completed_units", {}),
        "semester_gpas": data["semester_gpas"],
        "cumulative_gpa": data["cumulative_gpa"],
        "completed_units": data.get("completed_units", 0),
        "ordered_semesters": data.get("ordered_semesters", []),
        "completed_units_breakdown": data.get("completed_units_breakdown", []),
        "electives_status": data.get("electives_status", {}),
        "academic_status": academic_status,
    }
    if user_role == "student" and data.get("term_grade_details") is not None:
        payload["term_grade_details"] = data.get("term_grade_details")
    return jsonify(payload)


def attach_academic_status(data: dict | None) -> dict | None:
    """إرفاق academic_status على بيانات كشف جاهزة (SSR / API)."""
    if not data:
        return data
    sid = (data.get("student_id") or "").strip()
    if not sid:
        return data
    try:
        data["academic_status"] = _academic_status_payload_from_transcript(sid, data)
    except Exception:
        data.setdefault("academic_status", {})
    return data


def _academic_status_payload_from_transcript(student_id: str, data: dict) -> dict:
    """
    حالة أكاديمية موجزة بنفس شكل /performance/status دون إعادة حساب الكشف.
    """
    from backend.services.performance import (
        _compute_status,
        _override_status_by_enrollment,
    )

    ordered = data.get("ordered_semesters", []) or []
    sem_gpas = data.get("semester_gpas", {}) or {}
    cumulative_gpa = data.get("cumulative_gpa", 0.0)
    completed_units = int(data.get("completed_units") or 0)
    status = _compute_status(
        ordered,
        sem_gpas,
        cumulative_gpa,
        semester_cumulative_gpas=data.get("semester_cumulative_gpas") or {},
        transcript=data.get("transcript") or {},
        transfer=data.get("transfer") or {},
        equated_semesters=data.get("equated_semesters") or [],
    )

    enrollment_status = "active"
    has_extra = False
    extra_note = ""
    try:
        with get_connection() as conn:
            cur = conn.cursor()
            cols = fetch_table_columns(conn, "students")
            if "enrollment_status" in cols:
                row = cur.execute(
                    "SELECT COALESCE(enrollment_status,'active') FROM students WHERE student_id = ?",
                    (student_id,),
                ).fetchone()
                enrollment_status = row[0] if row else "active"
            status = _override_status_by_enrollment(enrollment_status, status)
            exc_row = cur.execute(
                """
                SELECT id, type, note, is_active
                FROM student_exceptions
                WHERE student_id = ? AND type = 'extra_chance'
                ORDER BY id DESC
                LIMIT 1
                """,
                (student_id,),
            ).fetchone()
            has_extra = bool(exc_row and exc_row[3])
            extra_note = exc_row[2] if exc_row else ""
    except Exception:
        pass

    return {
        "status_code": status.get("code"),
        "status_label": status.get("label") or "",
        "semester_warning_count": int(status.get("semester_warning_count") or 0),
        "cumulative_warning_count": int(status.get("cumulative_warning_count") or 0),
        "semester_warning_limit": int(status.get("semester_warning_limit") or 4),
        "cumulative_warning_limit": int(status.get("cumulative_warning_limit") or 3),
        "dismissal_track": status.get("dismissal_track"),
        "internal_transfer_semester_reset": bool(status.get("internal_transfer_semester_reset")),
        "cumulative_gpa": cumulative_gpa,
        "completed_units": completed_units,
        "extra_chance": has_extra,
        "extra_chance_note": extra_note or "",
    }


def _compute_academic_status(student_id: str, data: dict):
    """
    حساب ملاحظة أكاديمية مختصرة (إنذارات/احتمال فصل) + فرصة استثنائية إن وُجدت.
    منطق موحّد مع performance._compute_status.
    """
    from backend.services.performance import _compute_status

    ordered = data.get("ordered_semesters", []) or []
    sem_gpas = data.get("semester_gpas", {}) or {}
    cumulative_gpa = data.get("cumulative_gpa", 0.0)
    status = _compute_status(
        ordered,
        sem_gpas,
        cumulative_gpa,
        semester_cumulative_gpas=data.get("semester_cumulative_gpas") or {},
        transcript=data.get("transcript") or {},
        transfer=data.get("transfer") or {},
        equated_semesters=data.get("equated_semesters") or [],
    )
    label = status.get("label") or "لا توجد بيانات درجات"

    extra_chance = False
    extra_note = ""
    try:
        with get_connection() as conn:
            cur = conn.cursor()
            row = cur.execute(
                """
                SELECT id, type, note, is_active
                FROM student_exceptions
                WHERE student_id = ? AND type = 'extra_chance'
                ORDER BY id DESC
                LIMIT 1
                """,
                (student_id,),
            ).fetchone()
            if row and row[3]:
                extra_chance = True
                extra_note = row[2] or ""
    except Exception:
        extra_chance = False
        extra_note = ""

    return {
        "label": label,
        "extra_chance": extra_chance,
        "extra_note": extra_note,
        "semester_warning_count": int(status.get("semester_warning_count") or 0),
        "cumulative_warning_count": int(status.get("cumulative_warning_count") or 0),
        "dismissal_track": status.get("dismissal_track"),
    }


def _export_transcript_excel(data, academic_status=None):
    buf = io.BytesIO()
    now = datetime.datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    filename = f"transcript_{data['student_id']}_{now}.xlsx"

    with pd.ExcelWriter(buf, engine="xlsxwriter") as writer:
        workbook = writer.book
        worksheet = workbook.add_worksheet("Transcript")
        writer.sheets["Transcript"] = worksheet

        bold = workbook.add_format({"bold": True})
        header_fmt = workbook.add_format({"bold": True, "bg_color": "#f0f0f0"})
        number_fmt = workbook.add_format({"num_format": "0.00"})

        row = 0
        worksheet.write(row, 0, "اسم الطالب", bold)
        worksheet.write(row, 1, data.get("student_name") or "")
        row += 1
        worksheet.write(row, 0, "الرقم الدراسي", bold)
        worksheet.write(row, 1, data.get("student_id") or "")
        row += 1
        worksheet.write(row, 0, "المعدل التراكمي", bold)
        worksheet.write(row, 1, data.get("cumulative_gpa") or 0, number_fmt)
        row += 1
        worksheet.write(row, 0, "الوحدات المنجزة", bold)
        worksheet.write(row, 1, data.get("completed_units") or 0)
        row += 2

        transcript = data.get("transcript", {})
        semester_gpas = data.get("semester_gpas", {})
        ordered_semesters = data.get("ordered_semesters", [])

        if not ordered_semesters:
            worksheet.write(row, 0, "لا توجد بيانات درجات متاحة", bold)
            row += 2
        else:
            for sem in ordered_semesters:
                worksheet.write(row, 0, f"الفصل: {sem}", bold)
                worksheet.write(row, 4, "المعدل الفصلي", bold)
                worksheet.write(row, 5, semester_gpas.get(sem, 0.0), number_fmt)

                # مجاميع وحدات ودرجات الفصل
                sem_courses = transcript.get(sem, []) or []
                sem_units = 0
                sem_points = 0.0
                for course in sem_courses:
                    u = int(course.get("units") or 0)
                    g = course.get("grade")
                    sem_units += u
                    if g is not None:
                        try:
                            sem_points += float(g) * u
                        except Exception:
                            pass
                worksheet.write(row, 6, "مجموع وحدات الفصل", bold)
                worksheet.write(row, 7, sem_units)
                worksheet.write(row, 8, "مجموع الدرجات", bold)
                worksheet.write(row, 9, sem_points, number_fmt)
                row += 1

                headers = ["المقرر", "الرمز", "الوحدات", "الدرجة"]
                for col, title in enumerate(headers):
                    worksheet.write(row, col, title, header_fmt)
                row += 1

        # ملاحظات أكاديمية في نهاية الكشف
        if academic_status:
            note = academic_status.get("label") or ""
            if academic_status.get("extra_chance"):
                note += (" — " if note else "") + "فرصة استثنائية"
                extra = academic_status.get("extra_note") or ""
                if extra:
                    note += f" ({extra})"
            worksheet.write(row, 0, "ملاحظات أكاديمية", bold)
            worksheet.write(row, 1, note)
            row += 1

        # ملاحظة رسمية عامة
        formal_note = (
            "هذا الكشف لغرض المتابعة الداخلية فقط، ولا يُعتد به لأي إجراءات رسمية مثل النقل أو التسجيل الخارجي. "
            "الإجراء الأكاديمي والمالي الرسمي يتم حصراً عن طريق مكتب المسجّل ومكتب الدراسة والامتحانات بالكلية."
        )
        worksheet.write(row, 0, "تنبيه رسمي", bold)
        worksheet.write(row, 1, formal_note)
        worksheet.set_column(0, 0, 32)
        worksheet.set_column(1, 1, 16)
        worksheet.set_column(2, 3, 12)
        worksheet.set_column(4, 5, 18)
        worksheet.set_column(6, 9, 18)

    buf.seek(0)
    return send_file(
        buf,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=filename,
    )


def _assert_can_export_transcript(student_id: str):
    """
    فحص صلاحيات تصدير/معاينة الكشف.
    يعيد (response, status_code) عند الرفض، أو None عند السماح.
    """
    user_role = session.get("user_role")
    if user_role == "student":
        sid_session = session.get("student_id") or session.get("user")
        if sid_session != student_id:
            return (
                jsonify({
                    "status": "error",
                    "message": "لا يمكنك تصدير سجل طالب آخر",
                    "code": "FORBIDDEN",
                }),
                403,
            )
    with get_connection() as conn:
        if not _student_in_effective_scope(conn, str(student_id or "").strip()):
            return (
                jsonify({
                    "status": "error",
                    "message": "لا يمكن تصدير هذا السجل: الطالب خارج نطاق قسمك أو نطاق العمل المعتمد.",
                    "code": "FORBIDDEN",
                }),
                403,
            )

    sup_eff = current_supervisor_effective()
    if sup_eff:
        instructor_id = session.get("instructor_id")
        if not instructor_id:
            return (
                jsonify({
                    "status": "error",
                    "message": "لا يوجد ربط بين حسابك وعضو هيئة تدريس",
                    "code": "FORBIDDEN",
                }),
                403,
            )
        with get_connection() as conn:
            cur = conn.cursor()
            row = cur.execute(
                "SELECT 1 FROM student_supervisor WHERE student_id = ? AND instructor_id = ? LIMIT 1",
                (student_id, instructor_id),
            ).fetchone()
            if not row:
                return (
                    jsonify({
                        "status": "error",
                        "message": "لا يمكنك تصدير سجل طالب غير مُسند إليك",
                        "code": "FORBIDDEN",
                    }),
                    403,
                )

    if user_role == "instructor" and not current_supervisor_effective():
        instructor_id = session.get("instructor_id")
        if not instructor_id:
            return (
                jsonify({
                    "status": "error",
                    "message": "لا يوجد ربط بين حسابك وعضو هيئة تدريس",
                    "code": "FORBIDDEN",
                }),
                403,
            )
        with get_connection() as conn:
            cur = conn.cursor()
            instr_row = cur.execute(
                "SELECT name FROM instructors WHERE id = ? LIMIT 1",
                (instructor_id,),
            ).fetchone()
            if not instr_row:
                return (
                    jsonify({
                        "status": "error",
                        "message": "لا يمكن تحديد المدرّس المرتبط بحسابك",
                        "code": "FORBIDDEN",
                    }),
                    403,
                )
            instructor_name = instr_row[0]

            term_name, term_year = get_current_term(conn=conn)
            semester_label = f"{(term_name or '').strip()} {(term_year or '').strip()}".strip()
            if not semester_label:
                return (
                    jsonify({
                        "status": "error",
                        "message": "لا يمكن تحديد الفصل الحالي",
                        "code": "FORBIDDEN",
                    }),
                    403,
                )

            allowed = cur.execute(
                """
                SELECT 1
                FROM registrations r
                JOIN schedule s ON r.course_name = s.course_name
                WHERE r.student_id = ?
                  AND s.semester = ?
                  AND s.instructor = ?
                LIMIT 1
                """,
                (student_id, semester_label, instructor_name),
            ).fetchone()
            if not allowed:
                return (
                    jsonify({
                        "status": "error",
                        "message": "لا يمكنك تصدير سجل طالب غير مسند إلى مقرراتك في الفصل الحالي",
                        "code": "FORBIDDEN",
                    }),
                    403,
                )
    return None


def _semester_totals_from_transcript(transcript: dict) -> dict:
    semester_totals = {}
    for sem, courses in (transcript or {}).items():
        sem_units = 0
        sem_points = 0.0
        for course in courses or []:
            u = int(course.get("units") or 0)
            g = course.get("grade")
            sem_units += u
            if g is not None:
                try:
                    sem_points += float(g) * u
                except Exception:
                    pass
        semester_totals[sem] = {"units": sem_units, "points": sem_points}
    return semester_totals


def _prepare_transcript_export_data(student_id: str, semester_filter: str = ""):
    """بيانات الكشف الجاهزة للمعاينة/PDF/Excel مع الحالة الأكاديمية."""
    data = _load_transcript_data(student_id)
    if semester_filter:
        sem = semester_filter
        original_transcript = data.get("transcript", {})
        if sem in original_transcript:
            data = {
                **data,
                "transcript": {sem: original_transcript.get(sem, [])},
                "ordered_semesters": [sem],
                "semester_gpas": {
                    sem: data.get("semester_gpas", {}).get(sem, 0.0),
                },
            }
    academic_status = _compute_academic_status(student_id, data)
    semester_totals = _semester_totals_from_transcript(data.get("transcript", {}))
    return data, academic_status, semester_totals


def _transcript_html_context(
    data: dict,
    academic_status: dict,
    semester_totals: dict,
    *,
    for_pdf: bool,
    pdf_download_url: str = "",
) -> dict:
    from backend.core.arabic_export import pdf_arabic_extra_css

    return {
        "for_pdf": for_pdf,
        "student_id": data["student_id"],
        "student_name": data.get("student_name", ""),
        "transcript": data.get("transcript", {}),
        "ordered_semesters": data.get("ordered_semesters", []),
        "semester_gpas": data.get("semester_gpas", {}),
        "cumulative_gpa": data.get("cumulative_gpa", 0.0),
        "completed_units": data.get("completed_units", 0),
        "semester_totals": semester_totals,
        "academic_status": academic_status,
        "pdf_download_url": pdf_download_url or "",
        "preview_banner_title": "معاينة كشف الدرجات",
        "preview_hide_names_toggle": True,
        "pdf_arabic_css": pdf_arabic_extra_css(for_pdf=False),
        "pdf_arabic_css_print": pdf_arabic_extra_css(for_pdf=True),
    }


@grades_bp.route("/export/<student_id>/preview")
@login_required
def export_transcript_preview(student_id):
    """معاينة HTML رسمية لكشف الدرجات (طباعة / حفظ PDF) — نفس صلاحيات التصدير."""
    from flask import render_template, url_for

    denied = _assert_can_export_transcript(student_id)
    if denied is not None:
        return denied

    semester_filter = (request.args.get("semester") or "").strip()
    data, academic_status, semester_totals = _prepare_transcript_export_data(
        student_id, semester_filter
    )
    pdf_kwargs = {"student_id": student_id, "format": "pdf"}
    if semester_filter:
        pdf_kwargs["semester"] = semester_filter
    ctx = _transcript_html_context(
        data,
        academic_status,
        semester_totals,
        for_pdf=False,
        pdf_download_url=url_for("grades.export_transcript", **pdf_kwargs),
    )
    return render_template("export_transcript.html", **ctx)


@grades_bp.route("/export/<student_id>")
@login_required
def export_transcript(student_id):
    fmt = (request.args.get("format") or "excel").lower()
    mode = (request.args.get("mode") or "detailed").lower()
    semester_filter = (request.args.get("semester") or "").strip()

    denied = _assert_can_export_transcript(student_id)
    if denied is not None:
        return denied

    data, academic_status, semester_totals = _prepare_transcript_export_data(
        student_id, semester_filter
    )

    if fmt in ("excel", "xlsx"):
        if mode == "summary":
            # تصدير ملخّص: وحدات منجزة + معدل تراكمي فقط
            summary = {
                "student_id": [data.get("student_id", "")],
                "student_name": [data.get("student_name", "")],
                "completed_units": [data.get("completed_units", 0)],
                "cumulative_gpa": [data.get("cumulative_gpa", 0.0)],
            }
            df = pd.DataFrame(summary)
            return excel_response_from_df(df, filename_prefix="transcript_summary")
        return _export_transcript_excel(data, academic_status=academic_status)
    if fmt in ("text", "txt"):
        return Response(str(data), mimetype="text/plain")
    if fmt in ("pdf",):
        from flask import render_template

        ctx = _transcript_html_context(
            data,
            academic_status,
            semester_totals,
            for_pdf=True,
        )
        html = render_template("export_transcript.html", **ctx)
        return pdf_response_from_html(html, filename_prefix=f"transcript_{student_id}")
    return jsonify({"status": "error", "message": "صيغة تصدير غير مدعومة"}), 400


@grades_bp.route("/delete/semester", methods=["POST"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def delete_semester():
    """Delete all grades for a student in a semester. Records audit rows for each deleted course."""
    from backend.core.capability_gates import capability_forbidden, session_has_capability

    if not session_has_capability("can_manage_transcript_admin"):
        return capability_forbidden("إدارة كشف الدرجات غير مسموحة لهذا الدور")
    data = request.get_json(force=True)
    student_id = data.get("student_id")
    semester = data.get("semester")
    reason_raw = data.get("reason")

    if not student_id or not semester:
        return jsonify({"status": "error", "message": "student_id و semester مطلوبة"}), 400

    with get_connection() as conn:
        cur = conn.cursor()
        try:
            _assert_transcript_edit_student_scope(conn, str(student_id).strip())
            reason = _require_post_publish_reason(
                reason_raw, required=_is_hod_transcript_editor()
            )
        except ValueError as exc:
            return jsonify({"status": "error", "message": str(exc)}), 400
        changed_by = _audit_changed_by(
            reason=reason,
            kind="post_publish_delete" if reason else "transcript_delete",
        )
        rows = cur.execute(
            "SELECT course_name, grade FROM grades WHERE student_id = ? AND semester = ?",
            (student_id, semester),
        ).fetchall()

        if not rows:
            return jsonify({"status": "ok", "message": "لا توجد درجات للحذف", "deleted": 0}), 200

        now_iso = datetime.datetime.utcnow().isoformat()
        deleted = 0
        for r in rows:
            # r can be Row or tuple
            if hasattr(r, "keys"):
                cname = r["course_name"]
                oldg = r["grade"]
            else:
                cname = r[0]
                oldg = r[1] if len(r) > 1 else None

            cur.execute(
                "INSERT INTO grade_audit (student_id, semester, course_name, old_grade, new_grade, changed_by, ts) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (student_id, semester, cname, (float(oldg) if oldg is not None else None), None, changed_by, now_iso),
            )
            deleted += 1

        cur.execute(
            "DELETE FROM grades WHERE student_id = ? AND semester = ?",
            (student_id, semester),
        )
        conn.commit()

    return jsonify({"status": "ok", "message": f"تم حذف {deleted} سجل(سجلات) للفصل {semester}", "deleted": deleted}), 200


@grades_bp.route("/delete/course", methods=["POST"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def delete_course():
    """Delete a single course result for a student in a semester. Records an audit row."""
    from backend.core.capability_gates import capability_forbidden, session_has_capability

    if not session_has_capability("can_manage_transcript_admin"):
        return capability_forbidden("إدارة كشف الدرجات غير مسموحة لهذا الدور")
    data = request.get_json(force=True)
    student_id = data.get("student_id")
    semester = data.get("semester")
    course_name = data.get("course_name")
    reason_raw = data.get("reason")

    if not student_id or not semester or not course_name:
        return jsonify({"status": "error", "message": "student_id و semester و course_name مطلوبة"}), 400

    with get_connection() as conn:
        cur = conn.cursor()
        try:
            _assert_transcript_edit_student_scope(conn, str(student_id).strip())
            reason = _require_post_publish_reason(
                reason_raw, required=_is_hod_transcript_editor()
            )
        except ValueError as exc:
            return jsonify({"status": "error", "message": str(exc)}), 400
        changed_by = _audit_changed_by(
            reason=reason,
            kind="post_publish_delete" if reason else "transcript_delete",
        )
        row = cur.execute(
            "SELECT grade FROM grades WHERE student_id = ? AND semester = ? AND course_name = ?",
            (student_id, semester, course_name),
        ).fetchone()

        if not row:
            return jsonify({"status": "ok", "message": "لا يوجد سجل لهذه المادة", "deleted": 0}), 200

        old_grade = row[0] if not hasattr(row, "keys") else row["grade"]
        now_iso = datetime.datetime.utcnow().isoformat()

        cur.execute(
            "INSERT INTO grade_audit (student_id, semester, course_name, old_grade, new_grade, changed_by, ts) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (student_id, semester, course_name, (float(old_grade) if old_grade is not None else None), None, changed_by, now_iso),
        )

        cur.execute(
            "DELETE FROM grades WHERE student_id = ? AND semester = ? AND course_name = ?",
            (student_id, semester, course_name),
        )
        conn.commit()

    return jsonify({"status": "ok", "message": f"تم حذف سجل المقرر {course_name}", "deleted": 1}), 200


@grades_bp.route("/drafts/<int:draft_id>/outcome-assessment", methods=["GET", "POST"])
@role_required(*_GRADE_DRAFT_SELF_SERVICE_ROLES)
def draft_outcome_assessment(draft_id: int):
    """بنود تقييم CLO ودرجات الطلاب المرتبطة بمسودة الدرجات."""
    if _is_supervisor_role():
        return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
    from backend.core.outcome_assessment_schema import ensure_outcome_assessment_schema
    from backend.core.plo_schema import ensure_plo_enhancement_schema
    from backend.services.outcome_assessment import (
        get_scores_matrix,
        list_assessment_items,
        list_clos_for_section,
        recompute_clo_mastery,
        save_assessment_items,
        save_student_scores,
    )

    with get_connection() as conn:
        _sync_schedule_pk_col(conn)
        cur = conn.cursor()
        ensure_plo_enhancement_schema(conn)
        ensure_outcome_assessment_schema(conn)
        d_row = cur.execute("SELECT * FROM grade_drafts WHERE id = ?", (int(draft_id),)).fetchone()
        if not d_row:
            return jsonify({"status": "error", "message": "draft not found"}), 404
        if not _instructor_can_access_draft(conn, d_row):
            return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
        d = dict(d_row) if hasattr(d_row, "keys") else {}
        section_id = int(d.get("section_id") or 0)
        semester = (d.get("semester") or "").strip()
        if not section_id:
            return jsonify({"status": "error", "message": "لا توجد شعبة مرتبطة بالمسودة"}), 400
        if request.method == "GET":
            clos = list_clos_for_section(cur, section_id, conn)
            matrix = get_scores_matrix(cur, section_id, semester)
            return jsonify({
                "status": "ok",
                "section_id": section_id,
                "semester": semester,
                "clos": clos,
                "assessment_items": matrix.get("items") or [],
                "scores": matrix.get("scores") or [],
            })
        if (d.get("status") or "") not in ("Draft", "Rejected"):
            return jsonify({"status": "error", "message": "لا يمكن تعديل بنود المخرجات بعد الإرسال"}), 400
        data = request.get_json(force=True) or {}
        if "items" in data:
            save_assessment_items(cur, section_id, semester, data.get("items") or [])
        if "scores" in data:
            save_student_scores(cur, data.get("scores") or [])
        recompute_clo_mastery(cur, section_id, semester)
        conn.commit()
        matrix = get_scores_matrix(cur, section_id, semester)
    return jsonify({"status": "ok", "assessment_items": matrix.get("items") or [], "scores": matrix.get("scores") or []})


# --- نشر الدرجات: جزئي + حزمة نهائية للقسم ---


@grades_bp.route("/drafts/<int:draft_id>/publish_partial", methods=["POST"])
@role_required("instructor", "head_of_department", "admin_main", "admin")
def publish_partial_grade_draft(draft_id: int):
    """نشر درجات الجزئي (أعمال + نصفي) للطلبة."""
    with get_connection() as conn:
        from backend.services.grade_publication import publish_partial_draft

        result = publish_partial_draft(conn, int(draft_id))
    if not result.get("ok"):
        return jsonify({"status": "error", "message": result.get("message")}), int(result.get("code") or 400)
    return jsonify({"status": "ok", **result}), 200


@grades_bp.route("/hod/final_batch", methods=["GET"])
@role_required("head_of_department", "admin_main", "admin")
def hod_final_batch_summary():
    """ملخص حزمة الدرجات النهائية للقسم + نسبة الإنجاز."""
    with get_connection() as conn:
        from backend.services.grade_publication import (
            _hod_department_id,
            build_hod_final_batch_summary,
            ensure_grade_publication_schema,
        )

        ensure_grade_publication_schema(conn)
        actor = _current_user_name()
        dept_id = _hod_department_id(conn, actor)
        if dept_id is None:
            return jsonify({"status": "error", "message": "لا يمكن تحديد قسمك"}), 403
        semester = _current_semester_label(conn)
        summary = build_hod_final_batch_summary(
            conn, department_id=int(dept_id), semester=semester, actor=actor
        )
    return jsonify({"status": "ok", **summary}), 200


@grades_bp.route("/hod/final_batch/submit", methods=["POST"])
@role_required("head_of_department", "admin_main", "admin")
def hod_submit_final_batch():
    """إرسال حزمة الدرجات النهائية للعميد بعد اكتمال 100%."""
    data = request.get_json(force=True) or {}
    with get_connection() as conn:
        from backend.services.grade_publication import (
            _hod_department_id,
            ensure_grade_publication_schema,
            submit_department_batch_to_dean,
        )

        ensure_grade_publication_schema(conn)
        actor = _current_user_name()
        dept_id = _hod_department_id(conn, actor)
        if dept_id is None:
            return jsonify({"status": "error", "message": "لا يمكن تحديد قسمك"}), 403
        semester = (data.get("semester") or "").strip() or _current_semester_label(conn)
        result = submit_department_batch_to_dean(
            conn,
            department_id=int(dept_id),
            semester=semester,
            actor=actor,
            hod_note=(data.get("hod_note") or "").strip(),
        )
    if not result.get("ok"):
        return jsonify({"status": "error", "message": result.get("message")}), int(result.get("code") or 400)
    return jsonify({"status": "ok", **result}), 200


@grades_bp.route("/dean/final_batches", methods=["GET"])
@role_required("admin_main", "admin", "system_admin", "college_dean", "academic_vice_dean")
def dean_list_final_batches():
    """حزم الدرجات النهائية المرسلة من الأقسام."""
    semester = (request.args.get("semester") or "").strip() or None
    with get_connection() as conn:
        from backend.services.grade_publication import ensure_grade_publication_schema, list_dean_batches

        ensure_grade_publication_schema(conn)
        batches = list_dean_batches(conn, semester)
    return jsonify({"status": "ok", "batches": batches}), 200


@grades_bp.route("/dean/final_batches/<int:batch_id>", methods=["GET"])
@role_required("admin_main", "admin", "system_admin", "college_dean", "academic_vice_dean")
def dean_get_final_batch(batch_id: int):
    with get_connection() as conn:
        from backend.services.grade_publication import ensure_grade_publication_schema, get_dean_batch_detail

        ensure_grade_publication_schema(conn)
        detail = get_dean_batch_detail(conn, int(batch_id))
    if not detail:
        return jsonify({"status": "error", "message": "الحزمة غير موجودة"}), 404
    return jsonify({"status": "ok", "batch": detail}), 200


@grades_bp.route("/dean/final_batches/<int:batch_id>/publish", methods=["POST"])
@role_required("admin_main", "admin", "system_admin", "college_dean", "academic_vice_dean")
def dean_publish_final_batch(batch_id: int):
    """اعتماد ونشر حزمة الدرجات النهائية للطلبة."""
    actor = _current_user_name() or "system"
    with get_connection() as conn:
        from backend.services.grade_publication import dean_publish_batch, ensure_grade_publication_schema

        ensure_grade_publication_schema(conn)
        result = dean_publish_batch(conn, int(batch_id), actor=actor)
    if not result.get("ok"):
        return jsonify({"status": "error", "message": result.get("message")}), int(result.get("code") or 400)
    log_activity("dean_publish_grade_batch", f"batch_id={batch_id}, published={result.get('published_grades')}")
    return jsonify({"status": "ok", **result}), 200


@grades_bp.route("/dean/final_batches/<int:batch_id>/return", methods=["POST"])
@role_required("admin_main", "admin", "system_admin", "college_dean", "academic_vice_dean")
def dean_return_final_batch(batch_id: int):
    data = request.get_json(force=True) or {}
    actor = _current_user_name() or "system"
    with get_connection() as conn:
        from backend.services.grade_publication import dean_return_batch, ensure_grade_publication_schema

        ensure_grade_publication_schema(conn)
        result = dean_return_batch(conn, int(batch_id), actor=actor, note=(data.get("note") or "").strip())
    if not result.get("ok"):
        return jsonify({"status": "error", "message": result.get("message")}), int(result.get("code") or 400)
    return jsonify({"status": "ok", **result}), 200


@grades_bp.route("/student/term_grades", methods=["GET"])
@login_required
def student_term_grades():
    """درجات الفصل المنشورة للطالب (جزئي/نهائي)."""
    if (session.get("user_role") or "").strip() != "student":
        return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
    sid = (session.get("student_id") or session.get("user") or "").strip()
    if not sid:
        return jsonify({"status": "error", "message": "لا يوجد ربط طالب"}), 403
    with get_connection() as conn:
        from backend.services.grade_publication import ensure_grade_publication_schema, student_term_grade_details

        ensure_grade_publication_schema(conn)
        semester = (request.args.get("semester") or "").strip() or _current_semester_label(conn)
        courses = student_term_grade_details(conn, sid, semester)
    return jsonify({"status": "ok", "semester": semester, "courses": courses}), 200

