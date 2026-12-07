import sys
import os
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
from models.models import Student
from flask import Blueprint, request, jsonify, render_template, current_app, send_file, session
from backend.core.auth import (
    login_required,
    role_required,
    current_supervisor_effective,
    SESSION_ACTIVE_MODE,
    _normalize_role,
    get_admin_department_scope_id,
    students_registry_view_only,
)
from backend.core.security import rate_limit, rate_limit_prod_enabled
from collections import defaultdict
import pandas as pd
import datetime
import hashlib
from .utilities import (
    get_connection,
    DB_FILE,
    excel_response_from_df,
    excel_response_from_frames,
    pdf_response_from_html,
    log_activity,
    get_schedule_published_at,
    get_current_term,
)
from .prereg_helpers import (
    evaluate_courses_prereqs,
    build_prereq_registration_issues_report,
    _build_prereq_match_context,
    _resolve_prereq_grade,
)
from backend.core.feature_flags import registration_program_course_mode
from backend.core.department_scope_policy import (
    ACADEMIC_REPORT_STAFF_ROLES,
    ACADEMIC_REPORT_VIEW_ROLES,
    assert_course_in_actor_scope,
    assert_student_in_actor_scope,
    courses_catalog_scope_sql,
    filter_report_rows_by_course_scope,
    resolve_import_department_binding,
    resolve_registration_course_scope_sql,
    resolve_scope_sql_for_aliased_student,
    resolve_effective_department_scope_id,
    resolve_users_list_scope,
    student_ids_for_department,
    major_program_id_for_department,
)
from backend.services.registration_policy import (
    check_general_sections_capacity,
    check_program_prereqs,
    map_courses_to_program_courses,
)
from backend.services import teaching_groups as tg_svc
from .attendance_export_core import (
    attendance_eligible_course_rows,
    attendance_export_role_bucket,
    attendance_uses_department_scope,
    build_schedule_semester_match,
    collect_attendance_export_state as _collect_attendance_export_state,
    course_rows_with_meta,
    effective_attendance_department_scope as _effective_attendance_department_scope,
    fallback_distinct_attendance_courses,
)
from .attendance_registration import (
    absence_summary_for_export,
    build_registration_roster,
    get_attendance_term_weeks,
    save_registration_marks,
)
from backend.database.database import is_postgresql, fetch_table_columns, table_exists

students_bp = Blueprint("students", __name__)
_RL_PROD = rate_limit_prod_enabled()


