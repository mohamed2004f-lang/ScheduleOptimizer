"""دليل صفحات المساعد الذكي حسب الدور — دور الصفحة، عملها، استخدامها، المشاكل."""

from __future__ import annotations

from typing import Any

_ALL_STAFF = (
    "instructor",
    "head_of_department",
    "academic_vice_dean",
    "quality_committee",
    "college_dean",
)
_UPPER = (
    "academic_vice_dean",
    "quality_committee",
    "college_dean",
)
_HOD_UP = (
    "head_of_department",
    "academic_vice_dean",
    "quality_committee",
    "college_dean",
)

ROLE_PAGE_HELP: list[dict[str, Any]] = [
    {
        "code": "my_courses",
        "label_ar": "مقرراتي",
        "href": "/my_courses",
        "path_prefixes": ("/my_courses", "/schedule/my_assigned_sections"),
        "modes": ("instructor", "head_of_department"),
        "page_guide_key": "my_courses",
        "keywords": (
            "مقرراتي",
            "شُعب",
            "شعب",
            "clo",
            "خطة أسبوعية",
            "محاور",
            "ملف المقرر",
            "my courses",
        ),
        "role_ar": "لوحة عمل الأستاذ لإدارة الشعب المكلّف بها ومتابعة الجودة التشغيلية للمقرر.",
        "purpose_ar": "تجميع الشعب، الخطة الأسبوعية، تقييم CLO، المحاور، الإعلانات، وتقرير الإغلاق في مكان واحد.",
        "how_works_ar": (
            "تُحمَّل الشعب من الجدول المعتمد. ما تدخله هنا يغذي لوحة مخرجات القسم "
            "وبطاقة الأداء وشواهد الاعتماد عند الربط اليدوي."
        ),
        "how_to_use_ar": [
            "افتح مقرراتي وتحقق من بطاقات الإحصائيات (شعب/طلاب/CLO/محاور).",
            "من تبويب الشُعب: حدّث المفردات والخطة الأسبوعية واربط كل أسبوع بـ CLO.",
            "أدخل نسب تحقق CLO بعد الاختبارات، ثم أكمل المحاور وأرسل تقرير الإغلاق.",
            "صدّر ملف المقرر الشامل لأرشيفك الشخصي عند الحاجة.",
        ],
        "problems_ar": [
            {
                "problem_ar": "لا تظهر شعب أو الأرقام صفر",
                "fix_ar": "تأكد من تكليفك في الجدول المعتمد لهذا الفصل؛ إن لزم تواصل مع رئيس القسم.",
            },
            {
                "problem_ar": "CLO غير مقيّم أو ضعيف",
                "fix_ar": "أدخل النسب من قسم التقييم في الشعبة اعتماداً على مسودات الدرجات المرتبطة بالمخرج.",
            },
            {
                "problem_ar": "تقرير الإغلاق لا يُرسل",
                "fix_ar": "أكمل تقييم CLO أولاً، ثم أرسل من تبويب التقارير قبل انتقال الفصل.",
            },
        ],
    },
    {
        "code": "grade_drafts",
        "label_ar": "مسودات الدرجات",
        "href": "/grade_drafts",
        "path_prefixes": ("/grade_drafts",),
        "modes": ("instructor", "head_of_department"),
        "page_guide_key": "grade_drafts",
        "keywords": ("درجات", "مسودة", "رصد", "نشر درجات", "كنترول", "grade"),
        "role_ar": "إدخال ومراجعة درجات الطلاب قبل الاعتماد/النشر الرسمي.",
        "purpose_ar": "حفظ مسودات آمنة قابلة للمراجعة دون اعتبارها نهائية قبل مسار الاعتماد.",
        "how_works_ar": "تُحفظ المسودات للمقرر/الشعبة ثم تمر عبر مسار المراجعة حسب صلاحيات الكلية.",
        "how_to_use_ar": [
            "اختر المقرر/الشعبة والفصل.",
            "أدخل الدرجات واحفظ المسودة.",
            "أرسل للمراجعة عند اكتمال الرصد — لا تُنشر كنهائية قبل الاعتماد.",
        ],
        "problems_ar": [
            {
                "problem_ar": "لا أستطيع الحفظ أو الإرسال",
                "fix_ar": "تحقق من نافذة الفصل وصلاحيتك على الشعبة، وأعد تحميل الصفحة بعد انقطاع الشبكة.",
            },
            {
                "problem_ar": "الدرجات لا تظهر للطلاب",
                "fix_ar": "المسودات غير مرئية للطلاب حتى الاعتماد/النشر الرسمي.",
            },
        ],
    },
    {
        "code": "attendance_export",
        "label_ar": "تصدير الحضور",
        "href": "/attendance_export",
        "path_prefixes": ("/attendance_export",),
        "modes": ("instructor", "head_of_department"),
        "page_guide_key": "attendance_export",
        "keywords": ("حضور", "غياب", "تصدير حضور", "attendance"),
        "role_ar": "استخراج كشوف الحضور/الغياب للشُعب.",
        "purpose_ar": "تصدير منظم للمتابعة الإدارية أو الأرشفة.",
        "how_works_ar": "تختار الشعبة/الفترة ثم تصدّر الملف حسب المتاح في الصفحة.",
        "how_to_use_ar": [
            "حدد الشعبة والفترة.",
            "صدّر الكشف وراجعه قبل التسليم الرسمي.",
        ],
        "problems_ar": [
            {
                "problem_ar": "ملف فارغ أو ناقص",
                "fix_ar": "تأكد من تسجيل الحضور في المصدر الصحيح وأن الشعبة ضمن تكليفك.",
            }
        ],
    },
    {
        "code": "instructor_quality_hub",
        "label_ar": "بوابة جودة الأستاذ",
        "href": "/academic_quality/instructor/quality-hub",
        "path_prefixes": ("/academic_quality/instructor/quality-hub",),
        "modes": ("instructor", "head_of_department", "academic_vice_dean", "college_dean"),
        "page_guide_key": "instructor_quality_hub",
        "keywords": ("بوابة جودة", "جودة الأستاذ", "تعبئة استبيان أستاذ"),
        "role_ar": "مدخل مبسّط لجودة الأستاذ دون قوائم الإدارة الكاملة.",
        "purpose_ar": "تعبئة الاستبيانات المطلوبة وروابط CLO/الهوية بسرعة.",
        "how_works_ar": "تجمع الروابط حسب وضعك الحالي (تعبئة + قراءة هوية + CLO).",
        "how_to_use_ar": [
            "افتح البوابة من قائمة الجودة للأستاذ.",
            "أكمل الاستبيانات المعلّقة ثم انتقل لمقرراتي للمخرجات.",
        ],
        "problems_ar": [
            {
                "problem_ar": "لا أرى قائمة ضمان الجودة الإدارية",
                "fix_ar": "هذا متعمّد لدور الأستاذ — استخدم البوابة ومقرراتي والمساعد.",
            }
        ],
    },
    {
        "code": "course_delivery_report",
        "label_ar": "تقرير تنفيذ المقرر",
        "href": "/course_delivery_page",
        "path_prefixes": ("/course_delivery_page", "/academic_quality/course_reports"),
        "modes": _ALL_STAFF,
        "page_guide_key": None,
        "keywords": (
            "تقرير مقرر",
            "تنفيذ المقرر",
            "مفردات",
            "نسب إنجاز",
            "course delivery",
            "جودة المقررات",
        ),
        "role_ar": "توثيق تنفيذ المفردات ونسب الإنجاز والفجوات للمقرر.",
        "purpose_ar": "شهادة تشغيلية لجودة تنفيذ المقرر تدعم الاعتماد عند الربط اليدوي.",
        "how_works_ar": "الأستاذ يعبّئ النسب والفجوات؛ القيادة تراجع الحزم من فهرس التقارير.",
        "how_to_use_ar": [
            "الأستاذ: عبّئ التقرير من مقرراتي أو صفحة تعبئة المقرر.",
            "للمعاينة/PDF: افتح تقارير جودة المقررات ثم اختر المقرر أو الحزمة.",
            "للاعتماد: اقترح الشاهد ثم اربط يدوياً في خريطة الاعتماد.",
        ],
        "problems_ar": [
            {
                "problem_ar": "لا أجد معاينة الطباعة",
                "fix_ar": "استخدم فهرس تقارير جودة المقررات وليس صفحة التعبئة وحدها.",
            }
        ],
    },
    {
        "code": "dashboard",
        "label_ar": "لوحة التحكم",
        "href": "/dashboard",
        "path_prefixes": ("/dashboard",),
        "modes": _HOD_UP,
        "page_guide_key": "dashboard",
        "keywords": ("لوحة التحكم", "لوحة رئيس", "dashboard", "تنبيهات قسم"),
        "role_ar": "ملخص تشغيلي للقسم/الكلية: إحصائيات، تنبيهات، واختصارات.",
        "purpose_ar": "معرفة ما يحتاج متابعة فورية (درجات، إغلاق، طلبات تسجيل، جدول).",
        "how_works_ar": "تجمع مؤشرات من التسجيل والجدول والجودة ضمن نطاق دورك.",
        "how_to_use_ar": [
            "راجع البطاقات والتنبيهات أولاً.",
            "انقر الاختصار للمهمة المعلّقة (طلبات، إغلاق، درجات).",
        ],
        "problems_ar": [
            {
                "problem_ar": "أرى بيانات أقل من الأدمن",
                "fix_ar": "رئيس القسم يرى نطاق قسمه فقط — هذا متوقع.",
            }
        ],
    },
    {
        "code": "schedule_form",
        "label_ar": "الجدول الدراسي",
        "href": "/schedule",
        "path_prefixes": ("/schedule",),
        "modes": _HOD_UP,
        "page_guide_key": "schedule_form",
        "keywords": ("جدول", "شعبة", "قاعة", "تعارض", "schedule", "نشر الجدول"),
        "role_ar": "بناء ونشر الجدول الدراسي للقسم.",
        "purpose_ar": "توزيع المحاضرات والتكليفات دون تعارضات قبل الاعتماد.",
        "how_works_ar": "المسودات تُحرَّر ثم تُعتمد/تُنشر حسب مسار الكلية؛ التكليف يغذي مقرراتي للأساتذة.",
        "how_to_use_ar": [
            "أضف/عدّل الخانات وتحقق من التعارضات.",
            "احفظ كمسودة ثم انشر بعد المراجعة.",
            "تأكد من تكليف الأساتذة الصحيح لكل شعبة.",
        ],
        "problems_ar": [
            {
                "problem_ar": "تعارض قاعة أو أستاذ",
                "fix_ar": "راجع مؤشرات التعارض في الصفحة وعدّل الوقت/القاعة قبل النشر.",
            },
            {
                "problem_ar": "الأستاذ لا يرى الشعبة في مقرراتي",
                "fix_ar": "تأكد من نشر الجدول وتكليف الأستاذ على الشعبة في الفصل الحالي.",
            },
        ],
    },
    {
        "code": "registration_requests",
        "label_ar": "طلبات التسجيل (إضافة/حذف)",
        "href": "/registration_requests",
        "path_prefixes": ("/registration_requests",),
        "modes": _HOD_UP,
        "page_guide_key": "registration_requests",
        "keywords": (
            "طلبات تسجيل",
            "إضافة حذف",
            "موافقة طلب",
            "add drop",
            "registration request",
        ),
        "role_ar": "مراجعة طلبات الطلاب لإضافة/حذف/تحويل شعب ضمن نطاق القسم.",
        "purpose_ar": "ضبط العبء والمقررات مع احترام نوافذ التقويم والقواعد.",
        "how_works_ar": "الطلب يمر بالموافقة؛ عند القبول يُنفَّذ على سجل التسجيل تلقائياً إن كانت النافذة مفتوحة.",
        "how_to_use_ar": [
            "افتح الطلبات المعلّقة وراجع الساعات والمتطلبات.",
            "وافق أو ارفض مع سبب واضح.",
            "إن فشل التنفيذ: تحقق من نافذة التقويم الأكاديمي.",
        ],
        "problems_ar": [
            {
                "problem_ar": "النافذة مغلقة",
                "fix_ar": "راجع التقويم الأكاديمي ونوافذ الإضافة/الحذف مع الإدارة.",
            },
            {
                "problem_ar": "لا تظهر طلبات قسم آخر",
                "fix_ar": "النطاق حسب قسمك — الأدمن يرى أوسع.",
            },
        ],
    },
    {
        "code": "department_lo_dashboard",
        "label_ar": "لوحة مخرجات القسم",
        "href": "/academic_quality/ilo/department/dashboard",
        "path_prefixes": ("/academic_quality/ilo/department",),
        "modes": _HOD_UP,
        "page_guide_key": "department_lo_dashboard",
        "keywords": ("مخرجات القسم", "plo", "تحقق clo", "لوحة مخرجات"),
        "role_ar": "متابعة تحقق مخرجات البرنامج عبر مقررات القسم.",
        "purpose_ar": "رصد الفجوات الحمراء/الصفراء وتوجيه الأساتذة لإكمال التقييم.",
        "how_works_ar": "تجمع نسب CLO التي يدخلها الأساتذة وتربطها بـ PLO.",
        "how_to_use_ar": [
            "اختر الفصل والقسم.",
            "راجع الألوان وحدد المقررات غير المقيّمة أو الضعيفة.",
            "اطلب من الأستاذ إكمال مقرراتي ثم أعد التحديث.",
        ],
        "problems_ar": [
            {
                "problem_ar": "مقرر بلا بيانات",
                "fix_ar": "الأستاذ لم يُدخل تقييم CLO بعد — ذكّره عبر مقرراتي.",
            }
        ],
    },
    {
        "code": "course_closure_reports",
        "label_ar": "تقارير إغلاق المقررات",
        "href": "/course_closure_reports",
        "path_prefixes": ("/course_closure_reports",),
        "modes": _HOD_UP,
        "page_guide_key": "course_closure_reports",
        "keywords": ("إغلاق مقرر", "تقرير إقفال", "اعتماد إغلاق", "closure"),
        "role_ar": "مراجعة واعتماد تقارير إغلاق الأساتذة.",
        "purpose_ar": "إغلاق حلقة الجودة الفصلية للمقرر.",
        "how_works_ar": "الأستاذ يرسل التقرير؛ رئيس القسم يراجع ويعتمد أو يعيد.",
        "how_to_use_ar": [
            "افتح التقارير المعلّقة.",
            "راجع CLO والتوصيات ثم اعتمد أو أعد مع ملاحظة.",
        ],
        "problems_ar": [
            {
                "problem_ar": "تقرير ناقص",
                "fix_ar": "أعد للأستاذ لاستكمال تقييم CLO قبل الاعتماد.",
            }
        ],
    },
    {
        "code": "department_archive",
        "label_ar": "أرشيف القسم",
        "href": "/academic_quality/archive",
        "path_prefixes": ("/academic_quality/archive",),
        "modes": _HOD_UP,
        "page_guide_key": "department_archive",
        "keywords": ("أرشيف القسم", "محضر", "قرار", "مراسلات", "شواهد قسم"),
        "role_ar": "خزانة وثائق القسم كشواهد تشغيلية.",
        "purpose_ar": "حفظ محاضر/قرارات/مراسلات قابلة للربط لاحقاً بالاعتماد.",
        "how_works_ar": "ترفع الوثيقة مصنّفة حسب النوع والفصل؛ المساعد يقترح الربط ولا يعتمد.",
        "how_to_use_ar": [
            "اختر الفصل والقسم.",
            "أضف وثيقة بالنوع الصحيح وارفع الملف.",
            "عند الاعتماد: اربط الشاهد يدوياً من خريطة الاعتماد.",
        ],
        "problems_ar": [
            {
                "problem_ar": "لا أجد الوثيقة لاحقاً",
                "fix_ar": "تحقق من فلتر الفصل/النوع والقسم الصحيح.",
            }
        ],
    },
    {
        "code": "department_policy_head",
        "label_ar": "سياسات القسم",
        "href": "/department_policy",
        "path_prefixes": ("/department_policy",),
        "modes": ("head_of_department",),
        "page_guide_key": "department_policy_head",
        "keywords": ("سياسات القسم", "سياسة", "اعتماد سياسة"),
        "role_ar": "صياغة سياسات داخلية للقسم وإرسالها للاعتماد.",
        "purpose_ar": "توحيد قواعد التوزيع والإرشاد والتأجيل داخل القسم.",
        "how_works_ar": "مسودة ثم إرسال للمدير/العمادة ثم معتمدة أو مرفوضة.",
        "how_to_use_ar": [
            "أضف سياسة واحفظ كمسودة.",
            "أرسل للاعتماد بعد اكتمال النص.",
        ],
        "problems_ar": [
            {
                "problem_ar": "معلّقة طويلاً",
                "fix_ar": "راجع صفحة اعتماد السياسات لدى العمادة/الأدمن.",
            }
        ],
    },
    {
        "code": "survey_results",
        "label_ar": "نتائج الاستبيانات",
        "href": "/academic_quality/surveys/results",
        "path_prefixes": ("/academic_quality/surveys/results",),
        "modes": _HOD_UP,
        "page_guide_key": "survey_results",
        "keywords": ("نتائج استبيان", "تقييم مقرر", "رضا", "survey results"),
        "role_ar": "عرض نتائج التقييم ضمن نطاق القسم أو الكلية حسب الدور.",
        "purpose_ar": "قراءة نقاط الضعف في التدريس والخدمة لدعم التحسين.",
        "how_works_ar": "تجمع الردود؛ رئيس القسم يرى نطاقه، والقيادة أوسع.",
        "how_to_use_ar": [
            "اختر الفصل ونوع الاستبيان.",
            "راجع الشعب/المقررات ذات المتوسط المنخفض.",
            "ناقش التحسين مع الأستاذ عبر المساعد أو التصعيد.",
        ],
        "problems_ar": [
            {
                "problem_ar": "أرى شعب أقل من الأدمن",
                "fix_ar": "النطاق حسب قسمك؛ الشعب اليتيمة تاريخياً قد تظهر للأدمن فقط.",
            }
        ],
    },
    {
        "code": "faculty_scorecards",
        "label_ar": "بطاقات أداء الأساتذة",
        "href": "/faculty_scorecards",
        "path_prefixes": ("/faculty_scorecards",),
        "modes": _HOD_UP,
        "page_guide_key": "faculty_scorecards",
        "keywords": ("بطاقة أداء", "scorecard", "أداء أستاذ"),
        "role_ar": "ملخص أداء تدريسي وتشغيلي لكل أستاذ.",
        "purpose_ar": "متابعة اكتمال المهام (CLO/إغلاق/محاور) والدعم الإداري.",
        "how_works_ar": "تُشتق المؤشرات من مقرراتي والتقارير المرتبطة.",
        "how_to_use_ar": [
            "اختر الفصل وراجع البطاقات الحمراء أولاً.",
            "وجّه الأستاذ لإكمال الفجوات من مقرراتي.",
        ],
        "problems_ar": [
            {
                "problem_ar": "بطاقة ضعيفة رغم التدريس الجيد",
                "fix_ar": "غالباً نقص إدخال CLO أو تقرير الإغلاق وليس التقييم التدريسي وحده.",
            }
        ],
    },
    {
        "code": "quality_dashboard",
        "label_ar": "لوحة الجودة الأكاديمية",
        "href": "/academic_quality/dashboard",
        "path_prefixes": ("/academic_quality/dashboard",),
        "modes": _HOD_UP,
        "page_guide_key": "academic_quality_dashboard",
        "keywords": ("لوحة الجودة", "مؤشرات جودة", "فجوات اعتماد"),
        "role_ar": "نظرة تشغيلية على مسارات الجودة — ليست درجة اعتماد رسمية.",
        "purpose_ar": "توجيه العمل نحو الأرشيف/الاستبيانات/الخرائط حسب الفجوة.",
        "how_works_ar": "تجمع مؤشرات تشغيلية من عدة مصادر دون إغلاق امتثال تلقائي.",
        "how_to_use_ar": [
            "راجع المؤشرات والفجوات.",
            "انتقل للأرشيف أو النتائج أو الخريطة حسب الحاجة.",
        ],
        "problems_ar": [
            {
                "problem_ar": "ظننت أن النسبة تعني اعتماداً",
                "fix_ar": "المؤشرات تشغيلية فقط؛ الاعتماد قرار بشري عبر الخريطة والشواهد.",
            }
        ],
    },
    {
        "code": "college_archive",
        "label_ar": "أرشيف الكلية",
        "href": "/academic_quality/college-archive",
        "path_prefixes": ("/academic_quality/college-archive",),
        "modes": _UPPER,
        "page_guide_key": "college_archive",
        "keywords": ("أرشيف الكلية", "خزانة عميد", "مشاركة أرشيف"),
        "role_ar": "خزائن قيادة الكلية والسجل المشترك.",
        "purpose_ar": "حفظ وثائق العميد/الوكيل/جودة الكلية ومشاركتها بأمان.",
        "how_works_ar": "مستودعات حسب الدور مع سجل مشترك وصلاحيات مشاركة.",
        "how_to_use_ar": [
            "افتح الخزانة المناسبة لدورك.",
            "ارفع الوثيقة وصنّفها ثم شارك عند الحاجة.",
        ],
        "problems_ar": [
            {
                "problem_ar": "لا أرى أرشيف القسم هنا",
                "fix_ar": "أرشيف القسم مسار منفصل تحت academic_quality/archive.",
            }
        ],
    },
    {
        "code": "college_profile",
        "label_ar": "هوية الكلية / الهرم الاستراتيجي",
        "href": "/academic_quality/college",
        "path_prefixes": ("/academic_quality/college",),
        "modes": ("college_dean", "quality_committee", "academic_vice_dean"),
        "page_guide_key": "college_profile",
        "keywords": ("هوية الكلية", "رسالة", "رؤية", "أهداف", "هرم", "profile"),
        "role_ar": "تحرير الرسالة/الرؤية/القيم وشجرة الأهداف (للمخوّلين).",
        "purpose_ar": "تأسيس الهوية المؤسسية التي تُقرأ لاحقاً في قصة الهوية للأساتذة.",
        "how_works_ar": "التحرير للمخوّلين؛ الباقون يقرؤون قصة الهوية دون KPI.",
        "how_to_use_ar": [
            "حدّث النصوص والأهداف بحذر.",
            "استخدم المساعد لمناقشة الصياغة ثم اعتمد بشرياً.",
        ],
        "problems_ar": [
            {
                "problem_ar": "لا زر تحرير",
                "fix_ar": "التعديل للعميد/الأدمن الرئيسي عادةً — استخدم وضع القراءة.",
            }
        ],
    },
    {
        "code": "accreditation_map",
        "label_ar": "خريطة الاعتماد والشواهد",
        "href": "/academic_quality/accreditation/map?scope=inst",
        "path_prefixes": ("/academic_quality/accreditation",),
        "modes": ("college_dean", "quality_committee", "academic_vice_dean"),
        "page_guide_key": "accreditation_map",
        "keywords": ("اعتماد", "شواهد", "خريطة", "inst", "prog", "امتثال"),
        "role_ar": "متابعة مؤشرات INST/PROG وربط الشواهد يدوياً.",
        "purpose_ar": "إغلاق الفجوات المعيارية بقرار بشري موثّق.",
        "how_works_ar": "الاقتراح آلي؛ الربط النهائي يدوي بعد مراجعة اللجنة.",
        "how_to_use_ar": [
            "اختر النطاق INST أو PROG.",
            "راجع المؤشر واربط الشاهد بعد التأكد.",
            "الاستبيان وحده لا يُغلق المعيار.",
        ],
        "problems_ar": [
            {
                "problem_ar": "لا أستطيع فتح الخريطة",
                "fix_ar": "قد تكون مقفلة مؤقتاً لصلاحيات أضيق — راجع الأدمن الرئيسي.",
            }
        ],
    },
    {
        "code": "survey_invites",
        "label_ar": "دعوات الاستبيانات الخارجية",
        "href": "/academic_quality/surveys/invites",
        "path_prefixes": ("/academic_quality/surveys/invites",),
        "modes": ("college_dean",),
        "page_guide_key": "survey_invites",
        "keywords": ("دعوات", "خريجين", "جهات عمل", "حملة استبيان"),
        "role_ar": "إنشاء روابط حملات للخريجين وجهات العمل.",
        "purpose_ar": "جمع تغذية راجعة خارجية منظّمة.",
        "how_works_ar": "تُنشأ الحملة بروابط؛ النتائج تظهر لاحقاً في نتائج الاستبيانات.",
        "how_to_use_ar": [
            "أنشئ حملة وحدد الجمهور.",
            "انشر الرابط وراقب الاستجابة.",
        ],
        "problems_ar": [
            {
                "problem_ar": "لا أرى صفحة الدعوات",
                "fix_ar": "مقصورة عادةً على العميد والأدمن الرئيسي.",
            }
        ],
    },
    {
        "code": "analytics_dashboard",
        "label_ar": "لوحة التحليلات",
        "href": "/analytics",
        "path_prefixes": ("/analytics",),
        "modes": _UPPER,
        "page_guide_key": "analytics_dashboard",
        "keywords": ("تحليلات", "إحصائيات كلية", "analytics"),
        "role_ar": "مؤشرات تحليلية أوسع للكلية.",
        "purpose_ar": "دعم القرار التشغيلي عبر اتجاهات التسجيل/الأداء.",
        "how_works_ar": "تجميع من قواعد التشغيل ضمن صلاحياتك.",
        "how_to_use_ar": [
            "اختر الفصل والمؤشر.",
            "صدّر عند الحاجة للتقارير الإدارية.",
        ],
        "problems_ar": [
            {
                "problem_ar": "أرقام تختلف عن لوحة القسم",
                "fix_ar": "نطاق الكلية أوسع من قسم واحد — قارن بنفس الفلاتر.",
            }
        ],
    },
    {
        "code": "term_closure",
        "label_ar": "إغلاق الفصل / تشغيل الفصل",
        "href": "/term_closure",
        "path_prefixes": ("/term_closure", "/term_ops"),
        "modes": _UPPER,
        "page_guide_key": None,
        "keywords": ("إغلاق فصل", "تشغيل فصل", "term closure", "نوافذ"),
        "role_ar": "إدارة انتقال الفصل والنوافذ التشغيلية الحساسة.",
        "purpose_ar": "إغلاق آمن للمهام الفصلية قبل الانتقال.",
        "how_works_ar": "تتحقق من اكتمال المسارات ثم تُغلق/تُفتح النوافذ حسب التقويم.",
        "how_to_use_ar": [
            "راجع قائمة التحقق قبل الإغلاق.",
            "لا تغلق وفي القسم مهام حرجة معلّقة دون تنسيق.",
        ],
        "problems_ar": [
            {
                "problem_ar": "أساتذة عالقون بعد الإغلاق",
                "fix_ar": "راجع النوافذ المتبقية أو افتح استثناءً مضبوطاً عبر التقويم/التشغيل.",
            }
        ],
    },
    {
        "code": "academic_calendar",
        "label_ar": "التقويم الأكاديمي",
        "href": "/academic_calendar",
        "path_prefixes": ("/academic_calendar",),
        "modes": _HOD_UP,
        "page_guide_key": "academic_calendar",
        "keywords": ("تقويم", "نوافذ", "تسجيل", "إضافة حذف", "calendar"),
        "role_ar": "ضبط فترات التسجيل والإضافة/الحذف والأنشطة الفصلية.",
        "purpose_ar": "حراسة عمليات الكتابة على التسجيل والجداول المرتبطة.",
        "how_works_ar": "النوافذ تمنع أو تسمح بالعمليات؛ الرسائل مثل نافذة مغلقة تأتي منها.",
        "how_to_use_ar": [
            "راجع نوافذ الفصل الحالي.",
            "عدّل عبر المخوّلين فقط ثم أبلغ رؤساء الأقسام.",
        ],
        "problems_ar": [
            {
                "problem_ar": "فشل حفظ تسجيل بسبب نافذة مغلقة",
                "fix_ar": "افتح النافذة المناسبة في التقويم أو انتظر الفترة الصحيحة.",
            }
        ],
    },
    {
        "code": "notifications_center",
        "label_ar": "مركز الإشعارات",
        "href": "/notifications",
        "path_prefixes": ("/notifications",),
        "modes": _ALL_STAFF,
        "page_guide_key": "notifications_center",
        "keywords": ("إشعارات", "تنبيهات", "notifications"),
        "role_ar": "متابعة التنبيهات التشغيلية لدورك.",
        "purpose_ar": "عدم إضاعة طلبات/اعتمادات/مهام معلّقة.",
        "how_works_ar": "تظهر أيضاً من الشريط العلوي؛ المركز للأرشيف والقراءة الجماعية.",
        "how_to_use_ar": [
            "افتح من الجرس أو المركز.",
            "علّم كمقروء بعد المعالجة.",
        ],
        "problems_ar": [
            {
                "problem_ar": "إشعار قديم",
                "fix_ar": "افتح الرابط وتحقق من حالة الطلب الحالية فقد تكون نُفذت.",
            }
        ],
    },
    {
        "code": "quality_assistant",
        "label_ar": "المساعد الذكي",
        "href": "/academic_quality/assistant",
        "path_prefixes": ("/academic_quality/assistant",),
        "modes": _ALL_STAFF,
        "page_guide_key": "quality_assistant",
        "keywords": ("مساعد", "دردشة", "مساعدة منظومة", "كيف أستخدم"),
        "role_ar": "مرشد حسب دورك لصفحات المنظومة والجودة — يقترح ولا يعتمد.",
        "purpose_ar": "شرح الصفحات، الاستخدام، المشاكل، والصياغة المعيارية.",
        "how_works_ar": "وضعان: دردشة جودة ومساعدة منظومة؛ الموضوعات تُصفّى حسب وضعك.",
        "how_to_use_ar": [
            "اختر وضعك ثم تبويب مساعدة المنظومة لأسئلة الصفحات.",
            "أو اسأل من الزر العائم في الصفحة الحالية عن دور الصفحة.",
        ],
        "problems_ar": [
            {
                "problem_ar": "رد عام غير مرتبط بصفحتي",
                "fix_ar": "اكتب اسم الصفحة أو استخدم الزر العائم من داخل الصفحة.",
            }
        ],
    },
    {
        "code": "survey_hub",
        "label_ar": "تعبئة الاستبيانات",
        "href": "/academic_quality/surveys",
        "path_prefixes": ("/academic_quality/surveys",),
        "modes": _ALL_STAFF,
        "page_guide_key": "survey_hub",
        "keywords": ("تعبئة استبيان", "استبيانات مطلوبة", "survey hub"),
        "role_ar": "إكمال الاستبيانات المطلوبة حسب وضعك.",
        "purpose_ar": "جمع تقييمات داخلية/دورية في وقتها.",
        "how_works_ar": "تعرض المطلوب لك فقط؛ النتائج المجمّعة للقيادة من صفحة أخرى.",
        "how_to_use_ar": [
            "افتح الاستبيان المعلّق وأكمل البنود.",
            "أرسل قبل إغلاق الدورة.",
        ],
        "problems_ar": [
            {
                "problem_ar": "لا أرى النتائج هنا",
                "fix_ar": "النتائج المجمّعة لرئيس القسم/القيادة من صفحة النتائج.",
            }
        ],
    },
    {
        "code": "ilo_catalog",
        "label_ar": "كتالوج مخرجات التعلم",
        "href": "/academic_quality/ilo",
        "path_prefixes": ("/academic_quality/ilo",),
        "modes": _ALL_STAFF,
        "page_guide_key": "ilo_catalog",
        "keywords": ("كتالوج مخرجات", "glo", "plo", "clo", "مصفوفة"),
        "role_ar": "عرض/إدارة هيكل GLO/PLO/CLO حسب صلاحيتك.",
        "purpose_ar": "ضمان اتساق المخرجات قبل التقييم في مقرراتي.",
        "how_works_ar": "الكتالوج مرجعي؛ التقييم الفعلي يتم في مقرراتي ولوحة القسم.",
        "how_to_use_ar": [
            "ابحث عن المقرر/البرنامج.",
            "راجع الربط PLO مع CLO قبل إدخال نسب التحقق.",
        ],
        "problems_ar": [
            {
                "problem_ar": "CLO غير مربوط",
                "fix_ar": "أصلح الربط من الكتالوج (للمخوّل) ثم أعد التقييم.",
            }
        ],
    },
]


