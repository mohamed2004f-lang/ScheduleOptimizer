"""أوائل الفصل الحالي مقابل المميزين التراكميين."""

from backend.services.performance import (
    SEMESTER_HONOR_MIN_UNITS,
    _rank_cumulative_honors,
    _rank_semester_honors,
)


def _student(**kwargs):
    base = {
        "student_id": "1",
        "student_name": "طالب",
        "enrollment_status": "active",
        "department_id": 1,
        "department_name": "ميكانيكا",
        "cumulative_gpa": 80.0,
        "completed_units": 40,
        "ordered_semesters": ["خريف 2025"],
        "last_semester": "خريف 2025",
        "semester_gpas": {"خريف 2025": 90.0},
        "semester_completed_units": {"خريف 2025": 15},
    }
    base.update(kwargs)
    return base


def test_semester_honors_requires_min_units_and_ranks_by_semester_gpa():
    term = "خريف 2025"
    students = [
        _student(
            student_id="a",
            student_name="عالي حمل ناقص",
            semester_gpas={term: 99.0},
            semester_completed_units={term: 11},  # أقل من 12 → يُستبعد
            cumulative_gpa=95.0,
        ),
        _student(
            student_id="b",
            student_name="ثاني فصلي",
            semester_gpas={term: 88.0},
            semester_completed_units={term: 12},
            cumulative_gpa=70.0,
        ),
        _student(
            student_id="c",
            student_name="أول فصلي",
            semester_gpas={term: 92.0},
            semester_completed_units={term: 14},
            cumulative_gpa=75.0,
        ),
        _student(
            student_id="d",
            student_name="بدون الفصل",
            semester_gpas={"ربيع 2024": 100.0},
            semester_completed_units={"ربيع 2024": 18},
            ordered_semesters=["ربيع 2024"],
            last_semester="ربيع 2024",
            cumulative_gpa=99.0,
        ),
    ]
    top = _rank_semester_honors(students, term, min_units=SEMESTER_HONOR_MIN_UNITS, limit=10)
    assert [r["student_id"] for r in top] == ["c", "b"]
    assert top[0]["semester_gpa"] == 92.0
    assert top[0]["semester_units"] == 14


def test_cumulative_honors_kept_independent_of_semester_units():
    term = "خريف 2025"
    students = [
        _student(
            student_id="low_load_high_cum",
            student_name="تراكمي عالي حمل قليل",
            semester_gpas={term: 99.0},
            semester_completed_units={term: 6},
            cumulative_gpa=97.5,
            completed_units=120,
        ),
        _student(
            student_id="mid",
            student_name="وسط",
            semester_gpas={term: 85.0},
            semester_completed_units={term: 15},
            cumulative_gpa=80.0,
            completed_units=60,
        ),
    ]
    cum = _rank_cumulative_honors(students, limit=5)
    assert cum[0]["student_id"] == "low_load_high_cum"
    sem = _rank_semester_honors(students, term, min_units=12, limit=5)
    assert [r["student_id"] for r in sem] == ["mid"]


def test_inactive_students_excluded_from_both_lists():
    term = "خريف 2025"
    students = [
        _student(
            student_id="out",
            enrollment_status="withdrawn",
            semester_gpas={term: 100.0},
            semester_completed_units={term: 18},
            cumulative_gpa=100.0,
        ),
        _student(
            student_id="in",
            semester_gpas={term: 80.0},
            semester_completed_units={term: 12},
            cumulative_gpa=80.0,
        ),
    ]
    assert [r["student_id"] for r in _rank_semester_honors(students, term)] == ["in"]
    assert [r["student_id"] for r in _rank_cumulative_honors(students)] == ["in"]
