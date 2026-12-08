from datetime import datetime

from flask import Blueprint, jsonify, render_template, request, send_file, session

from backend.core.auth import role_required, current_supervisor_effective, _normalize_role
from backend.core.department_scope_policy import (
    ACADEMIC_REPORT_STAFF_ROLES,
    ACADEMIC_REPORT_VIEW_ROLES,
    resolve_users_list_scope,
    resolve_scope_sql_for_aliased_student,
    student_in_actor_scope,
)
from backend.database.database import fetch_table_columns
from .utilities import get_connection, excel_response_from_df, pdf_response_from_html, get_current_term
from backend.services.grades import (
    _load_transcript_data,
    _load_all_transcripts_bulk,
    _student_in_effective_scope,
    build_semester_cumulative_gpas,
)


performance_bp = Blueprint("performance", __name__)

# الحد الأدنى لوحدات الفصل للمنافسة على أوائل الفصل (حمل ناجح منجز في ذلك الفصل)
SEMESTER_HONOR_MIN_UNITS = 12


def _norm_term_label(value: str | None) -> str:
    return " ".join(str(value or "").split()).strip()


def _match_semester_key(sem_map: dict | None, term_label: str | None) -> str | None:
    """إرجاع مفتاح الفصل داخل القاموس المطابق للتسمية المطلوبة (بعد تطبيع المسافات)."""
    target = _norm_term_label(term_label)
    if not target or not isinstance(sem_map, dict):
        return None
    for key in sem_map.keys():
        if _norm_term_label(key) == target:
            return key
    return None


def _rank_semester_honors(
    students: list[dict],
    term_label: str,
    *,
    min_units: int = SEMESTER_HONOR_MIN_UNITS,
    limit: int = 10,
) -> list[dict]:
    """
    أوائل الفصل: ترتيب تنازلي حسب المعدل الفصلي.
    يُستبعد من ليس لديهم بيانات لذلك الفصل، أو وحدات منجزة في الفصل أقل من الحد.
    """
    ranked: list[dict] = []
    for s in students or []:
        enrollment = (s.get("enrollment_status") or "active").strip().lower()
        if enrollment and enrollment not in ("active",):
            continue
        sem_gpas = s.get("semester_gpas") or {}
        sem_units = s.get("semester_completed_units") or {}
        key = _match_semester_key(sem_gpas, term_label)
        if not key:
            key = _match_semester_key(sem_units, term_label)
        if not key:
            continue
        try:
            units = int(sem_units.get(key) or 0)
        except (TypeError, ValueError):
            units = 0
        if units < int(min_units):
            continue
        try:
            gpa = float(sem_gpas.get(key) or 0.0)
        except (TypeError, ValueError):
            gpa = 0.0
        if gpa <= 0:
            continue
        ranked.append(
            {
                "student_id": s.get("student_id"),
                "student_name": s.get("student_name") or s.get("student_id"),
                "department_id": s.get("department_id"),
                "department_name": s.get("department_name") or "",
                "semester": key,
                "semester_gpa": round(gpa, 2),
                "semester_units": units,
                "cumulative_gpa": round(float(s.get("cumulative_gpa") or 0.0), 2),
                "completed_units": int(s.get("completed_units") or 0),
            }
        )
    ranked.sort(
        key=lambda x: (
            -float(x["semester_gpa"]),
            -int(x["semester_units"]),
            str(x.get("student_name") or ""),
        )
    )
    out = ranked[: max(1, int(limit))]
    for i, row in enumerate(out, start=1):
        row["rank"] = i
    return out


def _rank_cumulative_honors(
    students: list[dict],
    *,
    limit: int = 10,
) -> list[dict]:
    """الطلبة المميزون حسب المعدل التراكمي (نشطون ولديهم كشف درجات)."""
    ranked: list[dict] = []
    for s in students or []:
        enrollment = (s.get("enrollment_status") or "active").strip().lower()
        if enrollment and enrollment not in ("active",):
            continue
        try:
            gpa = float(s.get("cumulative_gpa") or 0.0)
        except (TypeError, ValueError):
            gpa = 0.0
        if gpa <= 0:
            continue
        ordered = s.get("ordered_semesters") or []
        if not ordered and not (s.get("last_semester") or ""):
            continue
        ranked.append(
            {
                "student_id": s.get("student_id"),
                "student_name": s.get("student_name") or s.get("student_id"),
                "department_id": s.get("department_id"),
                "department_name": s.get("department_name") or "",
                "cumulative_gpa": round(gpa, 2),
                "completed_units": int(s.get("completed_units") or 0),
                "last_semester": s.get("last_semester") or "",
                "last_semester_gpa": s.get("last_semester_gpa"),
            }
        )
    ranked.sort(
        key=lambda x: (
            -float(x["cumulative_gpa"]),
            -int(x["completed_units"]),
            str(x.get("student_name") or ""),
        )
    )
    out = ranked[: max(1, int(limit))]
    for i, row in enumerate(out, start=1):
        row["rank"] = i
    return out


def _load_rule_number(conn, rule_key: str, default: float) -> float:
    """
    قراءة قيمة رقمية من جدول academic_rules إن وُجدت، وإلا إرجاع القيمة الافتراضية.
    """
    try:
        cur = conn.cursor()
        row = cur.execute(
            "SELECT value_number FROM academic_rules WHERE rule_key = ? AND is_active = 1",
            (rule_key,),
        ).fetchone()
        if not row:
            return float(default)
        val = row[0]
        if val is None:
            return float(default)
        return float(val)
    except Exception:
        return float(default)


def _build_semester_cumulative_gpas(ordered_semesters, transcript: dict | None) -> dict[str, float]:
    """تغليف متوافق مع استدعاءات الأداء الداخلية."""
    return build_semester_cumulative_gpas(ordered_semesters, transcript)


def _count_trailing_true(flags: list[bool]) -> int:
    n = 0
    for flag in reversed(flags):
        if not flag:
            break
        n += 1
    return n


