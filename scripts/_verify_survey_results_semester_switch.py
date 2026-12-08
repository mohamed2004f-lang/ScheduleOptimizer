# -*- coding: utf-8 -*-
"""تحقق حي: نتائج الاستبيانات تظهر عند تغيير الفصل (صيغ قصيرة/طويلة)."""
from __future__ import annotations

import re
from urllib.parse import quote

from app import app
from backend.core.auth_constants import SESSION_KEY, SESSION_USER
from backend.services.multi_surveys import aggregate_template, list_templates
from backend.services.quality_metrics import resolve_survey_semester_label, term_label_from_conn
from backend.services.survey_analytics import build_course_eval_report, build_course_eval_results_bundle
from backend.services.survey_snapshots import list_available_semesters_for_trends
from backend.services.term_engine import semester_label_aliases
from backend.services.utilities import get_connection


INTERNAL_CODES = [
    "student_services",
    "student_facilities",
    "faculty_hod",
    "faculty_dean",
    "faculty_educational_process",
    "supervisor_advising",
    "supervisor_coordination",
    "staff_workplace",
    "staff_student_services",
]


def _login_hod(client):
    with client.session_transaction() as s:
        s[SESSION_KEY] = True
        s[SESSION_USER] = "ADMIN-MECH-ENG"
        s["username"] = "ADMIN-MECH-ENG"
        s["user_role"] = "head_of_department"
        s["role"] = "head_of_department"
        s["active_mode"] = "head"


def _count_html_scores(html: str) -> int:
    # نسب جاهزة ظاهرة في البطاقات (مثل 82.8 أو 84.7)
    return len(re.findall(r"\b\d{1,3}(?:\.\d)?\s*%|\b\d{1,3}\.\d\b", html))


def main() -> None:
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    _login_hod(client)

    with get_connection() as conn:
        current = term_label_from_conn(conn)
        available = list_available_semesters_for_trends(conn, 2)
        print("current", current)
        print("available", available)

        # فصول للفحص: كل المتاح + صيغ طويلة مكافئة للفصول ذات البيانات
        to_check: list[str] = []
        for sem in available:
            to_check.append(sem)
            for alias in semester_label_aliases(sem):
                if alias not in to_check:
                    to_check.append(alias)
        if current not in to_check:
            to_check.insert(0, current)

        failures: list[str] = []
        for sem in to_check:
            resolved = resolve_survey_semester_label(conn, sem)
            # بيانات خام متوقعة
            expected = {}
            for code in INTERNAL_CODES:
                agg = aggregate_template(conn, code, semester=sem, department_id=2)
                expected[code] = {
                    "n": int(agg.get("response_count") or 0),
                    "ready": bool(agg.get("aggregated")),
                    "score": agg.get("overall_score_percent"),
                }
            ce_summary = build_course_eval_report(conn, semester=sem, department_id=2)
            secs, _ = build_course_eval_results_bundle(
                conn, semester=sem, department_id=2, summary_only=True
            )
            ready_aggs = sum(1 for v in expected.values() if v["ready"])
            total_resp = sum(v["n"] for v in expected.values())
            ce_n = int(ce_summary.get("response_count") or 0)
            ce_ready = bool(ce_summary.get("aggregated"))
            sec_ready = sum(1 for s in (secs or []) if s.get("aggregated"))
            # لفصل الربيع المخزّن يجب أن تظهر تقييمات المقرر مع أي صيغة مكافئة
            if resolved.startswith("ربيع") and "25-26" in resolved:
                if ce_n < 100 or sec_ready < 20:
                    failures.append(f"ce_missing:{sem}")
                    print("  CE_EXPECT_FAIL ce_n", ce_n, "sec_ready", sec_ready)

            # صفحة النتائج
            url = f"/academic_quality/surveys/results?semester={quote(sem)}"
            page = client.get(url)
            html = page.get_data(as_text=True)
            ok_status = page.status_code == 200
            # التسمية المعروضة يجب أن تكون المحلولة (ذات البيانات) إن وُجدت
            shown = resolved in html
            # إن وُجدت نتائج مجمّعة في البيانات، يجب أن تظهر نسبها في الصفحة
            missing_scores = []
            for code, meta in expected.items():
                if meta["ready"] and meta["score"] is not None:
                    token = str(meta["score"])
                    if token not in html and token.replace(".", ",") not in html:
                        missing_scores.append(f"{code}:{token}")
            if ce_ready and ce_summary.get("overall_score_percent") is not None:
                token = str(ce_summary.get("overall_score_percent"))
                if token not in html and token.replace(".", ",") not in html:
                    missing_scores.append(f"course_eval:{token}")

            # يجب ألا يظهر خياران مكافئان لنفس الفصل في القائمة
            option_labels = re.findall(
                r'<option[^>]*value="([^"]+)"[^>]*>',
                html,
            )
            spring_opts = [o for o in option_labels if o.startswith("ربيع") and "25" in o]
            dup_spring = len(spring_opts) > 1

            has_data = total_resp > 0 or ce_n > 0
            page_ok = ok_status and shown and (not missing_scores) and (not dup_spring)
            # الفصل الحالي قد يكون بلا بيانات بعد التصفير — هذا مقبول إن لم تُطلب نتائج
            if not has_data and sem == current:
                page_ok = ok_status and not dup_spring

            print(
                "SEM",
                repr(sem),
                "->",
                repr(resolved),
                "status",
                page.status_code,
                "agg_ready",
                ready_aggs,
                "resp",
                total_resp,
                "ce",
                ce_n,
                "sec_ready",
                sec_ready,
                "/",
                len(secs or []),
                "missing_scores",
                missing_scores or "-",
                "dup_spring",
                dup_spring,
                "OK" if page_ok else "FAIL",
            )
            if not page_ok:
                failures.append(sem)

        # مقارنة مباشرة: الصيغة الطويلة = القصيرة لربيع
        short = "ربيع 25-26"
        long = "ربيع 2025/2026"
        if any(x.startswith("ربيع") for x in available):
            a_short = {
                c: aggregate_template(conn, c, semester=short, department_id=2).get("response_count")
                for c in INTERNAL_CODES
            }
            a_long = {
                c: aggregate_template(conn, c, semester=long, department_id=2).get("response_count")
                for c in INTERNAL_CODES
            }
            eq = a_short == a_long
            print("short_vs_long_counts_equal", eq)
            if not eq:
                failures.append("short_vs_long")
                print(" short", a_short)
                print(" long", a_long)
            p1 = client.get(f"/academic_quality/surveys/results?semester={quote(short)}")
            p2 = client.get(f"/academic_quality/surveys/results?semester={quote(long)}")
            h1, h2 = p1.get_data(as_text=True), p2.get_data(as_text=True)
            # بعد الحل يجب أن تُعرض نفس التسمية المختارة فعلياً (المحلولة)
            r1 = resolve_survey_semester_label(conn, short)
            r2 = resolve_survey_semester_label(conn, long)
            print("resolved_short", r1, "resolved_long", r2, "same", r1 == r2)
            # نفس النسب المميزة
            marker = "82.8"
            both = (marker in h1) and (marker in h2)
            print("both_pages_show_82.8", both, "len", len(h1), len(h2))
            if not both or r1 != r2:
                failures.append("page_parity")

    if failures:
        print("VERIFY_FAIL", failures)
        raise SystemExit(1)
    print("VERIFY_OK")


if __name__ == "__main__":
    main()
