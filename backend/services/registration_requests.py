import datetime
from flask import Blueprint, request, jsonify, session

from backend.database.database import is_postgresql, fetch_table_columns
from backend.services.utilities import get_connection
from backend.core.auth import login_required, role_required, current_supervisor_effective
from backend.core.auth_roles import _normalize_role
from backend.core.feature_flags import registration_program_course_mode
from backend.core.security import rate_limit, rate_limit_prod_enabled
from backend.services.registration_policy import map_courses_to_program_courses, check_program_prereqs, check_general_sections_capacity


registration_requests_bp = Blueprint("registration_requests", __name__)
_RL_PROD = rate_limit_prod_enabled()

_REVIEWER_ROLES = (
    "admin",
    "admin_main",
    "system_admin",
    "supervisor",
    "head_of_department",
)

_ROLE_LABEL_AR = {
    "admin": "إدارة النظام",
    "admin_main": "المسؤول الرئيسي",
    "system_admin": "مسؤول النظام",
    "supervisor": "المشرف الأكاديمي",
    "head_of_department": "رئيس القسم",
    "instructor": "أستاذ",
    "student": "طالب",
}

_STATUS_LABEL_AR = {
    "pending": "قيد المراجعة",
    "approved": "معتمد (غير منفّذ)",
    "executed": "منفّذ",
    "rejected": "مرفوض",
}


def _current_user() -> str:
    return session.get("user") or session.get("username") or ""


def _raw_role() -> str:
    return _normalize_role((session.get("user_role") or "").strip())


def _role_label_ar(role: str | None) -> str:
    r = _normalize_role((role or "").strip())
    return _ROLE_LABEL_AR.get(r, r or "—")


def _review_scope(conn) -> tuple[str, object] | tuple[None, object]:
    """نطاق مراجع الطلبات: all | department | advisees.

    يعتمد الدور المخزَّن (لا effective admin لرئيس القسم) حتى لا يرى طلبات كلية كاملة.
    """
    role = _raw_role()
    if role in ("admin", "admin_main", "system_admin"):
        return "all", None
    if role == "head_of_department":
        from backend.core.department_scope_policy import resolve_effective_department_scope_id

        dept = resolve_effective_department_scope_id(conn, _current_user())
        if dept is None:
            return None, (
                jsonify({
                    "status": "error",
                    "message": "تعذّر تحديد قسم رئيس القسم — لا يمكن عرض الطلبات.",
                    "code": "HOD_SCOPE_MISSING",
                }),
                403,
            )
        return "department", int(dept)
    if role == "supervisor" or current_supervisor_effective():
        instructor_id = session.get("instructor_id")
        if not instructor_id:
            return None, (
                jsonify({"status": "error", "message": "FORBIDDEN", "code": "SUPERVISOR_SCOPE_MISSING"}),
                403,
            )
        return "advisees", int(instructor_id)
    return None, (jsonify({"status": "error", "message": "FORBIDDEN"}), 403)


def _department_student_ids(conn, dept_id: int) -> set[str]:
    try:
        from backend.core.department_scope_policy import student_ids_for_department

        return set(student_ids_for_department(conn, int(dept_id)) or set())
    except Exception:
        rows = conn.cursor().execute(
            "SELECT student_id FROM students WHERE department_id = ?",
            (int(dept_id),),
        ).fetchall() or []
        out: set[str] = set()
        for r in rows:
            sid = str((r["student_id"] if hasattr(r, "keys") else r[0]) or "").strip()
            if sid:
                out.add(sid)
        return out


def _apply_review_scope_sql(conn, q: str, params: list, scope_kind: str, scope_val) -> tuple[str, list]:
    if scope_kind == "advisees":
        q += """
            AND student_id IN (
                SELECT student_id FROM student_supervisor WHERE instructor_id = ?
            )
        """
        params.append(scope_val)
    elif scope_kind == "department":
        ids = sorted(_department_student_ids(conn, int(scope_val)))
        if not ids:
            q += " AND 1=0"
        else:
            placeholders = ",".join("?" for _ in ids)
            q += f" AND student_id IN ({placeholders})"
            params.extend(ids)
    return q, params


def _can_review_student(conn, student_id: str, scope_kind: str, scope_val) -> bool:
    sid = (student_id or "").strip()
    if not sid:
        return False
    if scope_kind == "all":
        return True
    cur = conn.cursor()
    if scope_kind == "advisees":
        row = cur.execute(
            """
            SELECT 1 FROM student_supervisor
            WHERE student_id = ? AND instructor_id = ?
            LIMIT 1
            """,
            (sid, scope_val),
        ).fetchone()
        return row is not None
    if scope_kind == "department":
        return sid in _department_student_ids(conn, int(scope_val))
    return False


def _lookup_user_role(conn, username: str) -> str:
    un = (username or "").strip()
    if not un:
        return ""
    try:
        row = conn.cursor().execute(
            "SELECT role FROM users WHERE lower(username) = lower(?) LIMIT 1",
            (un,),
        ).fetchone()
        if not row:
            return ""
        return _normalize_role(str((row["role"] if hasattr(row, "keys") else row[0]) or ""))
    except Exception:
        return ""