def _ensure_registration_signature_tables(cur):
    # على PostgreSQL الجداول تُنشأ عبر Alembic (DDL متوافق)؛ إنشاء SQLite هنا يفشل (AUTOINCREMENT إلخ).
    if is_postgresql():
        return
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS registration_signatures (
            student_id TEXT NOT NULL,
            term TEXT NOT NULL,
            student_signed INTEGER NOT NULL DEFAULT 0,
            signed_at TEXT,
            signature_note TEXT,
            form_file_id INTEGER,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_by TEXT DEFAULT '',
            PRIMARY KEY (student_id, term)
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS registration_form_files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id TEXT NOT NULL,
            term TEXT NOT NULL,
            original_name TEXT DEFAULT '',
            stored_path TEXT NOT NULL,
            mime_type TEXT DEFAULT '',
            file_size INTEGER DEFAULT 0,
            sha256 TEXT DEFAULT '',
            uploaded_by TEXT DEFAULT '',
            uploaded_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS registration_signature_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id TEXT NOT NULL,
            term TEXT NOT NULL,
            form_version_id INTEGER,
            form_version_no INTEGER DEFAULT 0,
            student_signed INTEGER NOT NULL DEFAULT 0,
            signed_at TEXT,
            signature_note TEXT,
            form_file_id INTEGER,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_by TEXT DEFAULT '',
            UNIQUE(student_id, term, form_version_id)
        )
        """
    )


def _is_instructor_or_supervisor_view_only() -> bool:
    return students_registry_view_only()


def _can_manage_student_records() -> bool:
    """تعديل بيانات الطلبة (إضافة/حذف/حالة/مسار) — ليس نقل القسم."""
    from backend.core.capability_gates import session_has_capability

    if session_has_capability("can_manage_students"):
        return True
    # توافق: أدوار إدارة قديمة بلا مفتاح صريح
    role = _normalize_role((session.get("user_role") or "").strip())
    if role in ("admin", "admin_main", "system_admin"):
        return True
    return False


def _forbid_student_mutation_if_needed():
    if _can_manage_student_records():
        return None
    from backend.core.capability_gates import capability_forbidden

    return capability_forbidden("ليست لديك صلاحية تعديل بيانات الطلبة (عرض فقط)")


def _can_edit_student_registrations(conn, student_id: str) -> bool:
    """
    صلاحية تعديل التسجيل الفعلي:
    - الإدارة / رئيس القسم (حسب نطاقهم) مع can_manage_registrations_edit
    - المشرف الأكاديمي لطلبته المسندين فقط
    """
    from backend.core.auth import current_supervisor_effective
    from backend.core.capability_gates import session_has_capability

    sid = normalize_sid(student_id)
    if not sid:
        return False
    role = _normalize_role((session.get("user_role") or "").strip())
    if role in ("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department"):
        if current_supervisor_effective() and role not in ("admin", "admin_main", "system_admin"):
            # وضع مشرف لرئيس/عميد: نطاق الإشراف فقط
            allowed = _get_allowed_student_ids_for_role(conn, "supervisor")
            return allowed is not None and sid in allowed
        if role in ("college_dean", "academic_vice_dean", "head_of_department"):
            if not session_has_capability("can_manage_registrations_edit"):
                return False
        allowed = _get_allowed_student_ids_for_role(conn, role)
        return allowed is None or sid in allowed
    if role == "supervisor" or current_supervisor_effective():
        allowed = _get_allowed_student_ids_for_role(conn, "supervisor")
        return allowed is not None and sid in allowed
    return False


def _can_transfer_student_department() -> bool:
    """المسؤول الرئيسي / عميد / وكيل في وضع القيادة فقط + صلاحية النقل."""
    from backend.core.capability_gates import session_has_capability

    role = _normalize_role((session.get("user_role") or "").strip())
    if role not in ("admin_main", "system_admin", "college_dean", "academic_vice_dean"):
        return False
    if role == "college_dean":
        am = (session.get(SESSION_ACTIVE_MODE) or "dean").strip().lower()
        if am not in ("", "dean"):
            return False
    elif role == "academic_vice_dean":
        am = (session.get(SESSION_ACTIVE_MODE) or "vice_dean").strip().lower()
        if am not in ("", "vice_dean", "dean"):
            return False
    return session_has_capability("can_transfer_student_department")


def _can_rename_student_id() -> bool:
    """تصحيح الرقم الدراسي — صلاحية منفصلة (نفس نطاق النقل افتراضياً)."""
    from backend.core.capability_gates import session_has_capability

    role = _normalize_role((session.get("user_role") or "").strip())
    if role not in ("admin_main", "system_admin", "college_dean", "academic_vice_dean"):
        return False
    if role == "college_dean":
        am = (session.get(SESSION_ACTIVE_MODE) or "dean").strip().lower()
        if am not in ("", "dean"):
            return False
    elif role == "academic_vice_dean":
        am = (session.get(SESSION_ACTIVE_MODE) or "vice_dean").strip().lower()
        if am not in ("", "vice_dean", "dean"):
            return False
    return session_has_capability("can_rename_student_id")


def _discover_student_id_tables(conn) -> list[str]:
    """جداول تحتوي عمود student_id (students في النهاية)."""
    from backend.database.database import conn_is_postgresql, fetch_table_columns, table_exists

    cur = conn.cursor()
    tables: list[str] = []
    if conn_is_postgresql(conn):
        cur.execute(
            """
            SELECT DISTINCT table_name
            FROM information_schema.columns
            WHERE table_schema = 'public' AND lower(column_name) = 'student_id'
            ORDER BY table_name
            """
        )
        for r in cur.fetchall() or []:
            t = r[0] if not hasattr(r, "keys") else r["table_name"]
            if t and table_exists(conn, str(t)):
                tables.append(str(t))
    else:
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        for r in cur.fetchall() or []:
            t = r[0] if not hasattr(r, "keys") else r["name"]
            if not t or str(t).startswith("sqlite_"):
                continue
            if not table_exists(conn, str(t)):
                continue
            if "student_id" in fetch_table_columns(conn, str(t)):
                tables.append(str(t))
    ordered = [t for t in tables if t.lower() != "students"]
    if any(t.lower() == "students" for t in tables):
        ordered.append("students")
    return ordered


def _student_row_as_dict(row, cols: list[str]) -> dict:
    out: dict = {}
    for c in cols:
        try:
            if hasattr(row, "keys"):
                out[c] = row[c]
            else:
                idx = cols.index(c)
                out[c] = row[idx] if idx < len(row) else None
        except (KeyError, IndexError, ValueError):
            out[c] = None
    return out


def _apply_student_id_rename(
    conn,
    *,
    old_student_id: str,
    new_student_id: str,
    actor: str,
) -> dict:
    """تصحيح الرقم الدراسي مع نقل كل السجلات المرتبطة."""
    from backend.core.exceptions import ConflictError, NotFoundError, ValidationError

    old_sid = normalize_sid(old_student_id)
    new_sid = normalize_sid(new_student_id)
    if not old_sid:
        raise ValidationError("الرقم الدراسي الحالي مطلوب")
    if not new_sid:
        raise ValidationError("الرقم الدراسي الجديد مطلوب")
    if old_sid == new_sid:
        raise ValidationError("الرقم الجديد مطابق للرقم الحالي")

    cur = conn.cursor()
    cols = fetch_table_columns(conn, "students")
    old_row = cur.execute(
        "SELECT * FROM students WHERE student_id = ? LIMIT 1",
        (old_sid,),
    ).fetchone()
    if not old_row:
        raise NotFoundError("الطالب غير موجود")

    dup = cur.execute(
        "SELECT 1 FROM students WHERE student_id = ? LIMIT 1",
        (new_sid,),
    ).fetchone()
    if dup:
        raise ConflictError("الرقم الدراسي الجديد مستخدم لطالب آخر")

    data = _student_row_as_dict(old_row, cols)
    data["student_id"] = new_sid
    if "updated_at" in cols:
        data["updated_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()

    col_list = ", ".join(cols)
    placeholders = ", ".join("?" for _ in cols)
    cur.execute(
        f"INSERT INTO students ({col_list}) VALUES ({placeholders})",
        tuple(data.get(c) for c in cols),
    )

    for tbl in _discover_student_id_tables(conn):
        if tbl.lower() == "students":
            continue
        cur.execute(
            f"UPDATE {tbl} SET student_id = ? WHERE student_id = ?",
            (new_sid, old_sid),
        )

    cur.execute("DELETE FROM students WHERE student_id = ?", (old_sid,))
    if int(cur.rowcount or 0) < 1:
        raise NotFoundError("تعذّر إكمال تصحيح الرقم الدراسي")

    try:
        log_activity(
            action="student_id_rename",
            actor=actor,
            details=f"old_student_id={old_sid}; new_student_id={new_sid}",
        )
    except Exception:
        pass

    return {
        "old_student_id": old_sid,
        "new_student_id": new_sid,
        "student_id": new_sid,
    }


def _invalidate_students_list_cache() -> None:
    try:
        from backend.core.cache_setup import invalidate_list_prefix

        invalidate_list_prefix("students")
    except Exception:
        pass


def _apply_student_department_transfer(
    conn,
    *,
    student_id: str,
    department_id: int,
    actor: str,
) -> dict:
    """تحديد أو نقل قسم الطالب مع مزامنة برنامج القسم الرئيسي."""
    from backend.core.exceptions import NotFoundError, ValidationError

    cur = conn.cursor()
    cols = fetch_table_columns(conn, "students")
    if "department_id" not in cols:
        raise ValidationError("عمود department_id غير متوفر")

    select_cols = ["department_id"]
    if "current_program_id" in cols:
        select_cols.append("current_program_id")
    if "admission_program_id" in cols:
        select_cols.append("admission_program_id")
    if "pathway_stage" in cols:
        select_cols.append("COALESCE(pathway_stage, '') AS pathway_stage")
    if "track_code" in cols:
        select_cols.append("COALESCE(track_code, '') AS track_code")

    old = cur.execute(
        f"SELECT {', '.join(select_cols)} FROM students WHERE student_id = ? LIMIT 1",
        (student_id,),
    ).fetchone()
    if not old:
        raise NotFoundError("الطالب غير موجود")

    def _cell(row, idx: int, key: str):
        if hasattr(row, "keys"):
            try:
                return row[key]
            except (KeyError, IndexError):
                return row[idx] if idx < len(row) else None
        return row[idx] if idx < len(row) else None

    old_dept = _cell(old, 0, "department_id")
    idx = 1
    old_curr = None
    if "current_program_id" in cols:
        old_curr = _cell(old, idx, "current_program_id")
        idx += 1
    old_adm = None
    if "admission_program_id" in cols:
        old_adm = _cell(old, idx, "admission_program_id")
        idx += 1
    old_stage = ""
    if "pathway_stage" in cols:
        old_stage = str(_cell(old, idx, "pathway_stage") or "").strip()
        idx += 1
    old_track = ""
    if "track_code" in cols:
        old_track = str(_cell(old, idx, "track_code") or "").strip()

    dept_row = cur.execute(
        "SELECT id FROM departments WHERE id = ? AND COALESCE(is_active, 1) = 1 LIMIT 1",
        (int(department_id),),
    ).fetchone()
    if not dept_row:
        raise ValidationError("القسم المطلوب غير موجود أو غير نشط")

    prog_id = major_program_id_for_department(conn, int(department_id))
    sets = ["department_id = ?"]
    params: list = [int(department_id)]
    if prog_id is not None:
        if "admission_program_id" in cols:
            sets.append("admission_program_id = ?")
            params.append(int(prog_id))
        if "current_program_id" in cols and (old_stage != "specialized" or not old_track):
            sets.append("current_program_id = ?")
            params.append(int(prog_id))
    if "updated_at" in cols:
        sets.append("updated_at = CURRENT_TIMESTAMP")
    params.append(student_id)
    cur.execute(
        f"UPDATE students SET {', '.join(sets)} WHERE student_id = ?",
        tuple(params),
    )
    if int(cur.rowcount or 0) < 1:
        raise NotFoundError("الطالب غير موجود أو لم يُحدَّث")

    dept_name_row = cur.execute(
        "SELECT COALESCE(name_ar, code, '') FROM departments WHERE id = ? LIMIT 1",
        (int(department_id),),
    ).fetchone()
    dept_label = (dept_name_row[0] if dept_name_row else "") or f"#{department_id}"

    try:
        log_activity(
            action="student_department_transfer",
            actor=actor,
            details=(
                f"student_id={student_id}; "
                f"old_department_id={old_dept}; new_department_id={int(department_id)}; "
                f"old_program_id={old_curr}; new_program_id={prog_id}; "
                f"old_admission_program_id={old_adm}"
            ),
        )
    except Exception:
        pass

    return {
        "student_id": student_id,
        "department_id": int(department_id),
        "department_name": dept_label,
        "program_id": int(prog_id) if prog_id is not None else None,
    }


def _session_instructor_id(conn):
    """Resolve instructor_id from session, with DB fallback by username."""
    sid = session.get("instructor_id")
    try:
        if sid not in (None, ""):
            return int(sid)
    except (TypeError, ValueError):
        pass
    uname = (session.get("user") or session.get("username") or "").strip()
    if not uname:
        return None
    try:
        cur = conn.cursor()
        row = cur.execute(
            "SELECT instructor_id FROM users WHERE username = ? LIMIT 1",
            (uname,),
        ).fetchone()
        if row and row[0] not in (None, ""):
            iid = int(row[0])
            try:
                session["instructor_id"] = iid
            except Exception:
                pass
            return iid
    except Exception:
        current_app.logger.exception("resolve session instructor_id fallback failed")
    return None


def _enrollment_label_ar(enrollment_status: str) -> str:
    es = str(enrollment_status or "active").strip().lower()
    return {
        "active": "مسجّل",
        "withdrawn": "سحب ملف",
        "suspended": "إيقاف قيد",
        "graduated": "خريج",
    }.get(es, enrollment_status or "—")


def _format_status_action_period(term: str, year: str) -> str:
    t = (term or "").strip()
    y = (year or "").strip()
    if t and y:
        return f"{t} — {y}"
    return t or y


def students_filtered_from_request(request):
    """
    قائمة طلاب (dicts) حسب:
      بدون معامل → مسجّلون فقط (تشغيل يومي)
      active_only=1 → مسجّلون فقط
      include_inactive=1 → كل حالات القيد (أرشيف)
      enrollment_status=active|withdrawn|suspended|graduated → يُفضّل على الباقي
      join_term / join_year
    """
    from backend.core.services import StudentService

    active_only = request.args.get("active_only", "").lower() in ("1", "true", "yes")
    enrollment_status = (request.args.get("enrollment_status") or "").strip().lower()
    join_term = (request.args.get("join_term") or "").strip()
    join_year = (request.args.get("join_year") or "").strip()
    pathway_stage = (request.args.get("pathway_stage") or "").strip().lower()
    allowed_es = {"active", "withdrawn", "suspended", "graduated"}
    include_inactive = request.args.get("include_inactive", "").lower() in ("1", "true", "yes")
    if enrollment_status in allowed_es:
        students = StudentService.get_all_students(active_only=False)
        students = [s for s in students if (s.get("enrollment_status") or "active") == enrollment_status]
    elif active_only:
        students = StudentService.get_all_students(active_only=True)
    elif include_inactive:
        students = StudentService.get_all_students(active_only=False)
    else:
        # الافتراضي التشغيلي: مسجّلون فقط (لا خريج ولا إيقاف قيد ولا سحب ملف)
        students = StudentService.get_all_students(active_only=True)
    if join_term:
        students = [s for s in students if (s.get("join_term") or "").strip() == join_term]
    if join_year:
        students = [s for s in students if (s.get("join_year") or "").strip() == join_year]
    if pathway_stage:
        from backend.core.academic_pathway import PATHWAY_STAGES, normalize_pathway_stage

        ps = normalize_pathway_stage(pathway_stage)
        if ps in PATHWAY_STAGES:
            students = [
                s
                for s in students
                if normalize_pathway_stage(s.get("pathway_stage")) == ps
            ]
    return students


def students_filter_summary_ar(request) -> str:
    active_only = request.args.get("active_only", "").lower() in ("1", "true", "yes")
    enrollment_status = (request.args.get("enrollment_status") or "").strip().lower()
    join_term = (request.args.get("join_term") or "").strip()
    join_year = (request.args.get("join_year") or "").strip()
    parts = []
    allowed_es = {"active", "withdrawn", "suspended", "graduated"}
    include_inactive = request.args.get("include_inactive", "").lower() in ("1", "true", "yes")
    if enrollment_status in allowed_es:
        parts.append("حالة القيد: " + _enrollment_label_ar(enrollment_status))
    elif active_only or not include_inactive:
        parts.append("نطاق: مسجّلون فقط")
    else:
        parts.append("نطاق: جميع حالات القيد")
    if join_term:
        parts.append("فصل الالتحاق: " + join_term)
    if join_year:
        parts.append("سنة الالتحاق: " + join_year)
    return " — ".join(parts) if parts else "بدون فلترة"


# -----------------------------
# شرط المقررات الاختيارية بعد 100 وحدة
# -----------------------------
@students_bp.route("/electives_status")
@role_required(*ACADEMIC_REPORT_VIEW_ROLES)
def electives_status_api():
    sid = normalize_sid(request.args.get("student_id"))
    if not sid:
        return jsonify({"status": "error", "message": "student_id مطلوب"}), 400
    with get_connection() as conn:
        cur = conn.cursor()
        # Scope: تقييد الوصول حسب الدور (منع تسريب عند وصول instructor عبر normalize)
        allowed_student_ids = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
        if allowed_student_ids is not None and sid not in allowed_student_ids:
            return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
        try:
            from backend.services.electives import check_electives_requirement
            data = check_electives_requirement(cur, sid, required_electives=3)
        except Exception:
            data = {"active": False, "ok": True, "waived": False}
    return jsonify({"status": "ok", "data": data})


@students_bp.route("/electives_report")
@role_required(*ACADEMIC_REPORT_VIEW_ROLES)
def electives_report_api():
    """
    تقرير: الطلبة الذين تجاوزوا 100 وحدة ولا يزالون أقل من 3 مقررات اختيارية (بدون استثناء).
    """
    items = []
    with get_connection() as conn:
        cur = conn.cursor()
        # Scope: تقييد قائمة الطلاب حسب الدور
        allowed_student_ids = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
        if allowed_student_ids is not None and not allowed_student_ids:
            return jsonify({"status": "ok", "items": []})
        try:
            from backend.services.electives import check_electives_requirement
        except Exception:
            check_electives_requirement = None
        if allowed_student_ids is None:
            st_cols = fetch_table_columns(conn, "students")
            op = " WHERE COALESCE(enrollment_status, 'active') = 'active'" if "enrollment_status" in st_cols else ""
            rows = cur.execute(
                "SELECT student_id, COALESCE(student_name,'') AS student_name "
                f"FROM students{op} ORDER BY student_name, student_id"
            ).fetchall()
        else:
            placeholders = ",".join("?" for _ in allowed_student_ids)
            st_cols = fetch_table_columns(conn, "students")
            op = " AND COALESCE(enrollment_status, 'active') = 'active'" if "enrollment_status" in st_cols else ""
            rows = cur.execute(
                f"SELECT student_id, COALESCE(student_name,'') AS student_name "
                f"FROM students WHERE student_id IN ({placeholders}){op} "
                "ORDER BY student_name, student_id",
                list(allowed_student_ids),
            ).fetchall()
        for r in rows:
            sid = r[0] if isinstance(r, (list, tuple)) else r["student_id"]
            name = r[1] if isinstance(r, (list, tuple)) else (r.get("student_name", "") if hasattr(r, "get") else r["student_name"])
            if not check_electives_requirement:
                continue
            st = check_electives_requirement(cur, sid, required_electives=3)
            if st.get("active") and (not st.get("ok")) and (not st.get("waived")):
                items.append({
                    "student_id": sid,
                    "student_name": name or "",
                    **st,
                })
    return jsonify({"status": "ok", "items": items})


@students_bp.route("/electives_report/excel")
@role_required(*ACADEMIC_REPORT_VIEW_ROLES)
def electives_report_excel():
    r = electives_report_api()
    # electives_report_api returns (json, status) sometimes; normalize
    payload = r[0].get_json() if isinstance(r, tuple) else r.get_json()
    items = payload.get("items", []) if payload else []
    df = pd.DataFrame(items or [])
    if not df.empty:
        # ترتيب أعمدة ودية
        cols = ["student_id", "student_name", "completed_units", "electives_completed", "required_electives"]
        keep = [c for c in cols if c in df.columns] + [c for c in df.columns if c not in cols]
        df = df[keep]
    return excel_response_from_df(df, filename_prefix="electives_report")


@students_bp.route("/electives_report/pdf")
@role_required(*ACADEMIC_REPORT_VIEW_ROLES)
def electives_report_pdf():
    r = electives_report_api()
    payload = r[0].get_json() if isinstance(r, tuple) else r.get_json()
    items = payload.get("items", []) if payload else []
    rows_html = ""
    for it in items:
        rows_html += (
            "<tr>"
            f"<td>{it.get('student_id','')}</td>"
            f"<td>{it.get('student_name','')}</td>"
            f"<td style='text-align:center'>{it.get('completed_units','')}</td>"
            f"<td style='text-align:center'>{it.get('electives_completed','')}</td>"
            f"<td style='text-align:center'>{it.get('required_electives','')}</td>"
            "</tr>"
        )
    html = f"""
    <html dir="rtl" lang="ar">
    <head>
      <meta charset="utf-8"/>
      <style>
        body {{ font-family: Arial, sans-serif; }}
        h2 {{ margin: 0 0 10px 0; }}
        table {{ width: 100%; border-collapse: collapse; }}
        th, td {{ border: 1px solid #999; padding: 6px; font-size: 12px; }}
        th {{ background: #f2f2f2; }}
      </style>
    </head>
    <body>
      <h2>تقرير المقررات الاختيارية (بعد 100 وحدة)</h2>
      <p>يعرض الطلبة الذين تجاوزوا 100 وحدة ولم يكملوا 3 مقررات اختيارية (بدون استثناء).</p>
      <table>
        <thead>
          <tr>
            <th>رقم الطالب</th>
            <th>الاسم</th>
            <th>الوحدات المكتملة</th>
            <th>الاختيارية المكتملة</th>
            <th>المطلوب</th>
          </tr>
        </thead>
        <tbody>
          {rows_html or "<tr><td colspan='5' style='text-align:center'>لا توجد بيانات</td></tr>"}
        </tbody>
      </table>
    </body>
    </html>
    """
    return pdf_response_from_html(html, filename_prefix="electives_report")


# -----------------------------
# تقرير: مراجعة التسجيل (أسبقية + وحدات)
# -----------------------------
def _prereq_registration_report_payload():
    kind = (request.args.get("kind") or "").strip()
    course_q = (request.args.get("course_name") or request.args.get("dependent") or "").strip()
    prereq_q = (request.args.get("prereq") or "").strip()
    group = (request.args.get("group") or "all").strip()
    with get_connection() as conn:
        allowed = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
        return build_prereq_registration_issues_report(
            conn,
            allowed,
            kind=kind or None,
            course_q=course_q or None,
            prereq_q=prereq_q or None,
            group=group or "all",
        )


@students_bp.route("/prereq_registration_report")
@students_bp.route("/registration_review_report")
@role_required(*ACADEMIC_REPORT_VIEW_ROLES)
def prereq_registration_report_api():
    """تقرير قسم: أسبقية المقررات + انحراف حمل الوحدات في التسجيل الفعلي."""
    data = _prereq_registration_report_payload()
    return jsonify({"status": "ok", **data})


@students_bp.route("/prereq_registration_report/excel")
@students_bp.route("/registration_review_report/excel")
@role_required(*ACADEMIC_REPORT_VIEW_ROLES)
def prereq_registration_report_excel():
    data = _prereq_registration_report_payload()
    items = data.get("items") or []
    df = pd.DataFrame(items)
    if not df.empty:
        cols = [
            "student_id",
            "student_name",
            "total_units",
            "registered_count",
            "dependent_course",
            "prereq_course",
            "prereq_grade",
            "kind",
            "kind_label_ar",
            "issue_group",
            "prereq_status",
            "label_ar",
            "matched_course",
        ]
        keep = [c for c in cols if c in df.columns] + [c for c in df.columns if c not in cols]
        df = df[keep]
        df = df.rename(
            columns={
                "student_id": "رقم الطالب",
                "student_name": "الاسم",
                "total_units": "إجمالي الوحدات",
                "registered_count": "عدد المقررات",
                "dependent_course": "المقرر التابع",
                "prereq_course": "المتطلب السابق",
                "prereq_grade": "درجة المتطلب",
                "kind": "رمز التصنيف",
                "kind_label_ar": "التصنيف",
                "issue_group": "المجموعة",
                "prereq_status": "حالة المتطلب",
                "label_ar": "الوصف",
                "matched_course": "مطابقة المقرر",
            }
        )
    return excel_response_from_df(df, filename_prefix="registration_review_report")


@students_bp.route("/prereq_registration_report/pdf")
@students_bp.route("/registration_review_report/pdf")
@role_required(*ACADEMIC_REPORT_VIEW_ROLES)
def prereq_registration_report_pdf():
    data = _prereq_registration_report_payload()
    items = data.get("items") or []
    rows_html = ""
    for it in items:
        units = it.get("total_units")
        units_s = f"{units:g}" if isinstance(units, (int, float)) else (units or "—")
        rows_html += (
            "<tr>"
            f"<td>{it.get('student_id', '')}</td>"
            f"<td>{it.get('student_name', '')}</td>"
            f"<td style='text-align:center'>{units_s}</td>"
            f"<td>{it.get('dependent_course', '') or '—'}</td>"
            f"<td>{it.get('prereq_course', '') or '—'}</td>"
            f"<td style='text-align:center'>{it.get('prereq_grade', '') if it.get('prereq_grade') is not None else '—'}</td>"
            f"<td>{it.get('kind_label_ar', '')}</td>"
            "</tr>"
        )
    html = f"""
    <html dir="rtl" lang="ar">
    <head>
      <meta charset="utf-8"/>
      <style>
        body {{ font-family: Arial, sans-serif; }}
        h2 {{ margin: 0 0 10px 0; }}
        table {{ width: 100%; border-collapse: collapse; }}
        th, td {{ border: 1px solid #999; padding: 6px; font-size: 11px; }}
        th {{ background: #f2f2f2; }}
      </style>
    </head>
    <body>
      <h2>مراجعة التسجيل (أسبقية ووحدات)</h2>
      <p>أسبقية المقررات + حمل الوحدات خارج 12–18 — الإجمالي: {len(items)}</p>
      <table>
        <thead>
          <tr>
            <th>رقم الطالب</th>
            <th>الاسم</th>
            <th>الوحدات</th>
            <th>المقرر التابع</th>
            <th>المتطلب</th>
            <th>درجة المتطلب</th>
            <th>التصنيف</th>
          </tr>
        </thead>
        <tbody>
          {rows_html or "<tr><td colspan='7' style='text-align:center'>لا توجد بيانات</td></tr>"}
        </tbody>
      </table>
    </body>
    </html>
    """
    return pdf_response_from_html(html, filename_prefix="registration_review_report")


# -----------------------------
# تقرير: أعداد الطلبة حسب المقرر (التسجيلات الفعلية في registrations)
# -----------------------------
def _course_registration_count_rows(conn):
    """صف واحد لكل مقرر: عدد الطلبة المسجّلين فعلياً في جدول التسجيلات."""
    from backend.services.registration_roster import registration_course_count_rows

    actor = (session.get("user") or session.get("username") or "").strip()
    return registration_course_count_rows(conn, actor)


@students_bp.route("/course_registration_counts/roster")
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def course_registration_counts_roster():
    """قائمة طلبة مقرر واحد من التسجيل الفعلي (عند الطلب)."""
    from backend.services.registration_roster import registration_course_roster

    course_name = (request.args.get("course_name") or "").strip()
    if not course_name:
        return jsonify({"status": "error", "message": "course_name مطلوب"}), 400
    actor = (session.get("user") or session.get("username") or "").strip()
    with get_connection() as conn:
        students = registration_course_roster(conn, course_name, actor)
    if students is None:
        return jsonify({
            "status": "error",
            "message": "المقرر غير موجود أو خارج نطاقك",
            "code": "FORBIDDEN",
        }), 403
    return jsonify({
        "status": "ok",
        "course_name": course_name,
        "student_count": len(students),
        "students": students,
    })


@students_bp.route("/course_registration_counts")
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def course_registration_counts_api():
    """تقرير مجمّع: عدد الطلبة لكل مقرر من التسجيلات الفعلية."""
    with get_connection() as conn:
        items = _course_registration_count_rows(conn)
    total_registrations = sum(i["student_count"] for i in items)
    # طلبة مميّزون وقعوا في تسجيل واحد على الأقل (ضمن نفس نطاق التقرير)
    distinct_students = 0
    with get_connection() as conn:
        cur = conn.cursor()
        cols_stu = fetch_table_columns(conn, "students")
        active_only = "enrollment_status" in cols_stu
        actor = (session.get("user") or session.get("username") or "").strip()
        scope_sql, scope_params = resolve_scope_sql_for_aliased_student(conn, actor, "s")
        scope_and = f" AND ({scope_sql})" if scope_sql else ""
        if active_only:
            row = cur.execute(
                f"""
                SELECT COUNT(DISTINCT r.student_id)
                FROM registrations r
                LEFT JOIN students s ON s.student_id = r.student_id
                WHERE COALESCE(s.enrollment_status, 'active') = 'active'
                  {scope_and}
                """,
                scope_params if scope_params else (),
            ).fetchone()
        else:
            row = cur.execute(
                f"""
                SELECT COUNT(DISTINCT r.student_id)
                FROM registrations r
                LEFT JOIN students s ON s.student_id = r.student_id
                WHERE COALESCE(r.student_id, '') <> ''
                  {scope_and}
                """,
                scope_params if scope_params else (),
            ).fetchone()
        if row:
            distinct_students = int(row[0] or 0)
    return jsonify({
        "status": "ok",
        "items": items,
        "summary": {
            "courses_with_registrations": len(items),
            "total_registration_slots": total_registrations,
            "distinct_students_with_registration": distinct_students,
        },
    })


@students_bp.route("/course_registration_counts/excel")
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def course_registration_counts_excel():
    with get_connection() as conn:
        items = _course_registration_count_rows(conn)
    df = pd.DataFrame(items or [])
    if not df.empty:
        df = df.rename(columns={
            "course_name": "اسم المقرر",
            "course_code": "رمز المقرر",
            "units": "الوحدات",
            "student_count": "عدد الطلبة المسجلين",
        })
    return excel_response_from_df(df, filename_prefix="course_registration_counts")


@students_bp.route("/course_registration_counts/pdf")
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def course_registration_counts_pdf():
    with get_connection() as conn:
        items = _course_registration_count_rows(conn)
    rows_html = ""
    for it in items:
        rows_html += (
            "<tr>"
            f"<td>{it.get('course_name','')}</td>"
            f"<td style='text-align:center'>{it.get('course_code','')}</td>"
            f"<td style='text-align:center'>{it.get('units') if it.get('units') is not None else ''}</td>"
            f"<td style='text-align:center'>{it.get('student_count','')}</td>"
            "</tr>"
        )
    n = len(items)
    tot = sum(it.get("student_count") or 0 for it in items)
    html = f"""
    <html dir="rtl" lang="ar">
    <head>
      <meta charset="utf-8"/>
      <style>
        body {{ font-family: Arial, sans-serif; }}
        h2 {{ margin: 0 0 10px 0; }}
        table {{ width: 100%; border-collapse: collapse; }}
        th, td {{ border: 1px solid #999; padding: 6px; font-size: 12px; }}
        th {{ background: #f2f2f2; }}
      </style>
    </head>
    <body>
      <h2>تقرير أعداد التسجيل الفعلي بالمقررات</h2>
      <p>يُحتسب من جدول التسجيلات الفعلية؛ يُفضّل احتساب الطلبة ذوي القيد النشط عند توفر حالة القيد.</p>
      <p><strong>عدد المقررات:</strong> {n} — <strong>مجموع التسجيلات (مقعد-طالب):</strong> {tot}</p>
      <table>
        <thead>
          <tr>
            <th>المقرر</th>
            <th>رمز المقرر</th>
            <th>الوحدات</th>
            <th>عدد الطلبة</th>
          </tr>
        </thead>
        <tbody>
          {rows_html or "<tr><td colspan='4' style='text-align:center'>لا توجد تسجيلات</td></tr>"}
        </tbody>
      </table>
    </body>
    </html>
    """
    return pdf_response_from_html(html, filename_prefix="course_registration_counts")


# -----------------------------
# تقرير سجل الإضافة والإسقاط (المواد المضافة والمسقطة + التواريخ)
# -----------------------------
def _registration_changes_report_items(
    conn,
    date_from=None,
    date_to=None,
    student_id=None,
    student_ids=None,
    action=None,
    course_name_like=None,
    include_hidden=False,
    ids=None,
):
    """استعلام registration_changes_log مع فلترة اختيارية. يرجع قائمة قامات."""
    cur = conn.cursor()
    sql = """
        SELECT id, student_id, student_name, term, course_name, course_code, units,
               action, action_phase, action_time, performed_by, reason, notes,
               COALESCE(is_hidden, 0) AS is_hidden
        FROM registration_changes_log
        WHERE 1=1
    """
    params = []
    if ids:
        id_list = []
        for raw in ids:
            try:
                id_list.append(int(raw))
            except (TypeError, ValueError):
                continue
        if not id_list:
            return []
        placeholders = ",".join("?" for _ in id_list)
        sql += f" AND id IN ({placeholders})"
        params.extend(id_list)
    if not include_hidden:
        sql += " AND COALESCE(is_hidden, 0) = 0"
    if date_from:
        sql += " AND date(action_time) >= date(?)"
        params.append(date_from)
    if date_to:
        sql += " AND date(action_time) <= date(?)"
        params.append(date_to)
    if student_id:
        sql += " AND student_id = ?"
        params.append(student_id.strip())
    elif student_ids:
        # فلترة حسب مجموعة طلاب (يُستخدم لتقييد الوصول حسب الدور)
        ids_scope = [normalize_sid(sid) for sid in (student_ids or []) if normalize_sid(sid)]
        if ids_scope:
            placeholders = ",".join("?" for _ in ids_scope)
            sql += f" AND student_id IN ({placeholders})"
            params.extend(ids_scope)
    if action and str(action).lower() in ("add", "drop", "change"):
        sql += " AND action = ?"
        params.append(str(action).lower())
    if course_name_like and course_name_like.strip():
        sql += " AND (course_name LIKE ? OR course_code LIKE ?)"
        q = "%" + course_name_like.strip() + "%"
        params.extend([q, q])
    try:
        from flask import session as flask_session

        actor = (flask_session.get("user") or flask_session.get("username") or "").strip()
    except Exception:
        actor = ""
    course_scope_sql, course_scope_params = resolve_registration_course_scope_sql(
        conn, actor, registration_course_col="course_name"
    )
    if course_scope_sql:
        sql += course_scope_sql
        params.extend(course_scope_params)
    sql += " ORDER BY action_time DESC, id DESC"
    cur.execute(sql, params)
    rows = cur.fetchall()
    cols = [d[0] for d in cur.description]
    items = []
    for row in rows:
        items.append(dict(zip(cols, row)))
    return items


@students_bp.route("/registration_changes_report")
@role_required(*ACADEMIC_REPORT_VIEW_ROLES)
def registration_changes_report_api():
    """
    تقرير: المواد المضافة والمسقطة مع تواريخ الإضافة والإسقاط من registration_changes_log.
    معاملات اختيارية: date_from, date_to, student_id, action (add/drop), course_name (بحث جزئي).
    """
    date_from = request.args.get("date_from", "").strip() or None
    date_to = request.args.get("date_to", "").strip() or None
    student_id = request.args.get("student_id", "").strip() or None
    action = request.args.get("action", "").strip() or None
    course_name = request.args.get("course_name", "").strip() or None
    include_hidden = str(request.args.get("include_hidden") or "").strip().lower() in ("1", "true", "yes")
    with get_connection() as conn:
        # Scope: تقييد الوصول حسب الدور
        allowed_student_ids = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
        if allowed_student_ids is not None:
            if not allowed_student_ids:
                return jsonify({"status": "ok", "items": []})

            student_id_norm = normalize_sid(student_id) if student_id else ""
            if student_id_norm:
                if student_id_norm not in allowed_student_ids:
                    return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
                # نستخدم student_id كما هو
                student_ids = None
            else:
                student_ids = allowed_student_ids
            student_id = student_id_norm if student_id_norm else None
        else:
            student_ids = None

        items = _registration_changes_report_items(
            conn, date_from=date_from, date_to=date_to,
            student_id=student_id, student_ids=student_ids,
            action=action, course_name_like=course_name,
            include_hidden=include_hidden,
        )
    return jsonify({"status": "ok", "items": items})


@students_bp.route("/registration_changes_report/excel")
@role_required(*ACADEMIC_REPORT_VIEW_ROLES)
def registration_changes_report_excel():
    """تصدير تقرير الإضافة والإسقاط إلى Excel مع نفس الفلاتر."""
    date_from = request.args.get("date_from", "").strip() or None
    date_to = request.args.get("date_to", "").strip() or None
    student_id = request.args.get("student_id", "").strip() or None
    action = request.args.get("action", "").strip() or None
    course_name = request.args.get("course_name", "").strip() or None
    include_hidden = str(request.args.get("include_hidden") or "").strip().lower() in ("1", "true", "yes")
    with get_connection() as conn:
        # Scope: تقييد الوصول حسب الدور
        allowed_student_ids = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
        if allowed_student_ids is not None:
            if not allowed_student_ids:
                df = pd.DataFrame(columns=[])
                return excel_response_from_df(df, filename_prefix="registration_changes_report")

            student_id_norm = normalize_sid(student_id) if student_id else ""
            if student_id_norm:
                if student_id_norm not in allowed_student_ids:
                    return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
                student_ids = None
            else:
                student_ids = allowed_student_ids
            student_id = student_id_norm if student_id_norm else None
        else:
            student_ids = None

        items = _registration_changes_report_items(
            conn, date_from=date_from, date_to=date_to,
            student_id=student_id, student_ids=student_ids,
            action=action, course_name_like=course_name,
            include_hidden=include_hidden,
        )
    df = pd.DataFrame(items or [])
    if not df.empty and "action_time" in df.columns:
        df = df.sort_values("action_time", ascending=False)
    return excel_response_from_df(df, filename_prefix="registration_changes_report")


@students_bp.route("/registration_changes_report/pdf")
@role_required(*ACADEMIC_REPORT_VIEW_ROLES)
def registration_changes_report_pdf():
    """تصدير تقرير الإضافة والإسقاط إلى PDF بنفس أعمدة التقرير ومع نفس الفلاتر."""
    date_from = request.args.get("date_from", "").strip() or None
    date_to = request.args.get("date_to", "").strip() or None
    student_id = request.args.get("student_id", "").strip() or None
    action = request.args.get("action", "").strip() or None
    course_name = request.args.get("course_name", "").strip() or None
    include_hidden = str(request.args.get("include_hidden") or "").strip().lower() in ("1", "true", "yes")
    with get_connection() as conn:
        # Scope: تقييد الوصول حسب الدور
        allowed_student_ids = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
        if allowed_student_ids is not None:
            if not allowed_student_ids:
                return pdf_response_from_html(
                    """
                    <html dir="rtl" lang="ar"><body><p style="font-family:Arial,sans-serif;">لا توجد بيانات</p></body></html>
                    """,
                    filename_prefix="registration_changes_report",
                )

            student_id_norm = normalize_sid(student_id) if student_id else ""
            if student_id_norm:
                if student_id_norm not in allowed_student_ids:
                    return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
                student_ids = None
            else:
                student_ids = allowed_student_ids
            student_id = student_id_norm if student_id_norm else None
        else:
            student_ids = None

        items = _registration_changes_report_items(
            conn, date_from=date_from, date_to=date_to,
            student_id=student_id, student_ids=student_ids,
            action=action, course_name_like=course_name,
            include_hidden=include_hidden,
        )
    action_labels = {"add": "إضافة", "drop": "إسقاط", "change": "تعديل"}
    rows_html = ""
    for it in items:
        al = action_labels.get(it.get("action"), it.get("action") or "")
        rows_html += (
            "<tr>"
            f"<td>{_h(it.get('action_time'))}</td>"
            f"<td>{_h(it.get('student_id'))}</td>"
            f"<td>{_h(it.get('student_name'))}</td>"
            f"<td>{_h(it.get('term'))}</td>"
            f"<td>{_h(it.get('course_name'))}</td>"
            f"<td>{_h(it.get('course_code'))}</td>"
            f"<td style='text-align:center'>{_h(it.get('units'))}</td>"
            f"<td>{_h(al)}</td>"
            f"<td>{_h(it.get('performed_by'))}</td>"
            f"<td>{_h(it.get('reason') or it.get('notes'))}</td>"
            "</tr>"
        )

    html = f"""
    <html dir="rtl" lang="ar">
    <head>
      <meta charset="utf-8"/>
      <style>
        body {{ font-family: Arial, sans-serif; margin: 12px; }}
        h2 {{ margin: 0 0 10px 0; }}
        p {{ margin: 0 0 8px 0; color: #444; }}
        table {{ width: 100%; border-collapse: collapse; font-size: 11px; }}
        th, td {{ border: 1px solid #999; padding: 5px; }}
        th {{ background: #f2f2f2; }}
      </style>
    </head>
    <body>
      <h2>تقرير الإضافة والإسقاط</h2>
      <p>سجل المواد المضافة والمسقطة مع تواريخ الإضافة والإسقاط ومنفّذ العملية.</p>
      <table>
        <thead>
          <tr>
            <th>التاريخ والوقت</th>
            <th>رقم الطالب</th>
            <th>اسم الطالب</th>
            <th>الفصل</th>
            <th>المقرر</th>
            <th>الرمز</th>
            <th>الوحدات</th>
            <th>العملية</th>
            <th>منفّذ بواسطة</th>
            <th>سبب / ملاحظات</th>
          </tr>
        </thead>
        <tbody>
          {rows_html or "<tr><td colspan='10' style='text-align:center'>لا توجد بيانات</td></tr>"}
        </tbody>
      </table>
    </body>
    </html>
    """
    return pdf_response_from_html(html, filename_prefix="registration_changes_report")


def _h(v):
    """هروب بسيط للنص في HTML."""
    if v is None:
        return ""
    s = str(v).strip()
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


# -----------------------------
# تقارير: المقررات غير المنجزة + المقررات الراسب فيها الطلبة
# (تعريف النجاح: >= 50 أو نص "ناجح")
# -----------------------------
PASSING_GRADE = 50


def _grade_to_float_or_none(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        try:
            return float(v)
        except Exception:
            return None
    if isinstance(v, str):
        t = v.strip()
        if not t:
            return None
        # normalize Arabic digits? keep simple
        t2 = t.replace(",", ".")
        try:
            return float(t2)
        except Exception:
            return None
    return None


def _grade_pass_status(v):
    """
    يرجع:
      - True/False إذا أمكن تحديد نجاح/رسوب
      - None إذا لا يمكن تحديدها
    يدعم:
      - رقمية (>=50)
      - نصية "ناجح" / "راسب"
    """
    if v is None:
        return None
    if isinstance(v, str):
        t = v.strip()
        if not t:
            return None
        if "ناجح" in t:
            return True
        if "راسب" in t:
            return False
        # fallback numeric parse
        f = _grade_to_float_or_none(t)
        return (f >= PASSING_GRADE) if f is not None else None
    f = _grade_to_float_or_none(v)
    return (f >= PASSING_GRADE) if f is not None else None


def _best_grade_key(v):
    """
    مفتاح مقارنة لأفضل درجة:
    - رقمية: قيمتها
    - نصية: ناجح=100، راسب=0
    - غير معروف: -1
    """
    if v is None:
        return -1.0
    f = _grade_to_float_or_none(v)
    if f is not None:
        return f
    st = _grade_pass_status(v)
    if st is True:
        return 100.0
    if st is False:
        return 0.0
    return -1.0


def _best_grades_map(conn, student_id=None, student_ids=None, course_name_like=None):
    """
    يجمع كل محاولات grades ويحسب أفضل درجة لكل (طالب, مقرر).
    يرجع قاموس: (sid, course_name) -> info
    """
    cur = conn.cursor()
    sql = """
        SELECT g.student_id,
               COALESCE(s.student_name,'') AS student_name,
               g.course_name,
               COALESCE(g.course_code,'') AS course_code,
               COALESCE(g.units,0) AS units,
               COALESCE(g.semester,'') AS semester,
               g.grade
        FROM grades g
        LEFT JOIN students s ON s.student_id = g.student_id
        WHERE 1=1
    """
    params = []
    if student_id:
        sql += " AND g.student_id = ?"
        params.append(str(student_id).strip())
    elif student_ids:
        ids = [normalize_sid(sid) for sid in (student_ids or []) if normalize_sid(sid)]
        if ids:
            placeholders = ",".join("?" for _ in ids)
            sql += f" AND g.student_id IN ({placeholders})"
            params.extend(ids)
        else:
            return {}
    if course_name_like and str(course_name_like).strip():
        q = "%" + str(course_name_like).strip() + "%"
        sql += " AND (g.course_name LIKE ? OR g.course_code LIKE ?)"
        params.extend([q, q])
    sql += " ORDER BY g.student_id, g.course_name"
    rows = cur.execute(sql, params).fetchall()

    best = {}
    for r in rows:
        sid = str(r[0] if isinstance(r, (list, tuple)) else r["student_id"]).strip()
        sname = r[1] if isinstance(r, (list, tuple)) else r["student_name"]
        cname = r[2] if isinstance(r, (list, tuple)) else r["course_name"]
        ccode = r[3] if isinstance(r, (list, tuple)) else r["course_code"]
        units = r[4] if isinstance(r, (list, tuple)) else r["units"]
        sem = r[5] if isinstance(r, (list, tuple)) else r["semester"]
        grade = r[6] if isinstance(r, (list, tuple)) else r["grade"]
        if not cname:
            continue

        k = (sid, cname)
        entry = best.get(k)
        if not entry:
            entry = {
                "student_id": sid,
                "student_name": sname or "",
                "course_name": cname,
                "course_code": ccode or "",
                "units": int(units or 0),
                "attempts": 0,
                "best_grade": grade,
                "best_grade_key": _best_grade_key(grade),
                "best_semester": sem or "",
            }
            best[k] = entry
        entry["attempts"] += 1
        # prefer non-zero units if available
        if (entry.get("units") or 0) <= 0 and (units or 0) > 0:
            entry["units"] = int(units or 0)
        # best grade by key
        gk = _best_grade_key(grade)
        if gk > (entry.get("best_grade_key") or -1):
            entry["best_grade"] = grade
            entry["best_grade_key"] = gk
            entry["best_semester"] = sem or ""
    # determine pass/fail
    for entry in best.values():
        st = _grade_pass_status(entry.get("best_grade"))
        # if unknown but numeric key exists, deduce
        if st is None:
            fk = entry.get("best_grade_key")
            if fk is not None and fk >= 0:
                st = fk >= PASSING_GRADE
        entry["passed"] = bool(st) if st is not None else False
        # best_grade_display
        bg = entry.get("best_grade")
        if bg is None:
            entry["best_grade_display"] = "—"
        else:
            entry["best_grade_display"] = str(bg)
    return best


def _students_scope_rows(conn, student_id=None, student_ids=None):
    """يرجع قائمة طلاب ضمن النطاق المطلوب. التقارير الجماعية تستبعد غير المسجّلين."""
    from backend.core.enrollment_status_policy import operational_status_sql

    cur = conn.cursor()
    cols = fetch_table_columns(conn, "students")
    op_sql = operational_status_sql() if "enrollment_status" in cols else "1=1"
    if student_id:
        sid = normalize_sid(student_id)
        rows = cur.execute(
            "SELECT student_id, COALESCE(student_name,'') AS student_name FROM students WHERE student_id = ?",
            (sid,),
        ).fetchall()
    elif student_ids is not None:
        ids = [normalize_sid(s) for s in (student_ids or []) if normalize_sid(s)]
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        rows = cur.execute(
            f"SELECT student_id, COALESCE(student_name,'') AS student_name FROM students "
            f"WHERE student_id IN ({placeholders}) AND {op_sql}",
            ids,
        ).fetchall()
    else:
        rows = cur.execute(
            f"SELECT student_id, COALESCE(student_name,'') AS student_name FROM students WHERE {op_sql}"
        ).fetchall()
    return [{"student_id": normalize_sid(r[0]), "student_name": (r[1] or "")} for r in (rows or [])]


def _courses_catalog_rows(conn, course_name_like=None, actor_username=None):
    cur = conn.cursor()
    sql = """
        SELECT COALESCE(course_name,'') AS course_name,
               COALESCE(course_code,'') AS course_code,
               COALESCE(units,0) AS units
        FROM courses
        WHERE COALESCE(course_name,'') <> ''
    """
    params = []
    if course_name_like and str(course_name_like).strip():
        q = "%" + str(course_name_like).strip() + "%"
        sql += " AND (course_name LIKE ? OR course_code LIKE ?)"
        params.extend([q, q])
    scope_sql, scope_params = courses_catalog_scope_sql(conn, actor_username)
    if scope_sql:
        sql += scope_sql
        params.extend(scope_params)
    sql += " ORDER BY course_name"
    rows = cur.execute(sql, params).fetchall()
    out = []
    seen = set()
    for r in rows or []:
        cname = (r[0] or "").strip()
        ccode = (r[1] or "").strip()
        units = int(r[2] or 0)
        if not cname:
            continue
        # dedupe: prefer course_code when exists, otherwise normalized name
        key = ("code", ccode.lower()) if ccode else ("name", _normalize_course_name_key(cname))
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "course_name": cname,
            "course_code": ccode,
            "units": units,
        })
    return out


def _normalize_course_name_key(name: str) -> str:
    """تطبيع بسيط لاسم المقرر لتقليل مشاكل المطابقة النصية."""
    s = str(name or "").strip().lower()
    # توحيد مسافات/شرطات شائعة
    s = s.replace("ـ", "")
    for ch in ("-", "_", "/", "\\"):
        s = s.replace(ch, " ")
    s = " ".join(s.split())
    return s


def _classified_uncompleted_items(conn, student_id=None, student_ids=None, course_name_like=None, reason_filter=None):
    """
    التصنيف الموحّد:
      - not_registered: المقرر موجود بالخطة (courses) ولا توجد له أي محاولة في grades
      - failed: توجد محاولة/محاولات لكن أفضل نتيجة < 50 أو "راسب"
    """
    try:
        actor = (session.get("user") or session.get("username") or "").strip()
    except Exception:
        actor = ""
    students = _students_scope_rows(conn, student_id=student_id, student_ids=student_ids)
    if not students:
        return []
    catalog = _courses_catalog_rows(conn, course_name_like=course_name_like, actor_username=actor)
    if not catalog:
        return []

    scope_ids = [s["student_id"] for s in students]
    best = _best_grades_map(conn, student_ids=scope_ids, course_name_like=course_name_like)
    sname_map = {s["student_id"]: s.get("student_name") or "" for s in students}
    # فهارس مطابقة لكل طالب:
    # 1) by code (أدق)
    # 2) by normalized course name (fallback)
    by_student_code = {}
    by_student_name_norm = {}
    for (_sid, _cname), entry in (best or {}).items():
        sid = normalize_sid(_sid)
        code = str(entry.get("course_code") or "").strip().lower()
        cname_norm = _normalize_course_name_key(entry.get("course_name") or "")
        if sid not in by_student_code:
            by_student_code[sid] = {}
        if sid not in by_student_name_norm:
            by_student_name_norm[sid] = {}
        # إذا تكرر نفس الكود/الاسم نحتفظ بالأفضل
        if code:
            old = by_student_code[sid].get(code)
            if (not old) or ((entry.get("best_grade_key") or -1) > (old.get("best_grade_key") or -1)):
                by_student_code[sid][code] = entry
        if cname_norm:
            old = by_student_name_norm[sid].get(cname_norm)
            if (not old) or ((entry.get("best_grade_key") or -1) > (old.get("best_grade_key") or -1)):
                by_student_name_norm[sid][cname_norm] = entry

    out = []
    out_seen = set()
    for sid in scope_ids:
        for c in catalog:
            cname = c["course_name"]
            ccode_norm = str(c.get("course_code") or "").strip().lower()
            cname_norm = _normalize_course_name_key(cname)
            # المطابقة: code أولاً ثم اسم مُطبع
            b = None
            if ccode_norm:
                b = (by_student_code.get(sid) or {}).get(ccode_norm)
            if not b and cname_norm:
                b = (by_student_name_norm.get(sid) or {}).get(cname_norm)
            if b and b.get("passed"):
                continue

            if b:
                reason = "failed"
                reason_label = "راسب"
                attempts = int(b.get("attempts") or 0)
                best_grade_display = b.get("best_grade_display") or "—"
                best_semester = b.get("best_semester") or ""
                units = int(b.get("units") or c.get("units") or 0)
                course_code = (b.get("course_code") or c.get("course_code") or "").strip()
            else:
                reason = "not_registered"
                reason_label = "غير مسجل"
                attempts = 0
                best_grade_display = "—"
                best_semester = ""
                units = int(c.get("units") or 0)
                course_code = (c.get("course_code") or "").strip()

            if reason_filter and reason != reason_filter:
                continue

            # dedupe final rows per student+course
            dedupe_key = (sid, ("code", course_code.lower()) if course_code else ("name", _normalize_course_name_key(cname)))
            if dedupe_key in out_seen:
                continue
            out_seen.add(dedupe_key)

            out.append({
                "student_id": sid,
                "student_name": sname_map.get(sid, ""),
                "course_name": cname,
                "course_code": course_code,
                "units": units,
                "attempts": attempts,
                "best_grade_display": best_grade_display,
                "best_semester": best_semester,
                "reason": reason,
                "reason_label": reason_label,
            })
    return out


@students_bp.route("/uncompleted_courses_report")
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department", "supervisor")
def uncompleted_courses_report_api():
    """تقرير: المقررات غير المنجزة لطالب واحد مع تصنيف السبب (غير مسجل/راسب)."""
    sid = normalize_sid(request.args.get("student_id"))
    reason = (request.args.get("reason") or "").strip().lower() or None
    q = (request.args.get("q") or "").strip() or None
    if reason and reason not in ("failed", "not_registered"):
        return jsonify({"status": "error", "message": "reason يجب أن تكون failed أو not_registered"}), 400
    if not sid:
        return jsonify({"status": "error", "message": "student_id مطلوب"}), 400
    with get_connection() as conn:
        allowed_student_ids = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
        if allowed_student_ids is not None and sid not in allowed_student_ids:
            return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
        items = _classified_uncompleted_items(conn, student_id=sid, course_name_like=q, reason_filter=reason)
        items = sorted(items, key=lambda x: (x.get("course_name") or ""))
    summary = {
        "total_uncompleted": len(items),
        "failed_count": sum(1 for i in items if i.get("reason") == "failed"),
        "not_registered_count": sum(1 for i in items if i.get("reason") == "not_registered"),
    }
    return jsonify({"status": "ok", "student_id": sid, "summary": summary, "items": items})


@students_bp.route("/uncompleted_courses_report/excel")
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department", "supervisor")
def uncompleted_courses_report_excel():
    sid = normalize_sid(request.args.get("student_id"))
    r = uncompleted_courses_report_api()
    if isinstance(r, tuple):
        # propagate error status codes (e.g. 403)
        return r[0], r[1]
    payload = r[0].get_json() if isinstance(r, tuple) else r.get_json()
    items = payload.get("items", []) if payload else []
    df = pd.DataFrame(items or [])
    # ترتيب أعمدة ودية
    cols = ["student_id", "student_name", "course_name", "course_code", "units", "reason_label", "best_grade_display", "attempts", "best_semester"]
    if not df.empty:
        keep = [c for c in cols if c in df.columns] + [c for c in df.columns if c not in cols]
        df = df[keep]
    return excel_response_from_df(df, filename_prefix=f"uncompleted_courses_{sid or 'student'}")


@students_bp.route("/uncompleted_courses_report/pdf")
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department", "supervisor")
def uncompleted_courses_report_pdf():
    sid = normalize_sid(request.args.get("student_id"))
    r = uncompleted_courses_report_api()
    if isinstance(r, tuple):
        # propagate error status codes (e.g. 403)
        return r[0], r[1]
    payload = r[0].get_json() if isinstance(r, tuple) else r.get_json()
    items = payload.get("items", []) if payload else []
    rows_html = ""
    for it in items:
        rows_html += (
            "<tr>"
            f"<td>{_h(it.get('course_name'))}</td>"
            f"<td>{_h(it.get('course_code'))}</td>"
            f"<td style='text-align:center'>{_h(it.get('units'))}</td>"
            f"<td style='text-align:center'>{_h(it.get('reason_label'))}</td>"
            f"<td style='text-align:center'>{_h(it.get('best_grade_display'))}</td>"
            f"<td style='text-align:center'>{_h(it.get('attempts'))}</td>"
            f"<td>{_h(it.get('best_semester'))}</td>"
            "</tr>"
        )
    title = f"تقرير المقررات غير المنجزة للطالب ({sid})"
    html = f"""
    <html dir="rtl" lang="ar">
    <head>
      <meta charset="utf-8"/>
      <style>
        body {{ font-family: Arial, sans-serif; margin: 12px; }}
        h2 {{ margin: 0 0 10px 0; }}
        table {{ width: 100%; border-collapse: collapse; font-size: 11px; }}
        th, td {{ border: 1px solid #999; padding: 5px; }}
        th {{ background: #f2f2f2; }}
      </style>
    </head>
    <body>
      <h2>{_h(title)}</h2>
      <p>المقرر غير المنجز يشمل: غير مسجل، أو مسجل مع أفضل نتيجة أقل من 50.</p>
      <table>
        <thead>
          <tr>
            <th>المقرر</th><th>الرمز</th><th>الوحدات</th><th>التصنيف</th><th>أفضل درجة</th><th>المحاولات</th><th>آخر فصل (مرجعي)</th>
          </tr>
        </thead>
        <tbody>
          {rows_html or "<tr><td colspan='7' style='text-align:center'>لا توجد بيانات</td></tr>"}
        </tbody>
      </table>
    </body>
    </html>
    """
    return pdf_response_from_html(html, filename_prefix=f"uncompleted_courses_{sid or 'student'}")


@students_bp.route("/not_registered_courses_report")
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department", "supervisor")
def not_registered_courses_report_api():
    """
    تقرير عام: المقررات غير المسجل بها (من الخطة/قائمة المقررات) حسب أفضلية التصنيف.
    """
    course_name = (request.args.get("course_name") or "").strip() or None
    min_count = request.args.get("min_count")
    try:
        min_count = int(min_count) if min_count not in (None, "") else 0
    except Exception:
        min_count = 0
    include_students = (request.args.get("include_students") or "").strip().lower() in ("1", "true", "yes")

    with get_connection() as conn:
        allowed_student_ids = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
        if allowed_student_ids is not None and not allowed_student_ids:
            return jsonify({"status": "ok", "summary": [], "items": [] if include_students else []})
        items = _classified_uncompleted_items(
            conn,
            student_ids=None if allowed_student_ids is None else list(allowed_student_ids),
            course_name_like=course_name,
            reason_filter="not_registered",
        )

    by_course = {}
    for it in items:
        ck = (it.get("course_name") or "", it.get("course_code") or "")
        s = by_course.get(ck)
        if not s:
            s = {
                "course_name": ck[0],
                "course_code": ck[1],
                "units": int(it.get("units") or 0),
                "not_registered_count": 0,
            }
            by_course[ck] = s
        s["not_registered_count"] += 1

    summary = list(by_course.values())
    if min_count and min_count > 0:
        summary = [s for s in summary if int(s.get("not_registered_count") or 0) >= min_count]
    summary = sorted(summary, key=lambda x: (-(int(x.get("not_registered_count") or 0)), x.get("course_name") or ""))

    payload = {"status": "ok", "summary": summary}
    if include_students:
        payload["items"] = sorted(
            items,
            key=lambda x: (x.get("course_name") or "", x.get("student_name") or "", x.get("student_id") or ""),
        )
    return jsonify(payload)


@students_bp.route("/not_registered_courses_report/excel")
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department", "supervisor")
def not_registered_courses_report_excel():
    course_name = (request.args.get("course_name") or "").strip() or None
    min_count = request.args.get("min_count")
    try:
        min_count = int(min_count) if min_count not in (None, "") else 0
    except Exception:
        min_count = 0
    with get_connection() as conn:
        allowed_student_ids = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
        if allowed_student_ids is not None and not allowed_student_ids:
            return excel_response_from_frames({"Summary": pd.DataFrame([]), "Students": pd.DataFrame([])}, filename_prefix="not_registered_courses_report")
        items = _classified_uncompleted_items(
            conn,
            student_ids=None if allowed_student_ids is None else list(allowed_student_ids),
            course_name_like=course_name,
            reason_filter="not_registered",
        )
    by_course = {}
    for it in items:
        ck = (it.get("course_name") or "", it.get("course_code") or "")
        s = by_course.get(ck)
        if not s:
            s = {"course_name": ck[0], "course_code": ck[1], "units": int(it.get("units") or 0), "not_registered_count": 0}
            by_course[ck] = s
        s["not_registered_count"] += 1
    summary = list(by_course.values())
    if min_count and min_count > 0:
        summary = [s for s in summary if int(s.get("not_registered_count") or 0) >= min_count]
    summary = sorted(summary, key=lambda x: (-(int(x.get("not_registered_count") or 0)), x.get("course_name") or ""))
    df_summary = pd.DataFrame(summary or [])
    df_items = pd.DataFrame(sorted(items, key=lambda x: (x.get("course_name") or "", x.get("student_name") or "")) or [])
    return excel_response_from_frames({"Summary": df_summary, "Students": df_items}, filename_prefix="not_registered_courses_report")


@students_bp.route("/not_registered_courses_report/pdf")
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department", "supervisor")
def not_registered_courses_report_pdf():
    course_name = (request.args.get("course_name") or "").strip() or None
    min_count = request.args.get("min_count")
    try:
        min_count = int(min_count) if min_count not in (None, "") else 0
    except Exception:
        min_count = 0
    include_students = (request.args.get("include_students") or "").strip().lower() in ("1", "true", "yes")
    with get_connection() as conn:
        allowed_student_ids = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
        if allowed_student_ids is not None and not allowed_student_ids:
            html = "<html dir='rtl' lang='ar'><body style='font-family:Arial,sans-serif;'><h2>تقرير المقررات غير المسجل بها</h2><p>لا توجد بيانات ضمن نطاق صلاحياتك.</p></body></html>"
            return pdf_response_from_html(html, filename_prefix="not_registered_courses_report")
        items = _classified_uncompleted_items(
            conn,
            student_ids=None if allowed_student_ids is None else list(allowed_student_ids),
            course_name_like=course_name,
            reason_filter="not_registered",
        )
    by_course = {}
    for it in items:
        ck = (it.get("course_name") or "", it.get("course_code") or "")
        s = by_course.get(ck)
        if not s:
            s = {"course_name": ck[0], "course_code": ck[1], "units": int(it.get("units") or 0), "not_registered_count": 0}
            by_course[ck] = s
        s["not_registered_count"] += 1
    summary = list(by_course.values())
    if min_count and min_count > 0:
        summary = [s for s in summary if int(s.get("not_registered_count") or 0) >= min_count]
    summary = sorted(summary, key=lambda x: (-(int(x.get("not_registered_count") or 0)), x.get("course_name") or ""))

    sum_rows = "".join(
        "<tr>"
        f"<td>{_h(s.get('course_name'))}</td>"
        f"<td>{_h(s.get('course_code'))}</td>"
        f"<td style='text-align:center'>{_h(s.get('units'))}</td>"
        f"<td style='text-align:center'><strong>{_h(s.get('not_registered_count'))}</strong></td>"
        "</tr>"
        for s in summary
    )
    det_rows = ""
    if include_students:
        for it in sorted(items, key=lambda x: (x.get("course_name") or "", x.get("student_name") or "", x.get("student_id") or "")):
            det_rows += (
                "<tr>"
                f"<td>{_h(it.get('course_name'))}</td>"
                f"<td>{_h(it.get('course_code'))}</td>"
                f"<td>{_h(it.get('student_id'))}</td>"
                f"<td>{_h(it.get('student_name'))}</td>"
                "</tr>"
            )
    html = f"""
    <html dir="rtl" lang="ar">
    <head>
      <meta charset="utf-8"/>
      <style>
        body {{ font-family: Arial, sans-serif; margin: 12px; }}
        h2 {{ margin: 0 0 10px 0; }}
        h3 {{ margin: 16px 0 8px 0; }}
        table {{ width: 100%; border-collapse: collapse; font-size: 11px; }}
        th, td {{ border: 1px solid #999; padding: 5px; }}
        th {{ background: #f2f2f2; }}
      </style>
    </head>
    <body>
      <h2>تقرير المقررات غير المسجل بها</h2>
      <p>يعرض المقررات الموجودة بالخطة/قائمة المقررات والتي لا توجد لها أي محاولة في السجل الأكاديمي للطالب.</p>
      <h3>ملخص حسب المقرر</h3>
      <table>
        <thead><tr><th>المقرر</th><th>الرمز</th><th>الوحدات</th><th>عدد غير المسجلين</th></tr></thead>
        <tbody>{sum_rows or "<tr><td colspan='4' style='text-align:center'>لا توجد بيانات</td></tr>"}</tbody>
      </table>
      {"<h3>تفصيل الطلبة</h3><table><thead><tr><th>المقرر</th><th>الرمز</th><th>رقم الطالب</th><th>الاسم</th></tr></thead><tbody>"+det_rows+"</tbody></table>" if include_students else ""}
    </body>
    </html>
    """
    return pdf_response_from_html(html, filename_prefix="not_registered_courses_report")


def _failed_course_report_items(conn, *, allowed_student_ids, course_name_like=None):
    """صفوف الرسوب ضمن نطاق الطلبة والمقررات."""
    best = _best_grades_map(
        conn,
        student_id=None,
        student_ids=allowed_student_ids,
        course_name_like=course_name_like,
    )
    actor = (session.get("user") or session.get("username") or "").strip()
    failed = [v for v in (best or {}).values() if not v.get("passed")]
    return filter_report_rows_by_course_scope(conn, failed, actor)


@students_bp.route("/failed_courses_report")
@role_required(*ACADEMIC_REPORT_VIEW_ROLES)
def failed_courses_report_api():
    """
    تقرير عام: المقررات التي رسب فيها الطلبة.
    فلاتر:
      - course_name: بحث جزئي بالاسم/الرمز
      - min_failed: حد أدنى لعدد الراسبين في المقرر (ملخص)
      - include_students=1 لإرجاع قائمة الطلبة التفصيلية
    """
    course_name = (request.args.get("course_name") or "").strip() or None
    min_failed = request.args.get("min_failed")
    try:
        min_failed = int(min_failed) if min_failed not in (None, "") else 0
    except Exception:
        min_failed = 0
    include_students = (request.args.get("include_students") or "").strip().lower() in ("1", "true", "yes")

    with get_connection() as conn:
        allowed_student_ids = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
        if allowed_student_ids is not None and not allowed_student_ids:
            if include_students:
                return jsonify({"status": "ok", "summary": [], "items": []})
            return jsonify({"status": "ok", "summary": []})

        failed_items = _failed_course_report_items(
            conn,
            allowed_student_ids=allowed_student_ids,
            course_name_like=course_name,
        )

    # summary by course
    by_course = {}
    for it in failed_items:
        ck = (it.get("course_name") or "", it.get("course_code") or "")
        s = by_course.get(ck)
        if not s:
            s = {
                "course_name": it.get("course_name") or "",
                "course_code": it.get("course_code") or "",
                "units": int(it.get("units") or 0),
                "failed_count": 0,
            }
            by_course[ck] = s
        s["failed_count"] += 1
        if (s.get("units") or 0) <= 0 and (it.get("units") or 0) > 0:
            s["units"] = int(it.get("units") or 0)

    summary = list(by_course.values())
    if min_failed and min_failed > 0:
        summary = [s for s in summary if int(s.get("failed_count") or 0) >= min_failed]
    summary = sorted(summary, key=lambda x: (-(int(x.get("failed_count") or 0)), x.get("course_name") or ""))

    payload = {"status": "ok", "summary": summary}
    if include_students:
        payload["items"] = sorted(
            failed_items,
            key=lambda x: (x.get("course_name") or "", x.get("student_name") or "", x.get("student_id") or ""),
        )
    return jsonify(payload)


@students_bp.route("/failed_courses_report/excel")
@role_required(*ACADEMIC_REPORT_VIEW_ROLES)
def failed_courses_report_excel():
    course_name = (request.args.get("course_name") or "").strip() or None
    min_failed = request.args.get("min_failed")
    try:
        min_failed = int(min_failed) if min_failed not in (None, "") else 0
    except Exception:
        min_failed = 0
    with get_connection() as conn:
        allowed_student_ids = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
        if allowed_student_ids is not None and not allowed_student_ids:
            df_summary = pd.DataFrame([])
            df_items = pd.DataFrame([])
            return excel_response_from_frames(
                {"Summary": df_summary, "Students": df_items},
                filename_prefix="failed_courses_report",
            )
        failed_items = _failed_course_report_items(
            conn,
            allowed_student_ids=allowed_student_ids,
            course_name_like=course_name,
        )
    # build frames
    # summary
    by_course = {}
    for it in failed_items:
        ck = (it.get("course_name") or "", it.get("course_code") or "")
        s = by_course.get(ck)
        if not s:
            s = {"course_name": ck[0], "course_code": ck[1], "units": int(it.get("units") or 0), "failed_count": 0}
            by_course[ck] = s
        s["failed_count"] += 1
        if (s.get("units") or 0) <= 0 and (it.get("units") or 0) > 0:
            s["units"] = int(it.get("units") or 0)
    summary = list(by_course.values())
    if min_failed and min_failed > 0:
        summary = [s for s in summary if int(s.get("failed_count") or 0) >= min_failed]
    summary = sorted(summary, key=lambda x: (-(int(x.get("failed_count") or 0)), x.get("course_name") or ""))

    df_summary = pd.DataFrame(summary or [])
    df_items = pd.DataFrame(sorted(failed_items, key=lambda x: (x.get("course_name") or "", x.get("student_name") or "")) or [])
    return excel_response_from_frames(
        {"Summary": df_summary, "Students": df_items},
        filename_prefix="failed_courses_report",
    )


@students_bp.route("/failed_courses_report/pdf")
@role_required(*ACADEMIC_REPORT_VIEW_ROLES)
def failed_courses_report_pdf():
    course_name = (request.args.get("course_name") or "").strip() or None
    min_failed = request.args.get("min_failed")
    try:
        min_failed = int(min_failed) if min_failed not in (None, "") else 0
    except Exception:
        min_failed = 0
    include_students = (request.args.get("include_students") or "").strip().lower() in ("1", "true", "yes")

    with get_connection() as conn:
        allowed_student_ids = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
        if allowed_student_ids is not None and not allowed_student_ids:
            # بدون بيانات: صفحة PDF فارغة تجنب أي تسريب
            html = """
            <html dir="rtl" lang="ar"><body style="font-family:Arial,sans-serif;">
              <h2>تقرير مقررات الرسوب</h2>
              <p>لا توجد بيانات ضمن نطاق صلاحياتك.</p>
            </body></html>
            """
            return pdf_response_from_html(html, filename_prefix="failed_courses_report")

        failed_items = _failed_course_report_items(
            conn,
            allowed_student_ids=allowed_student_ids,
            course_name_like=course_name,
        )
    by_course = {}
    for it in failed_items:
        ck = (it.get("course_name") or "", it.get("course_code") or "")
        s = by_course.get(ck)
        if not s:
            s = {"course_name": ck[0], "course_code": ck[1], "units": int(it.get("units") or 0), "failed_count": 0}
            by_course[ck] = s
        s["failed_count"] += 1
        if (s.get("units") or 0) <= 0 and (it.get("units") or 0) > 0:
            s["units"] = int(it.get("units") or 0)
    summary = list(by_course.values())
    if min_failed and min_failed > 0:
        summary = [s for s in summary if int(s.get("failed_count") or 0) >= min_failed]
    summary = sorted(summary, key=lambda x: (-(int(x.get("failed_count") or 0)), x.get("course_name") or ""))

    sum_rows = ""
    for s in summary:
        sum_rows += (
            "<tr>"
            f"<td>{_h(s.get('course_name'))}</td>"
            f"<td>{_h(s.get('course_code'))}</td>"
            f"<td style='text-align:center'>{_h(s.get('units'))}</td>"
            f"<td style='text-align:center'><strong>{_h(s.get('failed_count'))}</strong></td>"
            "</tr>"
        )

    det_rows = ""
    if include_students:
        for it in sorted(failed_items, key=lambda x: (x.get("course_name") or "", x.get("student_name") or "", x.get("student_id") or "")):
            det_rows += (
                "<tr>"
                f"<td>{_h(it.get('course_name'))}</td>"
                f"<td>{_h(it.get('course_code'))}</td>"
                f"<td>{_h(it.get('student_id'))}</td>"
                f"<td>{_h(it.get('student_name'))}</td>"
                f"<td style='text-align:center'>{_h(it.get('best_grade_display'))}</td>"
                f"<td style='text-align:center'>{_h(it.get('attempts'))}</td>"
                "</tr>"
            )

    html = f"""
    <html dir="rtl" lang="ar">
    <head>
      <meta charset="utf-8"/>
      <style>
        body {{ font-family: Arial, sans-serif; margin: 12px; }}
        h2 {{ margin: 0 0 10px 0; }}
        h3 {{ margin: 16px 0 8px 0; }}
        table {{ width: 100%; border-collapse: collapse; font-size: 11px; }}
        th, td {{ border: 1px solid #999; padding: 5px; }}
        th {{ background: #f2f2f2; }}
      </style>
    </head>
    <body>
      <h2>تقرير مقررات الرسوب</h2>
      <p>يعرض المقررات التي توجد لها محاولات في كشف الدرجات لكن أفضل نتيجة فيها أقل من 50.</p>
      <h3>ملخص حسب المقرر</h3>
      <table>
        <thead><tr><th>المقرر</th><th>الرمز</th><th>الوحدات</th><th>عدد غير المنجزة</th></tr></thead>
        <tbody>{sum_rows or "<tr><td colspan='4' style='text-align:center'>لا توجد بيانات</td></tr>"}</tbody>
      </table>
      {"<h3>تفصيل الطلبة</h3><table><thead><tr><th>المقرر</th><th>الرمز</th><th>رقم الطالب</th><th>الاسم</th><th>أفضل درجة</th><th>المحاولات</th></tr></thead><tbody>"+det_rows+"</tbody></table>" if include_students else ""}
    </body>
    </html>
    """
    return pdf_response_from_html(html, filename_prefix="failed_courses_report")


@students_bp.route("/registration_changes_report/delete", methods=["POST"])
@role_required(*ACADEMIC_REPORT_STAFF_ROLES)
def registration_changes_report_delete():
    """
    حذف سجلات من registration_changes_log.
    - إن وُجدت ids: حذف المحدّد فقط (ضمن نطاق الدور).
    - وإلا: حذف حسب الفلاتر — أدمن فقط.
    """
    data = request.get_json(force=True) or {}
    id_list = _parse_change_ids(data)
    if id_list:
        with get_connection() as conn:
            items = _registration_changes_report_items(conn, ids=id_list, include_hidden=True)
            items = _scope_filter_change_items(conn, items)
            scoped_ids = [it["id"] for it in items if it.get("id") is not None]
            if not scoped_ids:
                return jsonify({"status": "error", "message": "لا توجد سجلات ضمن نطاقك"}), 403
            cur = conn.cursor()
            placeholders = ",".join("?" for _ in scoped_ids)
            cur.execute(
                f"DELETE FROM registration_changes_log WHERE id IN ({placeholders})",
                tuple(scoped_ids),
            )
            conn.commit()
            deleted_count = cur.rowcount if cur.rowcount is not None else len(scoped_ids)
        return jsonify({"status": "ok", "deleted": int(deleted_count)}), 200

    role = _normalize_role((session.get("user_role") or "").strip())
    if role not in ("admin", "admin_main", "system_admin"):
        return jsonify({"status": "error", "message": "حذف حسب الفلتر متاح للأدمن فقط. استخدم تحديد الصفوف."}), 403

    date_from = (data.get("date_from") or "").strip() or None
    date_to = (data.get("date_to") or "").strip() or None
    student_id = (data.get("student_id") or "").strip() or None
    action = (data.get("action") or "").strip() or None
    course_name = (data.get("course_name") or "").strip() or None

    with get_connection() as conn:
        items = _registration_changes_report_items(
            conn, date_from=date_from, date_to=date_to,
            student_id=student_id, action=action, course_name_like=course_name,
            include_hidden=True,
        )
        ids = [it.get("id") for it in items if it.get("id") is not None]
        deleted_count = 0
        if ids:
            cur = conn.cursor()
            placeholders = ",".join("?" for _ in ids)
            cur.execute(f"DELETE FROM registration_changes_log WHERE id IN ({placeholders})", ids)
            conn.commit()
            deleted_count = cur.rowcount if cur.rowcount is not None else len(ids)
    return jsonify({"status": "ok", "deleted": int(deleted_count)}), 200


def _parse_change_ids(data) -> list[int]:
    raw_ids = (data or {}).get("ids") if isinstance(data, dict) else None
    if not isinstance(raw_ids, list):
        return []
    out = []
    for raw in raw_ids:
        try:
            out.append(int(raw))
        except (TypeError, ValueError):
            continue
    return out


def _scope_filter_change_items(conn, items: list[dict]) -> list[dict]:
    allowed = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
    if allowed is None:
        return items
    allowed_set = set(allowed or [])
    return [it for it in items if normalize_sid(it.get("student_id")) in allowed_set]


@students_bp.route("/registration_changes_report/hide", methods=["POST"])
@role_required(*ACADEMIC_REPORT_STAFF_ROLES)
def registration_changes_report_hide():
    """إخفاء حركات (خطأ/تراجع) من التقرير الرسمي دون حذف نهائي."""
    data = request.get_json(force=True) or {}
    id_list = _parse_change_ids(data)
    if not id_list:
        return jsonify({"status": "error", "message": "حدّد سجلاً واحداً على الأقل"}), 400
    hidden = bool(data.get("hidden", True))
    with get_connection() as conn:
        items = _registration_changes_report_items(conn, ids=id_list, include_hidden=True)
        items = _scope_filter_change_items(conn, items)
        scoped_ids = [it["id"] for it in items if it.get("id") is not None]
        if not scoped_ids:
            return jsonify({"status": "error", "message": "لا توجد سجلات ضمن نطاقك"}), 403
        cur = conn.cursor()
        placeholders = ",".join("?" for _ in scoped_ids)
        cur.execute(
            f"UPDATE registration_changes_log SET is_hidden = ? WHERE id IN ({placeholders})",
            (1 if hidden else 0, *scoped_ids),
        )
        conn.commit()
        n = cur.rowcount if cur.rowcount is not None else len(scoped_ids)
    return jsonify({"status": "ok", "updated": int(n), "hidden": hidden}), 200


def _index_form_courses(courses: list[dict]) -> list[dict]:
    """ترقيم المقررات الفعلية فقط — بدون صفوف تسلسل فارغة."""
    out = []
    for row in courses or []:
        name = str((row or {}).get("name") or "").strip()
        if not name:
            continue
        item = dict(row)
        item["name"] = name
        out.append(item)
    for i, row in enumerate(out, start=1):
        row["index"] = i
    return out


def _enrich_course_code_units(conn, courses: list[dict]) -> list[dict]:
    """إكمال الرمز/الوحدات من جدول courses عند نقصها في سجل الحركات."""
    names = [
        str(c.get("name") or "").strip()
        for c in (courses or [])
        if str(c.get("name") or "").strip()
    ]
    if not names:
        return courses or []
    cur = conn.cursor()
    ph = ",".join("?" for _ in names)
    rows = cur.execute(
        f"""
        SELECT course_name,
               COALESCE(course_code, '') AS course_code,
               COALESCE(units, 0) AS units
        FROM courses
        WHERE course_name IN ({ph})
        """,
        tuple(names),
    ).fetchall()
    by_name: dict[str, tuple[str, int]] = {}
    for r in rows:
        n = (r["course_name"] if hasattr(r, "keys") else r[0]) or ""
        code = (r["course_code"] if hasattr(r, "keys") else r[1]) or ""
        units = r["units"] if hasattr(r, "keys") else r[2]
        try:
            units_i = int(units or 0)
        except (TypeError, ValueError):
            units_i = 0
        by_name[str(n).strip()] = (str(code).strip(), units_i)
    out = []
    for c in courses or []:
        item = dict(c)
        name = str(item.get("name") or "").strip()
        meta = by_name.get(name)
        code = str(item.get("code") or "").strip()
        units = item.get("units")
        # إن كان «الرمز» رقمًا فقط وهو نفس الوحدات → غالبًا بيانات خاطئة في السجل
        if meta:
            db_code, db_units = meta
            if (not code) or (code.isdigit() and str(units) == code):
                code = db_code or code
            try:
                units_empty = units in (None, "", 0, "0")
            except Exception:
                units_empty = True
            if units_empty and db_units:
                units = db_units
        item["code"] = code
        if units in (None, ""):
            item["units"] = ""
        else:
            try:
                item["units"] = int(units)
            except (TypeError, ValueError):
                item["units"] = units
        out.append(item)
    return out


def _student_display_name(conn, student_id: str, fallback: str = "") -> str:
    cur = conn.cursor()
    row = cur.execute(
        "SELECT COALESCE(student_name, '') FROM students WHERE student_id = ? LIMIT 1",
        (student_id,),
    ).fetchone()
    name = (row[0] if row else "") or ""
    return (name.strip() or (fallback or "").strip() or student_id)


def _fetch_actual_registration_courses(conn, student_id: str, term_label: str = "") -> list[dict]:
    """مقررات التسجيل الفعلي للطالب (مع رمز/وحدات من courses)."""
    cur = conn.cursor()
    term = " ".join((term_label or "").split()).strip()
    has_sem = False
    try:
        from backend.services.term_basket import registrations_has_semester

        has_sem = bool(registrations_has_semester(conn))
    except Exception:
        has_sem = False

    if has_sem and term:
        rows = cur.execute(
            """
            SELECT r.course_name,
                   COALESCE(c.course_code, '') AS course_code,
                   COALESCE(c.units, 0) AS units
            FROM registrations r
            LEFT JOIN courses c ON c.course_name = r.course_name
            WHERE r.student_id = ?
              AND TRIM(COALESCE(r.semester, '')) = ?
            ORDER BY r.course_name
            """,
            (student_id, term),
        ).fetchall()
    else:
        rows = cur.execute(
            """
            SELECT r.course_name,
                   COALESCE(c.course_code, '') AS course_code,
                   COALESCE(c.units, 0) AS units
            FROM registrations r
            LEFT JOIN courses c ON c.course_name = r.course_name
            WHERE r.student_id = ?
            ORDER BY r.course_name
            """,
            (student_id,),
        ).fetchall()

    out = []
    for r in rows:
        name = (r["course_name"] if hasattr(r, "keys") else r[0]) or ""
        code = (r["course_code"] if hasattr(r, "keys") else r[1]) or ""
        units = r["units"] if hasattr(r, "keys") else r[2]
        if not str(name).strip():
            continue
        try:
            units_int = int(units or 0)
        except (TypeError, ValueError):
            units_int = 0
        out.append(
            {
                "name": str(name).strip(),
                "code": str(code).strip(),
                "units": units_int if units_int else "",
                "status_tag": "",
            }
        )
    return out


@students_bp.route("/registration_changes_report/print_form", methods=["POST"])
@role_required(*ACADEMIC_REPORT_VIEW_ROLES)
def registration_changes_report_print_form():
    """
    نماذج رسمية مطابقة لاستمارات الكلية:
    - add: مقررات مضافة
    - drop: مقررات مسقطة
    - status|final|current: الوضع الحالي (تسجيل فعلي + وسم مضاف/مسقط)
    """
    from backend.services.enrollment import (
        _resolve_student_department_label,
        _split_semester_display,
        _registration_form_status_label,
        _classify_status_from_gpa,
    )
    from backend.services.grades import _load_transcript_data

    data = request.get_json(force=True) or {}
    form_type = str(data.get("form_type") or "status").strip().lower()
    if form_type in ("final", "current"):
        form_type = "status"
    if form_type not in ("add", "drop", "status"):
        return jsonify({"status": "error", "message": "نوع النموذج غير صالح"}), 400

    student_id = normalize_sid(data.get("student_id"))
    if not student_id:
        return jsonify({"status": "error", "message": "اختر طالباً واحداً للطباعة"}), 400

    id_list = _parse_change_ids(data)
    date_from = (data.get("date_from") or "").strip() or None
    date_to = (data.get("date_to") or "").strip() or None
    course_name = (data.get("course_name") or "").strip() or None
    include_hidden = bool(data.get("include_hidden"))
    term_hint = " ".join(str(data.get("term") or "").split()).strip()

    with get_connection() as conn:
        allowed = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
        if allowed is not None and student_id not in set(allowed or []):
            return jsonify({"status": "error", "message": "FORBIDDEN"}), 403

        if id_list:
            items = _registration_changes_report_items(conn, ids=id_list, include_hidden=True)
            items = [it for it in items if normalize_sid(it.get("student_id")) == student_id]
        else:
            items = _registration_changes_report_items(
                conn,
                student_id=student_id,
                date_from=date_from,
                date_to=date_to,
                course_name_like=course_name,
                include_hidden=include_hidden,
            )
        items = _scope_filter_change_items(conn, items)

        # حدّد الفصل المعتمد للطباعة
        term_label = term_hint
        if not term_label:
            for it in items:
                t = " ".join(str(it.get("term") or "").split()).strip()
                if t:
                    term_label = t
                    break
        if not term_label:
            tn, ty = get_current_term(conn=conn)
            term_label = f"{(tn or '').strip()} {(ty or '').strip()}".strip()

        student_name = _student_display_name(
            conn,
            student_id,
            next((it.get("student_name") or "" for it in items if it.get("student_name")), ""),
        )
        cur = conn.cursor()
        department = _resolve_student_department_label(cur, student_id)

        adds = [it for it in items if (it.get("action") or "").lower() == "add"]
        drops = [it for it in items if (it.get("action") or "").lower() == "drop"]
        if term_label:
            adds = [
                it
                for it in adds
                if (not str(it.get("term") or "").strip())
                or " ".join(str(it.get("term") or "").split()).strip() == term_label
            ]
            drops = [
                it
                for it in drops
                if (not str(it.get("term") or "").strip())
                or " ".join(str(it.get("term") or "").split()).strip() == term_label
            ]

        if form_type == "add":
            source_rows = adds
            if not source_rows:
                return jsonify({"status": "error", "message": "لا توجد مقررات مضافة مطابقة"}), 404
            courses = [
                {
                    "name": (r.get("course_name") or "").strip(),
                    "code": (r.get("course_code") or "").strip(),
                    "units": r.get("units") if r.get("units") not in (None, "") else "",
                    "status_tag": "",
                }
                for r in source_rows
            ]
            courses = _enrich_course_code_units(conn, courses)
            total_units = sum(
                int(c["units"] or 0)
                for c in courses
                if isinstance(c.get("units"), int) or str(c.get("units") or "").isdigit()
            )
            dropped_units = 0
            term_units = total_units
            show_status_col = False
            section_label = "(المقررات المضافة)"
            form_title = "نموذج تسجيل مقررات مضافة"
        elif form_type == "drop":
            source_rows = drops
            if not source_rows:
                return jsonify({"status": "error", "message": "لا توجد مقررات مسقطة مطابقة"}), 404
            courses = [
                {
                    "name": (r.get("course_name") or "").strip(),
                    "code": (r.get("course_code") or "").strip(),
                    "units": r.get("units") if r.get("units") not in (None, "") else "",
                    "status_tag": "",
                }
                for r in source_rows
            ]
            courses = _enrich_course_code_units(conn, courses)
            dropped_units = sum(
                int(c["units"] or 0)
                for c in courses
                if isinstance(c.get("units"), int) or str(c.get("units") or "").isdigit()
            )
            actual = _fetch_actual_registration_courses(conn, student_id, term_label)
            term_units = sum(int(c.get("units") or 0) for c in actual if c.get("units") not in ("", None))
            total_units = dropped_units
            show_status_col = False
            section_label = "(المقررات المسقطة)"
            form_title = "نموذج تسجيل مقررات مسقطة"
        else:
            # الوضع الحالي: التسجيل الفعلي + وسم المضاف، وإظهار المسقط بوسم جانبي
            actual = _fetch_actual_registration_courses(conn, student_id, term_label)
            added_names = {
                " ".join(str(r.get("course_name") or "").split()).strip()
                for r in adds
                if str(r.get("course_name") or "").strip()
            }
            courses = []
            for row in actual:
                name_key = " ".join(str(row.get("name") or "").split()).strip()
                tag = "مقرر مضاف" if name_key in added_names else ""
                courses.append({**row, "status_tag": tag})
            for r in drops:
                name = " ".join(str(r.get("course_name") or "").split()).strip()
                if not name:
                    continue
                # لا تكرر إن وُجد بنفس الاسم (نادر)
                if any(" ".join(str(c.get("name") or "").split()).strip() == name for c in courses):
                    continue
                courses.append(
                    {
                        "name": name,
                        "code": (r.get("course_code") or "").strip(),
                        "units": r.get("units") if r.get("units") not in (None, "") else "",
                        "status_tag": "مقرر مسقط",
                    }
                )
            if not courses and not adds and not drops:
                return jsonify(
                    {"status": "error", "message": "لا يوجد تسجيل فعلي أو حركات إضافة/إسقاط لهذا الطالب"}
                ), 404
            total_units = sum(
                int(c.get("units") or 0)
                for c in courses
                if c.get("status_tag") != "مقرر مسقط"
                and (isinstance(c.get("units"), int) or str(c.get("units") or "").isdigit())
            )
            dropped_units = sum(
                int(c.get("units") or 0)
                for c in courses
                if c.get("status_tag") == "مقرر مسقط"
                and (isinstance(c.get("units"), int) or str(c.get("units") or "").isdigit())
            )
            term_units = total_units
            show_status_col = True
            section_label = "(المقررات الحالية بعد الإضافة والإسقاط)"
            form_title = "نموذج الوضع الحالي بعد الإضافة والإسقاط"
            courses = _enrich_course_code_units(conn, courses)

        courses = _index_form_courses(courses)
        # أعد حساب المجاميع بعد الإثراء/التصفية
        if form_type == "add":
            total_units = sum(int(c.get("units") or 0) for c in courses if str(c.get("units") or "").isdigit() or isinstance(c.get("units"), int))
            term_units = total_units
        elif form_type == "drop":
            dropped_units = sum(int(c.get("units") or 0) for c in courses if str(c.get("units") or "").isdigit() or isinstance(c.get("units"), int))
            total_units = dropped_units
        else:
            total_units = sum(
                int(c.get("units") or 0)
                for c in courses
                if c.get("status_tag") != "مقرر مسقط"
                and (isinstance(c.get("units"), int) or str(c.get("units") or "").isdigit())
            )
            dropped_units = sum(
                int(c.get("units") or 0)
                for c in courses
                if c.get("status_tag") == "مقرر مسقط"
                and (isinstance(c.get("units"), int) or str(c.get("units") or "").isdigit())
            )
            term_units = total_units

        transcript = _load_transcript_data(student_id)
        completed_units = int(transcript.get("completed_units") or 0)
        cumulative_gpa = float(transcript.get("cumulative_gpa") or 0.0)
        grade_estimate = _classify_status_from_gpa(cumulative_gpa)
        status = _registration_form_status_label(student_id, transcript, grade_estimate)
        _semester_full, term_season, academic_year = _split_semester_display(term_label)
        form_date = f"....... / ........ / {datetime.date.today().year}"
        # أصل مطلق للشعار/CSS؛ المتصفح يعيد كتابة base عند فتح Blob إن لزم
        absolute_base = (request.url_root or request.host_url or "/").rstrip("/") + "/"
        if "://localhost/" in absolute_base and request.host:
            # تجنّب https://localhost من test_client عند وجود Host حقيقي
            scheme = "https" if request.is_secure else (request.scheme or "http")
            absolute_base = f"{scheme}://{request.host}/".replace(":///", "://")
        logo_url = absolute_base + "static/images/college_logo.png"

    return render_template(
        "add_drop_form_print.html",
        form_type=form_type,
        form_title=form_title,
        section_label=section_label,
        show_status_col=show_status_col,
        student_id=student_id,
        student_name=student_name,
        department=department,
        academic_year=academic_year,
        term_season=term_season,
        semester=_semester_full or term_label,
        courses=courses,
        total_units=total_units,
        dropped_units=dropped_units,
        term_units=term_units,
        completed_units=completed_units,
        cumulative_gpa=f"{cumulative_gpa:.2f}",
        status=status,
        form_date=form_date,
        absolute_base=absolute_base,
        logo_url=logo_url,
    )


_TECHNICAL_REG_NOTES = frozenset(
    {
        "bulk_save",
        "bulk_delete",
        "save_registrations",
        "delete_registrations",
        "system",
        "auto",
        "n/a",
        "na",
        "-",
        "—",
    }
)


def _format_reg_change_time(raw) -> str:
    """تاريخ مقروء للورقة الرسمية (بدون كسور ثوانٍ)."""
    if raw is None:
        return ""
    s = str(raw).strip()
    if not s:
        return ""
    s = s.replace("T", " ").replace("Z", "")
    if "." in s:
        s = s.split(".", 1)[0]
    # قص الثواني إن وُجدت HH:MM:SS → HH:MM
    parts = s.split(" ")
    if len(parts) == 2 and parts[1].count(":") == 2:
        hh, mm, _ss = parts[1].split(":")
        s = f"{parts[0]} {hh}:{mm}"
    return s


def _sanitize_reg_change_note(raw) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if text.lower() in _TECHNICAL_REG_NOTES:
        return ""
    return text


# -----------------------------
# مساعدة: تطبيع معرّف الطالب
# -----------------------------
def normalize_sid(sid):
    """تطبيع الرقم الدراسي؛ يتعامل مع int/float من Excel دون لاحقة .0."""
    if sid is None:
        return ""
    if isinstance(sid, bool):
        return str(sid).strip()
    if isinstance(sid, int):
        return str(sid)
    if isinstance(sid, float):
        if sid != sid:  # NaN
            return ""
        try:
            if sid == int(sid):
                return str(int(sid))
        except (OverflowError, ValueError):
            pass
        return str(sid).strip()
    s = str(sid).strip()
    if not s or s.lower() in ("nan", "none", "nat", "<na>"):
        return ""
    # Excel/CSV أحياناً يصدر الرقم كنص "23169.0"
    if len(s) > 2 and s.endswith(".0"):
        head = s[:-2]
        if head.isdigit() or (head.startswith("-") and head[1:].isdigit()):
            return head
    return s


_STUDENT_IMPORT_COL_ALIASES: dict[str, tuple[str, ...]] = {
    "student_id": (
        "student_id",
        "id",
        "رقم",
        "الرقم",
        "الرقم_الدراسي",
        "الرقم الدراسي",
        "رقم_الطالب",
        "رقم الطالب",
    ),
    "student_name": (
        "student_name",
        "name",
        "اسم",
        "اسم_الطالب",
        "اسم الطالب",
        "الاسم",
    ),
}


def _norm_student_import_col(name: str) -> str:
    return str(name or "").strip().lower().replace(" ", "_")


def _prepare_students_import_dataframe(df: "pd.DataFrame") -> "pd.DataFrame":
    """توحيد أسماء أعمدة استيراد الطلبة (إنجليزي/عربي)."""
    out = df.copy()
    out.columns = [_norm_student_import_col(c) for c in out.columns]
    rename: dict[str, str] = {}
    present = set(out.columns)
    for target, options in _STUDENT_IMPORT_COL_ALIASES.items():
        if target in present:
            continue
        for opt in options:
            key = _norm_student_import_col(opt)
            if key in present and key not in rename:
                rename[key] = target
                break
    if rename:
        out = out.rename(columns=rename)
    return out


def _resolve_actor_department_id(conn) -> int | None:
    """استنتاج قسم المستخدم الحالي (users.department_id ثم instructors.department_id)."""
    cur = conn.cursor()
    uname = (session.get("user") or session.get("username") or "").strip()
    if uname:
        try:
            row_u = cur.execute(
                "SELECT department_id FROM users WHERE lower(username)=lower(?) LIMIT 1",
                (uname,),
            ).fetchone()
            if row_u:
                dep = row_u[0] if not hasattr(row_u, "keys") else row_u["department_id"]
                if dep not in (None, ""):
                    return int(dep)
        except Exception:
            pass
    try:
        inst_id = int(session.get("instructor_id") or 0)
    except (TypeError, ValueError):
        inst_id = 0
    if inst_id:
        try:
            row_i = cur.execute(
                "SELECT department_id FROM instructors WHERE id = ? LIMIT 1",
                (inst_id,),
            ).fetchone()
            if row_i:
                dep = row_i[0] if not hasattr(row_i, "keys") else row_i["department_id"]
                if dep not in (None, ""):
                    return int(dep)
        except Exception:
            pass
    return None


def _resolve_student_import_department_binding(conn) -> tuple[int | None, int | None]:
    """قسم/برنامج الربط التلقائي عند استيراد Excel حسب نطاق المنفّذ."""
    return resolve_import_department_binding(conn)


def _bind_imported_students_department(
    conn,
    student_ids: list[str],
    dept_id: int,
    prog_id: int | None,
) -> int:
    """تعيين القسم/البرنامج للطلاب المستوردين دون الكتابة فوق تعيين سابق."""
    if not student_ids:
        return 0
    cols = fetch_table_columns(conn, "students")
    has_pathway = "pathway_stage" in cols
    has_updated = "updated_at" in cols
    placeholders = ",".join("?" for _ in student_ids)
    sets = ["department_id = COALESCE(department_id, ?)"]
    params: list = [int(dept_id)]
    if prog_id is not None:
        if "admission_program_id" in cols:
            sets.append("admission_program_id = COALESCE(admission_program_id, ?)")
            params.append(int(prog_id))
        if "current_program_id" in cols:
            sets.append("current_program_id = COALESCE(current_program_id, ?)")
            params.append(int(prog_id))
    if has_pathway:
        sets.append(
            """pathway_stage = CASE
                WHEN TRIM(COALESCE(track_code, '')) <> '' THEN pathway_stage
                WHEN pathway_stage IS NULL OR TRIM(COALESCE(pathway_stage, '')) = ''
                  THEN 'dept_admitted'
                ELSE pathway_stage
              END"""
        )
    if has_updated:
        sets.append("updated_at = CURRENT_TIMESTAMP")
    params.extend(student_ids)
    cur = conn.cursor()
    cur.execute(
        f"UPDATE students SET {', '.join(sets)} WHERE student_id IN ({placeholders})",
        tuple(params),
    )
    return int(cur.rowcount or 0)


def _get_allowed_student_ids_for_role(conn, user_role: str) -> set:
    """
    تُرجع set بأرقام الطلاب المسموح عرضهم/تصديرهم حسب role الحالي.
    - admin_main / admin: None يعني unrestricted
    - student: set يحتوي على سجله فقط
    - supervisor: طلابه فقط عبر student_supervisor
    - instructor: طلاب مقررات الفصل الحالي عبر schedule + registrations
    """
    role = _normalize_role((user_role or "").strip())
    actor = (session.get("user") or session.get("username") or "").strip()
    if role in ("admin_main", "admin", "system_admin"):
        scope_mode, scope_dep = resolve_users_list_scope(conn, actor)
        if scope_mode == "empty":
            return set()
        if scope_mode == "department" and scope_dep is not None:
            return {normalize_sid(s) for s in student_ids_for_department(conn, int(scope_dep))}
        return None

    if role == "college_dean":
        mode = (session.get(SESSION_ACTIVE_MODE) or "dean").strip().lower()
        if mode in ("instructor", "supervisor"):
            role = "supervisor" if mode == "supervisor" else "instructor"
        else:
            scope_mode, scope_dep = resolve_users_list_scope(
                conn, (session.get("user") or session.get("username") or "").strip()
            )
            if scope_mode == "empty":
                return set()
            if scope_mode == "department" and scope_dep is not None:
                return {normalize_sid(s) for s in student_ids_for_department(conn, int(scope_dep))}
            return None

    if role == "academic_vice_dean":
        mode = (session.get(SESSION_ACTIVE_MODE) or "vice_dean").strip().lower()
        if mode in ("dean", "hod", "head", "department_head"):
            mode = "vice_dean"
        if mode in ("instructor", "supervisor"):
            role = "supervisor" if mode == "supervisor" else "instructor"
        else:
            scope_mode, scope_dep = resolve_users_list_scope(
                conn, (session.get("user") or session.get("username") or "").strip()
            )
            if scope_mode == "empty":
                return set()
            if scope_mode == "department" and scope_dep is not None:
                return {normalize_sid(s) for s in student_ids_for_department(conn, int(scope_dep))}
            return None

    if role == "staff":
        scope_mode, scope_dep = resolve_users_list_scope(
            conn, (session.get("user") or session.get("username") or "").strip()
        )
        if scope_mode == "empty":
            return set()
        if scope_mode == "department" and scope_dep is not None:
            return {normalize_sid(s) for s in student_ids_for_department(conn, int(scope_dep))}
        return None

    # رئيس القسم:
    # - في وضع head: مقيّدة بقسم الحساب (department_id) لحماية العزل بين الأقسام.
    # - في وضع supervisor: مقيّدة بطلاب الإشراف.
    # - في وضع instructor: مقيّدة بطلاب مقرراته في الفصل الحالي.
    if role in ("head_of_department", "head", "hod", "head_of_dept", "department_head", "dept_head"):
        mode = (session.get(SESSION_ACTIVE_MODE) or "head").strip().lower()
        if mode in ("", "head", "hod", "department_head"):
            dept_id = _resolve_actor_department_id(conn)
            if not dept_id:
                # Fail-closed: لا نسمح بعرض عابر للأقسام عندما لا يوجد ربط قسم صالح.
                return set()
            return {normalize_sid(s) for s in student_ids_for_department(conn, int(dept_id))}
        role = "supervisor" if mode == "supervisor" else "instructor"

    cur = conn.cursor()

    if role == "student":
        sid_session = normalize_sid(session.get("student_id") or session.get("user"))
        return {sid_session} if sid_session else set()

    if role == "supervisor" or current_supervisor_effective():
        instructor_id = _session_instructor_id(conn)
        if not instructor_id:
            return set()
        rows = cur.execute(
            "SELECT student_id FROM student_supervisor WHERE instructor_id = ?",
            (instructor_id,),
        ).fetchall()
        return {normalize_sid(r[0]) for r in rows if r and r[0]}

    if role == "instructor":
        instructor_id = _session_instructor_id(conn)
        if not instructor_id:
            return set()
        instr_row = cur.execute(
            "SELECT name FROM instructors WHERE id = ? LIMIT 1",
            (instructor_id,),
        ).fetchone()
        instructor_name = instr_row[0] if instr_row else ""
        if not instructor_name:
            return set()

        term_name, term_year = get_current_term(conn=conn)
        semester_label = f"{(term_name or '').strip()} {(term_year or '').strip()}".strip()
        if not semester_label:
            return set()

        rows = cur.execute(
            """
            SELECT DISTINCT r.student_id
            FROM schedule s
            JOIN registrations r ON r.course_name = s.course_name
            WHERE s.semester = ?
              AND s.instructor = ?
              AND COALESCE(s.course_name,'') <> ''
            """,
            (semester_label, instructor_name),
        ).fetchall()
        return {normalize_sid(r[0]) for r in rows if r and r[0]}

    # أي role غير معروف: نمنع (بدون تسريب)
    return set()


def _students_list_fallback_payload(user_role: str) -> list[dict]:
    """جلب قائمة طلاب مباشرة من DB عند فشل Service Layer — يشمل القسم عند توفره."""
    with get_connection() as conn:
        cur = conn.cursor()
        cols = fetch_table_columns(conn, "students")
        has_status = "enrollment_status" in cols
        has_dept = "department_id" in cols
        has_pathway = "pathway_stage" in cols
        has_track = "track_code" in cols
        if has_dept:
            sel = [
                "s.student_id",
                "COALESCE(s.student_name, '') AS student_name",
            ]
            if has_status:
                sel.append("COALESCE(s.enrollment_status, 'active') AS enrollment_status")
            sel.extend(
                [
                    "s.department_id",
                    "COALESCE(d.name_ar, d.code, '') AS department_name",
                ]
            )
            if has_pathway:
                sel.append("COALESCE(s.pathway_stage, 'dept_admitted') AS pathway_stage")
            if has_track:
                sel.append("COALESCE(s.track_code, '') AS track_code")
            rows = cur.execute(
                f"SELECT {', '.join(sel)} FROM students s "
                "LEFT JOIN departments d ON d.id = s.department_id "
                "ORDER BY s.student_name, s.student_id"
            ).fetchall()
        else:
            rows = cur.execute(
                "SELECT student_id, COALESCE(student_name,'') AS student_name "
                "FROM students ORDER BY student_name, student_id"
            ).fetchall()
        allowed_student_ids = _get_allowed_student_ids_for_role(conn, user_role)

    def _cell(row, idx: int, key: str, default=None):
        if hasattr(row, "keys"):
            try:
                return row[key]
            except (KeyError, IndexError):
                return row[idx] if idx < len(row) else default
        return row[idx] if idx < len(row) else default

    out: list[dict] = []
    for r in rows:
        sid = _cell(r, 0, "student_id", "")
        if allowed_student_ids is not None and normalize_sid(sid) not in allowed_student_ids:
            continue
        item: dict = {
            "student_id": sid,
            "student_name": (_cell(r, 1, "student_name", "") or ""),
        }
        if has_dept:
            idx = 2
            if has_status:
                item["enrollment_status"] = (_cell(r, idx, "enrollment_status", "active") or "active")
                idx += 1
            raw_dep = _cell(r, idx, "department_id")
            try:
                item["department_id"] = int(raw_dep) if raw_dep not in (None, "") else None
            except (TypeError, ValueError):
                item["department_id"] = None
            item["department_name"] = (_cell(r, idx + 1, "department_name", "") or "")
            idx += 2
            if has_pathway:
                item["pathway_stage"] = (_cell(r, idx, "pathway_stage", "dept_admitted") or "dept_admitted")
                idx += 1
            if has_track:
                item["track_code"] = (_cell(r, idx, "track_code", "") or "")
        out.append(item)
    enrollment_status = (request.args.get("enrollment_status") or "").strip().lower()
    include_inactive = request.args.get("include_inactive", "").lower() in ("1", "true", "yes")
    active_only = request.args.get("active_only", "").lower() in ("1", "true", "yes")
    allowed_es = {"active", "withdrawn", "suspended", "graduated"}
    if enrollment_status in allowed_es:
        out = [s for s in out if (s.get("enrollment_status") or "active") == enrollment_status]
    elif not include_inactive or active_only:
        out = [s for s in out if (s.get("enrollment_status") or "active") == "active"]
    return out


# -----------------------------
# CRUD أساسي للطلاب
# -----------------------------
@students_bp.route("/list")
@login_required
def list_students():
    """جلب قائمة الطلاب. افتراضي: مسجّلون فقط. include_inactive=1 لكل الحالات."""
    try:
        from backend.core.cache_setup import list_cache_key, safe_cache_get, safe_cache_set
        from backend.core.exceptions import AppException

        _hit = safe_cache_get(list_cache_key("students"))
        if _hit is not None:
            return _hit

        user_role = session.get("user_role")
        with get_connection() as conn:
            allowed_student_ids = _get_allowed_student_ids_for_role(conn, user_role)

        if allowed_student_ids is not None and not allowed_student_ids:
            return jsonify([])

        students = students_filtered_from_request(request)
        if allowed_student_ids is not None:
            students = [s for s in students if normalize_sid(s.get("student_id")) in allowed_student_ids]
        role_n = _normalize_role((user_role or "").strip())
        scope_dep = get_admin_department_scope_id()
        if scope_dep is not None and role_n in ("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean"):
            program_ids_for_scope = set()
            with get_connection() as conn:
                cur = conn.cursor()
                for r in cur.execute(
                    "SELECT id FROM programs WHERE department_id = ?", (scope_dep,)
                ).fetchall() or []:
                    if not r:
                        continue
                    try:
                        pid = r["id"] if hasattr(r, "keys") else r[0]
                        if pid not in (None, ""):
                            program_ids_for_scope.add(int(pid))
                    except (TypeError, ValueError, KeyError, IndexError):
                        pass

            def _admin_scope_student_row(s):
                raw = s.get("department_id")
                if raw not in (None, ""):
                    try:
                        if int(raw) == int(scope_dep):
                            return True
                    except (TypeError, ValueError):
                        pass
                if program_ids_for_scope:
                    for key in ("current_program_id", "admission_program_id"):
                        p = s.get(key)
                        if p in (None, ""):
                            continue
                        try:
                            if int(p) in program_ids_for_scope:
                                return True
                        except (TypeError, ValueError):
                            pass
                return False

            students = [s for s in students if _admin_scope_student_row(s)]
        dept_labels: dict[int, str] = {}
        with get_connection() as conn:
            cur = conn.cursor()
            for r in cur.execute(
                "SELECT id, COALESCE(name_ar, code, '') AS dept_label FROM departments"
            ).fetchall() or []:
                try:
                    did = int(r["id"] if hasattr(r, "keys") else r[0])
                    label = str(r["dept_label"] if hasattr(r, "keys") else r[1] or "")
                    dept_labels[did] = label
                except (TypeError, ValueError, KeyError, IndexError):
                    continue
        # تحويل إلى كائنات Student للتوافق مع الكود القديم مع إضافة حالة القيد كحقول إضافية
        students_objects = []
        for s in students:
            obj = Student(s["student_id"], s["student_name"])
            # إرفاق حالة القيد وحقولها كخصائص إضافية
            setattr(obj, "enrollment_status", s.get("enrollment_status", "active"))
            setattr(obj, "status_changed_at", s.get("status_changed_at"))
            setattr(obj, "status_reason", s.get("status_reason", ""))
            setattr(obj, "status_changed_term", s.get("status_changed_term", ""))
            setattr(obj, "status_changed_year", s.get("status_changed_year", ""))
            setattr(obj, "graduation_plan", s.get("graduation_plan", ""))
            setattr(obj, "join_term", s.get("join_term", ""))
            setattr(obj, "join_year", s.get("join_year", ""))
            setattr(obj, "pathway_stage", s.get("pathway_stage", "dept_admitted"))
            setattr(obj, "track_code", s.get("track_code", ""))
            raw_dep = s.get("department_id")
            dep_id = None
            if raw_dep not in (None, ""):
                try:
                    dep_id = int(raw_dep)
                except (TypeError, ValueError):
                    dep_id = None
            setattr(obj, "department_id", dep_id)
            setattr(obj, "department_name", dept_labels.get(dep_id, "") if dep_id is not None else "")
            students_objects.append(obj)
        resp = jsonify([s.__dict__ for s in students_objects])
        safe_cache_set(list_cache_key("students"), resp)
        return resp
    except AppException as _list_app_exc:
        import logging as _logging

        _logging.getLogger(__name__).warning(
            "list_students AppException fallback: %s", _list_app_exc, exc_info=True
        )
        return jsonify(_students_list_fallback_payload(session.get("user_role")))
    except Exception as e:
        import logging as _logging

        _logging.getLogger(__name__).warning(
            "list_students Exception fallback: %s", e, exc_info=True
        )
        return jsonify(_students_list_fallback_payload(session.get("user_role")))


@students_bp.route("/graduates")
@login_required
def list_graduates():
    """قائمة الخريجين: الاسم، الرقم الدراسي، الهاتف، سنة التخرج، المعدل التراكمي."""
    try:
        from backend.services.grades import _load_transcript_data
        with get_connection() as conn:
            allowed = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
            cur = conn.cursor()
            cols = fetch_table_columns(conn, "students")
            has_status = "enrollment_status" in cols
            has_phone = "phone" in cols
            if not has_status:
                return jsonify([])
            sel = "student_id, student_name, status_changed_at"
            if has_phone:
                sel += ", phone"
            rows = cur.execute(f"""
                SELECT {sel}
                FROM students
                WHERE COALESCE(enrollment_status, 'active') = 'graduated'
                ORDER BY status_changed_at DESC, student_name, student_id
            """).fetchall()
        result = []
        for raw in rows:
            r = dict(raw) if hasattr(raw, "keys") else {
                "student_id": raw[0],
                "student_name": raw[1] if len(raw) > 1 else "",
                "status_changed_at": raw[2] if len(raw) > 2 else None,
                "phone": raw[3] if has_phone and len(raw) > 3 else "",
            }
            sid = r.get("student_id")
            if allowed is not None and sid not in allowed:
                continue
            try:
                tr = _load_transcript_data(sid)
                gpa = tr.get("cumulative_gpa")
            except Exception:
                gpa = None
            year = None
            if r.get("status_changed_at"):
                try:
                    from datetime import datetime
                    dt = datetime.fromisoformat(str(r["status_changed_at"]).replace("Z", "+00:00"))
                    year = dt.year
                except Exception:
                    pass
            result.append({
                "student_id": sid,
                "student_name": r.get("student_name") or "",
                "phone": (r.get("phone") or "") if has_phone else "",
                "graduation_year": year,
                "cumulative_gpa": gpa,
            })
        return jsonify(result)
    except Exception as e:
        from backend.core.exceptions import DatabaseError
        raise DatabaseError(f"فشل جلب قائمة الخريجين: {str(e)}")


@students_bp.route("/add", methods=["POST"])
@login_required
def add_student():
    """إضافة طالب جديد - يستخدم Service Layer"""
    try:
        blocked = _forbid_student_mutation_if_needed()
        if blocked is not None:
            return blocked
        from backend.core.services import StudentService
        from backend.core.exceptions import AppException
        
        data = request.get_json(force=True) or {}
        sid = data.get("student_id")
        name = data.get("student_name", "") or ""
        graduation_plan = (data.get("graduation_plan") or "").strip()
        join_term = (data.get("join_term") or "").strip()
        join_year = (data.get("join_year") or "").strip()
        
        result = StudentService.add_student(
            sid, name,
            graduation_plan=graduation_plan,
            join_term=join_term,
            join_year=join_year,
        )
        # ربط القسم تلقائياً لنطاق المنفّذ (رئيس قسم / نطاق أدمن مفعّل)
        # بنفس منطق استيراد Excel — دون الكتابة فوق قسم موجود
        bound_sid = (result or {}).get("student_id") or normalize_sid(sid)
        if bound_sid:
            with get_connection() as conn:
                dept_id, prog_id = _resolve_student_import_department_binding(conn)
                if dept_id is not None:
                    _bind_imported_students_department(conn, [bound_sid], dept_id, prog_id)
                    conn.commit()
                    result = dict(result or {})
                    result["department_id"] = int(dept_id)
                # نظام الوحدات التراثي 150/155 لـ MECH فقط — امسح القيمة لغير الميكانيكا
                from backend.core.graduation_targets import (
                    build_graduation_plan_options,
                    is_legacy_unit_system_code,
                )
                opts = build_graduation_plan_options(
                    conn,
                    student_id=bound_sid,
                    actor_username=(session.get("user") or session.get("username") or "").strip() or None,
                )
                plan_in = (graduation_plan or "").strip()
                if not opts.get("legacy_unit_system", {}).get("applicable"):
                    if is_legacy_unit_system_code(plan_in) or plan_in:
                        cur = conn.cursor()
                        cur.execute(
                            "UPDATE students SET graduation_plan = '' WHERE student_id = ?",
                            (bound_sid,),
                        )
                        conn.commit()
                        result = dict(result or {})
                        result["graduation_plan"] = ""
                elif plan_in and not is_legacy_unit_system_code(plan_in):
                    cur = conn.cursor()
                    cur.execute(
                        "UPDATE students SET graduation_plan = '' WHERE student_id = ?",
                        (bound_sid,),
                    )
                    conn.commit()
                    result = dict(result or {})
                    result["graduation_plan"] = ""
                result = dict(result or {})
                result["graduation_target_units"] = opts.get("graduation_target_units")
                result["graduation_plan_label"] = opts.get("label_ar")
            _invalidate_students_list_cache()
        return jsonify(result), 200
    except AppException:
        # يتم التعامل مع AppException تلقائياً من خلال error handlers
        raise
    except Exception as e:
        from backend.core.exceptions import DatabaseError
        raise DatabaseError(f"فشل إضافة الطالب: {str(e)}")


@students_bp.route("/update_status", methods=["POST"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def update_student_status():
    """تحديث حالة قيد الطالب (مسجَّل، سحب الملف، موقوف قيده، خريج) عبر Service Layer"""
    try:
        blocked = _forbid_student_mutation_if_needed()
        if blocked is not None:
            return blocked
        from backend.core.services import StudentService
        from backend.core.exceptions import AppException

        data = request.get_json(force=True) or {}
        sid = data.get("student_id")
        status = data.get("enrollment_status") or data.get("status")
        changed_at = data.get("status_changed_at") or data.get("changed_at")
        reason = data.get("status_reason") or data.get("reason", "")
        phone = data.get("phone") or ""
        status_changed_term = (data.get("status_changed_term") or data.get("action_term") or "").strip()
        status_changed_year = (data.get("status_changed_year") or data.get("action_year") or "").strip()

        result = StudentService.update_enrollment_status(
            student_id=sid,
            status=status,
            changed_at=changed_at,
            reason=reason or "",
            phone=phone,
            status_changed_term=status_changed_term,
            status_changed_year=status_changed_year,
        )
        return jsonify(result), 200
    except AppException:
        raise
    except Exception as e:
        from backend.core.exceptions import DatabaseError
        raise DatabaseError(f"فشل تحديث حالة قيد الطالب: {str(e)}")


@students_bp.route("/department/options", methods=["GET"])
@login_required
def student_department_options():
    """قائمة الأقسام النشطة (فلترة القائمة أو نقل/تحديد قسم الطالب)."""
    with get_connection() as conn:
        cur = conn.cursor()
        rows = cur.execute(
            """
            SELECT id, COALESCE(code, '') AS code, COALESCE(name_ar, name_en, code, '') AS label
            FROM departments
            WHERE COALESCE(is_active, 1) = 1
            ORDER BY COALESCE(name_ar, code, '')
            """
        ).fetchall()
    items = []
    for r in rows or []:
        items.append(
            {
                "id": int(r[0] if not hasattr(r, "keys") else r["id"]),
                "code": (r[1] if not hasattr(r, "keys") else r["code"]) or "",
                "label": (r[2] if not hasattr(r, "keys") else r["label"]) or "",
            }
        )
    return jsonify({"status": "ok", "items": items}), 200


@students_bp.route("/graduation_plan/options", methods=["GET"])
@login_required
def graduation_plan_options():
    """هدف تخرج القسم + خيارات نظام الوحدات التراثي (150/155 لـ MECH فقط)."""
    from backend.core.graduation_targets import build_graduation_plan_options

    student_id = (request.args.get("student_id") or "").strip()
    dept_raw = (request.args.get("department_id") or "").strip()
    dept_id = None
    if dept_raw:
        try:
            dept_id = int(dept_raw)
        except (TypeError, ValueError):
            return jsonify({"status": "error", "message": "department_id غير صالح"}), 400
    actor = (session.get("user") or session.get("username") or "").strip()
    with get_connection() as conn:
        scope_dep = resolve_effective_department_scope_id(conn, actor or None)
        if scope_dep is not None:
            # رئيس قسم / نطاق أدمن مفعّل: لا يُقبل department_id أجنبي
            if dept_id is not None and int(dept_id) != int(scope_dep):
                return jsonify({"status": "error", "message": "FORBIDDEN_DEPARTMENT_SCOPE"}), 403
            dept_id = int(scope_dep)
        if student_id:
            try:
                assert_student_in_actor_scope(conn, student_id, actor or None)
            except ValueError as exc:
                return jsonify({"status": "error", "message": str(exc)}), 403
        payload = build_graduation_plan_options(
            conn,
            student_id=student_id or None,
            department_id=dept_id,
            actor_username=actor or None,
        )
    payload["status"] = "ok"
    return jsonify(payload), 200


@students_bp.route("/department/transfer", methods=["POST"])
@login_required
def transfer_student_department():
    """تحديد أو نقل قسم الطالب — للمسؤول الرئيسي والعميد والوكيل فقط."""
    if not _can_transfer_student_department():
        return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
    data = request.get_json(force=True) or {}
    sid = normalize_sid(data.get("student_id"))
    dept_raw = data.get("department_id")
    if not sid:
        return jsonify({"status": "error", "message": "student_id مطلوب"}), 400
    try:
        dept_id = int(dept_raw)
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "department_id مطلوب"}), 400

    actor = (session.get("user") or session.get("username") or "").strip()
    try:
        with get_connection() as conn:
            allowed = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
            if allowed is not None and sid not in allowed:
                return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
            result = _apply_student_department_transfer(
                conn,
                student_id=sid,
                department_id=dept_id,
                actor=actor,
            )
            conn.commit()
        _invalidate_students_list_cache()
        return jsonify({"status": "ok", **result}), 200
    except Exception as exc:
        from backend.core.exceptions import AppException, ValidationError, NotFoundError

        if isinstance(exc, (ValidationError, NotFoundError, AppException)):
            raise
        from backend.core.exceptions import DatabaseError

        raise DatabaseError(f"فشل نقل قسم الطالب: {str(exc)}")


@students_bp.route("/student_id/rename", methods=["POST"])
@login_required
def rename_student_id():
    """تصحيح الرقم الدراسي — للمسؤول الرئيسي والعميد والوكيل في وضع القيادة."""
    if not _can_rename_student_id():
        return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
    data = request.get_json(force=True) or {}
    old_sid = normalize_sid(data.get("old_student_id") or data.get("student_id"))
    new_sid = normalize_sid(data.get("new_student_id"))
    if not old_sid or not new_sid:
        return jsonify({"status": "error", "message": "الرقم الحالي والجديد مطلوبان"}), 400

    actor = (session.get("user") or session.get("username") or "").strip()
    try:
        with get_connection() as conn:
            allowed = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
            if allowed is not None and old_sid not in allowed:
                return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
            result = _apply_student_id_rename(
                conn,
                old_student_id=old_sid,
                new_student_id=new_sid,
                actor=actor,
            )
            conn.commit()
        _invalidate_students_list_cache()
        return jsonify({"status": "ok", **result}), 200
    except Exception as exc:
        from backend.core.exceptions import AppException, ConflictError, NotFoundError, ValidationError

        if isinstance(exc, (ValidationError, NotFoundError, ConflictError, AppException)):
            raise
        from backend.core.exceptions import DatabaseError

        raise DatabaseError(f"فشل تصحيح الرقم الدراسي: {str(exc)}")


@students_bp.route("/pathway_stage/update", methods=["POST"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def update_student_pathway_stage():
    """تحديث مرحلة مسار الطالب (داخل القسم / ما قبل الشعبة / متخصص …)."""
    blocked = _forbid_student_mutation_if_needed()
    if blocked is not None:
        return blocked
    from backend.core.academic_pathway import (
        PATHWAY_STAGE_LABELS,
        normalize_pathway_stage,
    )

    data = request.get_json(force=True) or {}
    sid = normalize_sid(data.get("student_id"))
    if not sid:
        return jsonify({"status": "error", "message": "student_id مطلوب"}), 400
    stage = normalize_pathway_stage(data.get("pathway_stage"))
    track_code = (data.get("track_code") or "").strip().upper() or None
    if track_code == "":
        track_code = None

    with get_connection() as conn:
        cur = conn.cursor()
        allowed_student_ids = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
        if allowed_student_ids is not None and sid not in allowed_student_ids:
            return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
        from backend.database.database import fetch_table_columns

        cols = fetch_table_columns(conn, "students")
        if "pathway_stage" not in cols:
            return jsonify({"status": "error", "message": "عمود pathway_stage غير متوفر"}), 400
        old = cur.execute(
            """
            SELECT COALESCE(pathway_stage, ''), COALESCE(track_code, '')
            FROM students WHERE student_id = ? LIMIT 1
            """,
            (sid,),
        ).fetchone()
        if not old:
            return jsonify({"status": "error", "message": "الطالب غير موجود"}), 404
        old_stage = str(old[0] or "").strip()
        old_track = str(old[1] or "").strip()
        if stage == "specialized" and not track_code and not (old_track or "").strip():
            return (
                jsonify(
                    {
                        "status": "error",
                        "message": "أدخل رمز الشعبة (track_code) عند اختيار «متخصص»",
                    }
                ),
                400,
            )
        if stage == "specialized":
            tc = track_code or (old_track or "").strip() or None
            cur.execute(
                """
                UPDATE students SET pathway_stage = ?, track_code = ?
                WHERE student_id = ?
                """,
                (stage, tc, sid),
            )
        else:
            cur.execute(
                """
                UPDATE students SET pathway_stage = ?, track_code = NULL
                WHERE student_id = ?
                """,
                (stage, sid),
            )
            track_code = None
        conn.commit()
    try:
        log_activity(
            action="student_pathway_stage_update",
            actor=(session.get("user") or session.get("username") or "").strip(),
            details=(
                f"student_id={sid}; old={old_stage}; new={stage}; "
                f"track={track_code or old_track or ''}"
            ),
        )
    except Exception:
        pass
    return jsonify(
        {
            "status": "ok",
            "student_id": sid,
            "pathway_stage": stage,
            "pathway_stage_label": PATHWAY_STAGE_LABELS.get(stage, stage),
            "track_code": track_code or old_track or "",
        }
    ), 200


@students_bp.route("/pathway_progress", methods=["GET"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department", "supervisor")
def student_pathway_progress():
    """حاسبة منجز/متبقي حسب نطاق المتطلب (المرحلة ج)."""
    from backend.core.pathway_progress import compute_pathway_progress

    sid = normalize_sid(request.args.get("student_id"))
    if not sid:
        return jsonify({"status": "error", "message": "student_id مطلوب"}), 400
    with get_connection() as conn:
        cur = conn.cursor()
        allowed = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
        if allowed is not None and sid not in allowed:
            return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
        result = compute_pathway_progress(cur, sid)
    if result.get("status") == "error":
        return jsonify(result), 404
    return jsonify(result), 200


@students_bp.route("/pathway_progress/export", methods=["GET"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department", "supervisor")
def student_pathway_progress_export():
    from backend.core.pathway_export import frames_for_pathway_progress_export
    from backend.core.pathway_progress import compute_pathway_progress

    sid = normalize_sid(request.args.get("student_id"))
    if not sid:
        return jsonify({"status": "error", "message": "student_id مطلوب"}), 400
    with get_connection() as conn:
        cur = conn.cursor()
        allowed = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
        if allowed is not None and sid not in allowed:
            return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
        result = compute_pathway_progress(cur, sid)
    if result.get("status") == "error":
        return jsonify(result), 404
    from backend.services.utilities import excel_response_from_frames

    frames = frames_for_pathway_progress_export(result)
    return excel_response_from_frames(frames, filename_prefix=f"pathway_{sid}")


@students_bp.route("/pathway_progress/bulk_export", methods=["GET"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department", "supervisor")
def student_pathway_progress_bulk_export():
    """ملخص مسار لعدة طلاب (حسب فلاتر القائمة، حد 150)."""
    import pandas as pd

    from backend.core.pathway_progress import compute_pathway_progress
    from backend.services.utilities import excel_response_from_df

    user_role = session.get("user_role")
    with get_connection() as conn:
        allowed = _get_allowed_student_ids_for_role(conn, user_role)
    students = students_filtered_from_request(request)
    if allowed is not None:
        students = [s for s in students if normalize_sid(s.get("student_id")) in allowed]
    students = students[:150]
    rows_out = []
    with get_connection() as conn:
        cur = conn.cursor()
        for s in students:
            sid = normalize_sid(s.get("student_id"))
            if not sid:
                continue
            data = compute_pathway_progress(cur, sid)
            if data.get("status") != "ok":
                continue
            t = data.get("totals") or {}
            rows_out.append(
                {
                    "الرقم الدراسي": sid,
                    "الاسم": data.get("student_name") or s.get("student_name"),
                    "سنة الالتحاق": (s.get("join_year") or "").strip(),
                    "مرحلة المسار": data.get("pathway_stage"),
                    "الشعبة": data.get("track_code"),
                    "وضع التشغيل": data.get("operating_mode"),
                    "منجز الخطة": t.get("plan_completed_units"),
                    "متبقي التخرج": t.get("graduation_remaining"),
                    "اتجاه عام منجز": t.get("college_general_completed"),
                }
            )
    df = pd.DataFrame(rows_out) if rows_out else pd.DataFrame()
    return excel_response_from_df(df, filename_prefix="pathway_bulk")


@students_bp.route("/pathway_stages/meta", methods=["GET"])
@login_required
def pathway_stages_meta():
    from backend.core.academic_pathway import PATHWAY_STAGE_LABELS, PATHWAY_STAGES

    return jsonify(
        {
            "status": "ok",
            "items": [
                {"value": k, "label": PATHWAY_STAGE_LABELS.get(k, k)}
                for k in PATHWAY_STAGES
            ],
        }
    ), 200


@students_bp.route("/specialization/update", methods=["POST"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def update_student_specialization():
    """
    Sprint C:
    تحديث برنامج/مسار الطالب بعد التخصص (current_program_id, track_code, specialized_at_term)
    مع تسجيل تدقيق في activity_log.
    """
    blocked = _forbid_student_mutation_if_needed()
    if blocked is not None:
        return blocked
    data = request.get_json(force=True) or {}
    sid = normalize_sid(data.get("student_id"))
    if not sid:
        return jsonify({"status": "error", "message": "student_id مطلوب"}), 400

    prog_id_raw = data.get("current_program_id")
    if prog_id_raw in (None, ""):
        prog_id = None
    else:
        try:
            prog_id = int(prog_id_raw)
        except (TypeError, ValueError):
            return jsonify({"status": "error", "message": "current_program_id غير صالح"}), 400

    track_code = (data.get("track_code") or "").strip()
    specialized_at_term = (data.get("specialized_at_term") or "").strip()

    with get_connection() as conn:
        cur = conn.cursor()
        allowed_student_ids = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
        if allowed_student_ids is not None and sid not in allowed_student_ids:
            return jsonify({"status": "error", "message": "FORBIDDEN"}), 403

        old_row = cur.execute(
            """
            SELECT student_id, COALESCE(student_name,''), current_program_id, COALESCE(track_code,''), COALESCE(specialized_at_term,'')
            FROM students
            WHERE student_id = ?
            LIMIT 1
            """,
            (sid,),
        ).fetchone()
        if not old_row:
            return jsonify({"status": "error", "message": "الطالب غير موجود"}), 404

        if prog_id is not None:
            p_exists = cur.execute(
                "SELECT 1 FROM programs WHERE id = ? LIMIT 1",
                (prog_id,),
            ).fetchone()
            if not p_exists:
                return jsonify({"status": "error", "message": "البرنامج المطلوب غير موجود"}), 400

        cur.execute(
            """
            UPDATE students
            SET current_program_id = ?,
                track_code = ?,
                specialized_at_term = ?
            WHERE student_id = ?
            """,
            (prog_id, track_code, specialized_at_term, sid),
        )
        conn.commit()

        actor = (session.get("user") or session.get("username") or "").strip()
        try:
            log_activity(
                action="student_specialization_update",
                actor=actor,
                details=(
                    f"student_id={sid}; "
                    f"old_program_id={old_row[2] if old_row else None}; new_program_id={prog_id}; "
                    f"old_track={old_row[3] if old_row else ''}; new_track={track_code}; "
                    f"old_specialized_at={old_row[4] if old_row else ''}; new_specialized_at={specialized_at_term}"
                ),
            )
        except Exception:
            pass

    return jsonify(
        {
            "status": "ok",
            "student_id": sid,
            "current_program_id": prog_id,
            "track_code": track_code,
            "specialized_at_term": specialized_at_term,
        }
    ), 200


@students_bp.route("/specialization/summary", methods=["GET"])
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def specialization_summary():
    """
    Sprint C: لوحة تجميعية سريعة للتخصص/المسارات داخل القسم.
    """
    with get_connection() as conn:
        cur = conn.cursor()
        allowed_student_ids = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
        params = []
        where_parts = []
        if allowed_student_ids is not None:
            if not allowed_student_ids:
                return jsonify({"status": "ok", "totals": {"students": 0}, "by_program_track": []}), 200
            where_parts.append(
                f"s.student_id IN ({','.join('?' for _ in allowed_student_ids)})"
            )
            params.extend(list(allowed_student_ids))
        where_sql = (" WHERE " + " AND ".join(where_parts)) if where_parts else ""

        rows = cur.execute(
            f"""
            SELECT
              COALESCE(d.code, '') AS department_code,
              COALESCE(p.code, '') AS program_code,
              COALESCE(p.name_ar, '') AS program_name_ar,
              COALESCE(s.track_code, '') AS track_code,
              COUNT(*) AS students_count
            FROM students s
            LEFT JOIN programs p ON p.id = s.current_program_id
            LEFT JOIN departments d ON d.id = s.department_id
            {where_sql}
            GROUP BY COALESCE(d.code, ''), COALESCE(p.code, ''), COALESCE(p.name_ar, ''), COALESCE(s.track_code, '')
            ORDER BY department_code, program_code, track_code
            """,
            tuple(params),
        ).fetchall()
        out = []
        total = 0
        specialized = 0
        for r in rows:
            c = int(r[4] or 0)
            total += c
            if (r[1] or "").strip():
                specialized += c
            out.append(
                {
                    "department_code": r[0] or "",
                    "program_code": r[1] or "",
                    "program_name_ar": r[2] or "",
                    "track_code": r[3] or "",
                    "students_count": c,
                }
            )

    return jsonify(
        {
            "status": "ok",
            "totals": {
                "students": total,
                "specialized_students": specialized,
                "unspecialized_students": max(0, total - specialized),
            },
            "by_program_track": out,
        }
    ), 200


@students_bp.route("/delete", methods=["POST"])
@login_required
def delete_student():
    """حذف طالب - يستخدم Service Layer"""
    try:
        blocked = _forbid_student_mutation_if_needed()
        if blocked is not None:
            return blocked
        from backend.core.services import StudentService
        from backend.core.exceptions import AppException
        
        data = request.get_json(force=True) or {}
        sid = data.get("student_id")
        
        result = StudentService.delete_student(sid)
        # حذف البيانات المرتبطة (للتوافق مع الكود القديم)
        try:
            with get_connection() as conn:
                cur = conn.cursor()
                cur.execute("DELETE FROM registrations WHERE student_id = ?", (sid,))
                cur.execute("DELETE FROM grades WHERE student_id = ?", (sid,))
                cur.execute("DELETE FROM grade_audit WHERE student_id = ?", (sid,))
                conn.commit()
        except Exception:
            pass  # تجاهل الأخطاء في الحذف المرتبط
        
        return jsonify(result), 200
    except AppException:
        # يتم التعامل مع AppException تلقائياً من خلال error handlers
        raise
    except Exception as e:
        from backend.core.exceptions import DatabaseError
        raise DatabaseError(f"فشل حذف الطالب: {str(e)}")

# -----------------------------
# التسجيلات
# -----------------------------

def _registrations_has_teaching_group_column(conn) -> bool:
    try:
        cols = {c.lower() for c in fetch_table_columns(conn, "registrations")}
        return "teaching_group_id" in cols
    except Exception:
        return False


def _normalize_registration_items(data: dict) -> list[dict]:
    """[{course_name, teaching_group_id?}] من registrations أو registration_items."""
    items_raw = data.get("registration_items")
    if isinstance(items_raw, list) and items_raw:
        out: list[dict] = []
        for it in items_raw:
            if isinstance(it, dict):
                cn = (it.get("course_name") or "").strip()
                if not cn:
                    continue
                tg = it.get("teaching_group_id")
                out.append({
                    "course_name": cn,
                    "teaching_group_id": int(tg) if tg not in (None, "", 0) else None,
                })
            elif isinstance(it, str) and it.strip():
                out.append({"course_name": it.strip(), "teaching_group_id": None})
        return out
    courses = data.get("courses")
    if courses is None:
        courses = data.get("registrations", [])
    if not isinstance(courses, list):
        return []
    tg_map = data.get("teaching_groups") or data.get("registration_groups") or {}
    out = []
    seen: set[str] = set()
    for c in courses:
        if isinstance(c, dict):
            cn = (c.get("course_name") or "").strip()
            tg = c.get("teaching_group_id")
        else:
            cn = (c or "").strip()
            tg = tg_map.get(cn) or tg_map.get(c)
        if not cn or cn in seen:
            continue
        seen.add(cn)
        out.append({
            "course_name": cn,
            "teaching_group_id": int(tg) if tg not in (None, "", 0) else None,
        })
    return out


def _resolve_registration_teaching_groups(
    conn,
    *,
    student_id: str,
    items: list[dict],
    semester: str,
) -> list[dict]:
    resolved: list[dict] = []
    for item in items:
        cname = item["course_name"]
        tg_in = item.get("teaching_group_id")
        try:
            gid = tg_svc.resolve_teaching_group_for_registration(
                conn,
                student_id=student_id,
                course_name=cname,
                semester=semester,
                teaching_group_id=tg_in,
                require_explicit_for_split=True,
            )
        except ValueError as e:
            raise ValueError(str(e)) from e
        resolved.append({**item, "teaching_group_id": gid})
    return resolved


def _insert_registrations_rows(
    cur,
    conn,
    *,
    student_id: str,
    items: list[dict],
    course_pc_map: dict[str, int] | None = None,
    semester: str = "",
) -> None:
    has_tg = _registrations_has_teaching_group_column(conn)
    has_sem = False
    try:
        from backend.services.term_basket import registrations_has_semester

        has_sem = registrations_has_semester(conn)
    except Exception:
        has_sem = False
    label = (semester or "").strip()
    if has_sem and not label:
        try:
            from backend.services.term_basket import current_ops_label

            label = current_ops_label(conn)
        except Exception:
            label = ""
    pc_map = course_pc_map or {}
    for item in items:
        cname = item["course_name"]
        pcid = pc_map.get(cname)
        gid = item.get("teaching_group_id")
        if has_tg and has_sem:
            cur.execute(
                """
                INSERT INTO registrations (student_id, course_name, program_course_id, teaching_group_id, semester)
                VALUES (?, ?, ?, ?, ?)
                """,
                (student_id, cname, pcid, gid, label),
            )
        elif has_tg:
            cur.execute(
                """
                INSERT INTO registrations (student_id, course_name, program_course_id, teaching_group_id)
                VALUES (?, ?, ?, ?)
                """,
                (student_id, cname, pcid, gid),
            )
        elif has_sem and pcid is not None:
            cur.execute(
                "INSERT INTO registrations (student_id, course_name, program_course_id, semester) VALUES (?,?,?,?)",
                (student_id, cname, pcid, label),
            )
        elif has_sem:
            cur.execute(
                "INSERT INTO registrations (student_id, course_name, semester) VALUES (?,?,?)",
                (student_id, cname, label),
            )
        elif pcid is not None:
            cur.execute(
                "INSERT INTO registrations (student_id, course_name, program_course_id) VALUES (?,?,?)",
                (student_id, cname, pcid),
            )
        else:
            cur.execute(
                "INSERT INTO registrations (student_id, course_name) VALUES (?,?)",
                (student_id, cname),
            )
        try:
            from backend.services.term_basket import stamp_registration_semester

            stamp_registration_semester(cur, conn, student_id, cname, label)
        except Exception:
            pass


@students_bp.route("/teaching_group_options")
@login_required
def student_teaching_group_options():
    """خيارات مجموعات التدريس لمقرر/طالب (واجهة التسجيل)."""
    student_id = normalize_sid(request.args.get("student_id"))
    course_name = (request.args.get("course_name") or "").strip()
    if not student_id or not course_name:
        return jsonify({"status": "error", "message": "student_id و course_name مطلوبان"}), 400
    with get_connection() as conn:
        tname, tyear = get_current_term(conn=conn)
        sem = f"{(tname or '').strip()} {(tyear or '').strip()}".strip()
        opts = tg_svc.list_registration_group_options(
            conn, course_name=course_name, semester=sem, student_id=student_id
        )
    return jsonify({
        "status": "ok",
        "options": opts,
        "needs_choice": len(opts) > 1,
    })


def _registration_write_blocked(student_id: str | None = None):
    """423 موحّد قبل كتابة سلة التسجيلات."""
    from backend.services.term_closure import TermClosedError
    from backend.services.term_engine import (
        OP_REGISTRATION_WRITE,
        TermOperationError,
        assert_term_operation_for_request,
        http_term_blocked,
    )

    try:
        with get_connection() as conn:
            actor = (session.get("user") or session.get("username") or "").strip()
            assert_term_operation_for_request(
                conn,
                operation=OP_REGISTRATION_WRITE,
                actor=actor,
                student_id=student_id,
            )
    except (TermClosedError, TermOperationError) as exc:
        return http_term_blocked(exc)
    return None


@students_bp.route("/save_registrations", methods=["POST"])
@rate_limit(max_requests=60, window_seconds=60, enabled=_RL_PROD, per_user=True)
@role_required(
    "admin",
    "admin_main",
    "system_admin",
    "college_dean",
    "academic_vice_dean",
    "head_of_department",
    "supervisor",
)
def save_registrations():
    from backend.core.auth import current_supervisor_effective
    from backend.core.capability_gates import capability_forbidden, session_has_capability

    data = request.get_json(force=True) or {}
    sid = normalize_sid(data.get("student_id"))
    override_reason = (data.get("override_reason") or "").strip()
    prereq_override = bool(data.get("prereq_override"))
    prereq_override_reason = (data.get("prereq_override_reason") or "").strip()
    role = _normalize_role((session.get("user_role") or "").strip())
    is_sup = current_supervisor_effective()
    # المشرف يعدّل تسجيلات طلبته؛ غيره يحتاج can_manage_registrations_edit
    if not is_sup and not session_has_capability("can_manage_registrations_edit"):
        return capability_forbidden("تعديل التسجيلات الفعلية غير مسموح لهذا الدور")
    # المشرف (ومكافئوه) يتجاوز المتطلبات/الوحدات بسبب إلزامي — مثل رئيس القسم لنطاقه
    can_override_prereq = role in (
        "admin",
        "admin_main",
        "system_admin",
        "college_dean",
        "academic_vice_dean",
        "head_of_department",
        "supervisor",
    ) or is_sup
    can_override_units = can_override_prereq
    # توافق خلفي: بعض نسخ الواجهة القديمة لا ترسل مفاتيح prereq_override* وتكتفي بسبب عام.
    # في هذه الحالة، إذا كان الدور مخوّلاً، نستخدم override_reason كتجاوز متطلبات.
    if can_override_prereq and not prereq_override_reason and override_reason:
        prereq_override_reason = override_reason
    if can_override_prereq and prereq_override_reason and not prereq_override:
        prereq_override = True
    sig = data.get("signature") or {}
    student_signed = bool(sig.get("student_signed")) if isinstance(sig, dict) else bool(data.get("student_signed"))
    signed_at = (sig.get("signed_at") if isinstance(sig, dict) else data.get("signed_at")) or ""
    signature_note = (sig.get("signature_note") if isinstance(sig, dict) else data.get("signature_note")) or ""
    try:
        form_file_id = int((sig.get("form_file_id") if isinstance(sig, dict) else data.get("form_file_id")) or 0) or None
    except Exception:
        form_file_id = None
    try:
        form_version_id = int((sig.get("form_version_id") if isinstance(sig, dict) else data.get("form_version_id")) or 0) or None
    except Exception:
        form_version_id = None
    courses = data.get("courses")
    if courses is None:
        courses = data.get("registrations", [])
    reg_items = _normalize_registration_items(data)
    if not reg_items and courses is not None:
        reg_items = _normalize_registration_items({"registrations": courses})
    if not sid:
        return jsonify({"status": "error", "message": "student_id مطلوب"}), 400
    if not isinstance(courses, list) and not reg_items:
        return jsonify({"status": "error", "message": "courses/registrations يجب أن تكون قائمة"}), 400
    courses = [it["course_name"] for it in reg_items]

    # أستاذ عادي (غير مشرف فعّال) يبقى ممنوعاً
    if _is_instructor_or_supervisor_view_only() and not is_sup and role not in (
        "admin",
        "admin_main",
        "system_admin",
        "head_of_department",
    ):
        return jsonify({"status": "error", "message": "FORBIDDEN"}), 403

    with get_connection() as conn:
        if not _can_edit_student_registrations(conn, sid):
            return jsonify({
                "status": "error",
                "message": "لا يمكنك تعديل تسجيلات طالب خارج نطاق إشرافك أو قسمك",
                "code": "FORBIDDEN",
            }), 403

    blocked = _registration_write_blocked(sid)
    if blocked:
        return blocked

    old_courses = set()
    # منع تسجيل طالب غير فعّال (سحب ملف، موقوف قيده، خريج)
    try:
        with get_connection() as conn:
            cur = conn.cursor()
            # قراءة التسجيلات الحالية لهذا الطالب قبل التعديل لاستخراج الإضافات/الإسقاطات
            old_rows = cur.execute(
                "SELECT course_name FROM registrations WHERE student_id = ?",
                (sid,),
            ).fetchall()
            old_courses = {r[0] for r in old_rows}
            cols = fetch_table_columns(conn, "students")
            if "enrollment_status" in cols:
                row = cur.execute(
                    "SELECT COALESCE(enrollment_status, 'active') FROM students WHERE student_id = ?",
                    (sid,),
                ).fetchone()
                if row and (row[0] or "active") != "active":
                    return jsonify({
                        "status": "error",
                        "message": "لا يمكن تعديل التسجيلات لطالب غير مسجّل (حالة القيد: سحب ملف أو موقوف قيده أو خريج).",
                    }), 400
    except Exception:
        pass

    # Deduplicate provided courses while preserving order to avoid inserting duplicates
    seen = set()
    deduped_items: list[dict] = []
    for item in reg_items:
        cn = item["course_name"]
        if cn not in seen:
            seen.add(cn)
            deduped_items.append(item)
    reg_items = deduped_items
    courses = [it["course_name"] for it in reg_items]

    try:
        with get_connection() as conn:
            cur = conn.cursor()
            prereq_eval = evaluate_courses_prereqs(cur, sid, courses, old_courses)
            drop_violations = prereq_eval.get("drop_violations") or []
            if drop_violations:
                return jsonify(
                    {
                        "status": "error",
                        "code": "PREREQ_CO_DROP",
                        "message": drop_violations[0].get(
                            "message_ar",
                            "لا يمكن إبقاء المقرر التابع وإسقاط متطلبه وحده.",
                        ),
                        "drop_violations": drop_violations,
                    }
                ), 400
            blocked = prereq_eval.get("blocked") or {}
            if blocked:
                if not (can_override_prereq and prereq_override and prereq_override_reason):
                    return jsonify(
                        {
                            "status": "error",
                            "code": "PREREQ_BLOCKED",
                            "message": "بعض المتطلبات غير مستوفاة",
                            "blocked": blocked,
                            "can_override": bool(can_override_prereq),
                        }
                    ), 400

            # التحقق من حد الوحدات 12-19 (إلزامي) مع استثناء للأدمن/رئيس القسم/المشرف بشرط سبب
            try:
                total_units = 0
                if courses:
                    placeholders = ",".join("?" for _ in courses)
                    rows_u = cur.execute(
                        f"SELECT course_name, COALESCE(units,0) AS units FROM courses WHERE course_name IN ({placeholders})",
                        courses,
                    ).fetchall()
                    units_map = {r[0]: int(r[1] or 0) for r in rows_u}
                    total_units = sum(int(units_map.get(c, 0) or 0) for c in courses)
                out_of_range = (total_units < 12) or (total_units > 19)
                if out_of_range:
                    if not can_override_units:
                        return jsonify({
                            "status": "error",
                            "code": "UNITS_LIMIT",
                            "message": f"لا يمكن حفظ التسجيلات لأن إجمالي الوحدات ({total_units}) خارج المدى المسموح 12-19.",
                            "total_units": total_units,
                        }), 400
                    if not override_reason:
                        return jsonify({
                            "status": "error",
                            "code": "UNITS_OVERRIDE_REQUIRED",
                            "message": f"إجمالي الوحدات ({total_units}) خارج 12-19. أدخل سبب التجاوز للحفظ.",
                            "total_units": total_units,
                        }), 400
            except Exception:
                current_app.logger.exception("units limit check failed; continuing without blocking")
                out_of_range = False
                total_units = 0

            # Sprint B: ربط التسجيلات بالخطة + متطلبات الخطة + سعات الشُّعب (تحذير/منع بحسب الوضع)
            plan_mode = registration_program_course_mode()  # off|warn|enforce
            plan_warnings: list[str] = []
            course_pc_map: dict[str, int] = {}
            if plan_mode != "off":
                try:
                    course_pc_map, bind_warnings = map_courses_to_program_courses(cur, sid, courses)
                    if bind_warnings:
                        plan_warnings.extend(bind_warnings)
                    prereq_blocked = check_program_prereqs(cur, sid, course_pc_map)
                    if prereq_blocked:
                        plan_warnings.extend(prereq_blocked)
                    try:
                        old_pc_map, _ = map_courses_to_program_courses(cur, sid, list(old_courses))
                        old_pc_ids = set(int(v) for v in old_pc_map.values())
                    except Exception:
                        old_pc_ids = set()
                    try:
                        term_name, term_year = get_current_term(conn=conn)
                        term_label_for_cap = f"{term_name} {term_year}".strip()
                    except Exception:
                        term_label_for_cap = ""
                    cap_blocked = check_general_sections_capacity(
                        cur,
                        selected_pc_map=course_pc_map,
                        old_pc_ids=old_pc_ids,
                        term_label=term_label_for_cap,
                    )
                    if cap_blocked:
                        plan_warnings.extend(cap_blocked)
                except Exception:
                    current_app.logger.exception("program-course policy check failed")
                if plan_mode == "enforce" and plan_warnings:
                    return jsonify(
                        {
                            "status": "error",
                            "code": "PROGRAM_COURSE_POLICY",
                            "message": "تعذر حفظ التسجيلات بسبب سياسة ربط الخطة/الشُّعب.",
                            "plan_warnings": plan_warnings,
                        }
                    ), 400

            try:
                tname, tyear = get_current_term(conn=conn)
                reg_semester = f"{(tname or '').strip()} {(tyear or '').strip()}".strip()
            except Exception:
                reg_semester = ""
            try:
                reg_items_resolved = _resolve_registration_teaching_groups(
                    conn, student_id=sid, items=reg_items, semester=reg_semester
                )
            except ValueError as ve:
                return jsonify({
                    "status": "error",
                    "code": "TEACHING_GROUP_REQUIRED",
                    "message": str(ve),
                }), 400

            try:
                cur.execute("DELETE FROM registrations WHERE student_id = ?", (sid,))
                if reg_items_resolved:
                    _insert_registrations_rows(
                        cur,
                        conn,
                        student_id=sid,
                        items=reg_items_resolved,
                        course_pc_map=course_pc_map if course_pc_map else None,
                        semester=reg_semester,
                    )

                # حساب الفرق بين القديم والجديد لتسجيل سجل الإضافة/الإسقاط
                new_courses = set(courses)
                added = [c for c in courses if c not in old_courses]
                dropped = [c for c in old_courses if c not in new_courses]

                # جلب معلومات إضافية عن الطالب والمقررات
                try:
                    student_row = cur.execute(
                        "SELECT COALESCE(student_name,'') FROM students WHERE student_id = ?",
                        (sid,),
                    ).fetchone()
                    student_name = student_row[0] if student_row else ""
                except Exception:
                    student_name = ""

                def _get_course_meta(name: str):
                    try:
                        row = cur.execute(
                            "SELECT COALESCE(course_code,''), COALESCE(units,0) FROM courses WHERE course_name = ?",
                            (name,),
                        ).fetchone()
                        if row:
                            return row[0], int(row[1] or 0)
                    except Exception:
                        pass
                    return "", 0

                performed_by = (session.get("user") or "") if "user" in session else ""
                # نحاول حفظ اسم الفصل الحالي في السجل لسهولة التقارير
                try:
                    term_name, term_year = get_current_term(conn=conn)
                    term_label = f"{term_name} {term_year}".strip()
                except Exception:
                    term_label = ""
                now_iso = datetime.datetime.utcnow().isoformat()

                # حفظ/تحديث توثيق التوقيع (للـ "التسجيل الفعلي" للفصل الحالي)
                try:
                    _ensure_registration_signature_tables(cur)
                    form_version_no = 0
                    if form_version_id:
                        try:
                            row_v = cur.execute(
                                "SELECT COALESCE(version_no,0) FROM registration_form_versions WHERE id = ? LIMIT 1",
                                (form_version_id,),
                            ).fetchone()
                            form_version_no = int(row_v[0] or 0) if row_v else 0
                        except Exception:
                            form_version_no = 0
                    if term_label:
                        cur.execute(
                            """
                            INSERT INTO registration_signatures
                            (student_id, term, student_signed, signed_at, signature_note, form_file_id, updated_at, updated_by)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                            ON CONFLICT(student_id, term) DO UPDATE SET
                              student_signed=excluded.student_signed,
                              signed_at=excluded.signed_at,
                              signature_note=excluded.signature_note,
                              form_file_id=excluded.form_file_id,
                              updated_at=excluded.updated_at,
                              updated_by=excluded.updated_by
                            """,
                            (
                                sid,
                                term_label,
                                1 if student_signed else 0,
                                (str(signed_at).strip() or None),
                                (str(signature_note).strip() or None),
                                form_file_id,
                                now_iso,
                                performed_by,
                            ),
                        )
                        # حفظ سجل تاريخي حسب نسخة الاستمارة (إن وُجدت)، لإتاحة تتبع توقيع مختلف لكل نسخة/فصل.
                        if form_version_id:
                            cur.execute(
                                """
                                INSERT INTO registration_signature_events
                                (student_id, term, form_version_id, form_version_no, student_signed, signed_at, signature_note, form_file_id, updated_at, updated_by)
                                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                ON CONFLICT(student_id, term, form_version_id) DO UPDATE SET
                                  form_version_no=excluded.form_version_no,
                                  student_signed=excluded.student_signed,
                                  signed_at=excluded.signed_at,
                                  signature_note=excluded.signature_note,
                                  form_file_id=excluded.form_file_id,
                                  updated_at=excluded.updated_at,
                                  updated_by=excluded.updated_by
                                """,
                                (
                                    sid,
                                    term_label,
                                    form_version_id,
                                    form_version_no,
                                    1 if student_signed else 0,
                                    (str(signed_at).strip() or None),
                                    (str(signature_note).strip() or None),
                                    form_file_id,
                                    now_iso,
                                    performed_by,
                                ),
                            )
                except Exception:
                    current_app.logger.exception("failed to upsert registration_signatures in save_registrations")

                try:
                    for cname in added:
                        code, units = _get_course_meta(cname)
                        reason_txt = (override_reason if out_of_range else "")
                        if prereq_override and prereq_override_reason:
                            reason_txt = (reason_txt + " | " if reason_txt else "") + f"prereq_override: {prereq_override_reason}"
                        cur.execute(
                            """
                            INSERT INTO registration_changes_log
                            (student_id, student_name, term, course_name, course_code, units,
                             action, action_phase, action_time, performed_by, reason, notes,
                             prev_state, new_state)
                            VALUES (?, ?, ?, ?, ?, ?, 'add', ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                sid,
                                student_name,
                                term_label,
                                cname,
                                code,
                                units,
                                "manual",
                                now_iso,
                                performed_by,
                                reason_txt,
                                ("units_override" if out_of_range else "bulk_save"),
                                '{"registered": false}',
                                '{"registered": true}',
                            ),
                        )

                    for cname in dropped:
                        code, units = _get_course_meta(cname)
                        reason_txt = (override_reason if out_of_range else "")
                        if prereq_override and prereq_override_reason:
                            reason_txt = (reason_txt + " | " if reason_txt else "") + f"prereq_override: {prereq_override_reason}"
                        cur.execute(
                            """
                            INSERT INTO registration_changes_log
                            (student_id, student_name, term, course_name, course_code, units,
                             action, action_phase, action_time, performed_by, reason, notes,
                             prev_state, new_state)
                            VALUES (?, ?, ?, ?, ?, ?, 'drop', ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                sid,
                                student_name,
                                term_label,
                                cname,
                                code,
                                units,
                                "manual",
                                now_iso,
                                performed_by,
                                reason_txt,
                                ("units_override" if out_of_range else "bulk_save"),
                                '{"registered": true}',
                                '{"registered": false}',
                            ),
                        )
                except Exception:
                    current_app.logger.exception("failed to write registration_changes_log in save_registrations")

                conn.commit()

                # إعادة حساب التعارضات وتحديث جدول conflict_report
                try:
                    from backend.services.students import compute_per_student_conflicts
                    conflicts = compute_per_student_conflicts(conn)
                    # حذف تعارضات الطالب الحالي فقط
                    cur.execute("DELETE FROM conflict_report WHERE student_id = ?", (sid,))
                    # إضافة التعارضات الجديدة للطالب
                    for conf in conflicts:
                        if conf.get('student_id') == sid:
                            cur.execute(
                                "INSERT INTO conflict_report (student_id, day, time, conflicting_sections) VALUES (?,?,?,?)",
                                (conf.get('student_id',''), conf.get('day',''), conf.get('time',''), conf.get('conflicting_sections',''))
                            )
                    conn.commit()
                except Exception:
                    current_app.logger.exception("recompute conflict_report failed")

                # تسجيل العملية في سجل النشاط
                try:
                    log_activity(
                        action="save_registrations",
                        details=f"student_id={sid}, courses={','.join(courses)}",
                    )
                except Exception:
                    pass

                return jsonify(
                    {
                        "status": "ok",
                        "message": "تم حفظ التسجيلات",
                        "program_course_mode": plan_mode,
                        "plan_warnings": plan_warnings,
                        "prereq_warnings": prereq_eval.get("warnings") or [],
                        "prereq_coregister_pairs": prereq_eval.get("coregister_pairs") or [],
                        "prereq_validation": prereq_eval,
                        "prereq_overridden": bool(prereq_override and blocked),
                    }
                ), 200
            except Exception as e:
                conn.rollback()
                current_app.logger.exception("insert registrations failed")
                return jsonify({"status": "error", "message": str(e)}), 500
    except Exception as e:
        current_app.logger.exception("save_registrations outer failure")
        return jsonify({"status": "error", "message": str(e)}), 500

def _json_no_cache(payload, code: int = 200):
    """استجابة JSON مع منع التخزين المؤقت (تسجيلات فعلية تتغير بعد الحفظ)."""
    resp = jsonify(payload)
    resp.headers["Cache-Control"] = "no-store, max-age=0, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    if code != 200:
        return resp, code
    return resp


def _registration_row_dict(conn, row, labels_map: dict[int, str] | None = None) -> dict:
    if hasattr(row, "keys"):
        d = dict(row)
    elif len(row) >= 5:
        d = {
            "course_name": row[0],
            "course_code": row[1],
            "units": row[2],
            "registered_at": row[3],
            "teaching_group_id": row[4],
        }
    elif len(row) == 3:
        d = {"student_id": row[0], "course_name": row[1], "teaching_group_id": row[2]}
    elif len(row) == 2:
        d = {"student_id": row[0], "course_name": row[1]}
    else:
        d = {"course_name": row[0] if row else ""}
    out: dict = {}
    if d.get("student_id") is not None:
        out["student_id"] = d.get("student_id")
    out["course_name"] = d.get("course_name") or ""
    if d.get("course_code") is not None:
        out["course_code"] = d.get("course_code") or ""
    if d.get("units") is not None:
        out["units"] = d.get("units") or 0
    if d.get("registered_at") is not None:
        out["registered_at"] = d.get("registered_at")
    tg = d.get("teaching_group_id")
    if tg not in (None, "", 0):
        gid = int(tg)
        out["teaching_group_id"] = gid
        lbl = (labels_map or {}).get(gid) if labels_map else None
        if not lbl and conn and gid:
            g = tg_svc.get_teaching_group(conn, gid)
            lbl = (g or {}).get("display_label")
        out["teaching_group_label"] = lbl or ""
    return out


@students_bp.route("/get_registrations")
@login_required
def get_registrations():
    student_id = normalize_sid(request.args.get("student_id"))
    try:
        with get_connection() as conn:
            cur = conn.cursor()
            has_tg = _registrations_has_teaching_group_column(conn)
            tg_col = ", teaching_group_id" if has_tg else ""
            tg_sel = ", r.teaching_group_id" if has_tg else ""
            labels_map = tg_svc.teaching_group_labels_map(conn) if has_tg else {}

            # Scope: تقييد الوصول حسب الدور
            user_role = session.get("user_role")
            allowed_student_ids = _get_allowed_student_ids_for_role(conn, user_role)

            # أدوار يجب تقييدها (None يعني unrestricted)
            if allowed_student_ids is not None:
                if user_role == "student":
                    sid_session = normalize_sid(session.get("student_id") or session.get("user"))
                    if not sid_session:
                        return _json_no_cache([])
                    if student_id and student_id != sid_session:
                        return _json_no_cache([], 403)
                    student_id = sid_session

                # في الأدوار المقيّدة:
                # - إذا لم يُحدد student_id: أرجع تسجيلات جميع الطلبة المسموحين فقط.
                if not student_id:
                    if not allowed_student_ids:
                        return _json_no_cache([])
                    placeholders = ",".join("?" for _ in allowed_student_ids)
                    rows = cur.execute(
                        f"SELECT student_id, course_name{tg_col} FROM registrations WHERE student_id IN ({placeholders})",
                        list(allowed_student_ids),
                    ).fetchall()
                    return _json_no_cache([
                        _registration_row_dict(conn, r, labels_map) for r in rows
                    ])

                if not allowed_student_ids or student_id not in allowed_student_ids:
                    return _json_no_cache([])

                rows = cur.execute(
                    f"""SELECT r.course_name,
                              COALESCE(c.course_code, pc.course_code, '') AS course_code,
                              COALESCE(c.units, pc.units_override, cm.default_units, 0) AS units,
                              r.registered_at{tg_sel}
                       FROM registrations r
                       LEFT JOIN courses c ON LOWER(TRIM(c.course_name)) = LOWER(TRIM(r.course_name))
                       LEFT JOIN program_courses pc ON pc.id = r.program_course_id
                       LEFT JOIN course_master cm ON cm.id = pc.course_master_id
                       WHERE r.student_id = ?""",
                    (student_id,),
                ).fetchall()
                return _json_no_cache([
                    _registration_row_dict(conn, r, labels_map) for r in rows
                ])

            # unrestricted (admin/admin_main)
            if student_id:
                rows = cur.execute(
                    f"""SELECT r.course_name,
                              COALESCE(c.course_code, pc.course_code, '') AS course_code,
                              COALESCE(c.units, pc.units_override, cm.default_units, 0) AS units,
                              r.registered_at{tg_sel}
                       FROM registrations r
                       LEFT JOIN courses c ON LOWER(TRIM(c.course_name)) = LOWER(TRIM(r.course_name))
                       LEFT JOIN program_courses pc ON pc.id = r.program_course_id
                       LEFT JOIN course_master cm ON cm.id = pc.course_master_id
                       WHERE r.student_id = ?""",
                    (student_id,),
                ).fetchall()
                return _json_no_cache([
                    _registration_row_dict(conn, r, labels_map) for r in rows
                ])

            rows = cur.execute(
                f"SELECT student_id, course_name{tg_col} FROM registrations",
            ).fetchall()
            return _json_no_cache([
                _registration_row_dict(conn, r, labels_map) for r in rows
            ])
    except Exception:
        current_app.logger.exception("get_registrations failed")
        return _json_no_cache([])

@students_bp.route("/delete_registrations", methods=["POST"])
@role_required("admin")
def delete_registrations():
    data = request.get_json(force=True) or {}
    sid = normalize_sid(data.get("student_id"))
    if not sid:
        return jsonify({"status":"error","message":"student_id مطلوب"}), 400
    blocked = _registration_write_blocked(sid)
    if blocked:
        return blocked
    try:
        with get_connection() as conn:
            cur = conn.cursor()
            rows = cur.execute(
                "SELECT course_name FROM registrations WHERE student_id = ?",
                (sid,),
            ).fetchall()
            existing = [r[0] for r in rows]

            # سجل إسقاط لكل مقرر قبل الحذف
            try:
                student_row = cur.execute(
                    "SELECT COALESCE(student_name,'') FROM students WHERE student_id = ?",
                    (sid,),
                ).fetchone()
                student_name = student_row[0] if student_row else ""
            except Exception:
                student_name = ""

            def _get_course_meta(name: str):
                try:
                    row = cur.execute(
                        "SELECT COALESCE(course_code,''), COALESCE(units,0) FROM courses WHERE course_name = ?",
                        (name,),
                    ).fetchone()
                    if row:
                        return row[0], int(row[1] or 0)
                except Exception:
                    pass
                return "", 0

            performed_by = (session.get("user") or "") if "user" in session else ""
            # نحاول حفظ اسم الفصل الحالي في السجل
            try:
                term_name, term_year = get_current_term(conn=conn)
                term_label = f"{term_name} {term_year}".strip()
            except Exception:
                term_label = ""
            now_iso = datetime.datetime.utcnow().isoformat()

            try:
                for cname in existing:
                    code, units = _get_course_meta(cname)
                    cur.execute(
                        """
                        INSERT INTO registration_changes_log
                        (student_id, student_name, term, course_name, course_code, units,
                         action, action_phase, action_time, performed_by, reason, notes,
                         prev_state, new_state)
                        VALUES (?, ?, ?, ?, ?, ?, 'drop', ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            sid,
                            student_name,
                            term_label,
                            cname,
                            code,
                            units,
                            "manual",
                            now_iso,
                            performed_by,
                            "",
                            "delete_all",
                            '{"registered": true}',
                            '{"registered": false}',
                        ),
                    )
            except Exception:
                current_app.logger.exception("failed to write registration_changes_log in delete_registrations")

            cur.execute("DELETE FROM registrations WHERE student_id = ?", (sid,))
            conn.commit()
        return jsonify({"status":"ok","deleted_for": sid})
    except Exception as e:
        current_app.logger.exception("delete_registrations failed")
        return jsonify({"status":"error","message": str(e)}), 500


@students_bp.route("/recompute_conflicts", methods=["POST"])
@role_required("admin")
def recompute_conflicts_route():
    """
    إعادة حساب تعارضات الجدول لجميع الطلبة وملء conflict_report.
    يُستدعى يدوياً من صفحة النتائج أو تلقائياً بعد اعتماد الخطة/تحديث الجدول.
    """
    try:
        with get_connection() as conn:
            count = recompute_conflict_report(conn)
        return jsonify({"status": "ok", "message": f"تم تحديث التعارضات ({count} تعارض)", "count": count}), 200
    except Exception as e:
        current_app.logger.exception("recompute_conflicts failed")
        return jsonify({"status": "error", "message": str(e)}), 500


@students_bp.route("/import_registrations", methods=["POST"])
@rate_limit(max_requests=10, window_seconds=300, enabled=_RL_PROD, per_user=True)
@login_required
def import_registrations():
    if _is_instructor_or_supervisor_view_only():
        return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
    data = request.get_json(force=True) or {}
    items = data.get("items", []) or []
    added = 0
    skipped = 0
    actor = (session.get("user") or session.get("username") or "").strip()
    blocked = _registration_write_blocked()
    if blocked:
        return blocked
    with get_connection() as conn:
        cur = conn.cursor()
        cols = fetch_table_columns(conn, "students")
        has_uni = 'university_number' in cols

        for it in items:
            sid = normalize_sid(it.get("student_id"))
            name = it.get("name") or it.get("student_name") or ""
            uni = it.get("university_number") or ""
            regs = it.get("registrations", []) or it.get("courses", []) or []
            # dedupe registrations list for this imported record
            if regs:
                _seen = set()
                _dedup = []
                for c in regs:
                    if c not in _seen:
                        _seen.add(c)
                        _dedup.append(c)
                regs = _dedup
            if not sid:
                continue
            try:
                assert_student_in_actor_scope(conn, sid, actor)
                for cname in regs:
                    assert_course_in_actor_scope(conn, (cname or "").strip(), actor)
            except ValueError:
                skipped += 1
                continue
            try:
                if has_uni:
                    cur.execute(
                        """
                        INSERT INTO students (student_id, student_name, university_number) VALUES (?,?,?)
                        ON CONFLICT (student_id) DO NOTHING
                        """,
                        (sid, name, uni),
                    )
                else:
                    cur.execute(
                        """
                        INSERT INTO students (student_id, student_name) VALUES (?,?)
                        ON CONFLICT (student_id) DO NOTHING
                        """,
                        (sid, name),
                    )
                cur.execute("DELETE FROM registrations WHERE student_id = ?", (sid,))
                try:
                    tname, tyear = get_current_term(conn=conn)
                    reg_sem = f"{(tname or '').strip()} {(tyear or '').strip()}".strip()
                except Exception:
                    reg_sem = ""
                items = [{"course_name": c, "teaching_group_id": None} for c in regs]
                try:
                    resolved = _resolve_registration_teaching_groups(
                        conn, student_id=sid, items=items, semester=reg_sem
                    )
                    _insert_registrations_rows(cur, conn, student_id=sid, items=resolved, semester=reg_sem)
                except ValueError:
                    for c in regs:
                        cur.execute("INSERT INTO registrations (student_id, course_name) VALUES (?,?)", (sid, c))
                added += 1
            except Exception:
                current_app.logger.exception("import_registrations failed for %s", sid)
        conn.commit()
    return jsonify({"status":"ok","imported": added, "skipped": skipped})

# -----------------------------
# Export registrations
# -----------------------------
@students_bp.route("/export/registrations")
@login_required
def export_registrations_excel():
    if _is_instructor_or_supervisor_view_only():
        return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
    try:
        with get_connection() as conn:
            cur = conn.cursor()
            cols = fetch_table_columns(conn, "students")
            has_uni = 'university_number' in cols

            # Scope: تقييد تصدير التسجيلات حسب الدور
            allowed_student_ids = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
            student_filter_sql = ""
            student_filter_params = []
            if allowed_student_ids is not None:
                if not allowed_student_ids:
                    df = pd.DataFrame(columns=["student_id", "student_name", "university_number", "course_name", "course_code", "units"])
                    return excel_response_from_df(df, filename_prefix="registrations")
                placeholders = ",".join("?" for _ in allowed_student_ids)
                student_filter_sql = f"WHERE r.student_id IN ({placeholders})"
                student_filter_params = list(allowed_student_ids)

            # الفصل الحالي لتوثيق التوقيع (يرتبط بالتسجيل الفعلي)
            try:
                term_name, term_year = get_current_term(conn=conn)
                term_label = f"{term_name} {term_year}".strip()
            except Exception:
                term_label = ""

            # تأكد من وجود جدول التوقيعات حتى لا يفشل التصدير على قواعد قديمة
            try:
                _ensure_registration_signature_tables(cur)
            except Exception:
                pass

            sig_join = ""
            sig_params = []
            if term_label:
                sig_join = "LEFT JOIN registration_signatures rs ON rs.student_id = r.student_id AND rs.term = ?"
                sig_params = [term_label]

            if has_uni:
                rows = cur.execute(
                    f"""
                    SELECT r.student_id,
                           COALESCE(s.student_name, '') AS student_name,
                           COALESCE(s.university_number, '') AS university_number,
                           r.course_name,
                           COALESCE(c.course_code, '') AS course_code,
                           COALESCE(c.units, 0) AS units,
                           COALESCE(rs.student_signed, 0) AS student_signed,
                           COALESCE(rs.signed_at, '') AS signed_at,
                           COALESCE(rs.signature_note, '') AS signature_note,
                           COALESCE(rs.form_file_id, 0) AS form_file_id
                    FROM registrations r
                    LEFT JOIN students s ON r.student_id = s.student_id
                    LEFT JOIN courses c ON r.course_name = c.course_name
                    {sig_join}
                    {student_filter_sql}
                    ORDER BY r.student_id, r.course_name
                    """,
                    sig_params + student_filter_params,
                ).fetchall()
            else:
                rows = cur.execute(
                    f"""
                    SELECT r.student_id,
                           COALESCE(s.student_name, '') AS student_name,
                           '' AS university_number,
                           r.course_name,
                           COALESCE(c.course_code, '') AS course_code,
                           COALESCE(c.units, 0) AS units,
                           COALESCE(rs.student_signed, 0) AS student_signed,
                           COALESCE(rs.signed_at, '') AS signed_at,
                           COALESCE(rs.signature_note, '') AS signature_note,
                           COALESCE(rs.form_file_id, 0) AS form_file_id
                    FROM registrations r
                    LEFT JOIN students s ON r.student_id = s.student_id
                    LEFT JOIN courses c ON r.course_name = c.course_name
                    {sig_join}
                    {student_filter_sql}
                    ORDER BY r.student_id, r.course_name
                    """,
                    sig_params + student_filter_params,
                ).fetchall()

        data = []
        for r in rows:
            data.append({
                "student_id": r[0] or "",
                "student_name": r[1] or "",
                "university_number": r[2] or "",
                "course_name": r[3] or "",
                "course_code": r[4] or "",
                "units": int(r[5]) if r[5] is not None else 0,
                "student_signed": "نعم" if int(r[6] or 0) else "لا",
                "signed_at": r[7] or "",
                "signature_note": r[8] or "",
                "has_signed_form_file": "نعم" if int(r[9] or 0) else "لا",
            })
        df = pd.DataFrame(
            data,
            columns=[
                "student_id",
                "student_name",
                "university_number",
                "course_name",
                "course_code",
                "units",
                "student_signed",
                "signed_at",
                "signature_note",
                "has_signed_form_file",
            ],
        )
        return excel_response_from_df(df, filename_prefix="registrations")
    except Exception:
        current_app.logger.exception("export_registrations_excel failed")
        return jsonify({"status":"error","message":"فشل التصدير"}), 500


@students_bp.route("/registration_signature", methods=["GET"])
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def get_registration_signature():
    sid = normalize_sid(request.args.get("student_id"))
    if not sid:
        return jsonify({"status": "error", "message": "student_id مطلوب"}), 400
    term = (request.args.get("term") or "").strip()
    try:
        with get_connection() as conn:
            actor = (session.get("user") or session.get("username") or "").strip()
            try:
                assert_student_in_actor_scope(conn, sid, actor or None)
            except ValueError as exc:
                return jsonify({"status": "error", "message": str(exc)}), 403
            cur = conn.cursor()
            _ensure_registration_signature_tables(cur)
            if not term:
                try:
                    tname, tyear = get_current_term(conn=conn)
                    term = f"{tname} {tyear}".strip()
                except Exception:
                    term = ""
            if not term:
                return jsonify({"student_id": sid, "term": "", "student_signed": False, "signed_at": "", "signature_note": "", "form_file_id": None})
            row = cur.execute(
                """
                SELECT student_signed, COALESCE(signed_at,''), COALESCE(signature_note,''), form_file_id
                FROM registration_signatures
                WHERE student_id = ? AND term = ?
                """,
                (sid, term),
            ).fetchone()
            ev = cur.execute(
                """
                SELECT form_version_id, COALESCE(form_version_no,0)
                FROM registration_signature_events
                WHERE student_id = ? AND term = ?
                ORDER BY updated_at DESC, id DESC
                LIMIT 1
                """,
                (sid, term),
            ).fetchone()
            if not row:
                return jsonify({"student_id": sid, "term": term, "student_signed": False, "signed_at": "", "signature_note": "", "form_file_id": None, "form_version_id": (int(ev[0]) if ev and ev[0] else None), "form_version_no": (int(ev[1]) if ev and ev[1] else 0)})
            return jsonify(
                {
                    "student_id": sid,
                    "term": term,
                    "student_signed": bool(int(row[0] or 0)),
                    "signed_at": row[1] or "",
                    "signature_note": row[2] or "",
                    "form_file_id": (int(row[3]) if row[3] else None),
                    "form_version_id": (int(ev[0]) if ev and ev[0] else None),
                    "form_version_no": (int(ev[1]) if ev and ev[1] else 0),
                }
            )
    except Exception:
        current_app.logger.exception("get_registration_signature failed")
        return jsonify({"status": "error", "message": "فشل جلب التوقيع"}), 500


@students_bp.route("/registration_signature/upload", methods=["POST"])
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def upload_registration_signature_file():
    sid = normalize_sid(request.form.get("student_id"))
    if not sid:
        return jsonify({"status": "error", "message": "student_id مطلوب"}), 400
    term = (request.form.get("term") or "").strip()
    f = request.files.get("file")
    if not f:
        return jsonify({"status": "error", "message": "file مطلوب"}), 400

    if not term:
        try:
            with get_connection() as conn:
                tname, tyear = get_current_term(conn=conn)
                term = f"{tname} {tyear}".strip()
        except Exception:
            term = ""
    if not term:
        return jsonify({"status": "error", "message": "تعذر تحديد الفصل الحالي"}), 400

    filename = (f.filename or "").strip()
    ext = os.path.splitext(filename)[1].lower()
    allowed = {".pdf", ".png", ".jpg", ".jpeg", ".webp"}
    if ext not in allowed:
        return jsonify({"status": "error", "message": "صيغة غير مسموحة. المسموح: PDF/PNG/JPG/WEBP"}), 400

    raw = f.read()
    if not raw:
        return jsonify({"status": "error", "message": "ملف فارغ"}), 400
    if len(raw) > 10 * 1024 * 1024:
        return jsonify({"status": "error", "message": "حجم الملف كبير (الحد 10MB)"}), 400
    try:
        from backend.core.security import assert_upload_magic

        assert_upload_magic(raw, filename)
    except ValueError as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400

    sha = hashlib.sha256(raw).hexdigest()
    safe_term = "".join([c for c in term if c.isalnum() or c in (" ", "-", "_")]).strip().replace(" ", "_") or "term"
    base_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "uploads", "registration_forms"))
    os.makedirs(base_dir, exist_ok=True)
    stored_name = f"{sid}__{safe_term}__{sha[:12]}{ext}"
    stored_path = os.path.join(base_dir, stored_name)
    try:
        with open(stored_path, "wb") as out:
            out.write(raw)
    except Exception:
        current_app.logger.exception("failed to write signature file")
        return jsonify({"status": "error", "message": "فشل حفظ الملف"}), 500

    try:
        with get_connection() as conn:
            actor = (session.get("user") or session.get("username") or "").strip()
            try:
                assert_student_in_actor_scope(conn, sid, actor or None)
            except ValueError as exc:
                return jsonify({"status": "error", "message": str(exc)}), 403
            cur = conn.cursor()
            _ensure_registration_signature_tables(cur)
            uploaded_by = (session.get("user") or "") if "user" in session else ""
            mime = (f.mimetype or "").strip()
            if is_postgresql():
                row_new = cur.execute(
                    """
                    INSERT INTO registration_form_files
                        (student_id, term, original_name, stored_path, mime_type, file_size, sha256, uploaded_by, uploaded_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    RETURNING id
                    """,
                    (
                        sid,
                        term,
                        filename,
                        stored_path,
                        mime,
                        len(raw),
                        sha,
                        uploaded_by,
                        datetime.datetime.utcnow().isoformat(),
                    ),
                ).fetchone()
                file_id = int(row_new[0]) if row_new else 0
            else:
                cur.execute(
                    """
                    INSERT INTO registration_form_files
                        (student_id, term, original_name, stored_path, mime_type, file_size, sha256, uploaded_by, uploaded_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sid,
                        term,
                        filename,
                        stored_path,
                        mime,
                        len(raw),
                        sha,
                        uploaded_by,
                        datetime.datetime.utcnow().isoformat(),
                    ),
                )
                file_id = int(cur.lastrowid or 0)
            conn.commit()
        return jsonify({"status": "ok", "file_id": file_id, "download_url": f"/students/registration_signature/file/{file_id}"})
    except Exception:
        current_app.logger.exception("upload_registration_signature_file failed")
        return jsonify({"status": "error", "message": "فشل تسجيل الملف في قاعدة البيانات"}), 500


@students_bp.route("/registration_signature/file/<int:file_id>", methods=["GET"])
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def download_registration_signature_file(file_id: int):
    try:
        with get_connection() as conn:
            cur = conn.cursor()
            _ensure_registration_signature_tables(cur)
            row = cur.execute(
                "SELECT original_name, stored_path, mime_type, student_id FROM registration_form_files WHERE id = ?",
                (int(file_id),),
            ).fetchone()
            if not row:
                return jsonify({"status": "error", "message": "الملف غير موجود"}), 404
            original_name = row[0] or "signed_form"
            stored_path = row[1] or ""
            mime_type = row[2] or ""
            file_sid = normalize_sid(row[3] if len(row) > 3 else "")
            actor = (session.get("user") or session.get("username") or "").strip()
            if file_sid:
                try:
                    assert_student_in_actor_scope(conn, file_sid, actor or None)
                except ValueError as exc:
                    return jsonify({"status": "error", "message": str(exc)}), 403
        from backend.core.security import resolve_safe_upload_path

        forms_dir = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "uploads", "registration_forms")
        )
        safe = resolve_safe_upload_path(stored_path, allowed_root=forms_dir)
        if not safe:
            return jsonify({"status": "error", "message": "مسار الملف غير موجود على القرص"}), 404
        return send_file(
            safe,
            mimetype=(mime_type or "application/octet-stream"),
            as_attachment=True,
            download_name=original_name,
        )
    except Exception:
        current_app.logger.exception("download_registration_signature_file failed")
        return jsonify({"status": "error", "message": "فشل تحميل الملف"}), 500


@students_bp.route("/registration_signatures/list", methods=["GET"])
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def registration_signatures_list():
    """
    إرجاع توثيقات التوقيع للفصل الحالي (أو فصل محدد):
    - term (اختياري)
    - signed_only=1 (اختياري)
    """
    term = (request.args.get("term") or "").strip()
    signed_only = str(request.args.get("signed_only") or "").lower() in ("1", "true", "yes")
    try:
        with get_connection() as conn:
            cur = conn.cursor()
            _ensure_registration_signature_tables(cur)

            if not term:
                try:
                    tname, tyear = get_current_term(conn=conn)
                    term = f"{tname} {tyear}".strip()
                except Exception:
                    term = ""

            if not term:
                return jsonify({"term": "", "items": []})

            allowed_student_ids = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
            where = ["rs.term = ?"]
            params = [term]
            if signed_only:
                where.append("COALESCE(rs.student_signed,0) = 1")
            if allowed_student_ids is not None:
                if not allowed_student_ids:
                    return jsonify({"term": term, "items": []})
                placeholders = ",".join("?" for _ in allowed_student_ids)
                where.append(f"rs.student_id IN ({placeholders})")
                params.extend(list(allowed_student_ids))

            q = f"""
            SELECT rs.student_id,
                   COALESCE(s.student_name,'') AS student_name,
                   COALESCE(s.university_number,'') AS university_number,
                   COALESCE(rs.student_signed,0) AS student_signed,
                   COALESCE(rs.signed_at,'') AS signed_at,
                   COALESCE(rs.signature_note,'') AS signature_note,
                   COALESCE(rs.form_file_id,0) AS form_file_id,
                   (
                     SELECT COALESCE(e.form_version_no,0)
                     FROM registration_signature_events e
                     WHERE e.student_id = rs.student_id AND e.term = rs.term
                     ORDER BY e.updated_at DESC, e.id DESC
                     LIMIT 1
                   ) AS form_version_no
            FROM registration_signatures rs
            LEFT JOIN students s ON s.student_id = rs.student_id
            WHERE {' AND '.join(where)}
            ORDER BY rs.student_id
            """
            rows = cur.execute(q, params).fetchall()
            items = []
            for r in rows:
                items.append(
                    {
                        "student_id": r[0] or "",
                        "student_name": r[1] or "",
                        "university_number": r[2] or "",
                        "student_signed": bool(int(r[3] or 0)),
                        "signed_at": r[4] or "",
                        "signature_note": r[5] or "",
                        "form_file_id": (int(r[6]) if r[6] else None),
                        "form_version_no": int(r[7] or 0),
                    }
                )
            return jsonify({"term": term, "items": items})
    except Exception:
        current_app.logger.exception("registration_signatures_list failed")
        return jsonify({"status": "error", "message": "فشل تحميل قائمة التوقيعات"}), 500


@students_bp.route("/export/registration_signatures", methods=["GET"])
@login_required
@role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
def export_registration_signatures():
    """
    تصدير قائمة الطلبة الموقعين (أو الجميع) للفصل الحالي إلى Excel.
    query:
      - term (اختياري)
      - signed_only=1 (افتراضي: 1)
    """
    term = (request.args.get("term") or "").strip()
    signed_only = str(request.args.get("signed_only") or "1").lower() in ("1", "true", "yes")
    try:
        with get_connection() as conn:
            cur = conn.cursor()
            _ensure_registration_signature_tables(cur)
            if not term:
                try:
                    tname, tyear = get_current_term(conn=conn)
                    term = f"{tname} {tyear}".strip()
                except Exception:
                    term = ""

            if not term:
                df = pd.DataFrame(columns=["term", "student_id", "student_name", "university_number", "student_signed", "signed_at", "signature_note", "has_form_file"])
                return excel_response_from_df(df, filename_prefix="registration_signatures")

            allowed_student_ids = _get_allowed_student_ids_for_role(conn, session.get("user_role"))
            where = ["rs.term = ?"]
            params = [term]
            if signed_only:
                where.append("COALESCE(rs.student_signed,0) = 1")
            if allowed_student_ids is not None:
                if not allowed_student_ids:
                    df = pd.DataFrame(columns=["term", "student_id", "student_name", "university_number", "student_signed", "signed_at", "signature_note", "has_form_file"])
                    return excel_response_from_df(df, filename_prefix="registration_signatures")
                placeholders = ",".join("?" for _ in allowed_student_ids)
                where.append(f"rs.student_id IN ({placeholders})")
                params.extend(list(allowed_student_ids))

            q = f"""
            SELECT rs.term,
                   rs.student_id,
                   COALESCE(s.student_name,'') AS student_name,
                   COALESCE(s.university_number,'') AS university_number,
                   COALESCE(rs.student_signed,0) AS student_signed,
                   COALESCE(rs.signed_at,'') AS signed_at,
                   COALESCE(rs.signature_note,'') AS signature_note,
                   COALESCE(rs.form_file_id,0) AS form_file_id,
                   (
                     SELECT COALESCE(e.form_version_no,0)
                     FROM registration_signature_events e
                     WHERE e.student_id = rs.student_id AND e.term = rs.term
                     ORDER BY e.updated_at DESC, e.id DESC
                     LIMIT 1
                   ) AS form_version_no
            FROM registration_signatures rs
            LEFT JOIN students s ON s.student_id = rs.student_id
            WHERE {' AND '.join(where)}
            ORDER BY rs.student_id
            """
            rows = cur.execute(q, params).fetchall()

        data = []
        for r in rows:
            data.append(
                {
                    "term": r[0] or "",
                    "student_id": r[1] or "",
                    "student_name": r[2] or "",
                    "university_number": r[3] or "",
                    "student_signed": "نعم" if int(r[4] or 0) else "لا",
                    "signed_at": r[5] or "",
                    "signature_note": r[6] or "",
                    "has_form_file": "نعم" if int(r[7] or 0) else "لا",
                    "form_version_no": int(r[8] or 0),
                }
            )
        df = pd.DataFrame(
            data,
            columns=["term", "student_id", "student_name", "university_number", "student_signed", "signed_at", "signature_note", "has_form_file", "form_version_no"],
        )
        return excel_response_from_df(df, filename_prefix="registration_signatures")
    except Exception:
        current_app.logger.exception("export_registration_signatures failed")
        return jsonify({"status": "error", "message": "فشل تصدير قائمة التوقيعات"}), 500


@students_bp.route("/export/attendance")
@login_required
def export_attendance_excel():
    """
    تصدير سجلات الحضور/الغياب في ملف Excel متعدد الأوراق.
    يسمح بتحديد مقررات متعددة (?course=اسم1&course=اسم2) وتحديد عدد الأسابيع (?weeks=10).
    """
    try:
        r = _collect_attendance_export_state(get_connection, get_current_term, normalize_sid, course_name_lock=None)
        if r["kind"] == "http":
            return r["response"]
        if r["kind"] == "empty_excel":
            frames = [("ملخص", pd.DataFrame(r["summaries"]))]
            return excel_response_from_frames(frames, filename_prefix="attendance")

        weeks = r["weeks"]
        selected_courses = r["selected_courses"]
        course_students = r["course_students"]
        attendance_map = r["attendance_map"]
        missing_courses = r["missing_courses"]
        term_weeks = get_attendance_term_weeks()

        summaries = []
        frames = []
        week_columns = [f"الأسبوع {i}" for i in range(1, weeks + 1)]

        for course_name in selected_courses:
            students_list = course_students.get(course_name, [])
            notes = ""
            if not students_list:
                notes = "لا توجد تسجيلات للمقرر"
            summaries.append({
                "المقرر": course_name,
                "عدد الطلبة": len(students_list),
                "عدد الأسابيع": weeks,
                "مقام نسبة الغياب": term_weeks,
                "ملاحظات": notes
            })

            rows = []
            for student in students_list:
                sid = student["student_id"]
                row = {
                    "الرقم الدراسي": sid,
                    "اسم الطالب": student["student_name"]
                }
                week_statuses = attendance_map.get((course_name, sid), {})
                for idx, col in enumerate(week_columns, start=1):
                    row[col] = week_statuses.get(idx, "")
                abs_stats = absence_summary_for_export(
                    attendance_map,
                    course_name=course_name,
                    student_id=sid,
                    term_weeks=term_weeks,
                )
                row["أسابيع الغياب"] = abs_stats["absence_label"]
                row["نسبة الغياب %"] = abs_stats["absence_percent"]
                rows.append(row)

            if rows:
                df = pd.DataFrame(rows)
            else:
                df = pd.DataFrame(
                    columns=[
                        "الرقم الدراسي",
                        "اسم الطالب",
                        *week_columns,
                        "أسابيع الغياب",
                        "نسبة الغياب %",
                    ]
                )
            frames.append((course_name, df))

        seen_missing = set()
        for missing in missing_courses:
            mk = missing.lower()
            if mk in seen_missing:
                continue
            seen_missing.add(mk)
            summaries.append({
                "المقرر": missing,
                "عدد الطلبة": 0,
                "عدد الأسابيع": weeks,
                "ملاحظات": "المقرر غير موجود في قاعدة البيانات"
            })

        summary_df = pd.DataFrame(summaries)
        frames.insert(0, ("ملخص", summary_df))

        return excel_response_from_frames(frames, filename_prefix="attendance")
    except Exception:
        current_app.logger.exception("export_attendance_excel failed")
        return jsonify({"status": "error", "message": "فشل تصدير الحضور"}), 500


def _attendance_status_label_ar(code: str) -> str:
    c = (code or "").strip().lower()
    if c == "present":
        return "حضور"
    if c == "absent":
        return "غياب"
    if c == "late":
        return "تأخر"
    if c == "excused":
        return "معذور"
    # خلايا الأسابيع غير المسجّلة تبقى فارغة (بدون — أو -)
    if not c or c in ("-", "—", "–", "none", "null"):
        return ""
    return str(code or "").strip()


def _normalize_attendance_print_orientation() -> str:
    o = (request.args.get("orientation") or "landscape").strip().lower()
    return o if o in ("portrait", "landscape") else "landscape"


def _attendance_print_context(course: str, *, print_orientation: str | None = None):
    """يُرجع (None, dict للقالب) أو (tuple استجابة خطأ, None)."""
    from backend.services.attendance_export_core import parse_attendance_course_option

    if print_orientation is None:
        print_orientation = _normalize_attendance_print_orientation()
    elif print_orientation not in ("portrait", "landscape"):
        print_orientation = "landscape"
    course = (course or "").strip()
    if not course:
        return (jsonify({"status": "error", "message": "حدد اسم المقرر"}), 400), None

    cname, tgid = parse_attendance_course_option(course)
    tgid_arg = request.args.get("teaching_group_id")
    if tgid is None and tgid_arg not in (None, ""):
        try:
            tgid = int(tgid_arg)
        except (TypeError, ValueError):
            tgid = None

    r = _collect_attendance_export_state(
        get_connection,
        get_current_term,
        normalize_sid,
        course_name_lock=cname or course,
        teaching_group_id_lock=tgid,
    )
    if r["kind"] == "http":
        return r["response"], None
    if r["kind"] == "empty_excel":
        return jsonify({"status": "error", "message": "لا توجد مقررات مسموحة أو بيانات للمقرر"}), 404
    if len(r["selected_courses"]) != 1:
        return jsonify({"status": "error", "message": "المقرر غير متاح أو غير مسموح لحسابك"}), 403

    cn = r["selected_courses"][0]
    weeks = r["weeks"]
    students_list = r["course_students"].get(cn, [])
    attendance_map = r["attendance_map"]
    semester_label = r["semester_label"] or ""
    group_label = (r.get("group_label") or "").strip()

    course_code = ""
    instructor_name = ""
    with get_connection() as conn:
        cur = conn.cursor()
        crow = cur.execute(
            "SELECT COALESCE(course_code,'') FROM courses WHERE course_name = ? LIMIT 1",
            (cn,),
        ).fetchone()
        if crow:
            course_code = crow[0] or ""
        if semester_label:
            irow = None
            tg_id = r.get("teaching_group_id")
            if tg_id:
                try:
                    irow = cur.execute(
                        """
                        SELECT COALESCE(instructor,'') FROM schedule
                        WHERE course_name = ? AND semester = ?
                          AND teaching_group_id = ?
                        LIMIT 1
                        """,
                        (cn, semester_label, int(tg_id)),
                    ).fetchone()
                except Exception:
                    irow = None
            if not irow:
                try:
                    irow = cur.execute(
                        """
                        SELECT COALESCE(instructor,'') FROM schedule
                        WHERE course_name = ? AND semester = ? LIMIT 1
                        """,
                        (cn, semester_label),
                    ).fetchone()
                except Exception:
                    irow = None
            if irow:
                instructor_name = irow[0] or ""

    table_rows = []
    for student in students_list:
        sid = student["student_id"]
        week_statuses = attendance_map.get((cn, sid), {})
        cells = []
        for w in range(1, weeks + 1):
            raw = week_statuses.get(w, "")
            cells.append(_attendance_status_label_ar(str(raw)))
        table_rows.append({
            "student_id": sid,
            "student_name": student["student_name"] or "",
            "weeks": cells,
        })

    generated_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    display_course = f"{cn} — مجموعة {group_label}" if group_label and group_label != "الكل" else cn
    ctx = {
        "course_name": display_course,
        "course_code": course_code,
        "semester_label": semester_label,
        "instructor_name": instructor_name,
        "group_label": group_label,
        "weeks": weeks,
        "week_numbers": list(range(1, weeks + 1)),
        "table_rows": table_rows,
        "student_count": len(students_list),
        "generated_at": generated_at,
        "print_orientation": print_orientation,
    }
    return None, ctx


@students_bp.route("/export/attendance/print")
@login_required
def export_attendance_print():
    """معاينة رسمية للطباعة (مقرر واحد)."""
    try:
        err, ctx = _attendance_print_context(
            request.args.get("course") or "",
            print_orientation=_normalize_attendance_print_orientation(),
        )
        if err is not None:
            return err
        return render_template("attendance_sheet_print.html", **ctx)
    except Exception:
        current_app.logger.exception("export_attendance_print failed")
        return jsonify({"status": "error", "message": "فشل إنشاء صفحة الطباعة"}), 500


@students_bp.route("/export/attendance/pdf")
@login_required
def export_attendance_pdf():
    """تصدير PDF لمقرر واحد."""
    try:
        err, ctx = _attendance_print_context(
            request.args.get("course") or "",
            print_orientation=_normalize_attendance_print_orientation(),
        )
        if err is not None:
            return err
        html = render_template("attendance_sheet_print.html", **ctx)
        safe_name = "".join(ch if ch.isalnum() or ch in " -_" else "_" for ch in ctx["course_name"])[:60]
        return pdf_response_from_html(html, filename_prefix=f"attendance_{safe_name}")
    except Exception:
        current_app.logger.exception("export_attendance_pdf failed")
        return jsonify({"status": "error", "message": "فشل تجهيز PDF"}), 500


@students_bp.route("/attendance/register/config")
@login_required
def attendance_register_config():
    """إعدادات تسجيل الحضور (عدد أسابيع الفصل للمقام الثابت)."""
    weeks = get_attendance_term_weeks()
    return jsonify({"status": "ok", "term_weeks": weeks})


def _parse_optional_teaching_group_id(raw) -> int | None | object:
    """None = غير مُرسل؛ int؛ أو 'bad' عند قيمة غير صالحة."""
    if raw in (None, ""):
        return None
    try:
        tgid = int(raw)
    except (TypeError, ValueError):
        return "bad"
    return tgid if tgid > 0 else None


@students_bp.route("/attendance/register/roster")
@login_required
def attendance_register_roster():
    """قائمة طلاب المقرر لأسبوع محدد مع نسبة الغياب."""
    course = (request.args.get("course") or request.args.get("course_name") or "").strip()
    week_raw = request.args.get("week")
    week_number = None
    if week_raw not in (None, ""):
        try:
            week_number = int(week_raw)
        except (TypeError, ValueError):
            return jsonify({"status": "error", "message": "رقم أسبوع غير صالح"}), 400
    tgid = _parse_optional_teaching_group_id(request.args.get("teaching_group_id"))
    if tgid == "bad":
        return jsonify({"status": "error", "message": "معرّف مجموعة غير صالح"}), 400
    result = build_registration_roster(
        get_connection,
        get_current_term,
        normalize_sid,
        course_name=course,
        week_number=week_number,
        teaching_group_id=tgid,
    )
    if not result.get("ok"):
        return result["response"]
    return jsonify({"status": "ok", **result["data"]})


@students_bp.route("/attendance/register/save", methods=["POST"])
@login_required
def attendance_register_save():
    """حفظ حضور أسبوع واحد لمقرر."""
    data = request.get_json(force=True) or {}
    course = (data.get("course_name") or data.get("course") or "").strip()
    try:
        week_number = int(data.get("week_number") or data.get("week"))
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "رقم أسبوع غير صالح"}), 400
    marks = data.get("marks") or data.get("students") or []
    tgid = _parse_optional_teaching_group_id(data.get("teaching_group_id"))
    if tgid == "bad":
        return jsonify({"status": "error", "message": "معرّف مجموعة غير صالح"}), 400
    result = save_registration_marks(
        get_connection,
        get_current_term,
        normalize_sid,
        course_name=course,
        week_number=week_number,
        marks=marks,
        teaching_group_id=tgid,
    )
    if not result.get("ok"):
        return result["response"]
    return jsonify({"status": "ok", "saved": result.get("saved", 0), **result["data"]})


@students_bp.route("/attendance_allowed_courses")
@login_required
def attendance_allowed_courses():
    """
    قائمة مقررات الحضور من التسجيل الفعلي (registrations).
    الجدول الدراسي اختياري — لا يُشترط اعتماده لظهور المقرر.
    """
    from backend.services.registration_roster import registration_attendance_course_rows

    user_role = (session.get("user_role") or "").strip()
    mode = (session.get(SESSION_ACTIVE_MODE) or "").strip().lower()
    effective_supervisor = current_supervisor_effective()
    role_for_scope = user_role
    if user_role == "head_of_department":
        if mode in ("", "head", "hod", "department_head"):
            role_for_scope = "head_of_department"
        elif effective_supervisor:
            role_for_scope = "supervisor"
        else:
            role_for_scope = "instructor"
    if not user_role:
        return jsonify({"status": "error", "message": "FORBIDDEN"}), 403

    role_bucket = attendance_export_role_bucket()
    actor = (session.get("user") or session.get("username") or "").strip()

    with get_connection() as conn:
        cur = conn.cursor()
        term_name, term_year = get_current_term(conn=conn)
        semester_label = f"{(term_name or '').strip()} {(term_year or '').strip()}".strip()
        if not semester_label:
            return jsonify(
                {"status": "error", "message": "لا يمكن تحديد الفصل الحالي", "code": "FORBIDDEN"}
            ), 403

        kwargs: dict = {
            "dept_scope_id": None,
            "role_bucket": role_bucket,
            "instructor_id": None,
            "instructor_name": None,
            "supervisor_instructor_id": None,
        }
        if attendance_uses_department_scope(role_bucket):
            kwargs["dept_scope_id"] = _effective_attendance_department_scope(conn)
        elif effective_supervisor:
            instructor_id = session.get("instructor_id")
            if not instructor_id:
                return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
            kwargs["supervisor_instructor_id"] = int(instructor_id)
        elif role_for_scope == "instructor":
            instructor_id = session.get("instructor_id")
            if not instructor_id:
                return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
            instr_row = cur.execute(
                "SELECT name FROM instructors WHERE id = ? LIMIT 1",
                (instructor_id,),
            ).fetchone()
            if not instr_row:
                return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
            kwargs["instructor_id"] = int(instructor_id)
            kwargs["instructor_name"] = instr_row[0]
        else:
            return jsonify({"status": "error", "message": "FORBIDDEN"}), 403

        rows = registration_attendance_course_rows(
            conn, cur, term_name, term_year, actor, **kwargs
        )
        from backend.services.attendance_export_core import expand_attendance_course_options

        instr_id = kwargs.get("instructor_id")
        courses = expand_attendance_course_options(
            conn,
            rows,
            semester=semester_label,
            role_bucket=role_bucket,
            instructor_id=int(instr_id) if instr_id is not None else None,
        )

    schedule_published = False
    try:
        with get_connection() as conn:
            schedule_published = get_schedule_published_at(conn) is not None
    except Exception:
        pass

    return jsonify({
        "status": "ok",
        "courses": courses,
        "schedule_published": schedule_published,
        "source": "registrations",
    })


# -----------------------------
# Eligible courses for registration
# -----------------------------
@students_bp.route("/eligible_courses")
@login_required
def eligible_courses():
    """
    المقررات المتاحة للطالب: عرض الفصل المعتمد فقط (term_course_offerings).
    إن لم يُعتمد العرض تُرجع eligible فارغة و offerings_published=False.
    schedule_published يبقى لاعتماد الجدول الزمني وليس لقائمة التسجيل.
    """
    sid = normalize_sid(request.args.get("student_id"))
    if not sid:
        return jsonify({
            "eligible": [],
            "completed": [],
            "schedule_published": False,
            "offerings_published": False,
        })

    try:
        with get_connection() as conn:
            cur = conn.cursor()
            published_at = get_schedule_published_at(conn)
            schedule_published = published_at is not None

            from backend.services.term_engine import ensure_term_engine_tables, parse_ops_term
            from backend.services.term_offerings import published_offered_course_names

            ensure_term_engine_tables(conn)
            term_name, term_year = get_current_term(conn=conn)
            parsed = parse_ops_term(term_name, term_year)
            term_key = (parsed or {}).get("term_key") or ""

            student_dept = None
            try:
                srow = cur.execute(
                    "SELECT department_id FROM students WHERE student_id = ? LIMIT 1",
                    (sid,),
                ).fetchone()
                if srow and srow[0] not in (None, ""):
                    student_dept = int(srow[0])
            except Exception:
                student_dept = None

            offered_names, offerings_published = published_offered_course_names(
                conn, term_key=term_key, department_id=student_dept
            )

            try:
                all_rows = cur.execute(
                    "SELECT course_name, COALESCE(course_code, ''), COALESCE(units, 0) FROM courses"
                ).fetchall()
                all_courses = [
                    {"course_name": str(r[0]).strip(), "course_code": r[1], "units": r[2]}
                    for r in all_rows
                    if str(r[0] or "").strip()
                ]
            except Exception:
                all_courses = []

            by_name = {c["course_name"]: c for c in all_courses}
            # أفضل درجة ناجحة (وليس آخر محاولة) + مطابقة الرمز/المعادل — نفس منطق المتطلبات
            match_ctx = _build_prereq_match_context(cur, sid)
            completed = []
            completed_seen: set[str] = set()
            for cn, _cc, _g in match_ctx.get("grade_rows") or []:
                cname = str(cn or "").strip()
                if not cname or cname in completed_seen:
                    continue
                raw, grade_val, _matched = _resolve_prereq_grade(match_ctx, cname)
                if raw != "passed":
                    continue
                completed_seen.add(cname)
                meta = by_name.get(cname) or {
                    "course_name": cname,
                    "course_code": "",
                    "units": 0,
                }
                completed.append({**meta, "grade": grade_val})

            if not offerings_published:
                return jsonify({
                    "eligible": [],
                    "completed": completed,
                    "schedule_published": schedule_published,
                    "offerings_published": False,
                })

            eligible = []
            for scn in sorted(offered_names):
                raw, _grade_val, _matched = _resolve_prereq_grade(match_ctx, scn)
                if raw == "passed":
                    continue
                eligible.append(by_name.get(scn) or {"course_name": scn, "course_code": "", "units": 0})

        return jsonify({
            "eligible": eligible,
            "completed": completed,
            "schedule_published": schedule_published,
            "offerings_published": True,
        })
    except Exception:
        current_app.logger.exception("eligible_courses failed")
        return jsonify({
            "eligible": [],
            "completed": [],
            "schedule_published": False,
            "offerings_published": False,
        })

# -----------------------------
# Timetable conflicts (robust)
# -----------------------------
def parse_time_range(value):
    """
    Accept formats:
      - "08:00-10:00"
      - "08:00 - 10:00"
      - "08:00" (treated as start only)
      - "08:00/10:00" etc.
    Return tuple (start, end) where end may be '' if not available.
    """
    if not value:
        return ("", "")
    v = str(value).strip()
    # try common delimiters
    for sep in ['-', '–', '—', '/', '\\', ' to ']:
        if sep in v:
            parts = [p.strip() for p in v.split(sep) if p.strip()]
            if len(parts) >= 2:
                return (parts[0], parts[1])
    # single time
    return (v, '')

def _group_flat_student_conflicts(conn, flat_rows):
    """
    حوّل صفوفاً مسطّحة {student_id, day, time, conflicting_sections}
    إلى تجميع slots كما تتوقعه الواجهة (day/start_time/end_time/entries).
    """
    cur = conn.cursor()
    rows = list(flat_rows or [])

    def _get(row, key):
        if isinstance(row, dict):
            return row.get(key) or ""
        try:
            return row[key] or ""
        except Exception:
            return ""

    student_ids = sorted({
        str(_get(r, "student_id")).strip()
        for r in rows
        if str(_get(r, "student_id")).strip()
    })
    name_map = {}
    if student_ids:
        try:
            q2 = "SELECT student_id, COALESCE(student_name,'') as student_name FROM students WHERE student_id IN ({})".format(
                ",".join("?" for _ in student_ids)
            )
            rows2 = cur.execute(q2, student_ids).fetchall()
            name_map = {r["student_id"]: r["student_name"] for r in rows2}
        except Exception:
            name_map = {}

    slots = {}
    for r in rows:
        sid = str(_get(r, "student_id")).strip()
        day = str(_get(r, "day")).strip()
        ts = str(_get(r, "time")).strip()
        sections = _get(r, "conflicting_sections")
        start, end = parse_time_range(ts)
        start = start or ""
        end = end or ""
        room = ""
        key = f"{day}|{start}|{end}|{room}"
        if key not in slots:
            slots[key] = {
                "day": day,
                "start_time": start,
                "end_time": end,
                "time": ts,
                "room": room,
                "entries": [],
            }
        slots[key]["entries"].append({
            "student_id": sid,
            "student_name": name_map.get(sid, ""),
            "course_name": sections,
            "section": "",
            "note": "",
        })
    return [s for s in slots.values() if s["entries"]]


def _filter_flat_student_conflicts_for_actor(conn, flat_rows):
    """
    عزل تعارضات الطلبة حسب نطاق الممثّل (رئيس قسم / مشرف / …).
    None = بلا تقييد (كلية)، set فارغ = لا نتائج.
    """
    role = (session.get("user_role") or "").strip()
    allowed = _get_allowed_student_ids_for_role(conn, role)
    if allowed is None:
        return list(flat_rows or [])
    if not allowed:
        return []

    def _sid(row):
        if isinstance(row, dict):
            return normalize_sid(row.get("student_id"))
        try:
            return normalize_sid(row["student_id"] if "student_id" in row.keys() else row[0])
        except Exception:
            try:
                return normalize_sid(getattr(row, "student_id", None))
            except Exception:
                return ""

    out = []
    for r in flat_rows or []:
        sid = _sid(r)
        if sid and sid in allowed:
            out.append(r)
    return out


def _group_scoped_student_conflicts(conn, flat_rows):
    """تجميع تعارضات الطلبة بعد تطبيق نطاق القسم/الدور."""
    return _group_flat_student_conflicts(
        conn, _filter_flat_student_conflicts_for_actor(conn, flat_rows)
    )


@students_bp.route("/timetable/conflicts")
@login_required
def timetable_conflicts():
    """
    Return conflicts grouped by (day, start, end, room).

    - الافتراضي (?live=1): حساب حي من التسجيلات + جدول schedule الحالي
      (لا يعتمد على «إنتاج الجداول» ولا على فراغ conflict_report).
    - ?live=0&source=report: قراءة conflict_report إن وُجدت صفوف، وإلا حساب حي.
    - رئيس القسم والمشرف يرون طلبتهم ضمن النطاق فقط.
    """
    try:
        live_raw = (request.args.get("live") or "1").strip().lower()
        want_live = live_raw not in ("0", "false", "no")
        want_report = (request.args.get("source") or "").strip().lower() in ("report", "conflict_report")

        with get_connection() as conn:
            cur = conn.cursor()

            if want_report and not want_live:
                try:
                    if table_exists(conn, "conflict_report"):
                        rows = cur.execute(
                            """
                            SELECT
                                COALESCE(student_id,'') AS student_id,
                                COALESCE(day,'') AS day,
                                COALESCE(time,'') AS time,
                                COALESCE(conflicting_sections,'') AS conflicting_sections
                            FROM conflict_report
                            """
                        ).fetchall()
                        if rows:
                            return jsonify({
                                "conflicts": _group_scoped_student_conflicts(conn, rows),
                                "source": "conflict_report",
                            })
                except Exception:
                    current_app.logger.exception("timetable/conflicts: conflict_report path failed")

            # حساب حي من التسجيلات × الجدول المعروض (schedule أولاً)
            try:
                flat = compute_per_student_conflicts(conn, prefer_schedule=True)
                return jsonify({
                    "conflicts": _group_scoped_student_conflicts(conn, flat),
                    "source": "live_schedule",
                })
            except Exception:
                current_app.logger.exception("timetable/conflicts: live compute failed")

            # --- Fallback: legacy robust parsing (may produce false positives) ---
            table_name = None
            for t in ("timetable", "schedule", "sessions"):
                if table_exists(conn, t):
                    table_name = t
                    break
            if not table_name:
                table_name = "schedule" if table_exists(conn, "schedule") else "timetable"

            col_names = fetch_table_columns(conn, table_name)

            has_start = "start_time" in col_names and "end_time" in col_names
            select_cols = []
            if "day" in col_names:
                select_cols.append("COALESCE(day, '') AS day")
            else:
                select_cols.append("COALESCE(weekday, '') AS day")
            if has_start:
                select_cols.append("COALESCE(start_time, '') AS start_time")
                select_cols.append("COALESCE(end_time, '') AS end_time")
            elif "time" in col_names:
                select_cols.append("COALESCE(time, '') AS time_single")
            elif "time_range" in col_names:
                select_cols.append("COALESCE(time_range, '') AS time_single")
            elif "timeslot" in col_names:
                select_cols.append("COALESCE(timeslot, '') AS time_single")
            else:
                select_cols.append("COALESCE(time, '') AS time_single")

            for cname in ("room", "course_name", "student_id", "section", "note"):
                if cname in col_names:
                    select_cols.append(f"COALESCE({cname}, '') AS {cname}")
                else:
                    select_cols.append(f"'' AS {cname}")

            q = f"SELECT {', '.join(select_cols)} FROM {table_name}"
            try:
                rows = cur.execute(q).fetchall()
            except Exception:
                current_app.logger.exception("timetable/conflicts: query failed (check table/columns)")
                return jsonify({"conflicts": [], "source": "legacy_empty"})

            allowed = _get_allowed_student_ids_for_role(conn, session.get("user_role"))

            slots = {}
            for r in rows:
                rowd = dict(r)
                day = rowd.get("day", "") or ""
                if "start_time" in rowd and "end_time" in rowd:
                    start = rowd.get("start_time", "") or ""
                    end = rowd.get("end_time", "") or ""
                else:
                    ts = rowd.get("time_single", "") or ""
                    start, end = parse_time_range(ts)
                room = rowd.get("room", "") or ""
                course = rowd.get("course_name", "") or ""
                sid = normalize_sid(rowd.get("student_id", "") or "")
                if allowed is not None:
                    if not sid or sid not in allowed:
                        continue
                section = rowd.get("section", "") or ""
                note = rowd.get("note", "") or ""

                key = f"{day}|{start}|{end}|{room}"
                slots.setdefault(key, {"day": day, "start_time": start, "end_time": end, "room": room, "entries": []})
                slots[key]["entries"].append({
                    "student_id": sid,
                    "student_name": "",
                    "course_name": course,
                    "section": section,
                    "note": note,
                })

            student_ids = sorted({e["student_id"] for s in slots.values() for e in s["entries"] if e["student_id"]})
            name_map = {}
            if student_ids:
                try:
                    q2 = "SELECT student_id, COALESCE(student_name,'') as student_name FROM students WHERE student_id IN ({})".format(
                        ",".join("?" for _ in student_ids)
                    )
                    rows2 = cur.execute(q2, student_ids).fetchall()
                    name_map = {r["student_id"]: r["student_name"] for r in rows2}
                except Exception:
                    current_app.logger.exception("timetable/conflicts: failed fetching student names")

            conflicts = []
            for k, s in slots.items():
                entries = s["entries"]
                unique_students = {e["student_id"] for e in entries if e["student_id"]}
                unique_course_sections = {(e["course_name"], e.get("section", "")) for e in entries}
                if len(entries) > 1 and (len(unique_students) > 1 or len(unique_course_sections) > 1):
                    for e in entries:
                        sid = e.get("student_id") or ""
                        e["student_name"] = name_map.get(sid, "")
                    s["key"] = k
                    conflicts.append(s)

            return jsonify({"conflicts": conflicts, "source": "legacy"})
    except Exception:
        current_app.logger.exception("timetable_conflicts failed outer")
        return jsonify({"conflicts": []})


# -----------------------------
# استيراد / تصدير بيانات الطلاب (موجودة سابقاً)
# -----------------------------
@students_bp.route("/export/excel")
@login_required
def students_export_excel():
    try:
        user_role = session.get("user_role")
        with get_connection() as conn:
            allowed_student_ids = _get_allowed_student_ids_for_role(conn, user_role)

        if allowed_student_ids is not None and not allowed_student_ids:
            return excel_response_from_df(
                pd.DataFrame(columns=[
                    "الرقم الدراسي",
                    "اسم الطالب",
                    "فصل الالتحاق",
                    "سنة الالتحاق",
                    "خطة التخرج",
                    "مرحلة المسار",
                    "رمز الشعبة",
                    "حالة القيد",
                    "فصل وسنة الإجراء",
                    "ملاحظة القيد",
                    "تاريخ آخر تغيير للحالة",
                ]),
                filename_prefix="students",
            )

        students = students_filtered_from_request(request)
        if allowed_student_ids is not None:
            students = [s for s in students if normalize_sid(s.get("student_id")) in allowed_student_ids]
        from backend.core.graduation_targets import build_graduation_plan_options

        rows_out = []
        with get_connection() as conn:
            for s in students:
                opts = build_graduation_plan_options(
                    conn,
                    student_id=s.get("student_id"),
                    department_id=s.get("department_id"),
                    current_legacy_plan=(s.get("graduation_plan") or "").strip(),
                )
                rows_out.append(
                    {
                        "الرقم الدراسي": s.get("student_id"),
                        "اسم الطالب": s.get("student_name") or "",
                        "فصل الالتحاق": (s.get("join_term") or "").strip(),
                        "سنة الالتحاق": (s.get("join_year") or "").strip(),
                        "خطة التخرج (تراثي)": (s.get("graduation_plan") or "").strip(),
                        "هدف وحدات القسم": opts.get("graduation_target_units")
                        if opts.get("graduation_target_units") is not None
                        else "",
                        "مرحلة المسار": (s.get("pathway_stage") or "").strip(),
                        "رمز الشعبة": (s.get("track_code") or "").strip(),
                        "حالة القيد": _enrollment_label_ar(s.get("enrollment_status")),
                        "فصل وسنة الإجراء": _format_status_action_period(
                            s.get("status_changed_term"), s.get("status_changed_year")
                        )
                        or "—",
                        "ملاحظة القيد": (s.get("status_reason") or "").strip(),
                        "تاريخ آخر تغيير للحالة": (s.get("status_changed_at") or "") or "—",
                    }
                )
        _cols = [
            "الرقم الدراسي",
            "اسم الطالب",
            "فصل الالتحاق",
            "سنة الالتحاق",
            "خطة التخرج (تراثي)",
            "هدف وحدات القسم",
            "مرحلة المسار",
            "رمز الشعبة",
            "حالة القيد",
            "فصل وسنة الإجراء",
            "ملاحظة القيد",
            "تاريخ آخر تغيير للحالة",
        ]
        df = pd.DataFrame(rows_out, columns=_cols) if rows_out else pd.DataFrame(columns=_cols)
        return excel_response_from_df(df, filename_prefix="students")
    except Exception:
        current_app.logger.exception("students_export_excel failed")
        return jsonify({"status": "error", "message": "فشل التصدير"}), 500

@students_bp.route("/export/pdf")
@login_required
def students_export_pdf():
    try:
        user_role = session.get("user_role")
        with get_connection() as conn:
            allowed_student_ids = _get_allowed_student_ids_for_role(conn, user_role)

        if allowed_student_ids is not None and not allowed_student_ids:
            generated_at = datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")
            summary = students_filter_summary_ar(request)
            html = render_template(
                "export_students.html",
                students=[],
                rows=[],
                filter_summary=summary,
                generated_at=generated_at,
            )
            return pdf_response_from_html(html, filename_prefix="students")

        students = students_filtered_from_request(request)
        if allowed_student_ids is not None:
            students = [s for s in students if normalize_sid(s.get("student_id")) in allowed_student_ids]
        rows = []
        for s in students:
            rows.append(
                {
                    "student_id": s.get("student_id"),
                    "student_name": s.get("student_name") or "",
                    "join_term": (s.get("join_term") or "").strip(),
                    "join_year": (s.get("join_year") or "").strip(),
                    "graduation_plan": (s.get("graduation_plan") or "").strip(),
                    "enrollment_label_ar": _enrollment_label_ar(s.get("enrollment_status")),
                    "status_action_period": _format_status_action_period(
                        s.get("status_changed_term"), s.get("status_changed_year")
                    )
                    or "—",
                    "status_reason": (s.get("status_reason") or "").strip(),
                    "status_changed_at": (s.get("status_changed_at") or "") or "—",
                }
            )
        generated_at = datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")
        summary = students_filter_summary_ar(request)
        html = render_template(
            "export_students.html",
            students=rows,
            rows=rows,
            filter_summary=summary,
            generated_at=generated_at,
        )
        return pdf_response_from_html(html, filename_prefix="students")
    except Exception:
        current_app.logger.exception("students_export_pdf failed")
        return jsonify({"status": "error", "message": "فشل التصدير إلى PDF"}), 500

@students_bp.route("/import/excel", methods=["POST"])
@rate_limit(max_requests=10, window_seconds=300, enabled=_RL_PROD, per_user=True)
@login_required
def students_import_excel():
    blocked = _forbid_student_mutation_if_needed()
    if blocked is not None:
        return blocked
    f = request.files.get("file")
    if not f:
        return jsonify({"status": "error", "message": "اختر ملف Excel أولاً"}), 400
    try:
        df = pd.read_excel(f)
        if df is None or df.empty:
            return jsonify({"status": "error", "message": "الملف فارغ — لا توجد صفوف للاستيراد"}), 400
        df = _prepare_students_import_dataframe(df)
        if not {"student_id", "student_name"}.issubset(set(df.columns)):
            return jsonify(
                {
                    "status": "error",
                    "message": (
                        "أعمدة مطلوبة غير موجودة. استخدم: student_id و student_name "
                        "(أو: الرقم الدراسي / اسم الطالب)"
                    ),
                }
            ), 400
        rows = df.to_dict(orient="records")
        imported_ids: list[str] = []
        with get_connection() as conn:
            cur = conn.cursor()
            for r in rows:
                sid = normalize_sid(r.get("student_id"))
                raw_name = r.get("student_name")
                try:
                    if raw_name is not None and pd.isna(raw_name):
                        name = ""
                    else:
                        name = str(raw_name or "").strip()
                except (TypeError, ValueError):
                    name = str(raw_name or "").strip()
                if not sid:
                    continue
                imported_ids.append(sid)
                if is_postgresql():
                    cur.execute(
                        """
                        INSERT INTO students (student_id, student_name)
                        VALUES (?, ?)
                        ON CONFLICT(student_id) DO UPDATE SET
                          student_name=excluded.student_name,
                          updated_at=CURRENT_TIMESTAMP
                        """,
                        (sid, name),
                    )
                else:
                    cur.execute(
                        """
                        INSERT INTO students (student_id, student_name) VALUES (?,?)
                        ON CONFLICT(student_id) DO UPDATE SET
                          student_name=excluded.student_name
                        """,
                        (sid, name),
                    )
            dept_id, prog_id = _resolve_student_import_department_binding(conn)
            department_bound = 0
            if dept_id is not None and imported_ids:
                department_bound = _bind_imported_students_department(
                    conn, imported_ids, dept_id, prog_id
                )
            conn.commit()
        _invalidate_students_list_cache()
        payload: dict = {"status": "ok", "imported": len(imported_ids)}
        if dept_id is not None:
            payload["department_id"] = dept_id
            payload["department_bound"] = department_bound
        return jsonify(payload), 200
    except Exception as e:
        current_app.logger.exception("students_import_excel failed")
        return jsonify({"status": "error", "message": f"فشل الاستيراد: {e}"}), 500


def compute_timetable_conflicts(conn):
    """Compute conflicts given an open DB connection.
    Returns list of conflict dicts analogous to the /timetable/conflicts route (but without jsonify)."""
    cur = conn.cursor()

    # detect table
    table_name = None
    for t in ("timetable", "schedule", "sessions"):
        if table_exists(conn, t):
            table_name = t
            break
    if not table_name:
        table_name = "schedule" if table_exists(conn, "schedule") else "timetable"

    col_names = fetch_table_columns(conn, table_name)

    has_start = 'start_time' in col_names and 'end_time' in col_names

    select_cols = []
    if 'day' in col_names:
        select_cols.append("COALESCE(day, '') AS day")
    else:
        select_cols.append("COALESCE(weekday, '') AS day")
    if has_start:
        select_cols.append("COALESCE(start_time, '') AS start_time")
        select_cols.append("COALESCE(end_time, '') AS end_time")
    elif 'time' in col_names:
        select_cols.append("COALESCE(time, '') AS time_single")
    elif 'time_range' in col_names:
        select_cols.append("COALESCE(time_range, '') AS time_single")
    elif 'timeslot' in col_names:
        select_cols.append("COALESCE(timeslot, '') AS time_single")
    else:
        select_cols.append("COALESCE(time, '') AS time_single")

    for cname in ("room", "course_name", "student_id", "section", "note"):
        if cname in col_names:
            select_cols.append(f"COALESCE({cname}, '') AS {cname}")
        else:
            select_cols.append(f"'' AS {cname}")

    q = f"SELECT {', '.join(select_cols)} FROM {table_name}"
    try:
        rows = cur.execute(q).fetchall()
    except Exception:
        return []

    slots = {}
    for r in rows:
        rowd = dict(r)
        day = rowd.get("day", "") or ""
        if "start_time" in rowd and "end_time" in rowd:
            start = rowd.get("start_time", "") or ""
            end = rowd.get("end_time", "") or ""
        else:
            ts = rowd.get("time_single", "") or ""
            start, end = parse_time_range(ts)
        room = rowd.get("room", "") or ""
        course = rowd.get("course_name", "") or ""
        sid = rowd.get("student_id", "") or ""
        section = rowd.get("section", "") or ""
        note = rowd.get("note", "") or ""

        key = f"{day}|{start}|{end}|{room}"
        slots.setdefault(key, {"day": day, "start_time": start, "end_time": end, "room": room, "entries": []})
        slots[key]["entries"].append({
            "student_id": sid,
            "student_name": "",
            "course_name": course,
            "section": section,
            "note": note
        })

    student_ids = sorted({e["student_id"] for s in slots.values() for e in s["entries"] if e["student_id"]})
    name_map = {}
    if student_ids:
        try:
            q2 = "SELECT student_id, COALESCE(student_name,'') as student_name FROM students WHERE student_id IN ({})".format(
                ",".join("?" for _ in student_ids)
            )
            rows2 = cur.execute(q2, student_ids).fetchall()
            name_map = {r["student_id"]: r["student_name"] for r in rows2}
        except Exception:
            name_map = {}

    conflicts = []
    for k, s in slots.items():
        entries = s["entries"]
        unique_students = {e["student_id"] for e in entries if e["student_id"]}
        unique_course_sections = {(e["course_name"], e.get("section", "")) for e in entries}
        if len(entries) > 1 and (len(unique_students) > 1 or len(unique_course_sections) > 1):
            for e in entries:
                sid = e.get("student_id") or ""
                e["student_name"] = name_map.get(sid, "")
            s["key"] = k
            conflicts.append(s)

    return conflicts


def compute_per_student_conflicts(conn, prefer_schedule=False):
    """
    Compute conflicts where a student has 2+ different courses at the same day/time.
    Returns list of dicts: { student_id, day, time, conflicting_sections, conflict_id }.

    عند توفر teaching_group_id: تُحسب فقط حصص مجموعة الطالب، وليس كل شعب المقرر.
    طالب بلا مجموعة لهذا المقرر لا تُحقَن أوقاته (يتجنب تضارباً وهمياً من كل الشعب).

    prefer_schedule=True: اقرأ من schedule أولاً (صفحة الجدول قبل/بدون إنتاج).
    وإلا: optimized_schedule إن وُجدت صفوف (لمطابقة شبكة النتائج)، وإلا schedule.
    عند أهمية التجميع بالمجموعة يُفضَّل schedule لأن optimized_schedule بلا teaching_group_id.
    """
    from backend.database.database import fetch_table_columns, table_exists

    cur = conn.cursor()
    sched_has_tg = False
    if table_exists(conn, "schedule"):
        try:
            sched_has_tg = "teaching_group_id" in {
                c.lower() for c in fetch_table_columns(conn, "schedule")
            }
        except Exception:
            sched_has_tg = False

    def _read_from(table, with_tg=False):
        try:
            tg_sel = ", teaching_group_id" if with_tg else ", NULL AS teaching_group_id"
            return cur.execute(
                f"""
                SELECT DISTINCT course_name, day, time{tg_sel}
                FROM {table}
                WHERE course_name IS NOT NULL AND course_name != ''
                AND day IS NOT NULL AND day != ''
                AND time IS NOT NULL AND time != ''
                """
            ).fetchall()
        except Exception:
            return []

    schedule_rows = []
    # عند وجود عمود المجموعة: فضّل schedule الحي (optimized بلا teaching_group_id)
    if prefer_schedule or sched_has_tg:
        schedule_rows = _read_from("schedule", with_tg=sched_has_tg)
        if not schedule_rows:
            schedule_rows = _read_from("optimized_schedule", with_tg=False)
    else:
        schedule_rows = _read_from("optimized_schedule", with_tg=False)
        if not schedule_rows:
            schedule_rows = _read_from("schedule", with_tg=sched_has_tg)

    if not schedule_rows:
        return []

    # course_name -> [(day, time)]  (كل الحصص / مقررات بلا مجموعات)
    # (course_name, tgid) -> [(day, time)]
    course_schedule = defaultdict(list)
    course_group_schedule = defaultdict(list)
    courses_with_groups: set[str] = set()
    for row in schedule_rows:
        if hasattr(row, "keys"):
            course_name = (row["course_name"] or "").strip()
            day = (row["day"] or "").strip()
            time = (row["time"] or "").strip()
            raw_tg = row["teaching_group_id"] if "teaching_group_id" in row.keys() else None
        else:
            course_name = (row[0] or "").strip() if row[0] else ""
            day = (row[1] or "").strip() if len(row) > 1 and row[1] else ""
            time = (row[2] or "").strip() if len(row) > 2 and row[2] else ""
            raw_tg = row[3] if len(row) > 3 else None
        try:
            tgid = int(raw_tg or 0)
        except (TypeError, ValueError):
            tgid = 0
        if course_name and day and time:
            course_schedule[course_name].append((day, time))
            if tgid > 0:
                course_group_schedule[(course_name, tgid)].append((day, time))
                courses_with_groups.add(course_name)

    def time_to_minutes(time_str):
        try:
            parts = str(time_str).strip().split(":")
            if len(parts) >= 2:
                h = int(parts[0])
                m = int(parts[1])
                return h * 60 + m
        except Exception:
            pass
        return None

    def parse_time_range(time_str):
        if not time_str:
            return None, None
        time_str = str(time_str).strip()
        for sep in ["-", "–", "—", "/", " to "]:
            if sep in time_str:
                parts = [p.strip() for p in time_str.split(sep, 1)]
                if len(parts) == 2:
                    start_min = time_to_minutes(parts[0])
                    end_min = time_to_minutes(parts[1])
                    if start_min is not None and end_min is not None:
                        if end_min < start_min:
                            start_min, end_min = end_min, start_min
                        return start_min, end_min
        single_min = time_to_minutes(time_str)
        return single_min, single_min

    reg_has_tg = False
    try:
        reg_has_tg = table_exists(conn, "registrations") and "teaching_group_id" in {
            c.lower() for c in fetch_table_columns(conn, "registrations")
        }
    except Exception:
        reg_has_tg = False

    try:
        if reg_has_tg:
            registrations = cur.execute(
                """
                SELECT student_id, course_name, teaching_group_id
                FROM registrations
                WHERE student_id IS NOT NULL
                AND student_id != ''
                AND course_name IS NOT NULL
                AND course_name != ''
                """
            ).fetchall()
        else:
            registrations = cur.execute(
                """
                SELECT DISTINCT student_id, course_name
                FROM registrations
                WHERE student_id IS NOT NULL
                AND student_id != ''
                AND course_name IS NOT NULL
                AND course_name != ''
                """
            ).fetchall()
    except Exception as e:
        import logging

        logging.getLogger(__name__).error("Error reading registrations: %s", e)
        return []

    student_schedule = defaultdict(lambda: defaultdict(list))
    for reg in registrations:
        if hasattr(reg, "keys"):
            student_id = (reg["student_id"] or "").strip()
            course_name = (reg["course_name"] or "").strip()
            raw_tg = reg["teaching_group_id"] if reg_has_tg and "teaching_group_id" in reg.keys() else None
        else:
            student_id = (reg[0] or "").strip() if reg[0] else ""
            course_name = (reg[1] or "").strip() if len(reg) > 1 and reg[1] else ""
            raw_tg = reg[2] if reg_has_tg and len(reg) > 2 else None
        try:
            tgid = int(raw_tg or 0)
        except (TypeError, ValueError):
            tgid = 0
        if not student_id or not course_name:
            continue

        if reg_has_tg and course_name in courses_with_groups:
            if tgid > 0:
                # مجموعة الطالب فقط — لا كل شعب المقرر
                slots = course_group_schedule.get((course_name, tgid)) or []
            else:
                # مسجّل بلا مجموعة على مقرر مقسّم: لا تضارب وهمي من كل الشعب
                slots = []
        else:
            slots = course_schedule.get(course_name) or []

        if not slots:
            continue

        for day, time_str in slots:
            start_min, end_min = parse_time_range(time_str)
            student_schedule[student_id][day].append(
                {
                    "course_name": course_name,
                    "time_str": time_str,
                    "start_min": start_min,
                    "end_min": end_min,
                }
            )

    conflicts = []
    conflict_id = 0
    for student_id, days_dict in student_schedule.items():
        for day, courses in days_dict.items():
            n = len(courses)
            for i in range(n):
                for j in range(i + 1, n):
                    course1 = courses[i]
                    course2 = courses[j]
                    if course1["course_name"] == course2["course_name"]:
                        continue
                    has_overlap = False
                    if (
                        course1["start_min"] is not None
                        and course1["end_min"] is not None
                        and course2["start_min"] is not None
                        and course2["end_min"] is not None
                    ):
                        latest_start = max(course1["start_min"], course2["start_min"])
                        earliest_end = min(course1["end_min"], course2["end_min"])
                        if latest_start < earliest_end:
                            has_overlap = True
                    elif course1["time_str"] == course2["time_str"] and course1["time_str"]:
                        has_overlap = True
                    if has_overlap:
                        conflict_id += 1
                        conflicting_courses = sorted(
                            [course1["course_name"], course2["course_name"]]
                        )
                        conflicts.append(
                            {
                                "conflict_id": conflict_id,
                                "student_id": student_id,
                                "day": day,
                                "time": course1["time_str"] or course2["time_str"] or "",
                                "conflicting_sections": ", ".join(conflicting_courses),
                            }
                        )

    return conflicts


def recompute_conflict_report(conn):
    """
    إعادة حساب تعارضات الجدول لجميع الطلبة وملء جدول conflict_report من جديد.
    يُستدعى بعد تغيير التسجيلات أو الجدول لضمان ظهور التعارضات (مثل طالبة حنين).
    """
    cur = conn.cursor()
    conflicts = compute_per_student_conflicts(conn)
    try:
        cur.execute("DELETE FROM conflict_report")
        for c in conflicts:
            cur.execute(
                """INSERT INTO conflict_report (student_id, day, time, conflicting_sections) VALUES (?, ?, ?, ?)""",
                (
                    c.get("student_id") or "",
                    c.get("day") or "",
                    c.get("time") or "",
                    c.get("conflicting_sections") or "",
                ),
            )
        conn.commit()
        return len(conflicts)
    except Exception:
        conn.rollback()
        raise


def compute_student_conflicts(conn):
    """Detect conflicts where a student has 2+ schedule entries at the same day/time.
    Uses registrations JOIN schedule to detect overlapping enrollments. Returns flat rows:
    [{ student_id, day, time, conflicting_sections }, ...]
    """
    cur = conn.cursor()
    # Build a flexible day/time expression covering common column names
    day_expr = "COALESCE(s.day, s.weekday, '')"
    time_expr = "COALESCE(s.start_time, s.time, s.time_range, s.timeslot, '')"

    q = f"""
        SELECT r.student_id as student_id,
               {day_expr} as day,
               {time_expr} as time,
               GROUP_CONCAT(s.course_name || CASE WHEN COALESCE(s.section,'')<>'' THEN '('||COALESCE(s.section,'')||')' ELSE '' END, ' | ') as conflicting_sections,
               COUNT(*) as cnt
        FROM registrations r
        JOIN schedule s ON r.course_name = s.course_name
        WHERE COALESCE(r.student_id, '') <> ''
        GROUP BY r.student_id, day, time
        HAVING COUNT(*) > 1
    """
    try:
        rows = cur.execute(q).fetchall()
    except Exception:
        return []

    out = []
    for r in rows:
        out.append({
            'student_id': r['student_id'] or '',
            'day': r['day'] or '',
            'time': r['time'] or '',
            'conflicting_sections': r['conflicting_sections'] or ''
        })
    return out
