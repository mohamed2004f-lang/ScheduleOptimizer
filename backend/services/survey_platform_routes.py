"""مسارات منصة الاستبيانات (و-0 → و-5)."""

from __future__ import annotations

import logging
import os
from urllib.parse import quote

import io

from flask import abort, jsonify, redirect, render_template, request, send_file, session, url_for

from backend.core.security import rate_limit
from backend.core.auth import (
    SESSION_ACTIVE_MODE,
    _normalize_role,
    can_access_accreditation_workspace,
    can_manage_survey_invites,
    can_view_survey_results,
    get_admin_department_scope_id,
    is_college_quality_lead_session,
    is_supervisor_effective_session,
    login_required,
    role_required,
)
from backend.core.department_scope_policy import (
    head_home_department_id,
    resolve_effective_department_scope_id,
)
from backend.core.survey_platform import (
    EMPLOYER_ORG_TYPES,
    EXTERNAL_SURVEY_CODES,
    RESPONDENT_ROLE_LABELS,
    ROLE_SURVEY_FILL_GUIDE,
    survey_question_section_title,
    survey_template_intro,
)
from backend.services.survey_invites import (
    create_survey_invite,
    invite_fill_context,
    list_external_cycles,
    list_public_departments,
    list_public_tracks_for_department,
    list_survey_invites,
    submit_invite_survey,
    validate_invite,
)
from backend.services.survey_eligibility import (
    FACULTY_EXTERNAL_COLLABORATOR_TEMPLATE,
    is_instructor_template_required,
)
from backend.services.multi_surveys import (
    aggregate_template,
    get_template_by_code,
    list_pending_for_respondent_role,
    list_pending_for_user,
    list_template_questions,
    list_templates,
    parse_answers_payload,
    submit_survey_response,
    survey_metrics_from_aggregates,
    survey_respondent_role,
    _resolve_subject,
)
from backend.services.evaluation_survey import likert_labels_ar, likert_scale_context
from backend.services.quality_metrics import (
    term_label_from_conn,
    normalize_term_label,
    resolve_survey_semester_label,
)
from backend.services.survey_analytics import (
    build_course_eval_report,
    build_course_eval_results_bundle,
    export_course_eval_by_course_xlsx,
    export_course_eval_section_xlsx,
    export_course_eval_missing_sections_xlsx,
    export_course_eval_sections_xlsx,
    export_course_eval_sections_docx,
    build_course_eval_sections_export_context,
    course_eval_sections_export_bytes,
    export_package_xlsx,
    export_single_survey_xlsx,
    is_exportable_template_code,
    prepare_combined_pdf_context,
    prepare_single_survey_pdf_context,
    prepare_course_eval_section_pdf_context,
    prepare_course_eval_by_course_pdf_context,
    enrich_survey_export_context,
)
from backend.services.survey_accreditation_links import SurveyLinkCache
from backend.services.survey_accreditation import (
    accreditation_links_display,
    primary_evidence_indicator_code,
    register_survey_as_evidence,
)
from backend.services.survey_export_bundle import (
    build_external_survey_bundle_zip,
    build_survey_bundle_zip,
)
from backend.services.survey_external_analytics import (
    aggregate_external_template_scoped,
    build_external_export_bytes,
    export_external_package_xlsx,
    prepare_external_combined_pdf_context,
    prepare_external_single_pdf_context,
)
from backend.services.survey_snapshots import (
    build_external_trends_chart_data,
    build_trends_chart_data,
    closure_reminder_status,
    close_cycle_and_snapshot,
    compare_cycle_snapshots,
    compare_semester_snapshots,
    get_cycle_closure,
    get_semester_closure,
    close_semester_and_snapshot,
    list_available_cycles_for_trends,
    list_available_semesters_for_trends,
    list_closed_cycles,
    list_closed_semesters,
    list_cycle_snapshots,
    list_semester_snapshots,
    course_eval_summary_from_closure_snapshot,
    survey_archive_dir,
)
from backend.services.survey_completion import (
    build_survey_completion_report,
    export_pending_completion_xlsx,
    list_departments_for_completion,
    resolve_completion_department_id,
)
from backend.services.utilities import get_connection, excel_response_from_df, pdf_response_from_html
import pandas as pd

logger = logging.getLogger(__name__)


def _session_payload() -> dict:
    return {
        "user": session.get("user"),
        "user_role": session.get("user_role"),
        "student_id": session.get("student_id"),
        "instructor_id": session.get("instructor_id"),
        "is_supervisor": session.get("is_supervisor"),
    }


def _user_department_id(conn) -> int | None:
    uname = (session.get("user") or session.get("username") or "").strip()
    scoped = resolve_effective_department_scope_id(conn, uname)
    if scoped is not None:
        return int(scoped)
    role = _normalize_role((session.get("user_role") or "").strip())
    if role == "head_of_department":
        hid = head_home_department_id(conn, uname)
        if hid is not None:
            return int(hid)
    cur = conn.cursor()
    row = cur.execute(
        "SELECT department_id FROM users WHERE lower(username)=lower(?) LIMIT 1",
        ((session.get("user") or "").strip(),),
    ).fetchone()
    if row and row[0] is not None:
        try:
            return int(row[0])
        except (TypeError, ValueError):
            pass
    iid = session.get("instructor_id")
    if iid and role in (
        "instructor",
        "head_of_department",
        "supervisor",
        "college_dean",
        "academic_vice_dean",
    ):
        try:
            iid_i = int(iid)
        except (TypeError, ValueError):
            iid_i = 0
        if iid_i:
            inst = cur.execute(
                "SELECT department_id FROM instructors WHERE id = ? LIMIT 1",
                (iid_i,),
            ).fetchone()
            if inst and inst[0] is not None:
                return int(inst[0])
    return None


def _completion_scope(conn) -> tuple[int | None, bool]:
    role = _normalize_role((session.get("user_role") or "").strip())
    raw_dept = (request.args.get("department_id") or "").strip()
    requested: int | None = None
    if raw_dept:
        try:
            requested = int(raw_dept)
        except (TypeError, ValueError):
            requested = None
    return resolve_completion_department_id(
        conn,
        role=role,
        username=(session.get("user") or "").strip(),
        requested_department_id=requested,
        session_scope_id=get_admin_department_scope_id(),
    )


def _external_results_scope(conn) -> tuple[int | None, bool, list[dict]]:
    """
    نطاق نتائج الاستبيانات الخارجية.
    رئيس القسم: قسمه فقط. العميد/الأدمن/الوكيل/رئيس الجودة: فلتر اختياري لكل الأقسام.
    """
    role = _normalize_role((session.get("user_role") or "").strip())
    raw_dept = (request.args.get("department_id") or "").strip()
    requested: int | None = None
    if raw_dept:
        try:
            requested = int(raw_dept)
        except (TypeError, ValueError):
            requested = None

    if role == "head_of_department":
        hid = head_home_department_id(conn, (session.get("user") or "").strip())
        dept = int(hid) if hid is not None else _user_department_id(conn)
        return dept, False, []

    can_pick = role in (
        "admin",
        "admin_main",
        "system_admin",
        "college_dean",
        "academic_vice_dean",
    ) or is_college_quality_lead_session()
    departments = list_departments_for_completion(conn) if can_pick else []
    if not can_pick:
        return None, False, []
    if requested is not None:
        return int(requested), True, departments
    scoped = get_admin_department_scope_id()
    if scoped is not None:
        return int(scoped), True, departments
    return None, True, departments


def _require_survey_results_access():
    if not can_view_survey_results():
        abort(403)


def _require_survey_invite_manage():
    if not can_manage_survey_invites():
        abort(403)


def _session_active_mode(role: str) -> str:
    am = (session.get(SESSION_ACTIVE_MODE) or "").strip().lower()
    if role == "head_of_department":
        return am if am in ("head", "instructor", "supervisor") else "head"
    if role == "college_dean":
        return am if am in ("dean", "instructor", "supervisor") else "dean"
    if role == "academic_vice_dean":
        return am if am in ("vice_dean", "instructor", "supervisor") else "vice_dean"
    if role == "instructor":
        return am if am in ("instructor", "supervisor") else "instructor"
    return am


def _active_mode_label_ar(role: str, active_mode: str, supervisor_effective: bool) -> str:
    if supervisor_effective:
        return "المشرف الأكاديمي"
    if role == "head_of_department" and active_mode in ("", "head", "hod", "department_head"):
        return "رئيس القسم (استبيانات الأستاذ)"
    if role == "head_of_department" and active_mode == "instructor":
        return "رئيس القسم — وضع الأستاذ"
    if role == "college_dean" and active_mode in ("", "dean"):
        return "عميد الكلية (استبيانات الأستاذ)"
    if role == "college_dean" and active_mode == "instructor":
        return "عميد الكلية — وضع الأستاذ"
    if role == "academic_vice_dean" and active_mode in ("", "vice_dean"):
        return "وكيل الشؤون العلمية (استبيانات الأستاذ)"
    if role == "academic_vice_dean" and active_mode == "instructor":
        return "وكيل الشؤون العلمية — وضع الأستاذ"
    return RESPONDENT_ROLE_LABELS.get(
        survey_respondent_role(role, active_mode), role
    )


def _supervisor_report_status(conn, instructor_id, semester: str) -> dict:
    if not instructor_id:
        return {"submitted": False, "submitted_at": None}
    cur = conn.cursor()
    row = cur.execute(
        """
        SELECT submitted_at FROM supervisor_quality_reports
        WHERE supervisor_instructor_id = ? AND semester = ?
        LIMIT 1
        """,
        (int(instructor_id), semester),
    ).fetchone()
    if not row:
        return {"submitted": False, "submitted_at": None}
    return {"submitted": True, "submitted_at": row[0]}


