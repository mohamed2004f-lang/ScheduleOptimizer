"""مطابقة تسميات الفصل لنتائج الاستبيانات (ربيع 25-26 ↔ ربيع 2025/2026)."""

from __future__ import annotations

from backend.services.term_engine import (
    dedupe_semester_labels,
    semester_label_aliases,
    semester_labels_equivalent,
)


def test_spring_short_and_long_are_equivalent():
    assert semester_labels_equivalent("ربيع 25-26", "ربيع 2025/2026")
    aliases = semester_label_aliases("ربيع 2025/2026")
    assert "ربيع 25-26" in aliases
    assert "ربيع 2025/2026" in aliases


def test_dedupe_keeps_one_spring_label():
    labels = dedupe_semester_labels(["ربيع 25-26", "ربيع 2025/2026", "خريف 2026/2027"])
    springs = [x for x in labels if x.startswith("ربيع")]
    assert len(springs) == 1
    assert "خريف 2026/2027" in labels