def _equated_semester_set(
    equated_semesters: list | set | None,
    transcript: dict | None,
) -> set[str]:
    out = {str(s).strip() for s in (equated_semesters or []) if str(s).strip()}
    if out:
        return out
    for sem, courses in (transcript or {}).items():
        if any(bool(c.get("is_equated")) for c in (courses or [])):
            key = str(sem or "").strip()
            if key:
                out.add(key)
    return out


def _semester_warning_start_index(
    ordered_semesters: list,
    *,
    transfer: dict | None = None,
    equated_semesters: list | set | None = None,
    transcript: dict | None = None,
) -> tuple[int, bool]:
    """
    فهرس أول فصل يُحتسب فيه إنذار فصلي.
    الانتقال الداخلي بين أقسام الكلية (وسم منتقل/معادلة داخلية) يصفّر الإنذارات الفصلية السابقة.
    التنسيب/الانتقال الخارجي لا يصفّر السلسلة الفصلية.
    """
    # افتراضي: تجاهل أول فصل قيد فقط
    start = 1 if ordered_semesters else 0
    kind = str((transfer or {}).get("kind") or "").strip().lower()
    if kind != "internal":
        return start, False

    eq_set = _equated_semester_set(equated_semesters, transcript)
    last_eq_idx = -1
    for idx, sem in enumerate(ordered_semesters or []):
        if str(sem or "").strip() in eq_set:
            last_eq_idx = idx
    if last_eq_idx < 0:
        return start, False
    # ابدأ العد من الفصل التالي لآخر فصل معادلة داخلية
    return max(last_eq_idx + 1, 0), True


def _compute_status(
    ordered_semesters,
    semester_gpas,
    cumulative_gpa,
    *,
    semester_cumulative_gpas: dict | None = None,
    transcript: dict | None = None,
    transfer: dict | None = None,
    equated_semesters: list | set | None = None,
):
    """
    حالة أكاديمية وفق لائحة الكلية الحالية:
    - إنذار فصلي: معدل فصلي < حد الإنذار الفصلي (افتراضي 50%) بعد أول فصل.
    - فصل فصلي: 4 إنذارات فصلية متتالية (قابلة للضبط عبر max_consecutive_warnings).
    - إنذار تراكمي: معدل تراكمي جارٍ < حد الإنذار التراكمي بعد تجاوز فصول الاستثناء الأولى.
    - فصل تراكمي: 3 إنذارات تراكمية متتالية (max_consecutive_cumulative_warnings).
    - الانتقال الداخلي داخل الكلية يصفّر الإنذارات الفصلية فقط ويبقي التراكمية.
    """
    empty = {
        "code": "no_data",
        "label": "لا توجد بيانات درجات",
        "semester_warning_count": 0,
        "cumulative_warning_count": 0,
        "semester_warning_limit": 4,
        "cumulative_warning_limit": 3,
        "dismissal_track": None,
        "internal_transfer_semester_reset": False,
    }
    if not ordered_semesters:
        return empty

    with get_connection() as conn:
        warning_threshold = _load_rule_number(conn, "warning_semester_threshold", 50.0)
        cum_warning_threshold = _load_rule_number(conn, "warning_cumulative_threshold", 50.0)
        dismissal_cgpa_threshold = _load_rule_number(conn, "dismissal_cgpa_threshold", 35.0)
        dismissal_min_semesters = max(0, int(_load_rule_number(conn, "dismissal_min_semesters", 2.0)))
        sem_limit = max(1, int(_load_rule_number(conn, "max_consecutive_warnings", 4.0)))
        cum_limit = max(1, int(_load_rule_number(conn, "max_consecutive_cumulative_warnings", 3.0)))
        study_normal_max = int(_load_rule_number(conn, "study_normal_max_semesters", 10.0))
        study_abs_max = int(_load_rule_number(conn, "study_absolute_max_semesters", 14.0))
        study_extra_semesters = int(_load_rule_number(conn, "study_extra_semesters_once", 2.0))
        study_extra_min_units = int(_load_rule_number(conn, "study_extra_semesters_min_units", 130.0))

    running_cgpa = dict(semester_cumulative_gpas or {})
    if not running_cgpa and transcript:
        running_cgpa = _build_semester_cumulative_gpas(ordered_semesters, transcript)

    sem_start_idx, internal_reset = _semester_warning_start_index(
        ordered_semesters,
        transfer=transfer,
        equated_semesters=equated_semesters,
        transcript=transcript,
    )

    sem_flags: list[bool] = []
    for idx, sem in enumerate(ordered_semesters):
        try:
            g = float(semester_gpas.get(sem) or 0.0)
        except (TypeError, ValueError):
            g = 0.0
        # قبل نقطة احتساب الإنذار الفصلي (أول فصل أو بعد انتقال داخلي): لا إنذار
        if idx < sem_start_idx:
            sem_flags.append(False)
        else:
            sem_flags.append(g < warning_threshold)

    cum_flags: list[bool] = []
    for idx, sem in enumerate(ordered_semesters):
        if idx < dismissal_min_semesters:
            cum_flags.append(False)
            continue
        try:
            if sem in running_cgpa:
                cg = float(running_cgpa.get(sem) or 0.0)
            elif idx == len(ordered_semesters) - 1:
                cg = float(cumulative_gpa or 0.0)
            else:
                cg = 0.0
                # بدون تراكمي جارٍ لا نحتسب إنذاراً تراكمياً للفصول الوسطى
                cum_flags.append(False)
                continue
        except (TypeError, ValueError):
            cum_flags.append(False)
            continue
        cum_flags.append(cg < cum_warning_threshold and cg > 0)

    sem_count = _count_trailing_true(sem_flags)
    cum_count = _count_trailing_true(cum_flags)

    dismissal_tracks = []
    if sem_count >= sem_limit:
        dismissal_tracks.append("semester")
    if cum_count >= cum_limit:
        dismissal_tracks.append("cumulative")
    dismissal_track = (
        "both" if len(dismissal_tracks) == 2
        else (dismissal_tracks[0] if dismissal_tracks else None)
    )

    if dismissal_track:
        status_code = "dismissal_risk"
        parts = []
        if "semester" in dismissal_tracks or dismissal_track == "semester":
            parts.append(
                f"إنذارات فصلية متتالية {sem_count}/{sem_limit} (معدل فصلي < {warning_threshold:.0f}%)"
            )
        if "cumulative" in dismissal_tracks or dismissal_track == "cumulative":
            parts.append(
                f"إنذارات تراكمية متتالية {cum_count}/{cum_limit} (تراكمي < {cum_warning_threshold:.0f}%)"
            )
        label = "معرّض للفصل — " + " · ".join(parts)
    elif sem_count > 0 or cum_count > 0:
        # رمز الحالة يعتمد المسار الأشد؛ العدد يظهر صراحة في التسمية
        primary = sem_count if sem_count >= cum_count else cum_count
        if primary >= 3:
            status_code = "warning_3"
        elif primary == 2:
            status_code = "warning_2"
        else:
            status_code = "warning_1"
        bits = []
        if sem_count > 0:
            bits.append(f"إنذار فصلي {sem_count}/{sem_limit}")
        if cum_count > 0:
            bits.append(f"إنذار تراكمي {cum_count}/{cum_limit}")
        label = " · ".join(bits)
        if sem_count > 0:
            label += f" (فصلي < {warning_threshold:.0f}%)"
        if cum_count > 0 and sem_count == 0:
            label += f" (تراكمي < {cum_warning_threshold:.0f}%)"
    else:
        status_code = "good"
        label = "طالب في وضع أكاديمي سليم"

    extra_notes = []
    try:
        cgpa = float(cumulative_gpa or 0.0)
    except Exception:
        cgpa = 0.0

    semesters_count = len(ordered_semesters)
    if semesters_count and cgpa > 0 and cgpa < dismissal_cgpa_threshold:
        extra_notes.append(
            f"المعدل التراكمي الحالي ({cgpa:.2f}%) أقل من الحد المرجعي {dismissal_cgpa_threshold:.0f}%."
        )

    if semesters_count:
        if semesters_count >= study_abs_max:
            extra_notes.append(
                f"تجاوز الطالب الحد الأقصى المطلق لمدة الدراسة ({study_abs_max} فصل دراسي اعتيادي أو أكثر)؛ "
                f"يجب عرض حالته على مجلس الكلية لاتخاذ قرار نهائي."
            )
        elif semesters_count >= max(study_abs_max - 2, study_normal_max):
            remaining = study_abs_max - semesters_count
            if remaining > 0:
                extra_notes.append(
                    f"تنبيه مدة الدراسة: تبقّى تقريباً {remaining} فصل/فصول قبل بلوغ الحد الأقصى المطلق لمدة الدراسة ({study_abs_max} فصلاً)."
                )
        elif semesters_count >= study_normal_max:
            extra_notes.append(
                f"تنبيه مدة الدراسة: عدد الفصول المنجزة ({semesters_count}) تجاوز المدة النظامية ({study_normal_max} فصول)، "
                f"لكن لم يصل بعد إلى الحد الأقصى المطلق ({study_abs_max}). يمكن النظر في منح فصول إضافية (حتى {study_extra_semesters} فصل/فصول) "
                f"لطالب اجتاز {study_extra_min_units} وحدة دراسية على الأقل وبتوصية من القسم."
            )

    if internal_reset:
        extra_notes.insert(
            0,
            "صُفِّرت الإنذارات الفصلية بعد الانتقال الداخلي بين أقسام الكلية (التراكمية مستمرة).",
        )

    if extra_notes:
        label = f"{label} — " + " ".join(extra_notes)

    return {
        "code": status_code,
        "label": label,
        "semester_warning_count": int(sem_count),
        "cumulative_warning_count": int(cum_count),
        "semester_warning_limit": int(sem_limit),
        "cumulative_warning_limit": int(cum_limit),
        "dismissal_track": dismissal_track,
        "internal_transfer_semester_reset": bool(internal_reset),
    }