def page_help_for_mode(mode: str) -> list[dict[str, Any]]:
    m = (mode or "").strip()
    return [p for p in ROLE_PAGE_HELP if m in (p.get("modes") or ())]


def match_page_help(
    query: str = "",
    *,
    mode: str = "",
    page_path: str = "",
    topic_code: str = "",
) -> dict[str, Any] | None:
    """مطابقة دليل صفحة حسب المسار أو الرمز أو الكلمات."""
    pages = page_help_for_mode(mode) if mode else list(ROLE_PAGE_HELP)
    if not pages:
        pages = list(ROLE_PAGE_HELP)

    code = (topic_code or "").strip().lower()
    if code:
        for p in pages:
            if str(p.get("code") or "").lower() == code:
                return p
        for p in ROLE_PAGE_HELP:
            if str(p.get("code") or "").lower() == code:
                return p

    path = (page_path or "").strip().split("?", 1)[0]
    if path:
        best = None
        best_len = -1
        for p in pages:
            for pref in p.get("path_prefixes") or ():
                pref_s = str(pref)
                if (
                    path == pref_s
                    or path.startswith(pref_s.rstrip("/") + "/")
                    or path.startswith(pref_s)
                ):
                    if len(pref_s) > best_len:
                        best = p
                        best_len = len(pref_s)
        if best is not None:
            return best

    q = (query or "").strip().lower()
    if not q:
        return None
    best = None
    best_score = 0
    for p in pages:
        score = 0
        for kw in p.get("keywords") or ():
            k = str(kw).lower()
            if k and k in q:
                score += 3 if len(k) > 4 else 2
        label = (p.get("label_ar") or "").lower()
        if label and label in q:
            score += 4
        elif label:
            for part in label.split():
                if len(part) > 2 and part in q:
                    score += 1
        if score > best_score:
            best_score = score
            best = p
    return best if best_score > 0 else None