def _count_supervisor_templates(conn) -> int:
    return sum(
        1
        for t in list_templates(conn)
        if (t.get("respondent_role") or "") == "supervisor"
        and not int(t.get("legacy_course_eval") or 0)
    )


def _enrich_pending_surveys(pending: list) -> list:
    out = []
    for p in pending or []:
        item = dict(p)
        code = (item.get("code") or "").strip()
        intro = survey_template_intro(code)
        if intro:
            item["intro"] = intro
        out.append(item)
    return out


def _count_templates_for_respondent(conn, respondent_role: str) -> int:
    role = (respondent_role or "").strip()
    return sum(
        1
        for t in list_templates(conn)
        if (t.get("respondent_role") or "") == role
        and not int(t.get("legacy_course_eval") or 0)
    )


def _student_registration_diag(conn, student_id: str) -> dict:
    sid = (student_id or "").strip()
    if not sid:
        return {"registration_count": 0, "unmatched_schedule_count": 0}
    cur = conn.cursor()
    reg_count = int(
        cur.execute(
            "SELECT COUNT(*) FROM registrations WHERE student_id = ?",
            (sid,),
        ).fetchone()[0]
        or 0
    )
    unmatched = int(
        cur.execute(
            """
            SELECT COUNT(*)
            FROM registrations r
            LEFT JOIN schedule sch
              ON lower(trim(sch.course_name)) = lower(trim(r.course_name))
            WHERE r.student_id = ?
              AND (
                    sch.course_name IS NULL
                    OR (
                          COALESCE(sch.instructor_id, 0) = 0
                          AND TRIM(COALESCE(sch.instructor, '')) = ''
                       )
                  )
            """,
            (sid,),
        ).fetchone()[0]
        or 0
    )
    return {
        "registration_count": reg_count,
        "unmatched_schedule_count": unmatched,
    }


def build_survey_hub_status(
    conn,
    *,
    role: str,
    session_data: dict,
    semester: str,
    department_id: int | None,
    active_mode: str,
    pending: list,
    supervisor_effective: bool,
    supervisor_template_count: int,
    dept_missing: bool,
) -> dict:
    """سياق تشخيصي لصفحة تعبئة الاستبيانات — يوضح سبب الفراغ أو العدد المتبقي."""
    role = _normalize_role((role or "").strip())
    pending = pending or []
    pending_count = len(pending)
    course_pending = sum(1 for p in pending if p.get("pending_kind") == "course_eval")
    platform_pending = pending_count - course_pending
    eff = survey_respondent_role(role, active_mode)

    details: dict = {
        "pending_count": pending_count,
        "course_eval_pending": course_pending,
        "platform_pending": platform_pending,
        "semester": semester,
    }
    messages: list[str] = []
    level = "info"
    show = False
    title = "ملخص الاستبيانات"

    if role in ("admin", "admin_main"):
        return {"show": False, "level": level, "title": title, "messages": messages, "details": details}

    if role == "student":
        show = True
        student_id = (session_data.get("student_id") or session_data.get("user") or "").strip()
        if not student_id:
            level = "warning"
            messages.append(
                "لم يُربط رقم الطالب بحسابك — لن تظهر تقييمات المقررات حتى يُصحَّح الربط في شؤون الطلبة."
            )
        else:
            from backend.services.student_survey_window import student_survey_fill_gate
            from backend.services.course_evaluations import (
                _student_evaluable_sections,
                list_pending_course_evaluations,
            )

            gate = student_survey_fill_gate(conn, semester)
            details["survey_window"] = {
                "open": bool(gate.get("open")),
                "reason": gate.get("reason"),
                "drop_ends_at": gate.get("drop_ends_at"),
                "closes_at": gate.get("closes_at"),
            }
            if not gate.get("open"):
                level = "warning"
                messages.append(gate.get("message_ar") or "ملء الاستبيانات مغلق حالياً.")
                return {"show": show, "level": level, "title": title, "messages": messages, "details": details}

            reg_diag = _student_registration_diag(conn, student_id)
            details.update(reg_diag)
            sections = _student_evaluable_sections(conn, student_id, semester)
            evaluable = len(sections)
            ce_pending = len(list_pending_course_evaluations(conn, student_id, semester=semester))
            details["evaluable_courses"] = evaluable
            details["course_eval_pending"] = ce_pending
            details["course_eval_completed"] = max(0, evaluable - ce_pending)
            details["platform_template_count"] = _count_templates_for_respondent(conn, "student")

            if pending_count > 0:
                level = "info"
                messages.append(
                    f"لديك {pending_count} عنصراً مطلوباً: "
                    f"{ce_pending} تقييم مقرر، {platform_pending} استبيان عام."
                )
            elif reg_diag["registration_count"] == 0:
                level = "warning"
                messages.append(
                    "لا توجد تسجيلات مقررات لحسابك — سجّل مواد الفصل الحالي أولاً ثم أعد فتح هذه الصفحة."
                )
            elif evaluable == 0:
                level = "warning"
                hint = (
                    "لديك تسجيلات لكن لا توجد شعب قابلة للتقييم في الجدول لهذا الفصل."
                )
                if reg_diag["unmatched_schedule_count"] > 0:
                    hint += (
                        f" ({reg_diag['unmatched_schedule_count']} مقرر(ات) بلا أستاذ أو بلا صف في الجدول)."
                    )
                else:
                    hint += " تحقق من ربط المقرر بالجدول ومن وجود أستاذ للشعبة."
                messages.append(hint)
            elif ce_pending == 0 and platform_pending == 0:
                level = "success"
                messages.append(
                    f"أكملت جميع التقييمات والاستبيانات المطلوبة لهذا الفصل "
                    f"({details['course_eval_completed']} مقرر/مجموعة تدريس)."
                )
                if details["platform_template_count"] == 0:
                    messages.append("لا توجد قوالب استبيان عام مفعّلة للطالب في النظام حالياً.")
            elif ce_pending == 0 and details["platform_template_count"] > 0:
                level = "success"
                messages.append("أكملت تقييم جميع المقررات القابلة للتقييم.")
            elif platform_pending == 0 and details["platform_template_count"] == 0 and ce_pending > 0:
                level = "warning"
                messages.append(
                    "تقييمات المقررات معلّقة لكن لم تُفعَّل قوالب الاستبيان العام للطالب بعد."
                )
        return {"show": show, "level": level, "title": title, "messages": messages, "details": details}

    if supervisor_effective:
        details["supervisor_template_count"] = supervisor_template_count
        if dept_missing:
            return {"show": False, "level": level, "title": title, "messages": messages, "details": details}
        show = pending_count == 0
        if pending_count == 0 and supervisor_template_count == 0:
            level = "secondary"
            messages.append("لم تُفعَّل قوالب استبيان المشرف بعد في النظام.")
        elif pending_count == 0:
            level = "success"
            messages.append("أكملت جميع استبيانات المشرف الأكاديمي لهذا الفصل.")
        return {"show": show, "level": level, "title": title, "messages": messages, "details": details}

    show = pending_count == 0
    details["platform_template_count"] = _count_templates_for_respondent(conn, eff)
    iid = session_data.get("instructor_id")
    teaching_roles = (
        "instructor",
        "head_of_department",
        "supervisor",
        "college_dean",
        "academic_vice_dean",
    )
    if role in teaching_roles and not iid:
        level = "warning"
        show = True
        messages.append(
            "لم يُربط رقم عضو هيئة التدريس (instructor_id) بحسابك — لن تظهر استبيانات الأستاذ/المشرف."
        )
    elif department_id is None and role in (
        "instructor",
        "head_of_department",
        "college_dean",
        "academic_vice_dean",
    ) and details["platform_template_count"] > 0:
        level = "warning"
        show = True
        messages.append("لم يُحدد قسم لحسابك — بعض الاستبيانات مرتبطة بالقسم.")
    elif pending_count == 0 and details["platform_template_count"] == 0:
        level = "secondary"
        messages.append(f"لا توجد قوالب استبيان مفعّلة لدور «{eff}» في النظام حالياً.")
    elif pending_count == 0:
        level = "success"
        messages.append("أكملت جميع الاستبيانات المطلوبة منك في هذا الدور لهذا الفصل.")
        if role in (
            "instructor",
            "head_of_department",
            "college_dean",
            "academic_vice_dean",
        ) and session_data.get("is_supervisor"):
            messages.append(
                "إن كنت مشرفاً أيضاً، راجع استبيانات المشرف من وضع المشرف في الشريط العلوي."
            )

    return {"show": show, "level": level, "title": title, "messages": messages, "details": details}