def _override_status_by_enrollment(enrollment_status: str, academic_status: dict) -> dict:
    """
    دمج حالة القيد (سحب ملف/إيقاف قيد) مع حالة الإنذار الأكاديمي.
    إذا كانت حالة القيد withdrawn/suspended نعرضها في تقرير الأداء بدل الأكاديمي.
    """
    try:
        es = (enrollment_status or "").strip().lower()
    except Exception:
        es = ""

    base = academic_status or {}
    counts = {
        "semester_warning_count": int(base.get("semester_warning_count") or 0),
        "cumulative_warning_count": int(base.get("cumulative_warning_count") or 0),
        "semester_warning_limit": int(base.get("semester_warning_limit") or 4),
        "cumulative_warning_limit": int(base.get("cumulative_warning_limit") or 3),
        "dismissal_track": base.get("dismissal_track"),
    }

    if es == "withdrawn":
        return {"code": "withdrawn", "label": "سحب ملف", **counts}
    if es == "suspended":
        return {"code": "suspended", "label": "إيقاف قيد", **counts}
    if es == "graduated":
        return {"code": "graduated", "label": "خريج", **counts}
    return base


def _status_payload(status: dict) -> dict:
    """حقول الحالة الأكاديمية المشتركة في تقارير الأداء."""
    return {
        "status_code": status.get("code"),
        "status_label": status.get("label") or "",
        "semester_warning_count": int(status.get("semester_warning_count") or 0),
        "cumulative_warning_count": int(status.get("cumulative_warning_count") or 0),
        "semester_warning_limit": int(status.get("semester_warning_limit") or 4),
        "cumulative_warning_limit": int(status.get("cumulative_warning_limit") or 3),
        "dismissal_track": status.get("dismissal_track"),
        "internal_transfer_semester_reset": bool(status.get("internal_transfer_semester_reset")),
    }