def format_page_help_bullets(page: dict[str, Any], *, question: str = "") -> list[str]:
    bullets: list[str] = []
    if question:
        bullets.append(f"سؤالك: {question}")
        bullets.append("")
    bullets.append(f"دور الصفحة: {page.get('role_ar') or '—'}")
    bullets.append(f"عملها: {page.get('purpose_ar') or '—'}")
    bullets.append(f"كيف تعمل: {page.get('how_works_ar') or '—'}")
    bullets.append("")
    bullets.append("كيف تستخدمها:")
    for i, step in enumerate(page.get("how_to_use_ar") or [], 1):
        bullets.append(f"{i}) {step}")
    problems = list(page.get("problems_ar") or [])
    if problems:
        bullets.append("")
        bullets.append("مشاكل شائعة وحلولها:")
        for item in problems:
            bullets.append(
                f"• {item.get('problem_ar') or 'مشكلة'}: {item.get('fix_ar') or '—'}"
            )
    bullets.append("")
    bullets.append("ملاحظة: إرشاد استخدام — ليس اعتماد امتثال تلقائي.")
    return bullets


def page_help_as_usage_topic(page: dict[str, Any]) -> dict[str, Any]:
    """تحويل دليل الصفحة لشكل مواضيع مساعدة المنظومة."""
    steps = list(page.get("how_to_use_ar") or [])
    return {
        "code": page.get("code"),
        "label_ar": page.get("label_ar"),
        "keywords": tuple(page.get("keywords") or ()),
        "steps_ar": steps,
        "links": (
            [{"href": page.get("href"), "label_ar": page.get("label_ar")}]
            if page.get("href")
            else []
        ),
        "page_guide_key": page.get("page_guide_key"),
        "role_ar": page.get("role_ar"),
        "purpose_ar": page.get("purpose_ar"),
        "how_works_ar": page.get("how_works_ar"),
        "problems_ar": list(page.get("problems_ar") or []),
        "rich_page_help": True,
    }


def list_page_help_topics(mode: str = "") -> list[dict[str, Any]]:
    pages = page_help_for_mode(mode) if mode else list(ROLE_PAGE_HELP)
    return [page_help_as_usage_topic(p) for p in pages]
