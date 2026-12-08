"""لائحة الإنذارات: 4 فصلية متتالية / 3 تراكمية متتالية مع عدّاد ظاهر."""

from __future__ import annotations

import backend.services.performance as perf


def _patch_rules(monkeypatch, **overrides):
    defaults = {
        "warning_semester_threshold": 50.0,
        "warning_cumulative_threshold": 50.0,
        "dismissal_cgpa_threshold": 35.0,
        "dismissal_min_semesters": 1.0,  # ابدأ الاحتساب من الفصل الثاني
        "max_consecutive_warnings": 4.0,
        "max_consecutive_cumulative_warnings": 3.0,
        "study_normal_max_semesters": 10.0,
        "study_absolute_max_semesters": 14.0,
        "study_extra_semesters_once": 2.0,
        "study_extra_semesters_min_units": 130.0,
    }
    defaults.update(overrides)

    def _load(_conn, key, default):
        return float(defaults.get(key, default))

    monkeypatch.setattr(perf, "_load_rule_number", _load)
    monkeypatch.setattr(perf, "get_connection", lambda: _NullConn())


class _NullConn:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_semester_warning_counts_and_dismissal_at_four(monkeypatch):
    _patch_rules(monkeypatch)
    ordered = ["س1", "س2", "س3", "س4", "س5"]
    # أول فصل يُتجاهل؛ ثم 4 فصول < 50
    gpas = {"س1": 60, "س2": 40, "س3": 41, "س4": 42, "س5": 43}
    st = perf._compute_status(ordered, gpas, 45.0)
    assert st["semester_warning_count"] == 4
    assert st["code"] == "dismissal_risk"
    assert st["dismissal_track"] == "semester"
    assert "4/4" in st["label"]


def test_semester_three_is_warning_not_dismissal(monkeypatch):
    _patch_rules(monkeypatch)
    ordered = ["س1", "س2", "س3", "س4"]
    gpas = {"س1": 70, "س2": 40, "س3": 41, "س4": 42}
    st = perf._compute_status(ordered, gpas, 55.0)
    assert st["semester_warning_count"] == 3
    assert st["code"] == "warning_3"
    assert st["dismissal_track"] is None
    assert "3/4" in st["label"]


def test_cumulative_three_triggers_dismissal(monkeypatch):
    _patch_rules(monkeypatch, dismissal_min_semesters=1.0)
    ordered = ["س1", "س2", "س3", "س4"]
    gpas = {"س1": 70, "س2": 70, "س3": 70, "س4": 70}
    run = {"س1": 70, "س2": 45, "س3": 44, "س4": 43}
    st = perf._compute_status(
        ordered,
        gpas,
        43.0,
        semester_cumulative_gpas=run,
    )
    assert st["cumulative_warning_count"] == 3
    assert st["code"] == "dismissal_risk"
    assert st["dismissal_track"] == "cumulative"
    assert "تراكمي" in st["label"]


def test_good_status_when_recovered(monkeypatch):
    _patch_rules(monkeypatch)
    ordered = ["س1", "س2", "س3", "س4"]
    gpas = {"س1": 40, "س2": 40, "س3": 40, "س4": 70}
    st = perf._compute_status(ordered, gpas, 60.0)
    assert st["semester_warning_count"] == 0
    assert st["code"] == "good"


def test_internal_transfer_resets_semester_warnings_keeps_cumulative(monkeypatch):
    _patch_rules(monkeypatch, dismissal_min_semesters=1.0)
    ordered = ["س1", "س2", "س3", "س4", "س5", "س6"]
    # قبل الانتقال سلسلة فصلية طويلة؛ بعده 3 فصول منخفضة فقط
    gpas = {"س1": 40, "س2": 40, "س3": 40, "س4": 45, "س5": 40, "س6": 41}
    run = {"س1": 40, "س2": 40, "س3": 40, "س4": 42, "س5": 41, "س6": 40}
    st = perf._compute_status(
        ordered,
        gpas,
        40.0,
        semester_cumulative_gpas=run,
        transfer={"kind": "internal", "label": "قسم قديم", "badge": "منتقل — من قسم قسم قديم"},
        equated_semesters=["س3"],
    )
    assert st["internal_transfer_semester_reset"] is True
    # العد الفصلي يبدأ بعد س3 → س4,س5,س6 = 3 (بدون التصفير كانت ≥4 → فصل فصلي)
    assert st["semester_warning_count"] == 3
    # التراكمية لا تُصفَّر
    assert st["cumulative_warning_count"] >= 3
    assert st["code"] == "dismissal_risk"
    assert st["dismissal_track"] == "cumulative"
    assert "صُفِّرت الإنذارات الفصلية" in st["label"]


def test_external_transfer_does_not_reset_semester_warnings(monkeypatch):
    _patch_rules(monkeypatch)
    ordered = ["س1", "س2", "س3", "س4", "س5"]
    gpas = {"س1": 60, "س2": 40, "س3": 40, "س4": 40, "س5": 40}
    st = perf._compute_status(
        ordered,
        gpas,
        55.0,
        transfer={"kind": "external", "label": "كلية أخرى", "badge": "منتقل — من كلية أخرى"},
        equated_semesters=["س2"],
    )
    assert st["internal_transfer_semester_reset"] is False
    assert st["semester_warning_count"] == 4
    assert st["code"] == "dismissal_risk"
