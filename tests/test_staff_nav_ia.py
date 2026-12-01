# -*- coding: utf-8 -*-
"""Smoke: هيكل القائمة الرئيسية + breadcrumb الجودة بعد إعادة ترتيب IA."""
from pathlib import Path

from backend.core.auth import compute_capabilities

ROOT = Path(__file__).resolve().parents[1]
NAV = (ROOT / "frontend" / "templates" / "base_nav.html").read_text(encoding="utf-8")
NAV_JS = (ROOT / "frontend" / "static" / "js" / "nav-auth.js").read_text(encoding="utf-8")
NAV_SHELL = (ROOT / "frontend" / "static" / "js" / "nav-shell.js").read_text(
    encoding="utf-8"
)
NAV_CODE = NAV + NAV_JS + NAV_SHELL
BC = (ROOT / "frontend" / "templates" / "partials" / "quality_breadcrumb.html").read_text(
    encoding="utf-8"
)


def test_nav_core_ids_preserved():
    for nav_id in (
        "navDashboard",
        "navStudentAffairsWrap",
        "navPlanningMenuWrap",
        "navAcademicRecordsMenuWrap",
        "navCatalogWrap",
        "navFacultySupervisionWrap",
        "navQualityAccreditationWrap",
        "navAdminSettingsWrap",
        "navAccountMenuWrap",
        "navTermClosure",
        "navHodCourseDeliveryTop",
        "navDeanFinalBatches",
        "navHodFinalBatch",
        "academicRecordsMenuList",
        "studentAffairsMenuList",
        "adminSettingsMenuList",
    ):
        assert f'id="{nav_id}"' in NAV, nav_id


def test_nav_short_labels_present():
    assert 'class="nav-label-short"' in NAV
    assert 'class="nav-label-full"' in NAV
    assert "الجودة" in NAV
    assert "المقررات" in NAV


def test_supervisor_nav_shell_keeps_quality_admin_out():
    assert "enforceSupervisorNavShell" in NAV_JS
    assert "navQualityAccreditationWrap" in NAV
    assert "هوية الكلية وبرنامجك" in NAV
    assert "supervisorSlimNav" in NAV_JS
    assert "!inSupervisorPortal && !supervisorSlimNav" in NAV_JS or "inSupervisorPortal && !supervisorSlimNav" in NAV_JS or (
        "وضع المشرف لا يشارك شريط الإدارة" in NAV_CODE
    )


def test_nav_role_secondary_and_expanded_order_config():
    assert "STAFF_NAV_SECONDARY_BY_ROLE" in NAV_JS
    assert "QUALITY_PRIMARY_ROLES" in NAV_JS
    assert "EXPANDED_NAV_ORDER" in NAV_JS
    assert "applyQualityNavTier" in NAV_JS
    assert "applyRoleDropdownOrders" in NAV_JS
    assert "applyStaffExpandedNav" in NAV_JS
    assert "COMPACT_PRIMARY_ORDER" not in NAV_JS
    assert "navDensityToggleWrap" not in NAV
    assert "navStaffCompactMoreWrap" not in NAV
    # الصنف يُضاف من JS وليس من القالب الثابت
    assert "nav-staff-expanded" in NAV_JS
    # رئيس القسم: الجودة primary مثل القيادات + اعتماد القسم في الترتيب
    assert "'head_of_department'" in NAV_CODE
    assert "navHodCourseDeliveryWrap" in NAV
    hod_block_start = NAV_JS.find("head_of_department: [")
    assert hod_block_start > 0
    assert "navHodCourseDeliveryWrap" in NAV_JS[hod_block_start : hod_block_start + 2500]


def test_nav_freeze_guards_after_dropdown_patch():
    assert "dispose()" not in NAV_SHELL
    assert "display: 'static'" in NAV_SHELL or 'display: "static"' in NAV_SHELL
    m = __import__("re").search(
        r"function\s+navHide\s*\(\s*el\s*\)\s*\{([^}]{0,240})\}",
        NAV_JS,
    )
    assert m and "navHide(" not in m.group(1)


def test_hod_head_ops_caps_and_quality():
    caps = compute_capabilities("head_of_department", 0, "head")
    assert caps.get("nav_staff_operations_menu") is True
    assert caps.get("nav_term_closure") is True
    assert caps.get("nav_surveys_results") is True
    assert caps.get("nav_admin_settings") is True
    assert caps.get("nav_users_admin") is False
    assert caps.get("nav_dashboard") is True
    assert caps.get("nav_supervision") is True


def test_hod_instructor_mode_not_staff_ops():
    caps = compute_capabilities("head_of_department", 0, "instructor")
    assert caps.get("nav_staff_operations_menu") is False
    assert caps.get("nav_instructor_portal_menu") is True


def test_dean_has_admin_settings_cap():
    caps = compute_capabilities("college_dean", 0, "dean")
    assert caps.get("nav_admin_settings") is True
    assert caps.get("nav_users_admin") is True


def test_vice_dean_no_admin_settings():
    caps = compute_capabilities("academic_vice_dean", 0, "vice_dean")
    assert caps.get("nav_admin_settings") is False
    assert caps.get("nav_term_closure") is True


def test_quality_breadcrumb_partial():
    assert "so-quality-breadcrumb" in BC
    assert "/academic_quality/dashboard" in BC
    assert "qa_crumb_hub" in BC


def test_archives_top_level_nav_menu():
    nav = (ROOT / "frontend" / "templates" / "base_nav.html").read_text(encoding="utf-8")
    assert 'id="navArchivesMenuWrap"' in nav
    assert ">الأرشيف<" in nav or "الأرشيف</span>" in nav
    assert 'id="navDeptArchive"' in nav
    assert 'id="navCollegeArchive"' in nav
    assert 'id="navArchiveShared"' in nav
    # لا تكرار داخل قائمة الجودة
    quality_chunk = nav.split('id="qualityAccreditationMenuList"')[1].split('id="archivesMenuList"')[0]
    assert "navDeptArchive" not in quality_chunk
    assert "الاعتماد</h6>" in quality_chunk or ">الاعتماد<" in quality_chunk
    pages = [
        "term_closure.html",
        "survey_results.html",
        "quality_assistant.html",
        "quality_glossary.html",
        "department_archive.html",
        "accreditation_compliance_map.html",
        "college_profile.html",
    ]
    for name in pages:
        text = (ROOT / "frontend" / "templates" / name).read_text(encoding="utf-8")
        assert "partials/quality_breadcrumb.html" in text, name