def register_survey_platform_routes(bp) -> None:
    @bp.route("/surveys")
    @login_required
    def surveys_hub():
        role = _normalize_role((session.get("user_role") or "").strip())
        active_mode = _session_active_mode(role)
        is_supervisor_db = session.get("is_supervisor")
        supervisor_effective = is_supervisor_effective_session(role, is_supervisor_db, active_mode)
        with get_connection() as conn:
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            dept_id = _user_department_id(conn)
            sess = _session_payload()
            pending = list_pending_for_user(
                conn,
                user_role=role,
                session_data=sess,
                semester=sem,
                department_id=dept_id,
                active_mode=active_mode,
            )
            if role == "student":
                from backend.services.course_evaluations import list_pending_course_evaluations

                student_id = (sess.get("student_id") or sess.get("user") or "").strip()
                if student_id:
                    ce_pending = list_pending_course_evaluations(
                        conn, student_id, semester=sem
                    )
                    pending = ce_pending + pending
            # تقارير جودة المقرر كمعلّقات في مركز الاستبيانات للأستاذ
            eff_early = survey_respondent_role(role, active_mode)
            if eff_early == "instructor" and session.get("instructor_id"):
                from backend.services.course_delivery import list_pending_quality_reports

                q_pending = list_pending_quality_reports(
                    conn,
                    instructor_id=int(session["instructor_id"]),
                    semester=sem,
                )
                pending = q_pending + pending
            pending = _enrich_pending_surveys(pending)
            eff = survey_respondent_role(role, active_mode)
            fill_guide = ROLE_SURVEY_FILL_GUIDE.get(role) or ROLE_SURVEY_FILL_GUIDE.get(eff, "")
            respondent_label = _active_mode_label_ar(role, active_mode, supervisor_effective)

            instructor_pending: list = []
            show_instructor_cross = False
            instructor_all_done = False
            if supervisor_effective and session.get("instructor_id"):
                instructor_pending = list_pending_for_respondent_role(
                    conn,
                    respondent_role="instructor",
                    session_data=sess,
                    semester=sem,
                    department_id=dept_id,
                )
                instructor_pending = _enrich_pending_surveys(instructor_pending)
                show_instructor_cross = True
                instructor_all_done = len(instructor_pending) == 0

            supervisor_report = _supervisor_report_status(
                conn, session.get("instructor_id"), sem
            )
            supervisor_template_count = _count_supervisor_templates(conn) if supervisor_effective else 0
            dept_missing = supervisor_effective and dept_id is None and supervisor_template_count > 0
            hub_status = build_survey_hub_status(
                conn,
                role=role,
                session_data=sess,
                semester=sem,
                department_id=dept_id,
                active_mode=active_mode,
                pending=pending,
                supervisor_effective=supervisor_effective,
                supervisor_template_count=supervisor_template_count,
                dept_missing=dept_missing,
            )

        return render_template(
            "survey_hub.html",
            pending=pending,
            semester=sem,
            user_role=role,
            respondent_role=eff,
            respondent_label=respondent_label,
            fill_guide=fill_guide,
            show_results_link=can_view_survey_results(role),
            show_external_invites_link=can_manage_survey_invites(role),
            supervisor_effective=supervisor_effective,
            active_mode=active_mode,
            show_instructor_cross=show_instructor_cross,
            instructor_pending=instructor_pending,
            instructor_all_done=instructor_all_done,
            supervisor_report=supervisor_report,
            supervisor_template_count=supervisor_template_count,
            dept_missing=dept_missing,
            department_id=dept_id,
            hub_status=hub_status,
        )

    @bp.route("/surveys/fill/<template_code>", methods=["GET"])
    @login_required
    def survey_fill_page(template_code: str):
        role = _normalize_role((session.get("user_role") or "").strip())
        active_mode = _session_active_mode(role)
        with get_connection() as conn:
            template = get_template_by_code(conn, template_code)
            if not template:
                return jsonify({"status": "error", "message": "الاستبيان غير موجود"}), 404
            allowed = (template.get("respondent_role") or "").strip()
            eff = survey_respondent_role(role, active_mode)
            if eff != allowed and not (role in ("admin", "admin_main") and request.args.get("preview")):
                return jsonify({"status": "error", "message": "غير مصرح بهذا الاستبيان"}), 403
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            if eff == "student":
                from backend.services.student_survey_window import student_survey_fill_gate

                gate = student_survey_fill_gate(conn, sem)
                if not gate.get("open"):
                    return render_template(
                        "survey_fill.html",
                        error=gate.get("message_ar") or "ملء الاستبيانات مغلق حالياً.",
                        template=template,
                        questions=[],
                        question_sections=[],
                        semester=sem,
                        subject_type="",
                        subject_id=0,
                        department_id=None,
                    )
            dept_id = _user_department_id(conn)
            if eff == "instructor":
                iid = session.get("instructor_id")
                try:
                    iid_int = int(iid) if iid is not None else None
                except (TypeError, ValueError):
                    iid_int = None
                if iid_int and not is_instructor_template_required(
                    conn,
                    template_code=template_code,
                    instructor_id=iid_int,
                    department_id=dept_id,
                ):
                    return jsonify(
                        {
                            "status": "error",
                            "message": "هذا الاستبيان غير مطلوب من حسابك (رئيس قسم أو متعاون خارجي).",
                        }
                    ), 403
            subj_type, subj_id = _resolve_subject(
                conn, template, department_id=dept_id, subject_id_arg=dept_id
            )
            code = (template.get("code") or "").strip()
            if code == FACULTY_EXTERNAL_COLLABORATOR_TEMPLATE and eff == "instructor":
                try:
                    ext_iid = int(session.get("instructor_id") or 0)
                except (TypeError, ValueError):
                    ext_iid = 0
                if ext_iid:
                    subj_type, subj_id = "external_teaching", ext_iid
            questions = list_template_questions(conn, int(template["id"]))
        code = (template.get("code") or "").strip()
        question_sections: list[dict] = []
        last_section = None
        for q in questions:
            sec = survey_question_section_title(code, int(q.get("sort_order") or 0))
            if sec and sec != last_section:
                question_sections.append({"kind": "section", "title": sec})
                last_section = sec
            question_sections.append({"kind": "question", "question": q})
        scale_ctx = likert_scale_context(questions)
        return render_template(
            "survey_fill.html",
            template=template,
            questions=questions,
            question_sections=question_sections,
            template_intro=survey_template_intro(code),
            likert_labels=likert_labels_ar(),
            scale_guide_note="اختر الرقم الذي يعبّر عن تجربتك هذا الفصل.",
            **scale_ctx,
            semester=sem,
            subject_type=subj_type,
            subject_id=subj_id,
            department_id=dept_id,
        )

    @bp.route("/surveys/submit", methods=["POST"])
    @login_required
    def survey_submit():
        role = _normalize_role((session.get("user_role") or "").strip())
        active_mode = _session_active_mode(role)
        data = request.get_json(force=True) if request.is_json else request.form
        code = (data.get("template_code") or "").strip()
        sem = (data.get("semester") or "").strip()
        comments = (data.get("comments") or "").strip()
        try:
            subj_id = int(data.get("subject_id") or 0)
        except (TypeError, ValueError):
            subj_id = 0
        subj_type = (data.get("subject_type") or "").strip()
        with get_connection() as conn:
            if not sem:
                sem = term_label_from_conn(conn)
            template = get_template_by_code(conn, code)
            if not template:
                return jsonify({"status": "error", "message": "الاستبيان غير موجود"}), 404
            eff = survey_respondent_role(role, active_mode)
            if eff != (template.get("respondent_role") or "").strip():
                return jsonify({"status": "error", "message": "غير مصرح"}), 403
            if eff == "student":
                from backend.services.student_survey_window import student_survey_fill_gate

                gate = student_survey_fill_gate(conn, sem)
                if not gate.get("open"):
                    return jsonify(
                        {
                            "status": "error",
                            "message": gate.get("message_ar") or "ملء الاستبيانات مغلق حالياً.",
                            "code": "SURVEY_WINDOW_CLOSED",
                        }
                    ), 403
            dept_id = _user_department_id(conn)
            if not subj_type:
                subj_type, subj_id = _resolve_subject(
                    conn, template, department_id=dept_id, subject_id_arg=dept_id
                )
            resp_role, resp_id = _respondent_key_from_session(eff)
            if code == FACULTY_EXTERNAL_COLLABORATOR_TEMPLATE and eff == "instructor" and resp_id:
                try:
                    subj_type, subj_id = "external_teaching", int(resp_id)
                except (TypeError, ValueError):
                    pass
            questions = list_template_questions(conn, int(template["id"]))
            answers = parse_answers_payload(dict(data), questions)
            if not resp_id:
                return jsonify({"status": "error", "message": "تعذر تحديد هوية المُقيِّم"}), 400
            if eff == "instructor":
                try:
                    iid_int = int(resp_id)
                except (TypeError, ValueError):
                    iid_int = None
                if iid_int and not is_instructor_template_required(
                    conn,
                    template_code=code,
                    instructor_id=iid_int,
                    department_id=dept_id,
                ):
                    return jsonify(
                        {
                            "status": "error",
                            "message": "هذا الاستبيان غير مطلوب من حسابك (رئيس قسم أو متعاون خارجي).",
                        }
                    ), 403
            try:
                rid = submit_survey_response(
                    conn,
                    template_code=code,
                    semester=sem,
                    respondent_role=resp_role,
                    respondent_id=resp_id,
                    subject_type=subj_type,
                    subject_id=subj_id,
                    department_id=dept_id,
                    answers=answers,
                    comments=comments,
                    submitted_by=(session.get("user") or "").strip(),
                )
                conn.commit()
            except ValueError as e:
                return jsonify({"status": "error", "message": str(e)}), 400
        if request.is_json or request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return jsonify({"status": "ok", "response_id": rid})
        return redirect(url_for("academic_quality.surveys_hub"))

    @bp.route("/surveys/invite/<token>", methods=["GET"])
    def survey_invite_fill_page(token: str):
        try:
            with get_connection() as conn:
                ctx = invite_fill_context(conn, token)
        except ValueError as e:
            return render_template(
                "survey_invite_error.html",
                message=str(e),
            ), 400
        return render_template(
            "survey_invite_fill.html",
            **ctx,
            employer_org_types=EMPLOYER_ORG_TYPES,
        )

    @bp.route("/surveys/api/invite/<token>/submit", methods=["POST"])
    @rate_limit(max_requests=20, window_seconds=60)
    def survey_invite_submit_api(token: str):
        from flask import current_app
        from backend.core.auth_throttle import increment_window
        from backend.services.survey_invites import hash_survey_invite_token

        # حد إضافي لكل رمز دعوة (بالإضافة لحد الـ IP) — يُتخطى في الاختبارات
        if not current_app.config.get("TESTING"):
            tok = (token or "").strip()
            if tok:
                try:
                    tok_key = hash_survey_invite_token(tok)[:24]
                except Exception:
                    tok_key = tok[:24]
                hits = increment_window(f"invite_sub:{tok_key}", 60)
                if hits > 12:
                    return jsonify({
                        "status": "error",
                        "message": "تم تجاوز الحد المسموح من الطلبات لهذا الرابط. يرجى المحاولة لاحقاً.",
                        "code": "RATE_LIMIT_EXCEEDED",
                    }), 429

        data = request.get_json(force=True) if request.is_json else request.form
        profile = data.get("profile") if isinstance(data.get("profile"), dict) else {}
        if not profile:
            profile = {
                k: data.get(k)
                for k in data.keys()
                if k not in ("answers", "comments", "template_code")
            }
        comments = (data.get("comments") or "").strip()
        try:
            with get_connection() as conn:
                invite = validate_invite(conn, token)
                ctx = invite_fill_context(conn, token)
                rid = submit_invite_survey(
                    conn,
                    token=token,
                    profile=profile,
                    answers_payload=dict(data),
                    comments=comments,
                )
                conn.commit()
        except ValueError as e:
            return jsonify({"status": "error", "message": str(e)}), 400
        return jsonify({
            "status": "ok",
            "response_id": rid,
            "template_code": invite.get("template_code"),
            "cycle_label": invite.get("cycle_label"),
            "open_comment_label": ctx.get("open_comment_label"),
        })

    @bp.route("/surveys/api/public/departments", methods=["GET"])
    def survey_public_departments_api():
        with get_connection() as conn:
            items = list_public_departments(conn)
        return jsonify({"status": "ok", "items": items})

    @bp.route("/surveys/api/public/tracks", methods=["GET"])
    def survey_public_tracks_api():
        try:
            dept_id = int(request.args.get("department_id") or 0)
        except (TypeError, ValueError):
            return jsonify({"status": "error", "message": "department_id مطلوب"}), 400
        if dept_id <= 0:
            return jsonify({"status": "error", "message": "department_id مطلوب"}), 400
        with get_connection() as conn:
            items = list_public_tracks_for_department(conn, dept_id)
        return jsonify({"status": "ok", "items": items})

    @bp.route("/surveys/invites")
    @login_required
    @role_required("admin_main", "system_admin", "college_dean")
    def survey_invites_admin_page():
        _require_survey_invite_manage()
        template_code = (request.args.get("template") or "").strip()
        with get_connection() as conn:
            tpl_by_code = {t["code"]: t for t in list_templates(conn)}
            invites_raw = list_survey_invites(conn, template_code=template_code or None)
            invites = []
            for inv in invites_raw or []:
                tc = inv.get("template_code") or ""
                tpl = tpl_by_code.get(tc, {})
                invites.append({**inv, "title_ar": tpl.get("title_ar") or tc})
            templates = [
                t for t in tpl_by_code.values()
                if (t.get("code") or "") in EXTERNAL_SURVEY_CODES
            ]
        return render_template(
            "survey_invites_admin.html",
            invites=invites,
            templates=templates,
            selected_template=template_code,
            external_codes=sorted(EXTERNAL_SURVEY_CODES),
        )

    @bp.route("/surveys/api/invites", methods=["GET"])
    @login_required
    @role_required("admin_main", "system_admin", "college_dean")
    def survey_invites_list_api():
        _require_survey_invite_manage()
        template_code = (request.args.get("template") or "").strip() or None
        with get_connection() as conn:
            items = list_survey_invites(conn, template_code=template_code)
        return jsonify({"status": "ok", "items": items})

    @bp.route("/surveys/api/invites", methods=["POST"])
    @login_required
    @role_required("admin_main", "system_admin", "college_dean")
    def survey_invites_create_api():
        _require_survey_invite_manage()
        data = request.get_json(force=True) or {}
        try:
            with get_connection() as conn:
                invite = create_survey_invite(
                    conn,
                    template_code=(data.get("template_code") or "").strip(),
                    cycle_label=(data.get("cycle_label") or "").strip(),
                    invite_kind=(data.get("invite_kind") or "campaign").strip(),
                    label_ar=(data.get("label_ar") or "").strip(),
                    expires_days=int(data.get("expires_days") or 90),
                    max_uses=int(data.get("max_uses") or 0),
                    created_by=(session.get("user") or "").strip(),
                    notes=(data.get("notes") or "").strip(),
                )
                conn.commit()
        except ValueError as e:
            return jsonify({"status": "error", "message": str(e)}), 400
        base = request.url_root.rstrip("/")
        invite_url = f"{base}/academic_quality/surveys/invite/{invite['token']}"
        return jsonify({"status": "ok", "invite": invite, "invite_url": invite_url})

    @bp.route("/surveys/results")
    @login_required
    @role_required(
        "admin",
        "admin_main",
        "system_admin",
        "college_dean",
        "academic_vice_dean",
        "head_of_department",
        "staff",
    )
    def surveys_results_page():
        _require_survey_results_access()
        code = (request.args.get("template") or "").strip()
        results_view = (request.args.get("view") or "internal").strip().lower()
        manage_invites = can_manage_survey_invites()
        with get_connection() as conn:
            current_term = term_label_from_conn(conn)
            raw_sem = (request.args.get("semester") or "").strip()
            sem = resolve_survey_semester_label(
                conn, normalize_term_label(raw_sem, conn) if raw_sem else current_term
            )
            dept_id = _user_department_id(conn)
            from backend.services.term_engine import dedupe_semester_labels

            available_semesters = list_available_semesters_for_trends(conn, dept_id)
            if sem:
                available_semesters = dedupe_semester_labels([sem] + list(available_semesters))
            closed_semesters = list_closed_semesters(conn, department_id=dept_id, limit=20)
            ext_dept_id, can_pick_ext_dept, ext_departments = _external_results_scope(conn)
            templates = list_templates(conn)
            external_cycles = list_external_cycles(conn)
            ext_cycle = (request.args.get("cycle") or "").strip()
            if not ext_cycle and external_cycles:
                ext_cycle = external_cycles[0]
            aggregates = []
            external_aggregates = []
            if results_view == "external":
                ext_codes = [code] if code and code in EXTERNAL_SURVEY_CODES else sorted(EXTERNAL_SURVEY_CODES)
                cycle_sem = ext_cycle or sem
                for ec in ext_codes:
                    external_aggregates.append(
                        aggregate_external_template_scoped(
                            conn, ec, cycle_label=cycle_sem, department_id=ext_dept_id
                        )
                    )
            elif code:
                if code in EXTERNAL_SURVEY_CODES:
                    cycle_sem = ext_cycle or sem
                    aggregates = [
                        aggregate_external_template_scoped(
                            conn, code, cycle_label=cycle_sem, department_id=ext_dept_id
                        )
                    ]
                else:
                    aggregates = [aggregate_template(conn, code, semester=sem, department_id=dept_id)]
            else:
                aggregates = []
                aggregates_by_code: dict[str, dict] = {}
                for t in templates:
                    if int(t.get("legacy_course_eval") or 0):
                        continue
                    tc = t["code"]
                    if tc in EXTERNAL_SURVEY_CODES:
                        continue
                    agg = aggregate_template(conn, tc, semester=sem, department_id=dept_id)
                    aggregates.append(agg)
                    aggregates_by_code[tc] = agg
            metrics = (
                survey_metrics_from_aggregates(aggregates_by_code)
                if not code and results_view != "external"
                else {}
            )
            tpl_by_code = {t["code"]: t for t in templates}
            from backend.core.survey_platform import RESPONDENT_ROLE_LABELS, survey_template_intro

            link_cache = SurveyLinkCache()

            enriched = []
            for agg in aggregates:
                tc = agg.get("template_code") or ""
                tpl = tpl_by_code.get(tc, {})
                cnt = int(agg.get("response_count") or 0)
                mn = int(agg.get("min_aggregate") or 1)
                intro = survey_template_intro(tc)
                enriched.append(
                    {
                        **agg,
                        "respondent_role": tpl.get("respondent_role"),
                        "respondent_label": RESPONDENT_ROLE_LABELS.get(
                            (tpl.get("respondent_role") or "").strip(), "—"
                        ),
                        "scope_note_ar": intro.get("scope_note_ar") or "",
                        "fill_url": f"/academic_quality/surveys/fill/{tc}",
                        "progress_pct": min(100, int((cnt / mn) * 100)) if mn > 0 else 0,
                        "remaining": max(0, mn - cnt),
                        "accreditation_links": accreditation_links_display(
                            tc, conn, semester=sem, department_id=dept_id, link_cache=link_cache
                        ),
                        "evidence_indicator_code": primary_evidence_indicator_code(
                            tc, conn, semester=sem, department_id=dept_id, link_cache=link_cache
                        ),
                    }
                )
            aggregates = enriched
            ext_enriched = []
            ext_link_cache = SurveyLinkCache()
            for agg in external_aggregates:
                tc = agg.get("template_code") or ""
                tpl = tpl_by_code.get(tc, {})
                cnt = int(agg.get("response_count") or 0)
                mn = int(agg.get("min_aggregate") or 1)
                ext_enriched.append(
                    {
                        **agg,
                        "respondent_role": tpl.get("respondent_role"),
                        "respondent_label": RESPONDENT_ROLE_LABELS.get(
                            (tpl.get("respondent_role") or "").strip(), "—"
                        ),
                        "progress_pct": min(100, int((cnt / mn) * 100)) if mn > 0 else 0,
                        "remaining": max(0, mn - cnt),
                        "accreditation_links": accreditation_links_display(
                            tc, conn, semester=sem, department_id=ext_dept_id, link_cache=ext_link_cache
                        ),
                        "evidence_indicator_code": primary_evidence_indicator_code(
                            tc, conn, semester=sem, department_id=ext_dept_id, link_cache=ext_link_cache
                        ),
                    }
                )
            external_aggregates = ext_enriched
            cur = conn.cursor()
            from backend.services.term_engine import semester_label_aliases

            _ce_aliases = semester_label_aliases(sem) or [sem]
            _ce_ph = ",".join("?" for _ in _ce_aliases)
            course_eval_row = cur.execute(
                f"SELECT COUNT(*) FROM course_evaluations WHERE semester IN ({_ce_ph})",
                tuple(_ce_aliases),
            ).fetchone()
            course_eval_count = int((course_eval_row[0] if course_eval_row else 0) or 0)
            course_eval_sections, course_eval_by_course = build_course_eval_results_bundle(
                conn, semester=sem, department_id=dept_id, summary_only=True
            )
            course_eval_summary = build_course_eval_report(
                conn, semester=sem, department_id=dept_id
            )
            try:
                course_eval_summary["primary_indicator"] = (
                    primary_evidence_indicator_code(
                        "student_course",
                        conn,
                        semester=sem,
                        department_id=dept_id,
                    )
                    or "INST-09-15"
                )
            except Exception:
                course_eval_summary["primary_indicator"] = "INST-09-15"
            semester_closure = get_semester_closure(conn, sem, dept_id)
            if not semester_closure and dept_id is not None:
                semester_closure = get_semester_closure(conn, sem, None)
            # فصل مُغلق: اعرض لقطة تقييم المقرر المحفوظة بدل إعادة الحساب الحي
            # (التسجيلات غالباً أُرشِفت فيختفي شرط نسبة المشاركة).
            if semester_closure:
                frozen = course_eval_summary_from_closure_snapshot(
                    conn, sem, dept_id, live_summary=course_eval_summary
                )
                if frozen:
                    course_eval_summary = frozen
                    if not course_eval_summary.get("primary_indicator"):
                        course_eval_summary["primary_indicator"] = "INST-09-15"
            agg_for_closure = sum(1 for a in aggregates if a.get("aggregated"))
            total_for_closure = len(aggregates) + 1
            if course_eval_summary.get("aggregated"):
                agg_for_closure += 1
            closure_reminder = closure_reminder_status(
                conn,
                sem,
                dept_id,
                aggregated_count=agg_for_closure,
                total_survey_count=total_for_closure,
            )
            cycle_closure = None
            if results_view == "external" and ext_cycle:
                cycle_closure = get_cycle_closure(conn, ext_cycle)
            from backend.services.survey_analytics import (
                build_course_eval_missing_sections_audit,
                get_course_eval_response_rate_percent,
            )

            course_eval_rate_percent = get_course_eval_response_rate_percent(conn)
            course_eval_missing_audit = build_course_eval_missing_sections_audit(
                conn, semester=sem, department_id=dept_id
            )
            ext_dept_label = None
            if ext_dept_id is not None:
                for d in ext_departments:
                    if int(d.get("id") or 0) == int(ext_dept_id):
                        ext_dept_label = d.get("label")
                        break
                if not ext_dept_label:
                    drow = cur.execute(
                        "SELECT COALESCE(name_ar, code, ?) FROM departments WHERE id = ? LIMIT 1",
                        (f"قسم #{ext_dept_id}", int(ext_dept_id)),
                    ).fetchone()
                    ext_dept_label = str(drow[0]) if drow and drow[0] else f"قسم #{ext_dept_id}"
        dept_qs = f"&department_id={ext_dept_id}" if ext_dept_id is not None else ""
        # ملخص KPI للواجهة (داخلي / خارجي)
        agg_ready = sum(1 for a in aggregates if a.get("aggregated"))
        sec_list = course_eval_sections or []
        sec_ready = sum(1 for s in sec_list if s.get("aggregated"))
        ext_ready = sum(1 for a in external_aggregates if a.get("aggregated"))
        ext_resp = sum(int(a.get("response_count") or 0) for a in external_aggregates)
        score_vals = [
            float(a["overall_score_percent"])
            for a in aggregates
            if a.get("aggregated") and a.get("overall_score_percent") is not None
        ]
        if course_eval_summary.get("aggregated") and course_eval_summary.get("overall_score_percent") is not None:
            try:
                score_vals.append(float(course_eval_summary["overall_score_percent"]))
            except (TypeError, ValueError):
                pass
        avg_ready = round(sum(score_vals) / len(score_vals), 1) if score_vals else None
        ext_scores = [
            float(a["overall_score_percent"])
            for a in external_aggregates
            if a.get("aggregated") and a.get("overall_score_percent") is not None
        ]
        ext_avg = round(sum(ext_scores) / len(ext_scores), 1) if ext_scores else None
        results_summary = {
            "internal_ready": agg_ready,
            "internal_total": len(aggregates),
            "sections_ready": sec_ready,
            "sections_total": len(sec_list),
            "missing_sections": int((course_eval_missing_audit or {}).get("missing_sections") or 0),
            "avg_ready_score": avg_ready,
            "course_eval_score": course_eval_summary.get("overall_score_percent"),
            "course_eval_aggregated": bool(course_eval_summary.get("aggregated")),
            "external_ready": ext_ready,
            "external_total": len(external_aggregates),
            "external_responses": ext_resp,
            "external_avg_score": ext_avg,
            "cycle_closed": bool(cycle_closure),
        }
        return render_template(
            "survey_results.html",
            aggregates=aggregates,
            external_aggregates=external_aggregates,
            external_cycles=external_cycles,
            external_cycle=ext_cycle,
            cycle_closure=cycle_closure,
            results_view=results_view,
            templates=templates,
            semester=sem,
            current_term=current_term,
            is_historical_semester=(sem != current_term),
            available_semesters=available_semesters,
            closed_semesters=closed_semesters,
            selected_template=code,
            survey_metrics=metrics,
            results_summary=results_summary,
            course_eval_count=course_eval_count,
            course_eval_sections=course_eval_sections,
            course_eval_by_course=course_eval_by_course,
            course_eval_summary=course_eval_summary,
            semester_closure=semester_closure,
            closure_reminder=closure_reminder,
            compliance_map_url=(
                f"/academic_quality/accreditation/map?semester={quote(sem, safe='')}"
                if can_access_accreditation_workspace()
                else ""
            ),
            course_eval_rate_percent=course_eval_rate_percent,
            course_eval_missing_audit=course_eval_missing_audit,
            can_manage_survey_invites=manage_invites,
            can_close_external_cycle=manage_invites,
            external_department_id=ext_dept_id,
            external_department_label=ext_dept_label,
            can_pick_external_department=can_pick_ext_dept,
            external_departments=ext_departments,
            external_department_qs=dept_qs,
        )

    @bp.route("/surveys/trends")
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_trends_page():
        with get_connection() as conn:
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            dept_id = _user_department_id(conn)
            semesters = list_available_semesters_for_trends(conn, dept_id)
            closed = list_closed_semesters(conn, department_id=dept_id, limit=30)
            sem_a = (request.args.get("semester_a") or "").strip()
            sem_b = (request.args.get("semester_b") or "").strip()
            if not sem_a and len(semesters) > 1:
                sem_b = semesters[0]
                sem_a = semesters[1]
            elif not sem_b and semesters:
                sem_b = semesters[0]
            comparison = None
            if sem_a and sem_b:
                comparison = compare_semester_snapshots(
                    conn, sem_a, sem_b, department_id=dept_id
                )
            chart_data = build_trends_chart_data(conn, department_id=dept_id)
            # لقطات الدورات الخارجية نطاق كلية — لا تُعرض لرئيس القسم
            role_n = _normalize_role((session.get("user_role") or "").strip())
            show_college_external = role_n in (
                "admin",
                "admin_main",
                "system_admin",
                "college_dean",
                "academic_vice_dean",
            ) or is_college_quality_lead_session()
            external_cycles: list[str] = []
            closed_ext: list = []
            external_comparison = None
            external_chart_data: dict = {
                "cycles": [],
                "overall_avg": [],
                "surveys": [],
                "has_data": False,
            }
            cycle_a = (request.args.get("cycle_a") or "").strip()
            cycle_b = (request.args.get("cycle_b") or "").strip()
            if show_college_external:
                external_cycles = list_available_cycles_for_trends(conn)
                closed_ext = list_closed_cycles(conn, limit=30)
                if not cycle_a and len(external_cycles) > 1:
                    cycle_b = external_cycles[0]
                    cycle_a = external_cycles[1]
                elif not cycle_b and external_cycles:
                    cycle_b = external_cycles[0]
                if cycle_a and cycle_b:
                    external_comparison = compare_cycle_snapshots(conn, cycle_a, cycle_b)
                external_chart_data = build_external_trends_chart_data(conn)
            else:
                cycle_a = ""
                cycle_b = ""
            closure_reminder = closure_reminder_status(conn, sem, dept_id)
        return render_template(
            "survey_trends.html",
            semester=sem,
            semesters=semesters,
            closed_semesters=closed,
            semester_a=sem_a,
            semester_b=sem_b,
            comparison=comparison,
            chart_data=chart_data,
            external_cycles=external_cycles,
            closed_external_cycles=closed_ext,
            cycle_a=cycle_a,
            cycle_b=cycle_b,
            external_comparison=external_comparison,
            external_chart_data=external_chart_data,
            closure_reminder=closure_reminder,
        )

    @bp.route("/surveys/api/trends/chart", methods=["GET"])
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_trends_chart_api():
        with get_connection() as conn:
            dept_id = _user_department_id(conn)
            data = build_trends_chart_data(conn, department_id=dept_id)
        return jsonify({"status": "ok", **data})

    @bp.route("/surveys/api/closure_reminder", methods=["GET"])
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_closure_reminder_api():
        with get_connection() as conn:
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            dept_id = _user_department_id(conn)
            reminder = closure_reminder_status(conn, sem, dept_id)
        return jsonify({"status": "ok", **reminder})

    @bp.route("/surveys/api/closure", methods=["GET"])
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_closure_status_api():
        with get_connection() as conn:
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            dept_id = _user_department_id(conn)
            closure = get_semester_closure(conn, sem, dept_id)
            snapshots = list_semester_snapshots(conn, sem, dept_id) if closure else []
        return jsonify(
            {
                "status": "ok",
                "semester": sem,
                "is_closed": closure is not None,
                "closure": closure,
                "snapshots": snapshots,
            }
        )

    @bp.route("/surveys/api/close_semester", methods=["POST"])
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_close_semester_api():
        data = request.get_json(force=True) or {}
        with get_connection() as conn:
            sem = (data.get("semester") or "").strip() or term_label_from_conn(conn)
            dept_id = _user_department_id(conn)
            force = str(data.get("force") or "").lower() in ("1", "true", "yes")
            register_ev = str(data.get("register_package_evidence") or "").lower() in (
                "1",
                "true",
                "yes",
            )
            try:
                result = close_semester_and_snapshot(
                    conn,
                    semester=sem,
                    department_id=dept_id,
                    actor=(session.get("user") or "").strip(),
                    force=force,
                    register_package_evidence=register_ev,
                )
            except ValueError as exc:
                return jsonify({"status": "error", "message": str(exc)}), 400
        return jsonify(result), 200

    @bp.route("/surveys/api/cycle_closure", methods=["GET"])
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_cycle_closure_status_api():
        cycle = (request.args.get("cycle") or "").strip()
        if not cycle:
            return jsonify({"status": "error", "message": "cycle مطلوب"}), 400
        with get_connection() as conn:
            closure = get_cycle_closure(conn, cycle)
            snapshots = list_cycle_snapshots(conn, cycle) if closure else []
        return jsonify(
            {
                "status": "ok",
                "cycle_label": cycle,
                "is_closed": closure is not None,
                "closure": closure,
                "snapshots": snapshots,
            }
        )

    @bp.route("/surveys/api/close_cycle", methods=["POST"])
    @login_required
    @role_required("admin_main", "system_admin", "college_dean")
    def surveys_close_cycle_api():
        _require_survey_invite_manage()
        data = request.get_json(force=True) or {}
        cycle = (data.get("cycle_label") or data.get("cycle") or "").strip()
        if not cycle:
            return jsonify({"status": "error", "message": "cycle_label مطلوب"}), 400
        force = str(data.get("force") or "").lower() in ("1", "true", "yes")
        register_ev = str(data.get("register_package_evidence") or "").lower() in (
            "1",
            "true",
            "yes",
        )
        with get_connection() as conn:
            try:
                result = close_cycle_and_snapshot(
                    conn,
                    cycle_label=cycle,
                    actor=(session.get("user") or "").strip(),
                    force=force,
                    register_package_evidence=register_ev,
                )
            except ValueError as exc:
                return jsonify({"status": "error", "message": str(exc)}), 400
        return jsonify(result), 200

    @bp.route("/surveys/api/snapshots/compare", methods=["GET"])
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_compare_snapshots_api():
        sem_a = (request.args.get("semester_a") or "").strip()
        sem_b = (request.args.get("semester_b") or "").strip()
        if not sem_a or not sem_b:
            return jsonify({"status": "error", "message": "semester_a و semester_b مطلوبان"}), 400
        with get_connection() as conn:
            dept_id = _user_department_id(conn)
            data = compare_semester_snapshots(
                conn, sem_a, sem_b, department_id=dept_id
            )
        return jsonify({"status": "ok", **data})

    @bp.route("/surveys/archives/<path:filename>")
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_download_archive(filename: str):
        from backend.core.security import resolve_safe_upload_path

        safe_name = os.path.basename((filename or "").strip())
        if not safe_name or safe_name != filename:
            return jsonify({"status": "error", "message": "اسم ملف غير صالح"}), 400
        joined = os.path.join(survey_archive_dir(), safe_name)
        safe = resolve_safe_upload_path(joined, allowed_root=survey_archive_dir())
        if not safe:
            return jsonify({"status": "error", "message": "الملف غير موجود"}), 404
        return send_file(
            safe,
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            as_attachment=True,
            download_name=safe_name,
        )

    @bp.route("/surveys/api/register_evidence", methods=["POST"])
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_register_evidence_api():
        """رفع تقرير استبيان كشاهد في خريطة امتثال الاعتماد."""
        data = request.get_json(force=True) or {}
        template_code = (data.get("template_code") or "").strip()
        indicator_code = (data.get("indicator_code") or "").strip().upper()
        if not template_code:
            return jsonify({"status": "error", "message": "template_code مطلوب"}), 400
        with get_connection() as conn:
            if not is_exportable_template_code(conn, template_code):
                return jsonify({"status": "error", "message": "قالب الاستبيان غير موجود"}), 404
            if not indicator_code:
                if template_code == "course_eval_sections":
                    indicator_code = ""
                else:
                    indicator_code = primary_evidence_indicator_code(template_code, conn) or ""
            if not indicator_code and template_code != "course_eval_sections":
                return jsonify({"status": "error", "message": "لا يوجد مؤشر اعتماد مرتبط بهذا الاستبيان"}), 400
            sem = (
                (data.get("cycle") or data.get("cycle_label") or data.get("semester") or "")
                .strip()
                or term_label_from_conn(conn)
            )
            dept_id = _user_department_id(conn)
            if template_code in EXTERNAL_SURVEY_CODES:
                dept_id = None
            export_format = (data.get("export_format") or data.get("format") or "").strip() or None
            try:
                result = register_survey_as_evidence(
                    conn,
                    template_code=template_code,
                    semester=sem,
                    department_id=dept_id,
                    indicator_code=indicator_code or None,
                    uploaded_by=(session.get("user") or "").strip(),
                    export_format=export_format,
                )
            except ValueError as exc:
                return jsonify({"status": "error", "message": str(exc)}), 400
        return jsonify({"status": "ok", **result}), 200

    @bp.route("/api/surveys/pending")
    @login_required
    def api_surveys_pending():
        role = _normalize_role((session.get("user_role") or "").strip())
        active_mode = _session_active_mode(role)
        with get_connection() as conn:
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            dept_id = _user_department_id(conn)
            pending = list_pending_for_user(
                conn,
                user_role=role,
                session_data=_session_payload(),
                semester=sem,
                department_id=dept_id,
                active_mode=active_mode,
            )
        return jsonify({"status": "ok", "semester": sem, "pending": pending})

    @bp.route("/api/surveys/aggregate")
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def api_surveys_aggregate():
        code = (request.args.get("template_code") or request.args.get("code") or "").strip()
        if not code:
            return jsonify({"status": "error", "message": "template_code مطلوب"}), 400
        with get_connection() as conn:
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            dept_id = _user_department_id(conn)
            agg = aggregate_template(conn, code, semester=sem, department_id=dept_id)
        return jsonify({"status": "ok", "aggregate": agg})

    @bp.route("/api/surveys/metrics")
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def api_surveys_metrics():
        with get_connection() as conn:
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            dept_id = _user_department_id(conn)
            m = survey_metrics_for_quality(conn, sem, dept_id)
        return jsonify({"status": "ok", "semester": sem, "survey_metrics": m})

    @bp.route("/surveys/export.xlsx")
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_export_xlsx():
        """ملخص سريع (صف واحد لكل استبيان) — للتوافق مع الإصدارات السابقة."""
        with get_connection() as conn:
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            dept_id = _user_department_id(conn)
            rows = []
            for t in list_templates(conn):
                if int(t.get("legacy_course_eval") or 0):
                    continue
                agg = aggregate_template(conn, t["code"], semester=sem, department_id=dept_id)
                rows.append(
                    {
                        "الاستبيان": agg.get("title_ar"),
                        "الرمز": t["code"],
                        "الفصل": sem,
                        "عدد_الإجابات": agg.get("response_count"),
                        "الحد_الأدنى": agg.get("min_aggregate"),
                        "مجمّع": "نعم" if agg.get("aggregated") else "لا",
                        "النتيجة_%": agg.get("overall_score_percent"),
                    }
                )
            df = pd.DataFrame(rows)
        return excel_response_from_df(df, filename_prefix="survey_results")

    @bp.route("/surveys/export/package")
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_export_package_html():
        """معاينة HTML لتقرير الاستبيانات الموحّد."""
        with get_connection() as conn:
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            dept_id = _user_department_id(conn)
            include_ce = (request.args.get("include_course_eval") or "1").strip().lower() not in (
                "0",
                "false",
                "no",
            )
            ctx = prepare_combined_pdf_context(
                conn,
                semester=sem,
                department_id=dept_id,
                include_course_eval=include_ce,
            )
        return render_template("survey_export_package.html", for_pdf=False, **ctx)

    @bp.route("/surveys/export/package.pdf")
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_export_package_pdf():
        """تقرير PDF موحّد للاستبيانات."""
        with get_connection() as conn:
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            dept_id = _user_department_id(conn)
            include_ce = (request.args.get("include_course_eval") or "1").strip().lower() not in (
                "0",
                "false",
                "no",
            )
            ctx = prepare_combined_pdf_context(
                conn,
                semester=sem,
                department_id=dept_id,
                include_course_eval=include_ce,
            )
            ctx = enrich_survey_export_context(ctx, for_pdf=True)
        html = render_template("survey_export_package.html", for_pdf=True, **ctx)
        sem_slug = (ctx.get("semester") or "report").replace(" ", "_")[:40]
        return pdf_response_from_html(html, filename_prefix=f"survey_package_{sem_slug}")

    @bp.route("/surveys/export/external/package.xlsx")
    @login_required
    @role_required(
        "admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean",
        "head_of_department", "staff",
    )
    def surveys_export_external_package_xlsx():
        _require_survey_results_access()
        cycle = (request.args.get("cycle") or "").strip()
        if not cycle:
            return jsonify({"status": "error", "message": "cycle مطلوب"}), 400
        with get_connection() as conn:
            ext_dept_id, _, _ = _external_results_scope(conn)
            return export_external_package_xlsx(
                conn, cycle_label=cycle, department_id=ext_dept_id
            )

    @bp.route("/surveys/export/external/package.pdf")
    @login_required
    @role_required(
        "admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean",
        "head_of_department", "staff",
    )
    def surveys_export_external_package_pdf():
        _require_survey_results_access()
        cycle = (request.args.get("cycle") or "").strip()
        if not cycle:
            return jsonify({"status": "error", "message": "cycle مطلوب"}), 400
        with get_connection() as conn:
            ext_dept_id, _, _ = _external_results_scope(conn)
            ctx = prepare_external_combined_pdf_context(
                conn, cycle_label=cycle, department_id=ext_dept_id
            )
            ctx = enrich_survey_export_context(ctx, for_pdf=True)
        html = render_template("survey_export_package.html", for_pdf=True, **ctx)
        cycle_slug = (cycle or "report").replace(" ", "_")[:40]
        return pdf_response_from_html(html, filename_prefix=f"survey_external_{cycle_slug}")

    @bp.route("/surveys/export/external/package")
    @login_required
    @role_required(
        "admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean",
        "head_of_department", "staff",
    )
    def surveys_export_external_package_html():
        _require_survey_results_access()
        cycle = (request.args.get("cycle") or "").strip()
        if not cycle:
            return jsonify({"status": "error", "message": "cycle مطلوب"}), 400
        with get_connection() as conn:
            ext_dept_id, _, _ = _external_results_scope(conn)
            ctx = prepare_external_combined_pdf_context(
                conn, cycle_label=cycle, department_id=ext_dept_id
            )
        return render_template("survey_export_package.html", for_pdf=False, **ctx)

    @bp.route("/surveys/export/external/bundle.zip")
    @login_required
    @role_required(
        "admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean",
        "head_of_department", "staff",
    )
    def surveys_export_external_bundle_zip():
        _require_survey_results_access()
        cycle = (request.args.get("cycle") or "").strip()
        if not cycle:
            return jsonify({"status": "error", "message": "cycle مطلوب"}), 400
        include_pdf = (request.args.get("include_pdf") or "1").strip().lower() not in (
            "0",
            "false",
            "no",
        )
        with get_connection() as conn:
            raw, filename, _meta = build_external_survey_bundle_zip(
                conn,
                cycle_label=cycle,
                include_pdf=include_pdf,
                render_template=render_template,
            )
        return send_file(
            io.BytesIO(raw),
            mimetype="application/zip",
            as_attachment=True,
            download_name=filename,
        )

    @bp.route("/surveys/export/external/<template_code>.xlsx")
    @login_required
    @role_required(
        "admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean",
        "head_of_department", "staff",
    )
    def surveys_export_external_single_xlsx(template_code: str):
        _require_survey_results_access()
        code = (template_code or "").strip()
        if code not in EXTERNAL_SURVEY_CODES:
            return jsonify({"status": "error", "message": "قالب خارجي غير معروف"}), 404
        cycle = (request.args.get("cycle") or "").strip()
        if not cycle:
            return jsonify({"status": "error", "message": "cycle مطلوب"}), 400
        with get_connection() as conn:
            ext_dept_id, _, _ = _external_results_scope(conn)
            raw, filename, _report = build_external_export_bytes(
                conn, code, cycle_label=cycle, department_id=ext_dept_id
            )
        return send_file(
            io.BytesIO(raw),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            as_attachment=True,
            download_name=filename,
        )

    @bp.route("/surveys/export/external/<template_code>.pdf")
    @login_required
    @role_required(
        "admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean",
        "head_of_department", "staff",
    )
    def surveys_export_external_single_pdf(template_code: str):
        _require_survey_results_access()
        code = (template_code or "").strip()
        if code not in EXTERNAL_SURVEY_CODES:
            return jsonify({"status": "error", "message": "قالب خارجي غير معروف"}), 404
        cycle = (request.args.get("cycle") or "").strip()
        if not cycle:
            return jsonify({"status": "error", "message": "cycle مطلوب"}), 400
        with get_connection() as conn:
            ext_dept_id, _, _ = _external_results_scope(conn)
            ctx = prepare_external_single_pdf_context(
                conn, code, cycle_label=cycle, department_id=ext_dept_id
            )
            if not ctx:
                return jsonify({"status": "error", "message": "قالب الاستبيان غير موجود"}), 404
            ctx = enrich_survey_export_context(ctx, for_pdf=True)
        html = render_template("survey_export_single.html", for_pdf=True, **ctx)
        return pdf_response_from_html(html, filename_prefix=ctx.get("filename_prefix", f"survey_{code}"))

    @bp.route("/surveys/export/external/<template_code>")
    @login_required
    @role_required(
        "admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean",
        "head_of_department", "staff",
    )
    def surveys_export_external_single_html(template_code: str):
        _require_survey_results_access()
        code = (template_code or "").strip()
        if code not in EXTERNAL_SURVEY_CODES:
            return jsonify({"status": "error", "message": "قالب خارجي غير معروف"}), 404
        cycle = (request.args.get("cycle") or "").strip()
        if not cycle:
            return jsonify({"status": "error", "message": "cycle مطلوب"}), 400
        with get_connection() as conn:
            ext_dept_id, _, _ = _external_results_scope(conn)
            ctx = prepare_external_single_pdf_context(
                conn, code, cycle_label=cycle, department_id=ext_dept_id
            )
            if not ctx:
                return jsonify({"status": "error", "message": "قالب الاستبيان غير موجود"}), 404
        return render_template("survey_export_single.html", for_pdf=False, **ctx)

    @bp.route("/surveys/export/bundle.zip")
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_export_bundle_zip():
        """حزمة ZIP: package + تقارير فردية (Excel وPDF إن توفر wkhtmltopdf)."""
        with get_connection() as conn:
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            dept_id = _user_department_id(conn)
            include_ce = (request.args.get("include_course_eval") or "1").strip().lower() not in (
                "0",
                "false",
                "no",
            )
            include_pdf = (request.args.get("include_pdf") or "1").strip().lower() not in (
                "0",
                "false",
                "no",
            )
            raw, filename, _meta = build_survey_bundle_zip(
                conn,
                semester=sem,
                department_id=dept_id,
                include_course_eval=include_ce,
                include_pdf=include_pdf,
                render_template=render_template,
            )
        return send_file(
            io.BytesIO(raw),
            mimetype="application/zip",
            as_attachment=True,
            download_name=filename,
        )

    @bp.route("/surveys/export/package.xlsx")
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_export_package_xlsx():
        """تقرير Excel موحّد متعدد الأوراق (ملخص + معايير + تحليل + بنود كل استبيان)."""
        with get_connection() as conn:
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            dept_id = _user_department_id(conn)
            include_ce = (request.args.get("include_course_eval") or "1").strip().lower() not in (
                "0",
                "false",
                "no",
            )
            return export_package_xlsx(
                conn,
                semester=sem,
                department_id=dept_id,
                include_course_eval=include_ce,
            )

    @bp.route("/surveys/export/course_eval_sections.xlsx")
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_export_course_eval_sections_xlsx():
        """تصدير تقييم المقررات — ملخص كل شعبة + تجميع مقرر/أستاذ."""
        with get_connection() as conn:
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            dept_id = _user_department_id(conn)
            return export_course_eval_sections_xlsx(
                conn, semester=sem, department_id=dept_id
            )

    @bp.route("/surveys/export/course_eval_sections.docx")
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_export_course_eval_sections_docx():
        """تصدير Word لتقييم المقررات حسب الشعبة."""
        with get_connection() as conn:
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            dept_id = _user_department_id(conn)
            try:
                return export_course_eval_sections_docx(
                    conn, semester=sem, department_id=dept_id
                )
            except RuntimeError as exc:
                return jsonify({"status": "error", "message": str(exc)}), 500

    @bp.route("/surveys/export/course_eval_sections")
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_export_course_eval_sections_html():
        """معاينة HTML لتقرير الشعب."""
        with get_connection() as conn:
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            dept_id = _user_department_id(conn)
            ctx = build_course_eval_sections_export_context(
                conn, semester=sem, department_id=dept_id
            )
        return render_template("survey_export_course_eval_sections.html", for_pdf=False, **ctx)

    @bp.route("/surveys/export/course_eval_sections.pdf")
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_export_course_eval_sections_pdf():
        """تقرير PDF لتقييم المقررات حسب الشعبة."""
        with get_connection() as conn:
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            dept_id = _user_department_id(conn)
            ctx = build_course_eval_sections_export_context(
                conn, semester=sem, department_id=dept_id
            )
        html = render_template("survey_export_course_eval_sections.html", for_pdf=True, **ctx)
        return pdf_response_from_html(html, filename_prefix=ctx.get("filename_prefix", "course_eval_sections"))

    @bp.route("/surveys/export/course_eval_missing_sections.xlsx")
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_export_course_eval_missing_sections_xlsx():
        """تصدير تدقيق شعب الجدول التي لم يُرسَل لها أي تقييم مقرر."""
        with get_connection() as conn:
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            dept_id = _user_department_id(conn)
            return export_course_eval_missing_sections_xlsx(
                conn, semester=sem, department_id=dept_id
            )

    @bp.route("/surveys/export/course_eval/section/<int:section_id>.xlsx")
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_export_course_eval_section_xlsx(section_id: int):
        """تصدير تقييم شعبة واحدة."""
        with get_connection() as conn:
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            resp = export_course_eval_section_xlsx(conn, section_id, semester=sem)
            if resp is None:
                return jsonify({"status": "error", "message": "الشعبة غير موجودة أو بلا تقييمات"}), 404
            return resp

    @bp.route("/surveys/export/course_eval/section/<int:section_id>")
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_export_course_eval_section_html(section_id: int):
        """معاينة HTML لتقييم شعبة واحدة — للطباعة أو حفظ PDF من المتصفح."""
        with get_connection() as conn:
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            dept_id = _user_department_id(conn)
            ctx = prepare_course_eval_section_pdf_context(
                conn, section_id, semester=sem, department_id=dept_id
            )
            if not ctx:
                return jsonify({"status": "error", "message": "الشعبة غير موجودة أو بلا تقييمات"}), 404
        return render_template("survey_export_single.html", for_pdf=False, **ctx)

    @bp.route("/surveys/export/course_eval/by-course.xlsx")
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_export_course_eval_by_course_xlsx():
        """تجميع تقييمات المقرر لنفس الأستاذ عبر شعب متعددة."""
        course_name = (request.args.get("course_name") or "").strip()
        try:
            instructor_id = int(request.args.get("instructor_id") or 0)
        except (TypeError, ValueError):
            instructor_id = 0
        if not course_name or not instructor_id:
            return jsonify({"status": "error", "message": "course_name و instructor_id مطلوبان"}), 400
        with get_connection() as conn:
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            dept_id = _user_department_id(conn)
            resp = export_course_eval_by_course_xlsx(
                conn,
                course_name,
                instructor_id,
                semester=sem,
                department_id=dept_id,
            )
            if resp is None:
                return jsonify({"status": "error", "message": "لا توجد تقييمات لهذا المقرر والأستاذ"}), 404
            return resp

    @bp.route("/surveys/export/course_eval/by-course")
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_export_course_eval_by_course_html():
        """معاينة HTML لتجميع مقرر + أستاذ."""
        course_name = (request.args.get("course_name") or "").strip()
        try:
            instructor_id = int(request.args.get("instructor_id") or 0)
        except (TypeError, ValueError):
            instructor_id = 0
        if not course_name or not instructor_id:
            return jsonify({"status": "error", "message": "course_name و instructor_id مطلوبان"}), 400
        with get_connection() as conn:
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            dept_id = _user_department_id(conn)
            ctx = prepare_course_eval_by_course_pdf_context(
                conn,
                course_name,
                instructor_id,
                semester=sem,
                department_id=dept_id,
            )
            if not ctx:
                return jsonify({"status": "error", "message": "لا توجد تقييمات لهذا المقرر والأستاذ"}), 404
        return render_template("survey_export_single.html", for_pdf=False, **ctx)

    @bp.route("/surveys/export/<template_code>")
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_export_single_html(template_code: str):
        """معاينة HTML لتقرير استبيان واحد."""
        code = (template_code or "").strip()
        with get_connection() as conn:
            if not is_exportable_template_code(conn, code):
                return jsonify({"status": "error", "message": "قالب الاستبيان غير موجود"}), 404
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            dept_id = _user_department_id(conn)
            ctx = prepare_single_survey_pdf_context(
                conn, code, semester=sem, department_id=dept_id
            )
            if not ctx:
                return jsonify({"status": "error", "message": "قالب الاستبيان غير موجود"}), 404
        return render_template("survey_export_single.html", for_pdf=False, **ctx)

    @bp.route("/surveys/export/<template_code>.pdf")
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_export_single_pdf(template_code: str):
        """تقرير PDF لاستبيان واحد."""
        code = (template_code or "").strip()
        with get_connection() as conn:
            if not is_exportable_template_code(conn, code):
                return jsonify({"status": "error", "message": "قالب الاستبيان غير موجود"}), 404
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            dept_id = _user_department_id(conn)
            ctx = prepare_single_survey_pdf_context(
                conn, code, semester=sem, department_id=dept_id
            )
            if not ctx:
                return jsonify({"status": "error", "message": "قالب الاستبيان غير موجود"}), 404
            ctx = enrich_survey_export_context(ctx, for_pdf=True)
        html = render_template("survey_export_single.html", for_pdf=True, **ctx)
        return pdf_response_from_html(html, filename_prefix=ctx.get("filename_prefix", f"survey_{code}"))

    @bp.route("/surveys/export/<template_code>.xlsx")
    @login_required
    @role_required("admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department")
    def surveys_export_single_xlsx(template_code: str):
        """تقرير Excel مفصّل لاستبيان واحد."""
        code = (template_code or "").strip()
        with get_connection() as conn:
            if not is_exportable_template_code(conn, code):
                return jsonify({"status": "error", "message": "قالب الاستبيان غير موجود"}), 404
            sem = (request.args.get("semester") or "").strip() or term_label_from_conn(conn)
            dept_id = _user_department_id(conn)
            return export_single_survey_xlsx(
                conn,
                code,
                semester=sem,
                department_id=dept_id,
            )

    @bp.route("/surveys/completion")
    @login_required
    @role_required(
        "admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department"
    )
    def surveys_completion_page():
        sem = (request.args.get("semester") or "").strip()
        load_error = None
        report = None
        dept_id = None
        can_pick_dept = False
        departments: list = []
        dept_missing = False
        try:
            with get_connection() as conn:
                if not sem:
                    sem = term_label_from_conn(conn)
                else:
                    sem = normalize_term_label(sem, conn)
                dept_id, can_pick_dept = _completion_scope(conn)
                role = _normalize_role((session.get("user_role") or "").strip())
                dept_missing = role == "head_of_department" and dept_id is None
                if not dept_missing:
                    report = build_survey_completion_report(
                        conn, semester=sem, department_id=dept_id
                    )
                departments = list_departments_for_completion(conn) if can_pick_dept else []
            return render_template(
                "survey_completion.html",
                semester=sem,
                report=report,
                department_id=dept_id,
                can_pick_department=can_pick_dept,
                departments=departments,
                dept_missing=dept_missing,
                load_error=None,
            )
        except Exception:
            logger.exception("surveys_completion_page failed semester=%r", sem)
            if not sem:
                try:
                    with get_connection() as conn:
                        sem = term_label_from_conn(conn)
                except Exception:
                    sem = ""
            try:
                return render_template(
                    "survey_completion.html",
                    semester=sem,
                    report=None,
                    department_id=None,
                    can_pick_department=False,
                    departments=[],
                    dept_missing=False,
                    load_error="تعذّر تحميل تقرير التغطية. تأكد من نشر آخر تحديث للنظام ثم أعد المحاولة.",
                ), 500
            except Exception:
                return jsonify(
                    {
                        "status": "error",
                        "message": "حدث خطأ غير متوقع",
                        "code": "UNKNOWN_ERROR",
                    }
                ), 500

    @bp.route("/surveys/api/completion")
    @login_required
    @role_required(
        "admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department"
    )
    def surveys_completion_api():
        with get_connection() as conn:
            raw = (request.args.get("semester") or "").strip()
            sem = normalize_term_label(raw, conn) if raw else term_label_from_conn(conn)
            dept_id, _can_pick = _completion_scope(conn)
            role = _normalize_role((session.get("user_role") or "").strip())
            if role == "head_of_department" and dept_id is None:
                return jsonify(
                    {
                        "status": "error",
                        "message": "لم يُحدد قسم لحساب رئيس القسم.",
                    }
                ), 400
            report = build_survey_completion_report(conn, semester=sem, department_id=dept_id)
        return jsonify({"status": "ok", "data": report})

    @bp.route("/surveys/export/completion/pending.xlsx")
    @login_required
    @role_required(
        "admin", "admin_main", "system_admin", "college_dean", "academic_vice_dean", "head_of_department"
    )
    def surveys_completion_pending_xlsx():
        with get_connection() as conn:
            raw = (request.args.get("semester") or "").strip()
            sem = normalize_term_label(raw, conn) if raw else term_label_from_conn(conn)
            dept_id, _can_pick = _completion_scope(conn)
            role = _normalize_role((session.get("user_role") or "").strip())
            if role == "head_of_department" and dept_id is None:
                return jsonify({"status": "error", "message": "قسم غير محدد"}), 400
            report = build_survey_completion_report(conn, semester=sem, department_id=dept_id)
        data = export_pending_completion_xlsx(report)
        fname = f"survey_completion_pending_{sem}.xlsx".replace("/", "-")
        return send_file(
            io.BytesIO(data),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            as_attachment=True,
            download_name=fname,
        )


def _respondent_key_from_session(respondent_role: str) -> tuple[str, str]:
    from backend.services.multi_surveys import _respondent_key

    return _respondent_key(respondent_role, _session_payload())