def _parse_csv_set(value: str) -> set[str]:
    if not value:
        return set()
    return {x.strip() for x in str(value).split(",") if x and x.strip()}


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


def _fetch_students_performance_meta(
    cur, *, extra_where: str = "", extra_params: tuple = ()
) -> list[dict]:
    cols = fetch_table_columns(cur.connection, "students")
    has_es = "enrollment_status" in cols
    has_dept = "department_id" in cols
    parts = [
        "s.student_id AS student_id",
        "COALESCE(s.student_name,'') AS student_name",
        "COALESCE(s.join_year,'') AS join_year",
    ]
    if has_es:
        parts.append("COALESCE(s.enrollment_status,'active') AS enrollment_status")
        if "status_changed_at" in cols:
            parts.append("s.status_changed_at AS status_changed_at")
        if "status_reason" in cols:
            parts.append("COALESCE(s.status_reason,'') AS status_reason")
        if "status_changed_term" in cols:
            parts.append("COALESCE(s.status_changed_term,'') AS status_changed_term")
        if "status_changed_year" in cols:
            parts.append("COALESCE(s.status_changed_year,'') AS status_changed_year")
    if has_dept:
        parts.append("s.department_id AS department_id")
        parts.append("COALESCE(d.name_ar, d.code, '') AS department_name")
    sql = "SELECT " + ", ".join(parts) + " FROM students s"
    if has_dept:
        sql += " LEFT JOIN departments d ON d.id = s.department_id"
    if extra_where.strip():
        # يتوقع استدعاءً بـ resolve_scope_sql_for_aliased_student(..., "s")
        sql += " WHERE " + extra_where.strip()
    sql += " ORDER BY s.student_id"
    out: list[dict] = []
    qp = tuple(extra_params) if extra_params else ()
    for r in cur.execute(sql, qp):
        d = {
            "student_id": r["student_id"],
            "student_name": r["student_name"] or "",
            "join_year": r["join_year"] or "",
            "enrollment_status": (r["enrollment_status"] if has_es else "active"),
            "department_id": (r["department_id"] if has_dept else None),
            "department_name": ((r["department_name"] if has_dept else "") or ""),
        }
        if has_es:
            if "status_changed_at" in r.keys():
                d["status_changed_at"] = r["status_changed_at"]
            else:
                d["status_changed_at"] = None
            d["status_reason"] = (r["status_reason"] if "status_reason" in r.keys() else "") or ""
            d["status_changed_term"] = (
                (r["status_changed_term"] if "status_changed_term" in r.keys() else "") or ""
            )
            d["status_changed_year"] = (
                (r["status_changed_year"] if "status_changed_year" in r.keys() else "") or ""
            )
        else:
            d["status_changed_at"] = None
            d["status_reason"] = ""
            d["status_changed_term"] = ""
            d["status_changed_year"] = ""
        out.append(d)
    return out


def _build_filter_summary_ar(
    status_codes: set[str],
    enrollment_values: set[str],
    exclude_enrollment: set[str],
    student_ids: set[str],
    exclude_status_codes: set[str] | None = None,
) -> str:
    parts = []
    status_labels = {
        "good": "سليم أكاديمياً",
        "warning_1": "إنذار (1)",
        "warning_2": "إنذار (2)",
        "warning_3": "إنذار (3)",
        "dismissal_risk": "معرّض للفصل",
        "no_data": "لا توجد بيانات درجات",
        "withdrawn": "سحب ملف (حالة قيد)",
        "suspended": "إيقاف قيد (حالة قيد)",
        "graduated": "خريج",
    }
    if status_codes:
        parts.append("الحالة الظاهرة في التقرير: " + "، ".join(sorted(status_labels.get(s, s) for s in status_codes)))
    en_labels = {"active": "مسجّل", "withdrawn": "سحب ملف", "suspended": "إيقاف قيد", "graduated": "خريج"}
    if enrollment_values:
        parts.append("حالة القيد: " + "، ".join(en_labels.get(e, e) for e in sorted(enrollment_values)))
    if exclude_enrollment:
        parts.append("مستثنى من التصدير: " + "، ".join(en_labels.get(e, e) for e in sorted(exclude_enrollment)))
    if student_ids:
        parts.append(f"طلبة محددون: {len(student_ids)}")
    ex_st = exclude_status_codes or set()
    if ex_st:
        parts.append(
            "مستثنى من التصدير (حالة ظاهرة): "
            + "، ".join(sorted(status_labels.get(s, s) for s in ex_st))
        )
    return " — ".join(parts) if parts else "بدون قيود إضافية (جميع الطلبة المطابقة لباقي المعايير)"


