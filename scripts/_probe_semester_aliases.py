# -*- coding: utf-8 -*-
from backend.services.survey_analytics import _semester_label_aliases, _semesters_equivalent
from backend.services.term_engine import parse_semester_label

for s in ("ربيع 25-26", "ربيع 2025/2026", "ربيع 2025-2026", "خريف 2026/2027", "خريف 26-27"):
    print(repr(s), "parsed", parse_semester_label(s))
    print("  aliases", _semester_label_aliases(s))

print("equiv", _semesters_equivalent("ربيع 25-26", "ربيع 2025/2026"))