def _serialize_request_row(conn, r) -> dict:
    reviewed_by = r["reviewed_by"]
    reviewer_role = _lookup_user_role(conn, reviewed_by) if reviewed_by else ""
    status = r["status"]
    if status == "pending":
        decision_ar = "بانتظار المراجعة — المشرف الأكاديمي أو رئيس القسم أو الإدارة"
        decision_by = None
    else:
        decision_by = reviewed_by or "—"
        decision_ar = (
            f"{_STATUS_LABEL_AR.get(status, status)} بواسطة "
            f"{decision_by}"
            + (f" ({_role_label_ar(reviewer_role)})" if reviewer_role else "")
        )
    return {
        "id": r["id"],
        "student_id": r["student_id"],
        "term": r["term"],
        "course_name": r["course_name"],
        "action": r["action"],
        "action_ar": "إضافة" if r["action"] == "add" else "إسقاط",
        "status": status,
        "status_ar": _STATUS_LABEL_AR.get(status, status),
        "requested_by": r["requested_by"],
        "reviewed_by": reviewed_by,
        "reviewed_by_role": reviewer_role or None,
        "reviewed_by_role_ar": _role_label_ar(reviewer_role) if reviewer_role else None,
        "decision_ar": decision_ar,
        "request_reason": r["request_reason"],
        "review_note": r["review_note"],
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


def _add_drop_operation(action: str) -> str:
    from backend.services.term_engine import OP_ADD_COURSE, OP_DROP_COURSE

    return OP_ADD_COURSE if action == "add" else OP_DROP_COURSE


def _term_guard(conn, action: str, semester: str, student_id: str | None = None):
    from backend.services.term_closure import TermClosedError
    from backend.services.term_engine import (
        TermOperationError,
        assert_term_operation_for_request,
        http_term_blocked,
    )

    try:
        assert_term_operation_for_request(
            conn,
            operation=_add_drop_operation(action),
            semester=semester,
            actor=_current_user(),
            student_id=student_id,
        )
        return None
    except (TermOperationError, TermClosedError) as exc:
        return http_term_blocked(exc)


def _operation_availability(conn, *, operation: str, semester: str, student_id: str) -> dict:
    from backend.services.term_closure import TermClosedError
    from backend.services.term_engine import TermOperationError, assert_term_operation_for_request

    try:
        assert_term_operation_for_request(
            conn,
            operation=operation,
            semester=semester or None,
            actor=_current_user(),
            student_id=student_id,
        )
        return {"open": True, "message": None, "code": None}
    except (TermOperationError, TermClosedError) as exc:
        code = getattr(exc, "code", None) or "TERM_BLOCKED"
        return {"open": False, "message": str(exc), "code": code}


def _current_ops_term(conn) -> str:
    from backend.services.utilities import get_current_term

    try:
        name, year = get_current_term(conn=conn)
        return f"{(name or '').strip()} {(year or '').strip()}".strip()
    except Exception:
        return ""


def _student_department_id(conn, student_id: str) -> int | None:
    try:
        row = conn.cursor().execute(
            "SELECT department_id FROM students WHERE student_id = ? LIMIT 1",
            (student_id,),
        ).fetchone()
        if not row:
            return None
        raw = row["department_id"] if hasattr(row, "keys") else row[0]
        if raw in (None, ""):
            return None
        return int(raw)
    except Exception:
        return None


def _student_offering_gate(conn, *, student_id: str, course_name: str) -> tuple[bool, dict]:
    """بوابة إضافة المقرر: يعتمد رئيس القسم عرض المقررات للقسم."""
    from backend.services.term_engine import ensure_term_engine_tables, parse_ops_term
    from backend.services.term_offerings import published_offered_course_names
    from backend.services.utilities import get_current_term

    ensure_term_engine_tables(conn)
    term_name, term_year = get_current_term(conn=conn)
    parsed = parse_ops_term(term_name, term_year) or {}
    term_key = (parsed.get("term_key") or "").strip()
    dept_id = _student_department_id(conn, student_id)
    offered, published = published_offered_course_names(
        conn, term_key=term_key, department_id=dept_id
    )
    meta = {
        "offerings_published": bool(published),
        "term_key": term_key,
        "department_id": dept_id,
        "offered_count": len(offered or []),
    }
    if not published:
        return False, {
            **meta,
            "code": "OFFERINGS_NOT_PUBLISHED",
            "message": "لم يعتمد رئيس القسم عرض المقررات لهذا الفصل بعد — لا يمكن طلب الإضافة حالياً.",
        }
    cname = (course_name or "").strip()
    if cname and cname not in offered:
        return False, {
            **meta,
            "code": "COURSE_NOT_OFFERED",
            "message": f"المقرر «{cname}» غير مدرج في عرض القسم المعتمد.",
        }
    return True, meta


def _student_registered_courses(conn, student_id: str, term: str) -> list[dict]:
    cur = conn.cursor()
    cols = {c.lower() for c in fetch_table_columns(conn, "registrations")}
    if "semester" in cols and term:
        rows = cur.execute(
            """
            SELECT course_name, COALESCE(semester, '') AS semester
            FROM registrations
            WHERE student_id = ? AND TRIM(COALESCE(semester, '')) = ?
            ORDER BY course_name
            """,
            (student_id, term.strip()),
        ).fetchall() or []
    else:
        rows = cur.execute(
            """
            SELECT course_name, COALESCE(semester, '') AS semester
            FROM registrations
            WHERE student_id = ?
            ORDER BY course_name
            """,
            (student_id,),
        ).fetchall() or []
    out = []
    for r in rows:
        if hasattr(r, "keys"):
            name = (r["course_name"] or "").strip()
            sem = (r["semester"] or "").strip() if "semester" in r.keys() else ""
        else:
            name = (r[0] or "").strip()
            sem = (r[1] or "").strip() if len(r) > 1 else ""
        if name:
            out.append({"course_name": name, "semester": sem})
    return out


def _session_student_id() -> str:
    return (session.get("student_id") or session.get("user") or "").strip()


@registration_requests_bp.route("/registration_requests/create", methods=["POST"])
@rate_limit(max_requests=60, window_seconds=60, enabled=_RL_PROD, per_user=True)
@login_required
def create_request():
    data = request.get_json(force=True) or {}
    student_id = (data.get("student_id") or "").strip()
    term = (data.get("term") or "").strip()
    course_name = (data.get("course_name") or "").strip()
    action = (data.get("action") or "").strip()
    reason = (data.get("reason") or data.get("request_reason") or "").strip()

    if action not in ("add", "drop"):
        return jsonify({"status": "error", "message": "action غير صالح"}), 400
    if not student_id or not course_name:
        return jsonify({"status": "error", "message": "student_id و course_name مطلوبة"}), 400

    # الطالب فقط يمكنه إنشاء طلب، ولـنفسه فقط
    user_role = session.get("user_role")
    if user_role != "student":
        return jsonify({"status": "error", "message": "FORBIDDEN"}), 403

    sid_session = _session_student_id()
    if sid_session != student_id:
        return jsonify({"status": "error", "message": "لا يمكنك إنشاء طلب لطالب آخر"}), 403

    from backend.core.enrollment_status_policy import is_operational_enrollment, lookup_student_enrollment_status

    if not is_operational_enrollment(lookup_student_enrollment_status(student_id)):
        return jsonify({
            "status": "error",
            "message": "لا يمكن إنشاء طلب إضافة/إسقاط لطالب غير مسجّل (خريج أو إيقاف قيد أو سحب ملف).",
            "code": "ENROLLMENT_INACTIVE",
        }), 400

    requested_by = _current_user()

    with get_connection() as conn:
        if not term:
            term = _current_ops_term(conn)
        if not term:
            return jsonify({"status": "error", "message": "تعذّر تحديد الفصل الحالي"}), 400

        blocked = _term_guard(conn, action, term, student_id)
        if blocked:
            return blocked

        if action == "add":
            ok_offer, offer_meta = _student_offering_gate(
                conn, student_id=student_id, course_name=course_name
            )
            if not ok_offer:
                return jsonify({
                    "status": "error",
                    "message": offer_meta.get("message") or "عرض المقررات غير متاح",
                    "code": offer_meta.get("code") or "OFFERINGS_BLOCKED",
                    "offerings_published": offer_meta.get("offerings_published"),
                }), 400
        else:
            registered = {
                r["course_name"] for r in _student_registered_courses(conn, student_id, term)
            }
            if course_name not in registered:
                return jsonify({
                    "status": "error",
                    "message": f"المقرر «{course_name}» غير مسجّل لديك في الفصل الحالي ولا يمكن إسقاطه.",
                    "code": "NOT_REGISTERED",
                }), 400

        pending = conn.cursor().execute(
            """
            SELECT id FROM registration_requests
            WHERE student_id = ? AND term = ? AND course_name = ? AND action = ?
              AND status = 'pending'
            LIMIT 1
            """,
            (student_id, term, course_name, action),
        ).fetchone()
        if pending:
            return jsonify({
                "status": "error",
                "message": "يوجد طلب معلّق بنفس المقرر والإجراء — انتظر المراجعة.",
                "code": "DUPLICATE_PENDING",
                "id": int(pending["id"] if hasattr(pending, "keys") else pending[0]),
            }), 409

        cur = conn.cursor()
        if is_postgresql():
            row_new = cur.execute(
                """
                INSERT INTO registration_requests
                (student_id, term, course_name, action, status, requested_by, request_reason)
                VALUES (?,?,?,?, 'pending', ?, ?)
                RETURNING id
                """,
                (student_id, term, course_name, action, requested_by, reason or None),
            ).fetchone()
            req_id = int(row_new[0]) if row_new else 0
        else:
            cur.execute(
                """
                INSERT INTO registration_requests
                (student_id, term, course_name, action, status, requested_by, request_reason)
                VALUES (?,?,?,?, 'pending', ?, ?)
                """,
                (student_id, term, course_name, action, requested_by, reason or None),
            )
            req_id = int(cur.lastrowid or 0)
        conn.commit()

    return jsonify({"status": "ok", "id": req_id, "term": term, "message": "تم إرسال الطلب للمراجعة"}), 200


@registration_requests_bp.route("/registration_requests/mine", methods=["GET"])
@rate_limit(max_requests=120, window_seconds=60, enabled=_RL_PROD, per_user=True)
@login_required
def list_my_requests():
    if (session.get("user_role") or "") != "student":
        return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
    student_id = _session_student_id()
    if not student_id:
        return jsonify({"status": "error", "message": "تعذّر تحديد هوية الطالب"}), 400

    term = (request.args.get("term") or "").strip()
    status = (request.args.get("status") or "").strip()
    q = """
        SELECT id, student_id, term, course_name, action, status,
               requested_by, reviewed_by, request_reason, review_note,
               created_at, updated_at
        FROM registration_requests
        WHERE student_id = ?
    """
    params: list = [student_id]
    if term:
        q += " AND term = ?"
        params.append(term)
    if status in ("pending", "approved", "rejected", "executed"):
        q += " AND status = ?"
        params.append(status)
    q += " ORDER BY created_at DESC, id DESC LIMIT 200"

    with get_connection() as conn:
        rows = conn.cursor().execute(q, params).fetchall() or []
        out = [_serialize_request_row(conn, r) for r in rows]
    return jsonify({"status": "ok", "student_id": student_id, "items": out})


@registration_requests_bp.route("/registration_requests/student_context", methods=["GET"])
@rate_limit(max_requests=120, window_seconds=60, enabled=_RL_PROD, per_user=True)
@login_required
def student_request_context():
    """سياق واجهة الطالب: نوافذ الإضافة/الإسقاط + عرض القسم + المقررات."""
    if (session.get("user_role") or "") != "student":
        return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
    student_id = _session_student_id()
    if not student_id:
        return jsonify({"status": "error", "message": "تعذّر تحديد هوية الطالب"}), 400

    from backend.services.term_engine import OP_ADD_COURSE, OP_DROP_COURSE, ensure_term_engine_tables, parse_ops_term
    from backend.services.term_offerings import published_offered_course_names
    from backend.services.utilities import get_current_term

    with get_connection() as conn:
        ensure_term_engine_tables(conn)
        term = _current_ops_term(conn)
        term_name, term_year = get_current_term(conn=conn)
        parsed = parse_ops_term(term_name, term_year) or {}
        term_key = (parsed.get("term_key") or "").strip()
        dept_id = _student_department_id(conn, student_id)

        add_av = _operation_availability(
            conn, operation=OP_ADD_COURSE, semester=term, student_id=student_id
        )
        drop_av = _operation_availability(
            conn, operation=OP_DROP_COURSE, semester=term, student_id=student_id
        )

        offered_names, offerings_published = published_offered_course_names(
            conn, term_key=term_key, department_id=dept_id
        )
        registered = _student_registered_courses(conn, student_id, term)
        registered_names = {r["course_name"] for r in registered}

        eligible = []
        if offerings_published:
            cur = conn.cursor()
            try:
                course_rows = cur.execute(
                    "SELECT course_name, COALESCE(course_code, ''), COALESCE(units, 0) FROM courses"
                ).fetchall() or []
                by_name = {
                    str(r[0]).strip(): {
                        "course_name": str(r[0]).strip(),
                        "course_code": r[1] or "",
                        "units": int(r[2] or 0),
                    }
                    for r in course_rows
                    if str(r[0] or "").strip()
                }
            except Exception:
                by_name = {}
            for name in sorted(offered_names):
                if name in registered_names:
                    continue
                eligible.append(
                    by_name.get(name) or {"course_name": name, "course_code": "", "units": 0}
                )

        pending_n = conn.cursor().execute(
            """
            SELECT COUNT(*) FROM registration_requests
            WHERE student_id = ? AND status = 'pending'
            """,
            (student_id,),
        ).fetchone()
        pending_count = int(pending_n[0] if pending_n else 0)

    add_allowed = bool(add_av["open"] and offerings_published)
    add_block = None
    if not offerings_published:
        add_block = "لم يعتمد رئيس القسم عرض المقررات لهذا الفصل بعد."
    elif not add_av["open"]:
        add_block = add_av["message"] or "نافذة الإضافة مغلقة."

    return jsonify({
        "status": "ok",
        "student_id": student_id,
        "term": term,
        "term_key": term_key,
        "department_id": dept_id,
        "add": {
            "window_open": bool(add_av["open"]),
            "offerings_published": bool(offerings_published),
            "allowed": add_allowed,
            "message": add_block,
            "code": None if add_allowed else (
                "OFFERINGS_NOT_PUBLISHED" if not offerings_published else add_av.get("code")
            ),
        },
        "drop": {
            "window_open": bool(drop_av["open"]),
            "allowed": bool(drop_av["open"]),
            "message": None if drop_av["open"] else (drop_av["message"] or "نافذة الإسقاط مغلقة."),
            "code": drop_av.get("code"),
        },
        "eligible_courses": eligible,
        "registered_courses": registered,
        "pending_count": pending_count,
    })


@registration_requests_bp.route("/registration_requests/list", methods=["GET"])
@role_required(*_REVIEWER_ROLES)
def list_requests():
    raw_role = _raw_role()
    is_supervisor = current_supervisor_effective()
    # منع الأستاذ غير المشرف من هذا المسار (ما لم يكن رئيس قسم)
    if raw_role == "instructor" and not is_supervisor:
        return jsonify({"status": "error", "message": "FORBIDDEN"}), 403

    student_id = (request.args.get("student_id") or "").strip()
    term = (request.args.get("term") or "").strip()
    action = (request.args.get("action") or "").strip()
    status = (request.args.get("status") or "").strip()

    q = """
        SELECT id, student_id, term, course_name, action, status,
               requested_by, reviewed_by, request_reason, review_note,
               created_at, updated_at
        FROM registration_requests
        WHERE 1=1
    """
    params: list = []

    with get_connection() as conn:
        scope_kind, scope_val = _review_scope(conn)
        if scope_kind is None:
            return scope_val  # type: ignore[return-value]
        q, params = _apply_review_scope_sql(conn, q, params, scope_kind, scope_val)
        if student_id:
            q += " AND student_id = ?"
            params.append(student_id)
        if term:
            q += " AND term = ?"
            params.append(term)
        if action in ("add", "drop"):
            q += " AND action = ?"
            params.append(action)
        if status in ("pending", "approved", "rejected", "executed"):
            q += " AND status = ?"
            params.append(status)
        q += " ORDER BY created_at DESC, id DESC"

        rows = conn.cursor().execute(q, params).fetchall()
        out = [_serialize_request_row(conn, r) for r in rows]

    scope_label = {
        "all": "كل الكلية (إدارة)",
        "department": "طلاب القسم (رئيس القسم)",
        "advisees": "الطلاب المشمولون بالإشراف",
    }.get(scope_kind, scope_kind)

    return jsonify({
        "status": "ok",
        "items": out,
        "viewer_role": raw_role,
        "viewer_role_ar": _role_label_ar(raw_role),
        "scope": scope_kind,
        "scope_ar": scope_label,
        "policy_ar": (
            "الموافقة/الرفض متاحة للمشرف الأكاديمي (طلابه)، "
            "ورئيس القسم (طلاب قسمه)، والإدارة (الكلية). "
            "يُحفظ اسم من اتخذ القرار في حقل reviewed_by."
        ),
    })


def _execute_registration_change(
    conn,
    student_id: str,
    course_name: str,
    action: str,
    *,
    reason: str | None = None,
    notes: str = "request_execute",
):
    """
    تنفيذ الإضافة/الإسقاط فعلياً على جدول registrations مع تسجيل العملية في سجل التغييرات.
    """
    from backend.services.students import normalize_sid

    sid = normalize_sid(student_id)
    cur = conn.cursor()

    rows = cur.execute(
        "SELECT course_name FROM registrations WHERE student_id = ?",
        (sid,),
    ).fetchall()
    current = {r[0] for r in rows}
    old_pc_rows = cur.execute(
        "SELECT program_course_id FROM registrations WHERE student_id = ? AND program_course_id IS NOT NULL",
        (sid,),
    ).fetchall()
    old_pc_ids = {int(r[0]) for r in old_pc_rows if r and r[0] not in (None, "")}

    # حد الوحدات 12-19 (إلزامي). المشرف لا يمكنه التجاوز، الأدمن يمكنه بشرط ملاحظة الموافقة.
    role = session.get("user_role") or ""
    # حساب الوحدات بعد التغيير المقترح
    proposed = set(current)
    if action == "add":
        proposed.add(course_name)
    elif action == "drop" and course_name in proposed:
        proposed.remove(course_name)
    # جلب وحدات ورموز المقررات دفعة واحدة (يشمل المقرر المُنفَّذ حتى لو خرج من مجموعة proposed بعد الإسقاط)
    meta_names = proposed | {course_name}
    course_lookup: dict[str, tuple[str, int]] = {}
    try:
        if meta_names:
            lst = list(meta_names)
            placeholders = ",".join("?" for _ in lst)
            rows_u = cur.execute(
                f"""
                SELECT course_name, COALESCE(course_code,'') AS course_code,
                       COALESCE(units,0) AS units
                FROM courses
                WHERE course_name IN ({placeholders})
                """,
                lst,
            ).fetchall()
            for r in rows_u:
                course_lookup[r[0]] = ((r[1] or "").strip(), int(r[2] or 0))
    except Exception:
        course_lookup = {}

    total_units = 0
    try:
        total_units = sum(course_lookup.get(c, ("", 0))[1] for c in proposed)
    except Exception:
        total_units = 0
    if total_units and (total_units < 12 or total_units > 19):
        if role not in ("admin", "admin_main", "system_admin"):
            raise ValueError(f"UNITS_LIMIT: إجمالي الوحدات ({total_units}) خارج 12-19 ولا يمكن تنفيذه بواسطة {role or 'user'}.")

    # Sprint B checks (warn/enforce)
    plan_mode = registration_program_course_mode()
    if plan_mode != "off":
        proposed_list = sorted([c for c in proposed if c])
        pc_map, bind_warn = map_courses_to_program_courses(cur, sid, proposed_list)
        plan_warns = list(bind_warn or [])
        plan_warns.extend(check_program_prereqs(cur, sid, pc_map))
        try:
            from backend.services.utilities import get_current_term

            term_name, term_year = get_current_term(conn=conn)
            term_label = f"{term_name} {term_year}".strip()
        except Exception:
            term_label = ""
        plan_warns.extend(
            check_general_sections_capacity(
                cur,
                selected_pc_map=pc_map,
                old_pc_ids=old_pc_ids,
                term_label=term_label,
            )
        )
        if plan_mode == "enforce" and plan_warns:
            raise ValueError("PROGRAM_COURSE_POLICY: " + " | ".join(plan_warns[:3]))

    if action == "add":
        if course_name in current:
            return
        if plan_mode != "off":
            pc_map_one, _ = map_courses_to_program_courses(cur, sid, [course_name])
            pcid = pc_map_one.get(course_name)
        else:
            pcid = None
        try:
            from backend.services.utilities import get_current_term
            tname, tyear = get_current_term(conn=conn)
            reg_sem = f"{(tname or '').strip()} {(tyear or '').strip()}".strip()
        except Exception:
            reg_sem = ""
        try:
            from backend.services import teaching_groups as tg_svc
            gid = tg_svc.resolve_teaching_group_for_registration(
                conn,
                student_id=sid,
                course_name=course_name,
                semester=reg_sem,
                teaching_group_id=None,
                require_explicit_for_split=True,
            )
        except ValueError as ve:
            raise ValueError(f"TEACHING_GROUP_REQUIRED: {ve}") from ve
        reg_cols = {c.lower() for c in fetch_table_columns(conn, "registrations")}
        if "teaching_group_id" in reg_cols and "semester" in reg_cols:
            cur.execute(
                "INSERT INTO registrations (student_id, course_name, program_course_id, teaching_group_id, semester) "
                "VALUES (?,?,?,?,?) ON CONFLICT (student_id, course_name, semester) DO NOTHING",
                (sid, course_name, int(pcid) if pcid is not None else None, gid, reg_sem or ""),
            )
        elif "teaching_group_id" in reg_cols:
            cur.execute(
                "INSERT INTO registrations (student_id, course_name, program_course_id, teaching_group_id) VALUES (?,?,?,?) ON CONFLICT (student_id, course_name) DO NOTHING",
                (sid, course_name, int(pcid) if pcid is not None else None, gid),
            )
        elif "semester" in reg_cols and pcid is not None:
            cur.execute(
                "INSERT INTO registrations (student_id, course_name, program_course_id, semester) VALUES (?,?,?,?) "
                "ON CONFLICT (student_id, course_name, semester) DO NOTHING",
                (sid, course_name, int(pcid), reg_sem or ""),
            )
        elif "semester" in reg_cols:
            cur.execute(
                "INSERT INTO registrations (student_id, course_name, semester) VALUES (?,?,?) "
                "ON CONFLICT (student_id, course_name, semester) DO NOTHING",
                (sid, course_name, reg_sem or ""),
            )
        elif pcid is not None:
            cur.execute(
                "INSERT INTO registrations (student_id, course_name, program_course_id) VALUES (?,?,?) ON CONFLICT (student_id, course_name) DO NOTHING",
                (sid, course_name, int(pcid)),
            )
        else:
            cur.execute(
                "INSERT INTO registrations (student_id, course_name) VALUES (?,?) ON CONFLICT (student_id, course_name) DO NOTHING",
                (sid, course_name),
            )
        try:
            from backend.services.term_basket import stamp_registration_semester

            stamp_registration_semester(cur, conn, sid, course_name, reg_sem)
        except Exception:
            pass
    elif action == "drop":
        if course_name not in current:
            return
        cur.execute(
            "DELETE FROM registrations WHERE student_id = ? AND course_name = ?",
            (sid, course_name),
        )
    else:
        return

    # تسجيل في سجل التغييرات
    try:
        student_row = cur.execute(
            "SELECT COALESCE(student_name,'') FROM students WHERE student_id = ?",
            (sid,),
        ).fetchone()
        student_name = student_row[0] if student_row else ""
    except Exception:
        student_name = ""

    course_code, units = course_lookup.get(course_name, ("", 0))
    performed_by = _current_user()
    # نحاول ربط السجل بالفصل الحالي
    try:
        from backend.services.utilities import get_current_term
        term_name, term_year = get_current_term(conn=conn)
        term_label = f"{term_name} {term_year}".strip()
    except Exception:
        term_label = ""
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

    prev_state = '{"registered": false}'
    new_state = '{"registered": true}'
    if action == "drop":
        prev_state, new_state = new_state, prev_state

    try:
        cur.execute(
            """
            INSERT INTO registration_changes_log
            (student_id, student_name, term, course_name, course_code, units,
             action, action_phase, action_time, performed_by, reason, notes,
             prev_state, new_state)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sid,
                student_name,
                term_label,
                course_name,
                course_code,
                units,
                action,
                "add_drop",
                now_iso,
                performed_by,
                (reason or None),
                (notes or "request_execute"),
                prev_state,
                new_state,
            ),
        )
    except Exception:
        # إذا لم يكن جدول السجل موجوداً بعد، لا نفشل العملية الأساسية
        pass


def _supervisor_advisee_allowed(conn, student_id: str) -> bool:
    """المشرف الفعّال فقط على طلبته المسندين عبر student_supervisor."""
    if not current_supervisor_effective():
        return False
    from backend.services.students import normalize_sid, _session_instructor_id

    sid = normalize_sid(student_id)
    if not sid:
        return False
    instructor_id = _session_instructor_id(conn)
    if not instructor_id:
        return False
    cur = conn.cursor()
    row = cur.execute(
        """
        SELECT 1 FROM student_supervisor
        WHERE student_id = ? AND instructor_id = ?
        LIMIT 1
        """,
        (sid, instructor_id),
    ).fetchone()
    return bool(row)


@registration_requests_bp.route("/registration_requests/supervisor_execute", methods=["POST"])
@rate_limit(max_requests=60, window_seconds=60, enabled=_RL_PROD, per_user=True)
@role_required("admin", "supervisor")
def supervisor_execute_add_drop():
    """
    تنفيذ إضافة/إسقاط مباشر من المشرف الأكاديمي لطلبته المسندين.
    يستخدم نوافذ OP_ADD_COURSE / OP_DROP_COURSE (وليس حفظ سلة التسجيل كاملة).
    """
    raw_role = (session.get("user_role") or "").strip()
    if raw_role == "instructor" and not current_supervisor_effective():
        return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
    if not current_supervisor_effective():
        return jsonify({"status": "error", "message": "يتطلب وضع المشرف الأكاديمي"}), 403

    data = request.get_json(force=True) or {}
    from backend.services.students import normalize_sid

    student_id = normalize_sid(data.get("student_id"))
    course_name = " ".join(str(data.get("course_name") or "").split()).strip()
    action = str(data.get("action") or "").strip().lower()
    purpose = str(data.get("purpose") or "").strip().lower()
    reason = " ".join(str(data.get("reason") or "").split()).strip()
    term = " ".join(str(data.get("term") or data.get("semester") or "").split()).strip()
    is_improve = purpose in ("improve", "gpa_improve", "retake") or action == "improve"
    if action == "improve":
        action = "add"
        is_improve = True

    if action not in ("add", "drop"):
        return jsonify({"status": "error", "message": "action يجب أن يكون add أو drop"}), 400
    if not student_id or not course_name:
        return jsonify({"status": "error", "message": "student_id و course_name مطلوبة"}), 400
    if is_improve and action != "add":
        return jsonify({"status": "error", "message": "تحسين المعدل يتم بالإضافة فقط"}), 400
    if not reason:
        if is_improve:
            reason = "تحسين المعدل بإعادة دراسة المقرر"
        else:
            return jsonify({"status": "error", "message": "سبب الإضافة/الإسقاط مطلوب"}), 400
    elif is_improve and "تحسين" not in reason:
        reason = f"تحسين المعدل — {reason}"

    from backend.core.enrollment_status_policy import is_operational_enrollment, lookup_student_enrollment_status

    if not is_operational_enrollment(lookup_student_enrollment_status(student_id)):
        return jsonify({
            "status": "error",
            "message": "لا يمكن تعديل تسجيل طالب غير مسجّل (خريج أو إيقاف قيد أو سحب ملف).",
            "code": "ENROLLMENT_INACTIVE",
        }), 400

    actor = _current_user()
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

    with get_connection() as conn:
        if not _supervisor_advisee_allowed(conn, student_id):
            return jsonify({"status": "error", "message": "FORBIDDEN"}), 403

        if not term:
            try:
                from backend.services.utilities import get_current_term

                tn, ty = get_current_term(conn=conn)
                term = f"{(tn or '').strip()} {(ty or '').strip()}".strip()
            except Exception:
                term = ""

        blocked = _term_guard(conn, action, term, student_id)
        if blocked:
            return blocked

        cur_chk = conn.cursor()
        already = cur_chk.execute(
            "SELECT 1 FROM registrations WHERE student_id = ? AND course_name = ? LIMIT 1",
            (student_id, course_name),
        ).fetchone()
        if action == "drop" and not already:
            return jsonify({
                "status": "error",
                "message": f"المقرر «{course_name}» غير مسجّل لهذا الطالب.",
            }), 404
        if action == "add" and already:
            return jsonify({
                "status": "error",
                "message": f"المقرر «{course_name}» مسجّل مسبقاً لهذا الطالب.",
            }), 400

        try:
            _execute_registration_change(
                conn,
                student_id,
                course_name,
                action,
                reason=reason,
                notes="supervisor_gpa_improve" if is_improve else "supervisor_add_drop",
            )
        except ValueError as ve:
            msg = str(ve)
            if msg.startswith("UNITS_LIMIT"):
                return jsonify({
                    "status": "error",
                    "code": "UNITS_LIMIT",
                    "message": "لا يمكن التنفيذ لأن إجمالي الوحدات سيخرج عن المدى 12–19.",
                }), 400
            if msg.startswith("TEACHING_GROUP_REQUIRED"):
                return jsonify({"status": "error", "code": "TEACHING_GROUP_REQUIRED", "message": msg.split(":", 1)[-1].strip()}), 400
            if msg.startswith("PROGRAM_COURSE_POLICY"):
                return jsonify({"status": "error", "code": "PROGRAM_COURSE_POLICY", "message": msg.split(":", 1)[-1].strip()}), 400
            return jsonify({"status": "error", "message": msg}), 400

        # أثر تدقيقي في جدول الطلبات (منفَّذ مباشرة بواسطة المشرف)
        try:
            cur = conn.cursor()
            if is_postgresql():
                cur.execute(
                    """
                    INSERT INTO registration_requests
                    (student_id, term, course_name, action, status, requested_by, request_reason,
                     reviewed_by, review_note, updated_at)
                    VALUES (?,?,?,?, 'executed', ?, ?, ?, ?, ?)
                    """,
                    (
                        student_id,
                        term,
                        course_name,
                        action,
                        actor,
                        reason,
                        actor,
                        "تنفيذ مباشر من المشرف",
                        now_iso,
                    ),
                )
            else:
                cur.execute(
                    """
                    INSERT INTO registration_requests
                    (student_id, term, course_name, action, status, requested_by, request_reason,
                     reviewed_by, review_note, updated_at)
                    VALUES (?,?,?,?, 'executed', ?, ?, ?, ?, ?)
                    """,
                    (
                        student_id,
                        term,
                        course_name,
                        action,
                        actor,
                        reason,
                        actor,
                        "تنفيذ مباشر من المشرف",
                        now_iso,
                    ),
                )
        except Exception:
            pass

        conn.commit()

    if is_improve:
        label = "إضافة لتحسين المعدل"
    else:
        label = "إضافة" if action == "add" else "إسقاط"
    return jsonify({
        "status": "ok",
        "message": f"تم تنفيذ {label} للمقرر «{course_name}» للطالب {student_id}.",
        "student_id": student_id,
        "course_name": course_name,
        "action": action,
        "purpose": "improve" if is_improve else "",
        "term": term,
    }), 200


@registration_requests_bp.route("/registration_requests/approve", methods=["POST"])
@rate_limit(max_requests=60, window_seconds=60, enabled=_RL_PROD, per_user=True)
@role_required(*_REVIEWER_ROLES)
def approve_request():
    raw_role = _raw_role()
    is_supervisor = current_supervisor_effective()
    if raw_role == "instructor" and not is_supervisor:
        return jsonify({"status": "error", "message": "FORBIDDEN"}), 403

    data = request.get_json(force=True) or {}
    req_id = data.get("id")
    execute_now = bool(data.get("execute_now", True))
    note = (data.get("note") or "").strip()
    if not req_id:
        return jsonify({"status": "error", "message": "id مطلوب"}), 400

    reviewer = _current_user()
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

    with get_connection() as conn:
        scope_kind, scope_val = _review_scope(conn)
        if scope_kind is None:
            return scope_val  # type: ignore[return-value]

        cur = conn.cursor()
        row = cur.execute(
            "SELECT id, student_id, term, course_name, action, status FROM registration_requests WHERE id = ?",
            (req_id,),
        ).fetchone()
        if not row:
            return jsonify({"status": "error", "message": "الطلب غير موجود"}), 404

        sid = row["student_id"] if hasattr(row, "keys") else row[1]
        if not _can_review_student(conn, sid, scope_kind, scope_val):
            return jsonify({
                "status": "error",
                "message": "لا صلاحية على طلب هذا الطالب ضمن نطاقك.",
                "code": "OUT_OF_SCOPE",
            }), 403

        if row["status"] not in ("pending", "approved"):
            return (
                jsonify(
                    {
                        "status": "error",
                        "message": f"لا يمكن اعتماد طلب حالته الحالية: {row['status']}",
                    }
                ),
                400,
            )

        status = "approved"
        if execute_now:
            blocked = _term_guard(
                conn,
                row["action"] if hasattr(row, "keys") else row[4],
                row["term"] if hasattr(row, "keys") else row[2],
                sid,
            )
            if blocked:
                return blocked
            # إذا كانت العملية ستؤدي لتجاوز حد الوحدات، الأدمن فقط يسمح وبشرط ملاحظة
            try:
                _execute_registration_change(conn, sid, row["course_name"], row["action"])
            except ValueError as ve:
                msg = str(ve)
                if msg.startswith("UNITS_LIMIT"):
                    # إذا الأدمن: نطلب note كسبب إلزامي
                    if raw_role in ("admin", "admin_main", "system_admin"):
                        if not note:
                            return jsonify({"status": "error", "code": "UNITS_OVERRIDE_REQUIRED", "message": "يتطلب سبب/ملاحظة لاعتماد وتنفيذ طلب يؤدي لتجاوز حد الوحدات."}), 400
                        # نعيد التنفيذ بعد توفر note (التجاوز مسموح للأدمن)
                        _execute_registration_change(conn, sid, row["course_name"], row["action"])
                    else:
                        return jsonify({"status": "error", "code": "UNITS_LIMIT", "message": "لا يمكن تنفيذ الطلب لأن التغيير يؤدي لتجاوز حد الوحدات 12-19."}), 400
                else:
                    raise
            status = "executed"

        cur.execute(
            """
            UPDATE registration_requests
            SET status = ?, reviewed_by = ?, review_note = ?, updated_at = ?
            WHERE id = ?
            """,
            (status, reviewer, note or None, now_iso, req_id),
        )
        conn.commit()

    return jsonify(
        {
            "status": "ok",
            "message": "تم اعتماد الطلب" + (" وتم التنفيذ" if execute_now else ""),
            "reviewed_by": reviewer,
            "reviewed_by_role_ar": _role_label_ar(raw_role),
            "final_status": status,
        }
    ), 200


@registration_requests_bp.route("/registration_requests/reject", methods=["POST"])
@rate_limit(max_requests=60, window_seconds=60, enabled=_RL_PROD, per_user=True)
@role_required(*_REVIEWER_ROLES)
def reject_request():
    raw_role = _raw_role()
    is_supervisor = current_supervisor_effective()
    if raw_role == "instructor" and not is_supervisor:
        return jsonify({"status": "error", "message": "FORBIDDEN"}), 403

    data = request.get_json(force=True) or {}
    req_id = data.get("id")
    note = (data.get("note") or "").strip()
    if not req_id:
        return jsonify({"status": "error", "message": "id مطلوب"}), 400

    reviewer = _current_user()
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

    with get_connection() as conn:
        scope_kind, scope_val = _review_scope(conn)
        if scope_kind is None:
            return scope_val  # type: ignore[return-value]

        cur = conn.cursor()
        row = cur.execute(
            "SELECT id, student_id, status FROM registration_requests WHERE id = ?",
            (req_id,),
        ).fetchone()
        if not row:
            return jsonify({"status": "error", "message": "الطلب غير موجود"}), 404

        sid = row["student_id"] if hasattr(row, "keys") else row[1]
        if not _can_review_student(conn, sid, scope_kind, scope_val):
            return jsonify({
                "status": "error",
                "message": "لا صلاحية على طلب هذا الطالب ضمن نطاقك.",
                "code": "OUT_OF_SCOPE",
            }), 403

        if row["status"] not in ("pending",):
            return (
                jsonify(
                    {
                        "status": "error",
                        "message": f"لا يمكن رفض طلب حالته الحالية: {row['status']}",
                    }
                ),
                400,
            )

        cur.execute(
            """
            UPDATE registration_requests
            SET status = 'rejected', reviewed_by = ?, review_note = ?, updated_at = ?
            WHERE id = ?
            """,
            (reviewer, note or None, now_iso, req_id),
        )
        conn.commit()

    return jsonify({
        "status": "ok",
        "message": "تم رفض الطلب",
        "reviewed_by": reviewer,
        "reviewed_by_role_ar": _role_label_ar(raw_role),
    }), 200