def _prepare_rows_for_print(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        item = dict(r)
        item["enrollment_label_ar"] = _enrollment_label_ar(item.get("enrollment_status"))
        item["status_action_period_ar"] = _format_status_action_period(
            item.get("status_changed_term"), item.get("status_changed_year")
        )
        out.append(item)
    return out


def _build_performance_export_rows(conn) -> list[dict]:
    cur = conn.cursor()
    uname = (session.get("user") or session.get("username") or "").strip()
    mode_blank, _ = resolve_users_list_scope(conn, uname)
    if mode_blank == "empty":
        return []
    st_where, st_params = resolve_scope_sql_for_aliased_student(conn, uname, "s")
    meta_rows = _fetch_students_performance_meta(cur, extra_where=st_where, extra_params=st_params)

    # --- Bulk load: جلب جميع بيانات الدرجات دفعة واحدة بدلاً من N+1 ---
    all_sids = [r["student_id"] for r in meta_rows]
    transcripts_bulk = _load_all_transcripts_bulk(all_sids) if all_sids else {}

    # --- Bulk load: جلب جميع student_exceptions دفعة واحدة ---
    exceptions_map: dict = {}
    if all_sids:
        placeholders = ",".join("?" for _ in all_sids)
        exc_rows = cur.execute(
            f"""
            SELECT se.student_id, se.id, se.note, se.is_active
            FROM student_exceptions se
            INNER JOIN (
                SELECT student_id, MAX(id) AS max_id
                FROM student_exceptions
                WHERE type = 'extra_chance'
                  AND student_id IN ({placeholders})
                GROUP BY student_id
            ) latest ON se.id = latest.max_id
            """,
            tuple(all_sids),
        ).fetchall()
        for er in exc_rows:
            exceptions_map[er["student_id"]] = {
                "is_active": bool(er["is_active"]),
                "note": er["note"] or "",
            }

    data_rows: list[dict] = []
    for r in meta_rows:
        sid = r["student_id"]
        name = r["student_name"]
        join_year = r["join_year"]
        enrollment_status = r["enrollment_status"]
        status_changed_at = r.get("status_changed_at")
        status_reason = r.get("status_reason") or ""
        status_changed_term = r.get("status_changed_term") or ""
        status_changed_year = r.get("status_changed_year") or ""

        tr = transcripts_bulk.get(sid, {})
        ordered = tr.get("ordered_semesters", []) or []
        sem_gpas = tr.get("semester_gpas", {}) or {}
        cumulative_gpa = tr.get("cumulative_gpa", 0.0)
        completed_units = int(tr.get("completed_units") or 0)
        run_cgpa = tr.get("semester_cumulative_gpas") or {}
        transcript = tr.get("transcript") or {}

        last_semester = ordered[-1] if len(ordered) >= 1 else ""
        prev_semester = ordered[-2] if len(ordered) >= 2 else ""
        third_semester = ordered[-3] if len(ordered) >= 3 else ""

        last_gpa = sem_gpas.get(last_semester, None) if last_semester else None
        prev_gpa = sem_gpas.get(prev_semester, None) if prev_semester else None
        third_gpa = sem_gpas.get(third_semester, None) if third_semester else None

        status = _compute_status(
            ordered,
            sem_gpas,
            cumulative_gpa,
            semester_cumulative_gpas=run_cgpa,
            transcript=transcript,
            transfer=tr.get("transfer") or {},
            equated_semesters=tr.get("equated_semesters") or [],
        )
        status = _override_status_by_enrollment(enrollment_status, status)

        exc_info = exceptions_map.get(sid)
        has_extra = bool(exc_info and exc_info["is_active"])
        extra_note = exc_info["note"] if exc_info else ""

        row = {
            "student_id": sid,
            "student_name": name,
            "join_year": join_year,
            "enrollment_status": enrollment_status,
            "status_changed_at": status_changed_at,
            "status_reason": status_reason,
            "status_changed_term": status_changed_term,
            "status_changed_year": status_changed_year,
            "last_semester": last_semester,
            "last_semester_gpa": last_gpa,
            "prev_semester": prev_semester,
            "prev_semester_gpa": prev_gpa,
            "third_semester": third_semester,
            "third_semester_gpa": third_gpa,
            "cumulative_gpa": cumulative_gpa,
            "completed_units": completed_units,
            "extra_chance": has_extra,
            "extra_chance_note": extra_note or "",
        }
        row.update(_status_payload(status))
        data_rows.append(row)
    return data_rows


def _performance_docx_response(rows: list[dict], filter_summary: str):
    import tempfile

    try:
        from docx import Document
        from docx.enum.text import WD_ALIGN_PARAGRAPH
    except ImportError:
        return (
            jsonify({"status": "error", "message": "مكتبة python-docx غير متوفرة. ثبّت docxtpl أو python-docx."}),
            500,
        )

    doc = Document()
    t = doc.add_paragraph()
    t.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r0 = t.add_run("جامعة درنة — كلية الهندسة — قسم الهندسة الميكانيكية")
    r0.bold = True

    t2 = doc.add_paragraph()
    t2.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r1 = t2.add_run("تقرير أداء الطلبة (وثيقة تقريرية)")
    r1.bold = True

    doc.add_paragraph(f"تاريخ الإصدار: {datetime.utcnow().strftime('%Y-%m-%d %H:%M')} UTC")
    doc.add_paragraph(f"معايير الاستخراج: {filter_summary}")

    headers = [
        "الرقم الدراسي",
        "الاسم",
        "سنة الالتحاق",
        "حالة القيد",
        "فصل وسنة الإجراء",
        "الفصل الأخير",
        "الفصل السابق",
        "المعدل التراكمي",
        "الوحدات",
        "الحالة / الملاحظات",
        "فرصة استثنائية",
    ]
    table = doc.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    for i, h in enumerate(headers):
        table.rows[0].cells[i].text = h

    def _sem_gpa(sem: str, gpa):
        if not sem:
            return "—"
        if gpa is None:
            return f"{sem} (—)"
        try:
            return f"{sem} ({float(gpa):.2f})"
        except Exception:
            return f"{sem} (—)"

    for row in rows:
        cells = table.add_row().cells
        cells[0].text = str(row.get("student_id") or "")
        cells[1].text = str(row.get("student_name") or "")
        cells[2].text = str(row.get("join_year") or "")
        cells[3].text = _enrollment_label_ar(row.get("enrollment_status"))
        sap = _format_status_action_period(
            row.get("status_changed_term"), row.get("status_changed_year")
        )
        cells[4].text = sap or "—"
        cells[5].text = _sem_gpa(row.get("last_semester") or "", row.get("last_semester_gpa"))
        cells[6].text = _sem_gpa(row.get("prev_semester") or "", row.get("prev_semester_gpa"))
        try:
            cg = row.get("cumulative_gpa")
            cells[7].text = f"{float(cg):.2f}" if cg is not None else "—"
        except Exception:
            cells[7].text = "—"
        cells[8].text = str(int(row.get("completed_units") or 0))
        cells[9].text = str(row.get("status_label") or "")
        ex = "لا"
        if row.get("extra_chance"):
            note = (row.get("extra_chance_note") or "").strip()
            ex = "نعم" + (f" — {note}" if note else "")
        cells[10].text = ex

    foot = doc.add_paragraph()
    foot.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _fr = foot.add_run("مُنشأ آلياً — لا يُعتمد دون توقيع الجهة المختصة عند الحاجة.")
    _fr.italic = True

    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".docx")
    tmp_path = tmp.name
    tmp.close()
    doc.save(tmp_path)
    fname = f"performance_report_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}.docx"
    return send_file(
        tmp_path,
        mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        as_attachment=True,
        download_name=fname,
    )


def _apply_export_filters(
    rows: list[dict],
    status_codes: set[str],
    enrollment_values: set[str],
    exclude_enrollment: set[str],
    student_ids: set[str],
    exclude_status_codes: set[str] | None = None,
) -> list[dict]:
    out = []
    ex_sc = exclude_status_codes or set()
    for r in rows:
        sid = str(r.get("student_id") or "").strip()
        sc = str(r.get("status_code") or "").strip()
        es = str(r.get("enrollment_status") or "active").strip().lower()

        if ex_sc and sc in ex_sc:
            continue
        if status_codes and sc not in status_codes:
            continue
        if enrollment_values and es not in enrollment_values:
            continue
        if exclude_enrollment and es in exclude_enrollment:
            continue
        if student_ids and sid not in student_ids:
            continue
        out.append(r)
    return out


@performance_bp.route("/report")
@role_required(*ACADEMIC_REPORT_VIEW_ROLES)
def performance_report():
    """
    تقرير موجز لأداء الطلبة:
    - آخر فصلين (أو ثلاثة فصول) مع معدلاتهم.
    - المعدل التراكمي والوحدات المنجزة.
    - حالة تقريبية حسب لائحة الإنذار (مادة 43) وبعض إشارات الفصل (مادة 44).
    """
    results = []
    current_term = ""

    def _empty_report(term: str = ""):
        return jsonify(
            {
                "students": [],
                "meta": {
                    "current_term": term,
                    "semester_honor_min_units": SEMESTER_HONOR_MIN_UNITS,
                },
                "departments": [],
                "semester_top_students": [],
                "cumulative_top_students": [],
            }
        )

    with get_connection() as conn:
        cur = conn.cursor()
        try:
            from backend.services.academic_rules import _ensure_default_rules

            _ensure_default_rules(conn)
        except Exception:
            pass

        term_name, term_year = get_current_term(conn=conn)
        current_term = f"{(term_name or '').strip()} {(term_year or '').strip()}".strip()

        uname = (session.get("user") or session.get("username") or "").strip()
        dept_mode, _dep = resolve_users_list_scope(conn, uname)
        if dept_mode == "empty":
            return _empty_report(current_term)
        st_where, st_params = resolve_scope_sql_for_aliased_student(conn, uname, "s")
        meta_rows = _fetch_students_performance_meta(cur, extra_where=st_where, extra_params=st_params)

        # Scope enforcement:
        # supervisor يرى فقط طلابه المسندين، بينما admin يرى الجميع
        user_role = session.get("user_role")
        is_supervisor = current_supervisor_effective()
        if is_supervisor or user_role == "instructor":
            instructor_id = session.get("instructor_id")
            if not instructor_id:
                return _empty_report(current_term)

            allowed_student_ids = set()
            if is_supervisor:
                allowed_student_ids = {
                    r[0]
                    for r in cur.execute(
                        "SELECT student_id FROM student_supervisor WHERE instructor_id = ?",
                        (instructor_id,),
                    ).fetchall()
                }
            else:
                instr_row = cur.execute(
                    "SELECT name FROM instructors WHERE id = ? LIMIT 1",
                    (instructor_id,),
                ).fetchone()
                instructor_name = instr_row[0] if instr_row else ""
                if not instructor_name:
                    return _empty_report(current_term)

                semester_label = current_term
                if not semester_label:
                    return _empty_report(current_term)

                allowed_student_ids = {
                    r[0]
                    for r in cur.execute(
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
                }

            if allowed_student_ids:
                meta_rows = [r for r in meta_rows if r.get("student_id") in allowed_student_ids]
            else:
                meta_rows = []

        # --- Bulk load: جلب جميع بيانات الدرجات دفعة واحدة بدلاً من N+1 ---
        report_sids = [r["student_id"] for r in meta_rows]
        transcripts_bulk = _load_all_transcripts_bulk(report_sids) if report_sids else {}

        # --- Bulk load: جلب جميع student_exceptions دفعة واحدة ---
        exceptions_map: dict = {}
        if report_sids:
            placeholders = ",".join("?" for _ in report_sids)
            exc_rows = cur.execute(
                f"""
                SELECT se.student_id, se.id, se.note, se.is_active
                FROM student_exceptions se
                INNER JOIN (
                    SELECT student_id, MAX(id) AS max_id
                    FROM student_exceptions
                    WHERE type = 'extra_chance'
                      AND student_id IN ({placeholders})
                    GROUP BY student_id
                ) latest ON se.id = latest.max_id
                """,
                tuple(report_sids),
            ).fetchall()
            for er in exc_rows:
                exceptions_map[er["student_id"]] = {
                    "is_active": bool(er["is_active"]),
                    "note": er["note"] or "",
                }

        for r in meta_rows:
            sid = r["student_id"]
            name = r["student_name"]
            join_year = r["join_year"]
            enrollment_status = r["enrollment_status"]
            status_changed_at = r.get("status_changed_at")
            status_reason = r.get("status_reason") or ""
            status_changed_term = r.get("status_changed_term") or ""
            status_changed_year = r.get("status_changed_year") or ""

            data = transcripts_bulk.get(sid, {})
            ordered = data.get("ordered_semesters", []) or []
            sem_gpas = data.get("semester_gpas", {}) or {}
            sem_units = data.get("semester_completed_units", {}) or {}
            cumulative_gpa = data.get("cumulative_gpa", 0.0)
            completed_units = int(data.get("completed_units") or 0)
            run_cgpa = data.get("semester_cumulative_gpas") or {}
            transcript = data.get("transcript") or {}

            last_semester = ordered[-1] if len(ordered) >= 1 else ""
            prev_semester = ordered[-2] if len(ordered) >= 2 else ""
            third_semester = ordered[-3] if len(ordered) >= 3 else ""

            last_gpa = sem_gpas.get(last_semester, None) if last_semester else None
            prev_gpa = sem_gpas.get(prev_semester, None) if prev_semester else None
            third_gpa = sem_gpas.get(third_semester, None) if third_semester else None

            status = _compute_status(
                ordered,
                sem_gpas,
                cumulative_gpa,
                semester_cumulative_gpas=run_cgpa,
                transcript=transcript,
                transfer=data.get("transfer") or {},
                equated_semesters=data.get("equated_semesters") or [],
            )
            status = _override_status_by_enrollment(enrollment_status, status)

            exc_info = exceptions_map.get(sid)
            has_extra = bool(exc_info and exc_info["is_active"])
            extra_note = exc_info["note"] if exc_info else ""

            # حقول مختصرة للفصل الحالي (للوحة التحليلات)
            cur_key = _match_semester_key(sem_gpas, current_term) or _match_semester_key(
                sem_units, current_term
            )
            current_term_gpa = None
            current_term_units = 0
            if cur_key:
                try:
                    current_term_gpa = float(sem_gpas.get(cur_key)) if sem_gpas.get(cur_key) is not None else None
                except (TypeError, ValueError):
                    current_term_gpa = None
                try:
                    current_term_units = int(sem_units.get(cur_key) or 0)
                except (TypeError, ValueError):
                    current_term_units = 0

            results.append(
                {
                    "student_id": sid,
                    "student_name": name,
                    "join_year": join_year,
                    "enrollment_status": enrollment_status,
                    "department_id": r.get("department_id"),
                    "department_name": r.get("department_name") or "",
                    "status_changed_at": status_changed_at,
                    "status_reason": status_reason,
                    "status_changed_term": status_changed_term,
                    "status_changed_year": status_changed_year,
                    "last_semester": last_semester,
                    "last_semester_gpa": last_gpa,
                    "prev_semester": prev_semester,
                    "prev_semester_gpa": prev_gpa,
                    "third_semester": third_semester,
                    "third_semester_gpa": third_gpa,
                    "ordered_semesters": ordered,
                    "semester_gpas": {k: float(v) for k, v in sem_gpas.items() if v is not None},
                    "semester_completed_units": {
                        k: int(v or 0) for k, v in sem_units.items()
                    },
                    "current_term_gpa": current_term_gpa,
                    "current_term_units": current_term_units,
                    "cumulative_gpa": cumulative_gpa,
                    "completed_units": completed_units,
                    "extra_chance": has_extra,
                    "extra_chance_note": extra_note or "",
                }
            )
            results[-1].update(_status_payload(status))

    semester_top = _rank_semester_honors(
        results,
        current_term,
        min_units=SEMESTER_HONOR_MIN_UNITS,
        limit=10,
    )
    cumulative_top = _rank_cumulative_honors(results, limit=10)

    departments = []
    seen_dept = set()
    for s in results:
        did = s.get("department_id")
        if did is None or did in seen_dept:
            continue
        seen_dept.add(did)
        departments.append(
            {
                "id": did,
                "name": (s.get("department_name") or "").strip() or f"قسم {did}",
            }
        )
    departments.sort(key=lambda d: str(d["name"]))

    return jsonify(
        {
            "students": results,
            "meta": {
                "current_term": current_term,
                "semester_honor_min_units": SEMESTER_HONOR_MIN_UNITS,
            },
            "departments": departments,
            "semester_top_students": semester_top,
            "cumulative_top_students": cumulative_top,
        }
    )


@performance_bp.route("/status/<student_id>")
@role_required("admin", "supervisor", "student")
def performance_status(student_id: str):
    """
    إرجاع حالة أكاديمية موجزة لطالب واحد:
    - status_code, status_label
    - cumulative_gpa, completed_units
    - extra_chance (فرصة استثنائية) إن وُجدت.
    يستخدمها كشف الدرجات لعرض ملاحظة سريعة.
    """
    sid = (student_id or "").strip()
    if not sid:
        return jsonify({"status": "error", "message": "student_id مطلوب"}), 400

    with get_connection() as conn:
        cur = conn.cursor()

        # Scope enforcement:
        # student يرى فقط سجله، supervisor يرى فقط طلابه
        user_role = session.get("user_role")
        if user_role == "student":
            sid_session = session.get("student_id") or session.get("user")
            if (sid_session or "").strip() != sid:
                return jsonify({"status": "error", "message": "FORBIDDEN"}), 403

        is_supervisor = current_supervisor_effective()
        if is_supervisor:
            instructor_id = session.get("instructor_id")
            if not instructor_id:
                return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
            allowed = cur.execute(
                """
                SELECT 1
                FROM student_supervisor
                WHERE student_id = ? AND instructor_id = ?
                LIMIT 1
                """,
                (sid, instructor_id),
            ).fetchone()
            if not allowed:
                return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
        elif user_role not in ("student",):
            uname = (session.get("user") or session.get("username") or "").strip()
            if not student_in_actor_scope(conn, sid, uname):
                return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
        if user_role == "instructor":
            instructor_id = session.get("instructor_id")
            if not instructor_id:
                return jsonify({"status": "error", "message": "FORBIDDEN"}), 403
            instr_row = cur.execute(
                "SELECT name FROM instructors WHERE id = ? LIMIT 1",
                (instructor_id,),
            ).fetchone()
            instructor_name = instr_row[0] if instr_row else ""
            if not instructor_name:
                return jsonify({"status": "error", "message": "FORBIDDEN"}), 403

            term_name, term_year = get_current_term(conn=conn)
            semester_label = f"{(term_name or '').strip()} {(term_year or '').strip()}".strip()
            if not semester_label:
                return jsonify({"status": "error", "message": "FORBIDDEN"}), 403

            allowed = cur.execute(
                """
                SELECT 1
                FROM schedule s
                JOIN registrations r ON r.course_name = s.course_name
                WHERE s.semester = ?
                  AND s.instructor = ?
                  AND r.student_id = ?
                LIMIT 1
                """,
                (semester_label, instructor_name, sid),
            ).fetchone()
            if not allowed:
                return jsonify({"status": "error", "message": "FORBIDDEN"}), 403

        nr = _normalize_role(user_role or "")
        if nr in ("admin", "admin_main", "head_of_department"):
            if not _student_in_effective_scope(conn, sid):
                return jsonify({"status": "error", "message": "FORBIDDEN"}), 403

        cols = fetch_table_columns(conn, "students")
        has_enrollment_status = "enrollment_status" in cols

        data = _load_transcript_data(sid)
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
        if has_enrollment_status:
            row = cur.execute(
                "SELECT COALESCE(enrollment_status,'active') FROM students WHERE student_id = ?",
                (sid,),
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
            (sid,),
        ).fetchone()
        has_extra = bool(exc_row and exc_row[3])
        extra_note = exc_row[2] if exc_row else ""

    payload = {
        "student_id": sid,
        "cumulative_gpa": cumulative_gpa,
        "completed_units": completed_units,
        "extra_chance": has_extra,
        "extra_chance_note": extra_note or "",
    }
    payload.update(_status_payload(status))
    return jsonify(payload)


@performance_bp.route("/extra_chance", methods=["POST"])
@role_required(*ACADEMIC_REPORT_STAFF_ROLES)
def set_extra_chance():
    """
    منح / إلغاء فرصة استثنائية لطالب.
    body:
      - student_id (مطلوب)
      - active: true/false (مطلوب)
      - note: ملاحظة اختيارية
      - created_by: اسم المستخدم (اختياري؛ يمكن إرساله من الواجهة)
    """
    data = request.get_json(force=True) or {}
    sid = (data.get("student_id") or "").strip()
    active_raw = data.get("active")
    note = (data.get("note") or "").strip() or None
    created_by = (data.get("created_by") or "").strip() or None

    if not sid:
        return jsonify({"status": "error", "message": "student_id مطلوب"}), 400

    is_active = 1 if bool(active_raw) else 0

    from datetime import datetime

    now = datetime.utcnow().isoformat()

    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO student_exceptions (student_id, type, note, created_by, created_at, is_active)
            VALUES (?, 'extra_chance', ?, ?, ?, ?)
            """,
            (sid, note, created_by, now, is_active),
        )
        conn.commit()

    return jsonify({"status": "ok"})


@performance_bp.route("/export")
@role_required(*ACADEMIC_REPORT_VIEW_ROLES)
def export_performance():
    """
    تصدير تقرير الأداء مع نفس فلاتر الاستعلام:
      - format=xlsx (افتراضي) | pdf | docx
      - status_codes, enrollment, exclude_enrollment, student_ids
      - exclude_status_codes: حالات تُستبعد (مثلاً no_data لمن لا كشف درجات)
    """
    from pandas import DataFrame

    fmt = (request.args.get("format") or "xlsx").lower().strip()
    status_codes = _parse_csv_set(request.args.get("status_codes", ""))
    enrollment_values = _parse_csv_set(request.args.get("enrollment", ""))
    exclude_enrollment = _parse_csv_set(request.args.get("exclude_enrollment", ""))
    exclude_status_codes = _parse_csv_set(request.args.get("exclude_status_codes", ""))
    student_ids = _parse_csv_set(request.args.get("student_ids", ""))

    with get_connection() as conn:
        data_rows = _build_performance_export_rows(conn)

    data_rows = _apply_export_filters(
        data_rows,
        status_codes=status_codes,
        enrollment_values=enrollment_values,
        exclude_enrollment=exclude_enrollment,
        student_ids=student_ids,
        exclude_status_codes=exclude_status_codes,
    )

    summary = _build_filter_summary_ar(
        status_codes,
        enrollment_values,
        exclude_enrollment,
        student_ids,
        exclude_status_codes=exclude_status_codes,
    )
    generated_at = datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")

    if fmt in ("pdf",):
        print_rows = _prepare_rows_for_print(data_rows)
        html = render_template(
            "performance_report_export_print.html",
            rows=print_rows,
            filter_summary=summary,
            generated_at=generated_at,
        )
        return pdf_response_from_html(html, filename_prefix="performance_report")

    if fmt in ("docx", "word"):
        return _performance_docx_response(data_rows, summary)

    # Excel (افتراضي)
    excel_rows = []
    for r in data_rows:
        er = dict(r)
        er["حالة القيد"] = _enrollment_label_ar(er.get("enrollment_status"))
        er["فصل وسنة الإجراء"] = _format_status_action_period(
            er.get("status_changed_term"), er.get("status_changed_year")
        ) or "—"
        er["ملاحظة القيد"] = (er.get("status_reason") or "").strip()
        er.pop("enrollment_status", None)
        er.pop("status_code", None)
        er.pop("third_semester", None)
        er.pop("third_semester_gpa", None)
        er.pop("status_changed_at", None)
        er.pop("status_reason", None)
        er.pop("status_changed_term", None)
        er.pop("status_changed_year", None)
        excel_rows.append(er)

    preferred = [
        "student_id",
        "student_name",
        "join_year",
        "حالة القيد",
        "فصل وسنة الإجراء",
        "ملاحظة القيد",
        "last_semester",
        "last_semester_gpa",
        "prev_semester",
        "prev_semester_gpa",
        "cumulative_gpa",
        "completed_units",
        "status_label",
        "extra_chance",
        "extra_chance_note",
    ]
    df = DataFrame(excel_rows)
    df = df[[c for c in preferred if c in df.columns]]
    return excel_response_from_df(df, filename_prefix="performance_report")

