  // دالة تسجيل الخروج — تنقل كامل إلى GET /logout (يمسح الجلسة + cookies)
  function handleLogout() {
    const btn = document.getElementById('logoutBtn');
    if (btn) btn.disabled = true;
    window.location.assign('/logout');
  }
  window.handleLogout = handleLogout;
  (function bindLogoutButton() {
    function attachOne(id) {
      const logoutBtn = document.getElementById(id);
      if (!logoutBtn || logoutBtn.dataset.logoutBound === '1') return;
      logoutBtn.dataset.logoutBound = '1';
      logoutBtn.addEventListener('click', function (ev) {
        ev.preventDefault();
        handleLogout();
      });
    }
    function attach() {
      attachOne('logoutBtn');
      attachOne('logoutBtnMobile');
    }
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', attach);
    } else {
      attach();
    }
  })();

  // إظهار/إخفاء عبر d-none فقط — متوافق مع CSP style-src-attr 'none' (STYLE_STRICT)
  function navHide(el) {
    if (!el) return;
    el.classList.add('d-none');
    el.setAttribute('aria-hidden', 'true');
  }
  function navShow(el, _displayWhenShown) {
    if (!el) return;
    el.classList.remove('d-none');
    el.removeAttribute('aria-hidden');
  }
  function navSetVisible(el, visible, displayWhenShown) {
    if (visible) navShow(el, displayWhenShown);
    else navHide(el);
  }
  function navIsHidden(el) {
    if (!el) return true;
    return el.classList.contains('d-none');
  }

  // التحقق من حالة تسجيل الدخول وتطبيق الشريط — DOMContentLoaded (وليس load) لتجنب وميض القائمة
  async function runNavAuthCheck() {
    const INSTRUCTOR_FLAT_WRAP_IDS = [
      'navInsLibraryWrap', 'navInsMyContactWrap', 'navInsQualityHubWrap', 'navInsIloCatalogWrap', 'navInstructorRowBreak',
      'navInsMyScheduleWrap', 'navInsMyExamsWrap', 'navInsMyAttendanceWrap',
      'navInsScheduleWrap', 'navInsCalendarWrap', 'navInsDeptExamsWrap',
      'navInsAttendanceWrap', 'navInsSupervisorWrap', 'navInsQualityAssistantWrap', 'navInsStudentLoWrap',
    ];

    function hideInstructorFlatNav() {
      INSTRUCTOR_FLAT_WRAP_IDS.forEach(id => {
        const el = document.getElementById(id);
        if (el) { navHide(el); }
      });
      const more = document.getElementById('navInstructorMoreWrap');
      if (more) { navHide(more); }
      const insCat = document.getElementById('navInsCatalogWrap');
      if (insCat) { navHide(insCat); }
    }

    function hideStudentNavShell() {
      ['navStudentPortalWrap', 'navStudentRegistrationsWrap', 'navStudentCatalogWrap', 'navStudentMoreWrap'].forEach(id => {
        const el = document.getElementById(id);
        if (el) { navHide(el); }
      });
    }

    function revealCatalogBrowseNav() {
      // قائمة الإدارة الثانوية — فقط للموظفين (رئيس قسم…)
      const wrap = document.getElementById('navCatalogWrap');
      if (wrap) navShow(wrap);
      ['navCourses', 'navPrereqs', 'navPrereqsFlowchart'].forEach(id => {
        const el = document.getElementById(id);
        if (el) navShow(el);
      });
      [
        'navCollegeCatalogCourses', 'navCollegeSharedCatalogCourses', 'navCollegeCatalogCoursesDivider',
      ].forEach(id => {
        const el = document.getElementById(id);
        if (el) navHide(el);
      });
    }

    function enforceStudentNavShell() {
      const hideIds = [
        'navDashboardWrap', 'navAnalyticsWrap', 'navStudentAffairsWrap', 'navAcademicRecordsMenuWrap', 'navDeptReportsMenuWrap',
        'navPlanningMenuWrap', 'navFacultySupervisionWrap', 'navCatalogWrap',
        'navAdminSettingsWrap', 'navQualityAccreditationWrap', 'navArchivesMenuWrap',
        'navMyCoursesWrap', 'navInstructorMoreWrap', 'navInstructorGradeDraftsWrap', 'navInsCatalogWrap',
      ].concat(INSTRUCTOR_FLAT_WRAP_IDS);
      hideIds.forEach(id => {
        const el = document.getElementById(id);
        if (el) { navHide(el); }
      });
      ['navStudentPortalWrap', 'navStudentRegistrationsWrap', 'navStudentCatalogWrap', 'navStudentMoreWrap'].forEach(id => {
        const el = document.getElementById(id);
        if (el) { navShow(el); }
      });
      const navBar = document.querySelector('.app-navbar');
      if (navBar) {
        navBar.classList.add('nav-shell-student');
        navBar.classList.remove('nav-shell-instructor', 'nav-staff-compact', 'nav-staff-expanded');
      }
    }

    function enforceInstructorNavShell() {
      hideStudentNavShell();
      const hideIds = [
        'navDashboardWrap', 'navAnalyticsWrap', 'navStudentAffairsWrap', 'navAcademicRecordsMenuWrap', 'navDeptReportsMenuWrap',
        'navPlanningMenuWrap', 'navFacultySupervisionWrap', 'navCatalogWrap',
        'navAdminSettingsWrap', 'navQualityAccreditationWrap',
        'navSupervisorPortalWrap', 'navSupervisorSurveysWrap',
        'navSupCollegeStoryWrap', 'navSupQualityReportWrap', 'navSupTranscriptWrap',
        'navSupPerformanceWrap', 'navSupAddDropFormsWrap', 'navSupSummaryPdfWrap', 'navSupSurveysFullWrap',
        'navSupervisorMoreWrap',
        'navHodCourseDeliveryWrap', 'navInstructorMoreWrap',
      ];
      hideIds.forEach(id => {
        const el = document.getElementById(id);
        if (el) { navHide(el); }
      });
      const showIds = [
        'navMyCoursesWrap', 'navInstructorGradeDraftsWrap', 'navInsCatalogWrap',
        'navInsLibraryWrap', 'navInsMyContactWrap', 'navInsQualityHubWrap', 'navInsIloCatalogWrap', 'navInstructorRowBreak',
        'navInsMyScheduleWrap', 'navInsMyExamsWrap', 'navInsMyAttendanceWrap',
        'navInsCalendarWrap', 'navInsDeptExamsWrap',
        'navInsAttendanceWrap', 'navArchivesMenuWrap',
      ];
      showIds.forEach(id => {
        const el = document.getElementById(id);
        if (el) { navShow(el); }
      });
      // إخفاء محرر الجدول الدراسي من قائمة الأستاذ (يبقى لرئيس القسم/الإدارة)
      const wrapInsSchedule = document.getElementById('navInsScheduleWrap');
      if (wrapInsSchedule) {
        navHide(wrapInsSchedule);
      }
      const navBar = document.querySelector('.app-navbar');
      if (navBar) {
        navBar.classList.add('nav-shell-instructor');
        navBar.classList.remove('nav-shell-student', 'nav-shell-supervisor', 'nav-staff-compact', 'nav-staff-expanded');
      }
    }

    function enforceSupervisorNavShell() {
      hideStudentNavShell();
      hideInstructorFlatNav();
      const hideIds = [
        'navDashboardWrap', 'navAnalyticsWrap', 'navStudentAffairsWrap', 'navAcademicRecordsMenuWrap', 'navDeptReportsMenuWrap',
        'navPlanningMenuWrap', 'navFacultySupervisionWrap', 'navCatalogWrap',
        'navAdminSettingsWrap', 'navQualityAccreditationWrap', 'navArchivesMenuWrap',
        'navMyCoursesWrap', 'navInstructorMoreWrap', 'navInstructorGradeDraftsWrap',
        'navHodCourseDeliveryWrap',
      ];
      hideIds.forEach(id => {
        const el = document.getElementById(id);
        if (el) { navHide(el); }
      });
      const wrapInsCat = document.getElementById('navInsCatalogWrap');
      if (wrapInsCat) navShow(wrapInsCat);
      const SUPERVISOR_FLAT_WRAP_IDS = [
        'navSupervisorPortalWrap', 'navSupervisorSurveysWrap',
        'navSupQualityReportWrap', 'navSupTranscriptWrap',
        'navSupPerformanceWrap', 'navSupAddDropFormsWrap',
        'navSupSummaryPdfWrap', 'navSupSurveysFullWrap',
      ];
      SUPERVISOR_FLAT_WRAP_IDS.forEach(id => {
        const el = document.getElementById(id);
        if (el) { navShow(el); }
      });
      const collegeStory = document.getElementById('navSupCollegeStoryWrap');
      if (collegeStory) {
        navHide(collegeStory);
      }
      const navBar = document.querySelector('.app-navbar');
      if (navBar) {
        navBar.classList.add('nav-shell-supervisor');
        navBar.classList.remove('nav-shell-student', 'nav-shell-instructor', 'nav-staff-compact', 'nav-staff-expanded');
      }
    }

    try {
      const response = await fetch('/auth/check', {
        credentials: 'include',
        cache: 'no-store',
        headers: { 'Accept': 'application/json' }
      });
      const data = await response.json();
      
      if (!data.authenticated) {
        // المستخدم غير مسجل دخول، توجيهه لصفحة تسجيل الدخول
        if (window.location.pathname !== '/login') {
          window.location.href = '/login';
        }
        return;
      }
      const role = String(data.role || '').trim();
      const caps = data.capabilities;
      const isDeanNav = role === 'college_dean';
      const isViceDeanNav = role === 'academic_vice_dean';
      const isCollegeLeadNav = isDeanNav || isViceDeanNav;
      const ACAD_STAFF_ROLES = ['admin', 'admin_main', 'system_admin', 'college_dean', 'academic_vice_dean', 'head_of_department'];
      function isLeadershipOpsMode() {
        if (isDeanNav) return activeModeNav === 'dean' || activeModeNav === '';
        if (isViceDeanNav) return activeModeNav === 'vice_dean' || activeModeNav === 'dean' || activeModeNav === '';
        return false;
      }
      function isInstructorPortalMode() {
        return activeModeNav === 'instructor' && (
          role === 'instructor' || role === 'head_of_department' || isCollegeLeadNav
        );
      }
      function isSupervisorPortalModeNav() {
        return activeModeNav === 'supervisor' && (
          role === 'supervisor' || role === 'instructor' || role === 'head_of_department' || isCollegeLeadNav
        );
      }
      function defaultActiveModeForRole() {
        if (role === 'head_of_department') return 'head';
        if (isDeanNav) return 'dean';
        if (isViceDeanNav) return 'vice_dean';
        return 'instructor';
      }
      window.SO_AUTH = data;
      window.SO_CAPS = caps || null;

      function syncSystemAlertsStrip() {
        const strip = document.getElementById('appSystemAlerts');
        if (!strip) return;
        const anyVisible = Array.from(strip.querySelectorAll('.app-system-alert')).some(
          (el) => !el.classList.contains('d-none')
        );
        strip.classList.toggle('is-empty', !anyVisible);
        strip.hidden = !anyVisible;
      }

      (function showMfaSoftNag() {
        const ban = document.getElementById('mfaSoftNagBanner');
        if (!ban) return;
        if (data.mfa_soft_nag) {
          ban.classList.remove('d-none');
        } else {
          ban.classList.add('d-none');
        }
        syncSystemAlertsStrip();
      })();

      (function initNotificationsPanel() {
        const wrap = document.getElementById('navNotificationsWrap');
        const toggle = document.getElementById('navNotificationsTop');
        const listEl = document.getElementById('navNotificationsList');
        const badge = document.getElementById('navNotificationsBadge');
        const markAllBtn = document.getElementById('navNotificationsMarkAll');
        if (!wrap || !toggle || !listEl) return;

        const PANEL_LIMIT = 8;
        let cacheItems = [];
        let loading = false;

        function esc(s) {
          return String(s == null ? '' : s)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
        }

        function prettyDate(raw) {
          const s = String(raw || '');
          try {
            const dt = s ? new Date(s) : null;
            if (dt && !isNaN(dt.getTime())) {
              return dt.toLocaleString('ar-LY', {
                year: 'numeric', month: 'short', day: 'numeric',
                hour: '2-digit', minute: '2-digit',
              });
            }
          } catch (_) {}
          return s ? s.replace('T', ' ').replace('Z', '').slice(0, 16) : '—';
        }

        function setBadge(count) {
          if (!badge) return;
          if (count > 0) {
            badge.textContent = String(count > 99 ? '99+' : count);
            badge.classList.remove('d-none');
          } else {
            badge.classList.add('d-none');
          }
        }

        function csrfHeaders() {
          const h = { 'Content-Type': 'application/json' };
          const token = (window.__CSRF_TOKEN__
            || document.querySelector('meta[name="csrf-token"]')?.getAttribute('content')
            || '').trim();
          if (token) {
            h['X-CSRFToken'] = token;
            h['X-CSRF-Token'] = token;
          }
          return h;
        }

        function renderList(items) {
          cacheItems = Array.isArray(items) ? items : [];
          const unread = cacheItems.filter((n) => !n.is_read).length;
          setBadge(unread);
          if (!cacheItems.length) {
            listEl.innerHTML = '<div class="so-notif-panel__empty text-muted small">لا توجد إشعارات حالياً.</div>';
            return;
          }
          const slice = cacheItems.slice(0, PANEL_LIMIT);
          listEl.innerHTML = slice.map((n) => {
            const unreadCls = n.is_read ? '' : ' is-unread';
            const badgeHtml = n.is_read
              ? ''
              : '<span class="so-notif-item__badge">غير مقروء</span>';
            return (
              `<button type="button" class="so-notif-item${unreadCls}" data-notif-id="${esc(n.id)}" role="listitem">` +
              `<p class="so-notif-item__title">${esc(n.title || 'إشعار')}</p>` +
              `<p class="so-notif-item__body">${esc(n.body || '')}</p>` +
              `<div class="so-notif-item__meta"><span dir="ltr">${esc(prettyDate(n.created_at))}</span>${badgeHtml}</div>` +
              `</button>`
            );
          }).join('');
        }

        async function refreshBadgeOnly() {
          try {
            const r = await fetch('/notifications/?unread=1', { credentials: 'include', cache: 'no-store' });
            const j = await r.json().catch(() => ({}));
            const n = Array.isArray(j.notifications) ? j.notifications.length : 0;
            setBadge(n);
          } catch (_) {}
        }

        async function loadPanel({ force } = {}) {
          if (loading) return;
          if (!force && cacheItems.length) {
            renderList(cacheItems);
            return;
          }
          loading = true;
          listEl.innerHTML = '<div class="so-notif-panel__empty text-muted small">جاري التحميل…</div>';
          try {
            const r = await fetch('/notifications/', { credentials: 'include', cache: 'no-store' });
            const j = await r.json().catch(() => ({}));
            if (!r.ok) {
              listEl.innerHTML = '<div class="so-notif-panel__empty text-danger small">تعذر تحميل الإشعارات.</div>';
              return;
            }
            renderList(Array.isArray(j.notifications) ? j.notifications : []);
          } catch (_) {
            listEl.innerHTML = '<div class="so-notif-panel__empty text-danger small">تعذر تحميل الإشعارات.</div>';
          } finally {
            loading = false;
          }
        }

        async function markIdsRead(ids) {
          const uniq = Array.from(new Set((ids || []).map((x) => Number(x)).filter((x) => x > 0)));
          if (!uniq.length) return;
          try {
            await fetch('/notifications/mark_read', {
              method: 'POST',
              credentials: 'include',
              headers: csrfHeaders(),
              body: JSON.stringify({ ids: uniq }),
            });
          } catch (_) {}
          cacheItems = cacheItems.map((n) => (
            uniq.includes(Number(n.id)) ? Object.assign({}, n, { is_read: true }) : n
          ));
          renderList(cacheItems);
        }

        const menu = wrap.querySelector('.so-notif-panel');

        function placeMobilePanel() {
          if (!menu) return;
          const isMobile = window.matchMedia('(max-width: 767.98px)').matches;
          menu.classList.toggle('so-notif-panel--mobile', isMobile);
          if (!isMobile) {
            menu.style.top = '';
            menu.style.left = '';
            menu.style.right = '';
            menu.style.width = '';
            menu.style.maxWidth = '';
            menu.style.transform = '';
            menu.style.position = '';
            return;
          }
          const rect = toggle.getBoundingClientRect();
          const top = Math.min(
            Math.round(rect.bottom + 8),
            Math.max(56, window.innerHeight - 80)
          );
          menu.style.position = 'fixed';
          menu.style.top = `${top}px`;
          menu.style.left = '0.5rem';
          menu.style.right = '0.5rem';
          menu.style.width = 'auto';
          menu.style.maxWidth = 'none';
          menu.style.transform = 'none';
        }

        toggle.addEventListener('show.bs.dropdown', () => {
          loadPanel({ force: true });
          placeMobilePanel();
        });
        toggle.addEventListener('shown.bs.dropdown', placeMobilePanel);
        window.addEventListener('resize', () => {
          if (toggle.getAttribute('aria-expanded') === 'true') placeMobilePanel();
        });

        listEl.addEventListener('click', (ev) => {
          const btn = ev.target.closest('[data-notif-id]');
          if (!btn) return;
          const id = Number(btn.getAttribute('data-notif-id'));
          if (!id) return;
          markIdsRead([id]);
        });

        if (markAllBtn) {
          markAllBtn.addEventListener('click', async (ev) => {
            ev.preventDefault();
            ev.stopPropagation();
            const ids = cacheItems.filter((n) => !n.is_read).map((n) => n.id);
            if (!ids.length) {
              await loadPanel({ force: true });
              return;
            }
            await markIdsRead(ids);
          });
        }

        refreshBadgeOnly();
      })();

      // إخفاء بعض الروابط — يُفضّل capabilities من الخادم؛ احتياطياً منطق الأدوار القديم
      let navUsers = false, navSup = false, navRules = false, navCollegeCatalog = false, navCollegeSharedCatalog = false;
      let showCourseReg = false, showScheduleVersions = false, showExamArch = false, showGradeDrafts = false;
      let showClosureReports = false, showFacultyScorecards = false, showFacultyDossier = false, showQualityDash = false, showSurveyAdmin = false, showIloCatalog = false, showDeptLoDash = false, showCollegeProfile = false, showProgramsPortal = false, showSupQuality = false, showStudentEvals = false, showStudentLo = false, showStudentRegs = false, showSurveysHub = false, showSurveysResults = false, showTermClosure = false, showTermOps = false;
      let canDeptScope = false;
      const dualInstructorSupervisor = role === 'instructor' && Number(data.is_supervisor || 0) === 1;
      const activeModeNav = (data.active_mode != null && data.active_mode !== '')
        ? String(data.active_mode).toLowerCase()
        : defaultActiveModeForRole();
      // بوابة المشرف: دور المشرف أو أي دور قيادي/أستاذ في وضع المشرف
      const inSupervisorPortal = role === 'supervisor'
        || (activeModeNav === 'supervisor' && (
          dualInstructorSupervisor
          || role === 'instructor'
          || role === 'head_of_department'
          || isCollegeLeadNav
        ));
      const inInstructorPortal = !dualInstructorSupervisor || activeModeNav !== 'supervisor';
      let isSupervisor = inSupervisorPortal;
      const alumniMode = !!(caps && caps.alumni_mode);
      const isStudentUi = (caps && caps.v >= 1) ? !!caps.is_student : (role === 'student');
      if (caps && caps.v >= 1) {
        navUsers = !!caps.nav_users_admin;
        navCollegeCatalog = !!caps.nav_college_catalog;
        navCollegeSharedCatalog = !!caps.nav_college_shared_catalog;
        navSup = !!caps.nav_supervision;
        navRules = !!caps.nav_academic_rules;
        showCourseReg = !!caps.nav_course_registration_report;
        showScheduleVersions = !!caps.nav_schedule_versions;
        showExamArch = !!caps.nav_exam_schedule_versions;
        showGradeDrafts = !!caps.nav_grade_drafts;
        showClosureReports = !!caps.nav_course_closure_reports;
        showFacultyScorecards = !!caps.nav_faculty_scorecards;
        showFacultyDossier = !!caps.nav_faculty_final_dossier;
        showQualityDash = !!caps.nav_academic_quality_dashboard;
        showSurveyAdmin = !!caps.nav_evaluation_survey_admin;
        showIloCatalog = !!caps.nav_ilo_catalog;
        showDeptLoDash = !!caps.nav_department_lo_dashboard;
        showCollegeProfile = !!caps.nav_college_profile;
        showProgramsPortal = !!caps.nav_programs_portal;
        showSupQuality = !!caps.nav_supervisor_quality_report;
        // صمام أمان: الطالب يجب أن يرى مدخل الاستبيانات حتى لو وصلت capabilities قديمة
        showStudentEvals = !!caps.nav_student_course_evaluations || role === 'student';
        showStudentLo = !!caps.nav_student_learning_outcomes;
        showStudentRegs = !!caps.nav_student_registrations;
        // صمام أمان مماثل لرابط /academic_quality/surveys
        showSurveysHub = !!caps.nav_surveys_hub || role === 'student';
        showSurveysResults = !!caps.nav_surveys_results;
        showTermClosure = !!caps.nav_term_closure;
        showTermOps = !!caps.nav_term_ops;
        isSupervisor = inSupervisorPortal || !!(caps && caps.is_supervisor_effective);
        canDeptScope = !!caps.can_switch_department_scope;
      } else {
        navUsers = (role === 'admin' || role === 'admin_main' || role === 'system_admin' || role === 'college_dean');
        navCollegeCatalog = navUsers;
        navCollegeSharedCatalog = (
          role === 'admin' || role === 'admin_main' || role === 'system_admin' ||
          role === 'college_dean' || role === 'academic_vice_dean' || role === 'head_of_department'
        );
        navSup = navUsers || role === 'head_of_department';
        navRules = navUsers;
        showCourseReg = ACAD_STAFF_ROLES.includes(role || '');
        showScheduleVersions = showCourseReg;
        showExamArch = showCourseReg;
        showGradeDrafts = ACAD_STAFF_ROLES.includes(role || '');
        showClosureReports = showCourseReg;
        showFacultyScorecards = showCourseReg || role === 'instructor';
        showFacultyDossier = showCourseReg;
        showQualityDash = showCourseReg;
        showSurveyAdmin = showCourseReg;
        showIloCatalog = showCourseReg;
        showDeptLoDash = showCourseReg;
        showCollegeProfile = true;
        showProgramsPortal = true;
        showSupQuality = isSupervisor;
        showStudentEvals = role === 'student';
        showStudentLo = role === 'student';
        showStudentRegs = role === 'student';
        showSurveysHub = ['student', 'instructor', 'supervisor', 'staff', 'head_of_department', 'college_dean', 'academic_vice_dean'].includes(role || '');
        showSurveysResults = ACAD_STAFF_ROLES.includes(role || '');
        showTermClosure = showSurveysResults;
        showTermOps = showSurveysResults;
        canDeptScope = (role === 'admin' || role === 'admin_main' || role === 'system_admin' || isLeadershipOpsMode());
      }
      const showMyCourses = (caps && caps.v >= 1)
        ? !!caps.nav_my_assigned_courses
        : (role === 'instructor' && inInstructorPortal);
      const showSupervisorPortal = (caps && caps.v >= 1)
        ? !!caps.nav_supervisor_dashboard
        : inSupervisorPortal;
      const showSupervisorPortalMenu = (caps && caps.v >= 1)
        ? !!caps.nav_supervisor_portal_menu
        : inSupervisorPortal;
      const instructorSlimNav = !!showMyCourses && inInstructorPortal && (
        role === 'instructor' ||
        (role === 'head_of_department' && activeModeNav === 'instructor') ||
        (isCollegeLeadNav && activeModeNav === 'instructor')
      );
      const showInstructorPortalMenu = (caps && caps.v >= 1)
        ? !!caps.nav_instructor_portal_menu
        : instructorSlimNav;
      // أولوية وضع الأستاذ النشط حتى لو أعاد بروفايل الصلاحيات تفعيل شريط الإدارة
      const useInstructorMore = isInstructorPortalMode()
        || (showInstructorPortalMenu && instructorSlimNav);
      const inTeachingPortalNav = (caps && caps.v >= 1)
        ? (!!caps.is_instructor_or_supervisor_nav
          || (role === 'staff' && !caps.nav_staff_operations_menu))
        : (useInstructorMore
          || isInstructorPortalMode()
          || isSupervisorPortalModeNav()
          || role === 'supervisor'
          || (role === 'instructor' && !isCollegeLeadNav && role !== 'head_of_department')
          || (role === 'staff'));
      let showStudentAffairsMenu = role !== 'student';
      if (caps && caps.v >= 1) showStudentAffairsMenu = !!caps.nav_student_affairs_menu;
      if (useInstructorMore) showStudentAffairsMenu = false;
      const wrapMy = document.getElementById('navMyCoursesWrap');
      if (wrapMy) navSetVisible(wrapMy, showMyCourses);
      const wrapSupPortal = document.getElementById('navSupervisorPortalWrap');
      if (wrapSupPortal) navSetVisible(wrapSupPortal, showSupervisorPortal);
      const wrapSupSurveys = document.getElementById('navSupervisorSurveysWrap');
      if (wrapSupSurveys) navSetVisible(wrapSupSurveys, showSupervisorPortalMenu);
      [
        'navSupQualityReportWrap', 'navSupTranscriptWrap',
        'navSupPerformanceWrap', 'navSupAddDropFormsWrap',
        'navSupSummaryPdfWrap', 'navSupSurveysFullWrap',
      ].forEach(id => {
        const el = document.getElementById(id);
        if (el) navSetVisible(el, showSupervisorPortalMenu);
      });
      const wrapSupCollege = document.getElementById('navSupCollegeStoryWrap');
      if (wrapSupCollege) {
        navHide(wrapSupCollege);
      }
      const wrapSupMore = document.getElementById('navSupervisorMoreWrap');
      if (wrapSupMore) { navHide(wrapSupMore); }
      const wrapStudentAffairs = document.getElementById('navStudentAffairsWrap');
      if (wrapStudentAffairs) navSetVisible(wrapStudentAffairs, showStudentAffairsMenu);
      let showStudentPortal = false, showStudentHubMore = false;
      if (caps && caps.v >= 1) {
        showStudentPortal = !!caps.nav_student_portal || isStudentUi;
        showStudentHubMore = !!caps.nav_student_hub_more || isStudentUi;
        showStudentRegs = !!caps.nav_student_registrations || isStudentUi;
      } else {
        showStudentPortal = isStudentUi;
        showStudentHubMore = isStudentUi;
        showStudentRegs = isStudentUi;
      }
      if (useInstructorMore || showInstructorPortalMenu) {
        showStudentPortal = false;
        showStudentHubMore = false;
        showStudentRegs = false;
      }
      if (alumniMode) {
        showStudentRegs = false;
        showStudentEvals = false;
      }
      const wrapStudentPortal = document.getElementById('navStudentPortalWrap');
      if (wrapStudentPortal) navSetVisible(wrapStudentPortal, showStudentPortal);
      const wrapStudentMore = document.getElementById('navStudentMoreWrap');
      if (wrapStudentMore) {
        navSetVisible(wrapStudentMore, showStudentHubMore);
        if (!showStudentHubMore) wrapStudentMore.classList.add('d-none');
      }
      const wrapEvals = document.getElementById('navStudentEvaluationsWrap');
      if (wrapEvals) navHide(wrapEvals);
      const wrapStudentLo = document.getElementById('navStudentLearningOutcomesWrap');
      if (wrapStudentLo) navHide(wrapStudentLo);
      const wrapStudentRegs = document.getElementById('navStudentRegistrationsWrap');
      if (wrapStudentRegs) navSetVisible(wrapStudentRegs, showStudentRegs);
      if (alumniMode) {
        [
          'navStudentSchedule', 'navStudentExams', 'navStudentAnnouncements',
          'navStudentCoursePages', 'navStudentRequests', 'navStudentEvaluations',
        ].forEach((id) => {
          const el = document.getElementById(id);
          if (el) {
            const li = el.closest('li');
            if (li) navHide(li);
            else navHide(el);
          }
        });
      }

      if (!navUsers) {
        const elUsers = document.getElementById('navUsersAdmin');
        if (elUsers) navHide(elUsers);
      }
      {
        const elHeadPolicy = document.getElementById('navDepartmentPolicyHead');
        if (elHeadPolicy) navSetVisible(elHeadPolicy, (role === 'head_of_department'));
        const elStuAcctReq = document.getElementById('navStudentAccountRequests');
        if (elStuAcctReq) {
          navSetVisible(elStuAcctReq, (
            role === 'head_of_department'
            || role === 'admin_main' || role === 'system_admin' || role === 'admin'
            || role === 'college_dean'
          ));
        }
        const elMainPolicy = document.getElementById('navDepartmentPolicyApprovals');
        if (elMainPolicy) navSetVisible(elMainPolicy, (role === 'admin_main' || role === 'college_dean' || role === 'system_admin'));
      }
      {
        const hodHeadModeSettings = role === 'head_of_department'
          && (activeModeNav === 'head' || activeModeNav === 'hod' || activeModeNav === 'department_head' || activeModeNav === '');
        const deanLeadSettings = role === 'college_dean' && isLeadershipOpsMode();
        const adminMainSettings = role === 'admin_main' || role === 'admin' || role === 'system_admin';
        // رئيس القسم: إعدادات قسم فقط — عميد: قيادة كلية — أدمن: إدارة كاملة
        const adminSettingsSubItems = adminMainSettings
          ? (navUsers || navRules || navCollegeCatalog || navCollegeSharedCatalog || navSup)
          : (deanLeadSettings
            ? (navUsers || navRules || true)
            : (hodHeadModeSettings && (role === 'head_of_department')));
        const showAdminSettingsMenu = !inTeachingPortalNav && (
          (caps && caps.v >= 1)
            ? (!!caps.nav_admin_settings && !!adminSettingsSubItems)
            : (!!adminSettingsSubItems && (adminMainSettings || deanLeadSettings || hodHeadModeSettings))
        );
        const wrapAdminSettings = document.getElementById('navAdminSettingsWrap');
        const labelFull = document.getElementById('adminSettingsMenuLabelFull');
        const labelShort = document.getElementById('adminSettingsMenuLabelShort');
        if (labelFull && labelShort) {
          if (hodHeadModeSettings) {
            labelFull.textContent = 'إعدادات القسم';
            labelShort.textContent = 'إعدادات القسم';
          } else if (deanLeadSettings) {
            labelFull.textContent = 'قيادة الكلية';
            labelShort.textContent = 'قيادة الكلية';
          } else {
            labelFull.textContent = 'الإدارة والإعدادات';
            labelShort.textContent = 'الإدارة والإعدادات';
          }
        }
        // إخفاء عناصر غير مناسبة حسب الدور (مع الإبقاء على نفس الـ ids)
        const elUsers = document.getElementById('navUsersAdmin');
        const elRules = document.getElementById('navAcademicRules');
        const elProjectStatus = document.getElementById('navProjectStatus');
        const elAdminBackup = document.getElementById('navAdminBackup');
        const elPermissionsAdmin = document.getElementById('navPermissionsAdmin');
        const elCc = document.getElementById('navCollegeCatalog');
        const elShared = document.getElementById('navCollegeSharedCatalog');
        const elHeadPolicy2 = document.getElementById('navDepartmentPolicyHead');
        const elMainPolicy2 = document.getElementById('navDepartmentPolicyApprovals');
        const showPermsPanel = role === 'admin_main' || role === 'system_admin';
        if (hodHeadModeSettings) {
          if (elUsers) navSetVisible(elUsers, navUsers);
          if (elRules) navHide(elRules);
          if (elProjectStatus) navHide(elProjectStatus);
          if (elAdminBackup) navHide(elAdminBackup);
          if (elPermissionsAdmin) navHide(elPermissionsAdmin);
          if (elCc) navHide(elCc);
          if (elMainPolicy2) navHide(elMainPolicy2);
          if (elHeadPolicy2) navShow(elHeadPolicy2);
          if (elShared) navShow(elShared);
        } else if (deanLeadSettings) {
          if (elUsers) navSetVisible(elUsers, navUsers);
          if (elRules) navSetVisible(elRules, navRules);
          if (elProjectStatus) navShow(elProjectStatus);
          if (elAdminBackup) navHide(elAdminBackup);
          if (elPermissionsAdmin) navHide(elPermissionsAdmin);
          if (elCc) navHide(elCc);
          if (elShared) navHide(elShared);
          if (elHeadPolicy2) navHide(elHeadPolicy2);
          if (elMainPolicy2) navShow(elMainPolicy2);
        } else if (adminMainSettings) {
          if (elUsers) navSetVisible(elUsers, navUsers);
          if (elRules) navSetVisible(elRules, navRules);
          if (elProjectStatus) navShow(elProjectStatus);
          if (elAdminBackup) navSetVisible(elAdminBackup, showPermsPanel);
          // لوحة الصلاحيات القديمة أُلغيت — المحرر في /users_admin?tab=profiles
          if (elPermissionsAdmin) navHide(elPermissionsAdmin);
          if (elCc) navSetVisible(elCc, (navCollegeCatalog || role === 'head_of_department'));
          if (elShared) navSetVisible(elShared, (navCollegeSharedCatalog || role === 'head_of_department'));
        }
        if (wrapAdminSettings) {
          if (!showAdminSettingsMenu) {
            navHide(wrapAdminSettings);
          } else if (!useInstructorMore && !isStudentUi && !inTeachingPortalNav) {
            wrapAdminSettings.classList.remove('d-none');
            wrapAdminSettings.classList.remove('d-none');
          }
        }
      }
      if (!navSup) {
        const elSup = document.getElementById('navSupervision');
        if (elSup) navHide(elSup);
      }
      if (!navRules) {
        const elRules = document.getElementById('navAcademicRules');
        // لا تُخفِ لائحة الإنذارات إذا كان العميد في وضع القيادة (يظهر في قيادة الكلية)
        if (elRules && !(role === 'college_dean' && isLeadershipOpsMode())) {
          navHide(elRules);
        }
      }
      {
        const elCc = document.getElementById('navCollegeCatalog');
        const elCcCourses = document.getElementById('navCollegeCatalogCourses');
        const elCcShared = document.getElementById('navCollegeSharedCatalog');
        const elCcSharedCourses = document.getElementById('navCollegeSharedCatalogCourses');
        const elCcDiv = document.getElementById('navCollegeCatalogCoursesDivider');
        const showCcCatalogMenu = !!navCollegeCatalog || role === 'head_of_department';
        const showSharedCatalogMenu = !!navCollegeSharedCatalog || role === 'head_of_department';
        const hodHeadModeCc = role === 'head_of_department'
          && (activeModeNav === 'head' || activeModeNav === 'hod' || activeModeNav === 'department_head' || activeModeNav === '');
        const deanLeadCc = role === 'college_dean' && isLeadershipOpsMode();
        // في قائمة الإدارة: رئيس القسم = مشترك فقط؛ العميد = لا كتالوج هنا؛ الأدمن = كامل
        if (elCc) {
          if (hodHeadModeCc || deanLeadCc) navHide(elCc);
          else navSetVisible(elCc, showCcCatalogMenu);
        }
        if (elCcShared) {
          if (deanLeadCc) navHide(elCcShared);
          else if (hodHeadModeCc) navShow(elCcShared);
          else navSetVisible(elCcShared, showSharedCatalogMenu);
        }
        if (elCcCourses) navSetVisible(elCcCourses, showCcCatalogMenu);
        if (elCcSharedCourses) navSetVisible(elCcSharedCourses, showSharedCatalogMenu);
        if (elCcDiv) navSetVisible(elCcDiv, (showCcCatalogMenu || showSharedCatalogMenu));
      }
      const elCourseRegReport = document.getElementById('navCourseRegistrationReport');
      if (elCourseRegReport) navSetVisible(elCourseRegReport, showCourseReg);
      const staffReportsFallback = ACAD_STAFF_ROLES.includes(role || '') && !inSupervisorPortal && !useInstructorMore;
      const showPerfReport = (caps && caps.v >= 1) ? !!caps.nav_performance_report : staffReportsFallback;
      const showElectivesReport = (caps && caps.v >= 1) ? !!caps.nav_electives_report : staffReportsFallback;
      const showRegChangesReport = (caps && caps.v >= 1) ? !!caps.nav_registration_changes_report : staffReportsFallback;
      const showFailedReport = (caps && caps.v >= 1) ? !!caps.nav_failed_courses_report : staffReportsFallback;
      const showNotRegReport = (caps && caps.v >= 1) ? !!caps.nav_not_registered_courses_report : staffReportsFallback;
      const showUncompletedReport = (caps && caps.v >= 1) ? !!caps.nav_uncompleted_courses_report : staffReportsFallback;
      const showPrereqRegReport = (caps && caps.v >= 1) ? !!caps.nav_prereq_registration_report : staffReportsFallback;
      const showGradeAuditReport = (caps && caps.v >= 1) ? !!caps.nav_grade_course_mapping_audit : staffReportsFallback;
      const showAnalyticsReport = (caps && caps.v >= 1) ? !!caps.nav_analytics_report : staffReportsFallback;
      const showDeptReportsHub = (caps && caps.v >= 1)
        ? !!(caps.nav_department_reports || caps.nav_academic_reports_section)
        : staffReportsFallback;
      function applyDepartmentReportNavVisibility() {
        const reportMap = [
          ['navPerformance', showPerfReport],
          ['navElectivesReport', showElectivesReport],
          ['navRegistrationChangesReport', showRegChangesReport],
          ['navFailedCoursesReport', showFailedReport],
          ['navNotRegisteredCoursesReport', showNotRegReport],
          ['navUncompletedCoursesReport', showUncompletedReport],
          ['navPrereqRegistrationReport', showPrereqRegReport],
          ['navGradeCourseAudit', showGradeAuditReport],
          ['navCourseRegistrationReport', showCourseReg],
        ];
        reportMap.forEach(function ([id, show]) {
          const el = document.getElementById(id);
          if (el) navSetVisible(el, show);
        });
        const anyReport = reportMap.some(function (pair) { return pair[1]; });
        const showMenu = !inSupervisorPortal && !useInstructorMore && !isStudentUi
          && (showDeptReportsHub || anyReport);
        const wrapDept = document.getElementById('navDeptReportsMenuWrap');
        if (wrapDept) {
          if (showMenu) {
            wrapDept.classList.remove('d-none');
            wrapDept.classList.remove('d-none');
          } else {
            navHide(wrapDept);
          }
        }
        const hub = document.getElementById('navDeptReportsHub');
        if (hub) navSetVisible(hub, showMenu);
        const hubDiv = document.getElementById('navDeptReportsHubDivider');
        if (hubDiv) navSetVisible(hubDiv, (showMenu && anyReport));
        // التحليلات أصبحت أيقونة رئيسية بجانب لوحة القيادة
        const analyticsWrap = document.getElementById('navAnalyticsWrap');
        if (analyticsWrap) {
          const showPrimaryAnalytics = showAnalyticsReport
            && !inSupervisorPortal && !useInstructorMore && !isStudentUi;
          navSetVisible(analyticsWrap, showPrimaryAnalytics);
        }
        // نماذج الإسقاط والإضافة تحت شؤون الطلبة
        const addDropForms = document.getElementById('navAddDropForms');
        if (addDropForms) {
          const showAddDropForms = showRegChangesReport
            && !inSupervisorPortal && !useInstructorMore && !isStudentUi;
          navSetVisible(addDropForms, showAddDropForms);
        }
      }
      applyDepartmentReportNavVisibility();
      const elScheduleVersions = document.getElementById('navScheduleVersions');
      if (elScheduleVersions) navSetVisible(elScheduleVersions, showScheduleVersions);
      const elExamScheduleVersions = document.getElementById('navExamScheduleVersions');
      if (elExamScheduleVersions) navSetVisible(elExamScheduleVersions, showExamArch);
      const elArchiveScheduleVersions = document.getElementById('navArchiveScheduleVersions');
      if (elArchiveScheduleVersions) navSetVisible(elArchiveScheduleVersions, showScheduleVersions);
      const elArchiveExamScheduleVersions = document.getElementById('navArchiveExamScheduleVersions');
      if (elArchiveExamScheduleVersions) navSetVisible(elArchiveExamScheduleVersions, showExamArch);
      const elArchiveTermClosure = document.getElementById('navArchiveTermClosure');
      if (elArchiveTermClosure) navSetVisible(elArchiveTermClosure, showTermClosure);
      const elArchivesOpsDivider = document.getElementById('navArchivesOpsDivider');
      const elArchivesOpsHeader = document.getElementById('navArchivesOpsHeader');
      const showArchivesOps = !!(showScheduleVersions || showExamArch || showTermClosure);
      if (elArchivesOpsDivider) navSetVisible(elArchivesOpsDivider, showArchivesOps);
      if (elArchivesOpsHeader) navSetVisible(elArchivesOpsHeader, showArchivesOps);
      const elGradeDrafts = document.getElementById('navGradeDrafts');
      if (elGradeDrafts) navSetVisible(elGradeDrafts, showGradeDrafts);
      const hodHeadModeNav = role === 'head_of_department'
        && (activeModeNav === 'head' || activeModeNav === 'hod' || activeModeNav === 'department_head' || activeModeNav === '');
      const showHodCourseDelivery = hodHeadModeNav;
      const elHodCourseDeliveryFaculty = document.getElementById('navHodCourseDeliveryFaculty');
      if (elHodCourseDeliveryFaculty) navSetVisible(elHodCourseDeliveryFaculty, showHodCourseDelivery);
      const elHodCoursePagesFaculty = document.getElementById('navHodCoursePagesFaculty');
      if (elHodCoursePagesFaculty) navSetVisible(elHodCoursePagesFaculty, showHodCourseDelivery);
      const elHodFinalBatch = document.getElementById('navHodFinalBatch');
      if (elHodFinalBatch) navSetVisible(elHodFinalBatch, showHodCourseDelivery);
      const showDeanFinalBatches = role === 'college_dean' || role === 'academic_vice_dean' || role === 'admin_main' || role === 'admin' || role === 'system_admin';
      const elDeanFinalBatches = document.getElementById('navDeanFinalBatches');
      if (elDeanFinalBatches) navSetVisible(elDeanFinalBatches, showDeanFinalBatches);
      const wrapHodCourseDelivery = document.getElementById('navHodCourseDeliveryWrap');
      if (wrapHodCourseDelivery) navSetVisible(wrapHodCourseDelivery, showHodCourseDelivery);
      if (showHodCourseDelivery) {
        fetch('/course_delivery/hod/pending', { credentials: 'include' })
          .then(r => r.json().catch(() => ({})))
          .then(j => {
            const n = Number((j.summary && j.summary.total_pending) != null ? j.summary.total_pending :
              ((j.pending_baselines || []).length + (j.pending_gate_reports || []).length + (j.pending_grade_drafts || []).length));
            const badge = document.getElementById('navHodCourseDeliveryBadge');
            if (!badge) return;
            if (n > 0) {
              badge.textContent = String(n);
              badge.classList.remove('d-none');
            } else {
              badge.classList.add('d-none');
            }
          })
          .catch(() => {});
      }
      const anyFacultyQuality = showClosureReports || showFacultyScorecards || showFacultyDossier || showSupQuality || showHodCourseDelivery;
      const elFacultyQualityDivider = document.getElementById('navFacultyQualityDivider');
      if (elFacultyQualityDivider) navSetVisible(elFacultyQualityDivider, anyFacultyQuality);
      const elClosure = document.getElementById('navCourseClosureReports');
      if (elClosure) navSetVisible(elClosure, showClosureReports);
      const elScorecards = document.getElementById('navFacultyScorecards');
      if (elScorecards) navSetVisible(elScorecards, showFacultyScorecards);
      const elDossier = document.getElementById('navFacultyFinalDossier');
      if (elDossier) navSetVisible(elDossier, showFacultyDossier);
      const elQuality = document.getElementById('navAcademicQuality');
      if (elQuality) navSetVisible(elQuality, showQualityDash);
      // قفل مؤقت: خرائط الاعتماد للأدمن الرئيسي / مسؤول النظام فقط
      const showAccredMaps = role === 'admin_main' || role === 'system_admin';
      const elAccredMap = document.getElementById('navAccreditationMap');
      if (elAccredMap) navSetVisible(elAccredMap, showAccredMaps);
      const elAccredMapProg = document.getElementById('navAccreditationMapProg');
      if (elAccredMapProg) navSetVisible(elAccredMapProg, showAccredMaps);
      const elDeptArchive = document.getElementById('navDeptArchive');
      if (elDeptArchive) navSetVisible(elDeptArchive, (showQualityDash && !useInstructorMore));
      const showCollegeArchive = (caps && caps.v >= 1)
        ? !!caps.nav_college_archive
        : (role === 'college_dean' || role === 'academic_vice_dean' || role === 'admin_main' || role === 'system_admin' || role === 'admin' || !!auth?.is_college_quality_lead);
      const elCollegeArchive = document.getElementById('navCollegeArchive');
      if (elCollegeArchive) navSetVisible(elCollegeArchive, (showCollegeArchive && !useInstructorMore && !(showSupervisorPortalMenu && inSupervisorPortal)));
      const showArchiveShared = showQualityDash || showCollegeArchive || role === 'instructor' || useInstructorMore;
      const elArchiveShared = document.getElementById('navArchiveShared');
      if (elArchiveShared) navSetVisible(elArchiveShared, showArchiveShared);
      const elDeptArchiveGuide = document.getElementById('navDeptArchiveGuide');
      if (elDeptArchiveGuide) navSetVisible(elDeptArchiveGuide, (showQualityDash && !useInstructorMore));
      const showQualityAssistant = (caps && caps.v >= 1)
        ? !!caps.nav_quality_assistant
        : (showQualityDash || !!caps?.nav_instructor_quality_hub);
      const elQualityAssistant = document.getElementById('navQualityAssistant');
      if (elQualityAssistant) navSetVisible(elQualityAssistant, showQualityAssistant && showQualityDash);
      const elQualityKnowledge = document.getElementById('navQualityKnowledge');
      if (elQualityKnowledge) navSetVisible(elQualityKnowledge, showQualityAssistant && showQualityDash);
      const elInsQualityAssistant = document.getElementById('navInsQualityAssistant');
      const wrapInsQualityAssistant = document.getElementById('navInsQualityAssistantWrap');
      const showInsQA = (caps && caps.v >= 1)
        ? (!!caps.nav_quality_assistant && !!caps.nav_instructor_quality_hub)
        : false;
      if (elInsQualityAssistant) navSetVisible(elInsQualityAssistant, showInsQA);
      if (wrapInsQualityAssistant && !useInstructorMore) {
        navHide(wrapInsQualityAssistant);
      }
      const elSurveysHub = document.getElementById('navSurveysHub');
      if (elSurveysHub) navSetVisible(elSurveysHub, showSurveysHub);
      const elSurveyAdmin = document.getElementById('navEvaluationSurveyAdmin');
      if (elSurveyAdmin) navSetVisible(elSurveyAdmin, showSurveyAdmin);
      const elSurveysResults = document.getElementById('navSurveysResults');
      if (elSurveysResults) navSetVisible(elSurveysResults, showSurveysResults);
      const showCourseQualityCollege = role === 'college_dean' || role === 'academic_vice_dean' || role === 'admin_main' || role === 'admin' || role === 'system_admin' || role === 'head_of_department';
      const elCourseQualityCollege = document.getElementById('navCourseQualityCollege');
      if (elCourseQualityCollege) navSetVisible(elCourseQualityCollege, showCourseQualityCollege);
      const elTermClosure = document.getElementById('navTermClosure');
      if (elTermClosure) navSetVisible(elTermClosure, showTermClosure);
      const elTermOps = document.getElementById('navTermOps');
      if (elTermOps) navSetVisible(elTermOps, showTermOps);
      const elTermOpsAffairs = document.getElementById('navTermOpsAffairs');
      if (elTermOpsAffairs) navSetVisible(elTermOpsAffairs, showTermOps);
      const elTermOfferings = document.getElementById('navTermOfferings');
      if (elTermOfferings) navSetVisible(elTermOfferings, showTermOps);
      const elSurveysCompletion = document.getElementById('navSurveysCompletion');
      if (elSurveysCompletion) navSetVisible(elSurveysCompletion, showSurveysResults);
      const elSurveysTrends = document.getElementById('navSurveysTrends');
      if (elSurveysTrends) navSetVisible(elSurveysTrends, showSurveysResults);
      const elSurveysInvites = document.getElementById('navSurveysInvites');
      const showSurveysInvites = (caps && caps.v >= 1)
        ? !!(caps.nav_surveys_invites || caps.can_manage_survey_invites)
        : (role === 'admin_main' || role === 'system_admin' || role === 'college_dean');
      if (elSurveysInvites) navSetVisible(elSurveysInvites, showSurveysInvites);
      const elCollegeProf = document.getElementById('navCollegeProfile');
      if (elCollegeProf) navSetVisible(elCollegeProf, showCollegeProfile);
      const elProgramsPortal = document.getElementById('navProgramsPortal');
      if (elProgramsPortal) navSetVisible(elProgramsPortal, showProgramsPortal);
      const elIlo = document.getElementById('navIloCatalog');
      if (elIlo) navSetVisible(elIlo, showIloCatalog);
      const elDeptLo = document.getElementById('navDepartmentLoDashboard');
      if (elDeptLo) navSetVisible(elDeptLo, showDeptLoDash);
      const elSupQ = document.getElementById('navSupervisorQualityReport');
      if (elSupQ) navSetVisible(elSupQ, showSupQuality);
      if (!isSupervisor) {
        const elSD = document.getElementById('navSupervisorDashboard');
        if (elSD) navHide(elSD);
      }
      const isInstructorOrSupervisor = (caps && caps.v >= 1)
        ? !!caps.is_instructor_or_supervisor_nav
        : ((role === 'instructor') || (role === 'supervisor') || isSupervisor);
      if (isInstructorOrSupervisor) {
        // phase-2 RBAC UI: إخفاء الصفحات غير المسموحة وإبقاء العرض فقط
        const hideIds = [
          'navDashboard',
          'navAnalyticsWrap',
          'navAnalytics',
          'navInstructors',
          'navSupervision',
          'navElectivesReport',
          'navAddDropForms',
          'navRegistrationChangesReport',
          'navFailedCoursesReport',
          'navNotRegisteredCoursesReport',
          'navUncompletedCoursesReport',
          'navPrereqRegistrationReport',
          'navGradeCourseAudit',
          'navCourseRegistrationReport',
          'navScheduleVersions',
          'navExamScheduleVersions',
          'navWithdrawnFiles',
          'navUsersAdmin',
          'navAcademicRules',
          'navCollegeCatalog',
          'navCollegeCatalogCourses',
          'navCollegeSharedCatalog',
          'navCollegeSharedCatalogCourses',
          'navQualityAccreditationWrap',
          'navAdminSettingsWrap',
        ];
        if (useInstructorMore) {
          hideIds.push(
            'navStudentAffairsWrap', 'navPlanningMenuWrap', 'navAcademicRecordsMenuWrap', 'navDeptReportsMenuWrap',
            'navStudentPortalWrap', 'navStudentRegistrationsWrap', 'navStudentMoreWrap',
          );
        }
        if (!showSupervisorPortal) {
          hideIds.push('navFacultySupervisionWrap');
        }
        hideIds.forEach(id => {
          const el = document.getElementById(id);
          if (el) navHide(el);
        });
        if (showSupervisorPortal && !dualInstructorSupervisor) {
          const wrapFs = document.getElementById('navFacultySupervisionWrap');
          if (wrapFs) wrapFs.classList.remove('d-none');
          ['navInstructors', 'navSupervision'].forEach(id => {
            const el = document.getElementById(id);
            if (el) navHide(el);
          });
          const elSD = document.getElementById('navSupervisorDashboard');
          if (elSD) navShow(elSD);
        }
      }

      const supervisorSlimNav = inSupervisorPortal && (
        !!showSupervisorPortal || !!showSupervisorPortalMenu
        || isSupervisorPortalModeNav() || role === 'supervisor'
      ) && (
        dualInstructorSupervisor || role === 'supervisor' || role === 'instructor'
        || role === 'head_of_department' || isCollegeLeadNav
      );
      // وضع المشرف لا يشارك شريط الإدارة حتى لو أعاد البروفايل تفعيل nav_staff_operations_menu
      const isStaffOpsNav = !inSupervisorPortal && !supervisorSlimNav && !isSupervisorPortalModeNav() && ((caps && caps.v >= 1)
        ? !!caps.nav_staff_operations_menu
        : (['admin', 'admin_main', 'system_admin'].includes(role || '')
          || (role === 'head_of_department' && (activeModeNav === 'head' || activeModeNav === 'hod' || activeModeNav === 'department_head' || activeModeNav === ''))
          || isLeadershipOpsMode()));
      let showTranscriptNav = true;
      let saAttendanceOnly = false;
      if (caps && caps.v >= 1) {
        showTranscriptNav = !!caps.nav_transcript_nav;
        saAttendanceOnly = !!caps.nav_student_affairs_attendance_only;
      } else {
        showTranscriptNav = ACAD_STAFF_ROLES.includes(role || '')
          || role === 'student' || inSupervisorPortal;
        saAttendanceOnly = (role === 'instructor' && inInstructorPortal && dualInstructorSupervisor);
      }
      const wrapInsGd = document.getElementById('navInstructorGradeDraftsWrap');
      const wrapInsMore = document.getElementById('navInstructorMoreWrap');
      if (wrapInsGd) navSetVisible(wrapInsGd, useInstructorMore);
      if (wrapInsMore) { navHide(wrapInsMore); }
      const instructorAlwaysFlat = [
        'navInsLibraryWrap', 'navInsMyContactWrap', 'navInsQualityHubWrap', 'navInsIloCatalogWrap', 'navInstructorRowBreak',
        'navInsMyScheduleWrap', 'navInsMyExamsWrap', 'navInsMyAttendanceWrap',
        'navInsCalendarWrap', 'navInsDeptExamsWrap',
        'navInsAttendanceWrap',
      ];
      instructorAlwaysFlat.forEach(id => {
        const el = document.getElementById(id);
        if (!el) return;
        if (useInstructorMore) {
          navShow(el);
        } else {
          navHide(el);
        }
      });
      const wrapInsSchedFlat = document.getElementById('navInsScheduleWrap');
      if (wrapInsSchedFlat) {
        navHide(wrapInsSchedFlat);
      }
      // تنزيل/إضافة/إسقاط للمقررات = وظيفة مشرف فقط → تظهر عبر navSupervisorPortalWrap عند التبديل لوضع المشرف
      const showInsSupervisorLink = false;
      const showInsStudentLo = useInstructorMore && !!showStudentLo && role !== 'student';
      function applyInstructorConditionalExtras() {
        if (!useInstructorMore) return;
        const wrapInsSup = document.getElementById('navInsSupervisorWrap');
        const elInsSup = document.getElementById('navInsSupervisor');
        if (elInsSup) navSetVisible(elInsSup, showInsSupervisorLink);
        if (wrapInsSup) {
          navHide(wrapInsSup);
        }
        const wrapInsQA = document.getElementById('navInsQualityAssistantWrap');
        if (wrapInsQA) {
          if (showInsQA) { navShow(wrapInsQA); }
          else { navHide(wrapInsQA); }
        }
        const wrapInsStudentLo = document.getElementById('navInsStudentLoWrap');
        const elInsStudentLo = document.getElementById('navInsStudentLo');
        if (elInsStudentLo) navSetVisible(elInsStudentLo, showInsStudentLo);
        if (wrapInsStudentLo) {
          if (showInsStudentLo) { navShow(wrapInsStudentLo); }
          else { navHide(wrapInsStudentLo); }
        }
      }
      applyInstructorConditionalExtras();
      if (useInstructorMore) {
        ['navPlanningMenuWrap', 'navAcademicRecordsMenuWrap', 'navDeptReportsMenuWrap', 'navStudentAffairsWrap'].forEach(id => {
          const el = document.getElementById(id);
          if (el) navHide(el);
        });
        const elInsIlo = document.getElementById('navInsIloCatalog');
        const wrapIlo = document.getElementById('navInsIloCatalogWrap');
        const showIlo = (showIloCatalog || role === 'instructor');
        if (elInsIlo) navSetVisible(elInsIlo, showIlo);
        if (wrapIlo) {
          if (showIlo) { navShow(wrapIlo); }
          else { navHide(wrapIlo); }
        }
        enforceInstructorNavShell();
        applyInstructorConditionalExtras();
      } else if (!isStudentUi) {
        hideStudentNavShell();
      }
      if (supervisorSlimNav) {
        [
          'navMyCoursesWrap', 'navInstructorGradeDraftsWrap', 'navInstructorMoreWrap',
          'navPlanningMenuWrap', 'navStudentAffairsWrap',
          'navFacultySupervisionWrap', 'navAdminSettingsWrap', 'navDashboardWrap', 'navAnalyticsWrap',
          'navHodCourseDeliveryWrap', 'navQualityAccreditationWrap',
        ].forEach(id => {
          const el = document.getElementById(id);
          if (el) navHide(el);
        });
        hideInstructorFlatNav();
        const wrapQuality = document.getElementById('navQualityAccreditationWrap');
        if (wrapQuality) {
          wrapQuality.classList.add('d-none');
          navHide(wrapQuality);
        }
        if (showSupervisorPortalMenu || supervisorSlimNav) {
          [
            'navSupervisorPortalWrap', 'navSupervisorSurveysWrap',
            'navSupQualityReportWrap', 'navSupTranscriptWrap',
            'navSupPerformanceWrap', 'navSupAddDropFormsWrap',
            'navSupSummaryPdfWrap', 'navSupSurveysFullWrap',
          ].forEach(id => {
            const el = document.getElementById(id);
            if (el) { el.classList.remove('d-none'); }
          });
          const hideCollege = document.getElementById('navSupCollegeStoryWrap');
          if (hideCollege) {
            navHide(hideCollege);
          }
          enforceSupervisorNavShell();
          if (showSupervisorPortalMenu || showSupervisorPortal) {
            fetch('/supervisors/quality_context', { credentials: 'include', cache: 'no-store' })
              .then(r => r.json().catch(() => ({})))
              .then(j => {
                const pc = Number((j.surveys && j.surveys.pending_count) || 0);
                const badge = document.getElementById('navSupervisorSurveysBadge');
                if (!badge) return;
                if (pc > 0) {
                  badge.textContent = String(pc);
                  badge.classList.remove('d-none');
                } else {
                  badge.classList.add('d-none');
                }
              })
              .catch(() => {});
          }
        }
        const wrapAR = document.getElementById('navAcademicRecordsMenuWrap');
        if (wrapAR) {
          navHide(wrapAR);
        }
        const wrapDeptSup = document.getElementById('navDeptReportsMenuWrap');
        if (wrapDeptSup) {
          navHide(wrapDeptSup);
        }
        [
          'navGradeDrafts', 'navElectivesReport',
          'navAddDropForms', 'navRegistrationChangesReport', 'navFailedCoursesReport',
          'navNotRegisteredCoursesReport', 'navUncompletedCoursesReport',
          'navPrereqRegistrationReport',
          'navGradeCourseAudit', 'navCourseRegistrationReport',
          'navDeptReportsHub',
        ].forEach(id => {
          const el = document.getElementById(id);
          if (el) navHide(el);
        });
        const elAnalyticsWrapSup = document.getElementById('navAnalyticsWrap');
        if (elAnalyticsWrapSup) navHide(elAnalyticsWrapSup);
        const elTranscriptSup = document.getElementById('navTranscript');
        if (elTranscriptSup) navSetVisible(elTranscriptSup, showTranscriptNav);
        const elPerfSup = document.getElementById('navPerformance');
        if (elPerfSup) navHide(elPerfSup);
      }
      if (isStaffOpsNav && !useInstructorMore && !supervisorSlimNav && !inSupervisorPortal) {
        [
          'navMyCoursesWrap', 'navSupervisorPortalWrap',
          'navInstructorGradeDraftsWrap', 'navInstructorMoreWrap',
        ].forEach(id => {
          const el = document.getElementById(id);
          if (el) navHide(el);
        });
        hideInstructorFlatNav();
        [
          'navInsMySchedule', 'navInsMyExams', 'navInsMyAttendance',
          'navInsSupervisor', 'navInsQualityHub', 'navInsQualityAssistant', 'navInsIloCatalog', 'navInsStudentLo',
          'navInsLibrary', 'navInsMyContact', 'navInsSchedule', 'navInsCalendar', 'navInsDeptExams', 'navInsAttendance',
        ].forEach(id => {
          const el = document.getElementById(id);
          if (el) navHide(el);
        });
        if (!showSupervisorPortal) {
          const elSD = document.getElementById('navSupervisorDashboard');
          if (elSD) navHide(elSD);
        }
        if (!showSupQuality) {
          const elSupQFac = document.getElementById('navSupervisorQualityReport');
          if (elSupQFac) navHide(elSupQFac);
        }
        const showDashboardNav = (caps && caps.v >= 1)
          ? !!caps.nav_dashboard
          : (role !== 'student' && !inSupervisorPortal && !useInstructorMore);
        const wrapDashboard = document.getElementById('navDashboardWrap');
        if (wrapDashboard && !supervisorSlimNav) {
          navSetVisible(wrapDashboard, showDashboardNav);
        }
      }
      const elTranscript = document.getElementById('navTranscript');
      if (elTranscript && !supervisorSlimNav) navSetVisible(elTranscript, showTranscriptNav);
      if (saAttendanceOnly) {
        ['navStudents', 'navGraduates', 'navEnrollmentPlans', 'navRegistrations', 'navWithdrawnFiles', 'navRegistrationRequests'].forEach(id => {
          const el = document.getElementById(id);
          if (el) navHide(el);
        });
        const elAttendance = document.getElementById('navAttendance');
        if (elAttendance) navShow(elAttendance);
        const elPerf = document.getElementById('navPerformance');
        if (elPerf) navHide(elPerf);
        const elExamConflicts = document.getElementById('navExamsConflicts');
        if (elExamConflicts) navHide(elExamConflicts);
      }
      if (isSupervisor) {
        const elAttendance = document.getElementById('navAttendance');
        if (elAttendance) navHide(elAttendance);
      }

      const modeBanner = document.getElementById('activeModeBanner');
      /* إظهار الشريط: لا تعتمد فقط على caps.v (قد تفشل جلسات قديمة أو استجابة ناقصة) */
      const canSwitchMode =
        !!(caps && caps.can_switch_active_mode)
        || dualInstructorSupervisor
        || role === 'head_of_department'
        || isCollegeLeadNav;
      const switchProfile = (caps && caps.v >= 1)
        ? (caps.active_mode_switch_profile || '')
        : (role === 'head_of_department' ? 'triple'
          : (isDeanNav ? 'dean_triple'
            : (isViceDeanNav ? 'vice_dean_triple' : (dualInstructorSupervisor ? 'dual' : ''))));
      if (modeBanner) {
        if (canSwitchMode) {
          modeBanner.classList.remove('d-none');
          const am = (data.active_mode != null && data.active_mode !== '')
            ? data.active_mode.toString().toLowerCase()
            : defaultActiveModeForRole();
          const labelEl = document.getElementById('activeModeBannerLabel');
          if (labelEl) {
            const useDeanTriple = switchProfile === 'dean_triple' || switchProfile === 'dean_dual' || isDeanNav;
            const useViceDeanTriple = switchProfile === 'vice_dean_triple' || switchProfile === 'vice_dean_dual' || isViceDeanNav;
            if (switchProfile === 'triple' || role === 'head_of_department') {
              if (am === 'head' || am === 'hod' || am === 'department_head' || am === '')
                labelEl.textContent = 'الوضع الحالي: رئيس القسم (صلاحيات القسم والإدارة التشغيلية)';
              else if (am === 'supervisor')
                labelEl.textContent = 'الوضع الحالي: مشرف أكاديمي';
              else
                labelEl.textContent = 'الوضع الحالي: أستاذ (مقرراتي وتدريس)';
            } else if (useViceDeanTriple) {
              if (am === 'vice_dean' || am === 'dean' || am === '')
                labelEl.textContent = 'الوضع الحالي: وكيل الكلية للشؤون العلمية (صلاحيات القيادة الأكاديمية)';
              else if (am === 'supervisor')
                labelEl.textContent = 'الوضع الحالي: مشرف أكاديمي';
              else
                labelEl.textContent = 'الوضع الحالي: أستاذ (مقرراتي وتدريس)';
            } else if (useDeanTriple) {
              if (am === 'dean' || am === '')
                labelEl.textContent = 'الوضع الحالي: عميد الكلية (صلاحيات القيادة على مستوى الكلية)';
              else if (am === 'supervisor')
                labelEl.textContent = 'الوضع الحالي: مشرف أكاديمي';
              else
                labelEl.textContent = 'الوضع الحالي: أستاذ (مقرراتي وتدريس)';
            } else {
              labelEl.textContent = am === 'supervisor'
                ? 'الوضع الحالي: مشرف أكاديمي'
                : 'الوضع الحالي: أستاذ (مقرراتي وتدريس)';
            }
          }
          const dualG = document.getElementById('activeModeDualGroup');
          const tripleG = document.getElementById('activeModeTripleGroup');
          const useTriple = switchProfile === 'triple' || switchProfile === 'dean_triple' || switchProfile === 'dean_dual'
            || switchProfile === 'vice_dean_triple' || switchProfile === 'vice_dean_dual'
            || role === 'head_of_department' || isCollegeLeadNav;
          if (dualG) navSetVisible(dualG, !(useTriple));
          if (tripleG) navSetVisible(tripleG, useTriple);
          /** بعد تبديل الوضع: صفحة افتراضية مناسبة للدور الجديد (تجنّب بقاء صفحة رئيس القسم معلّقة مثل /dashboard) */
          function redirectAfterActiveModeSwitch(userRole, profile, newMode) {
            var m = String(newMode || '').toLowerCase().trim();
            if (userRole === 'head_of_department' || profile === 'triple') {
              if (m === 'head' || m === 'hod' || m === 'department_head') return '/dashboard';
              if (m === 'supervisor') return '/supervisor_dashboard';
              if (m === 'instructor') return '/my_courses';
              return '/';
            }
            if (userRole === 'college_dean' || profile === 'dean_triple' || profile === 'dean_dual') {
              if (m === 'dean' || m === '') return '/dashboard';
              if (m === 'supervisor') return '/supervisor_dashboard';
              if (m === 'instructor') return '/my_courses';
              return '/';
            }
            if (userRole === 'academic_vice_dean' || profile === 'vice_dean_triple' || profile === 'vice_dean_dual') {
              if (m === 'vice_dean' || m === 'dean' || m === '') return '/dashboard';
              if (m === 'supervisor') return '/supervisor_dashboard';
              if (m === 'instructor') return '/my_courses';
              return '/';
            }
            if (m === 'supervisor') return '/supervisor_dashboard';
            if (m === 'instructor') return '/my_courses';
            return '/';
          }
          const switchMode = function(mode) {
            const csrf = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content') || '';
            const headers = {
              'Content-Type': 'application/json',
              'Accept': 'application/json',
              'X-Requested-With': 'XMLHttpRequest'
            };
            if (csrf) headers['X-CSRFToken'] = csrf;
            fetch('/auth/active_mode', {
              method: 'POST',
              credentials: 'include',
              cache: 'no-store',
              headers: headers,
              body: JSON.stringify({ mode: mode })
            }).then(function(r) {
              if (r.ok) {
                var next = redirectAfterActiveModeSwitch(role, switchProfile, mode);
                window.location.assign(next);
                return;
              }
              return r.json().catch(function() { return null; }).then(function(j) {
                var msg = (j && j.message) ? j.message : ('HTTP ' + r.status);
                console.error('active_mode failed', r.status, j);
                alert('تعذّر تبديل الوضع: ' + msg);
              });
            }).catch(function(err) {
              console.error('active_mode fetch', err);
              alert('تعذّر تبديل الوضع: ' + (err && err.message ? err.message : String(err)));
            });
          };
          if (useTriple) {
            const bHead = document.getElementById('btnActiveModeHead');
            const bHodIns = document.getElementById('btnHodInstructor');
            const bHodSup = document.getElementById('btnHodSupervisor');
            const headActive = am === 'head' || am === 'hod' || am === 'department_head' || am === '';
            const deanActive = am === 'dean' || am === '';
            const viceDeanActive = am === 'vice_dean' || am === 'dean' || am === '';
            if (bHead) {
              if (role === 'college_dean') {
                bHead.textContent = 'عميد الكلية';
                bHead.classList.toggle('active', deanActive);
                bHead.onclick = function() { switchMode('dean'); };
              } else if (role === 'academic_vice_dean') {
                bHead.textContent = 'وكيل الشؤون العلمية';
                bHead.classList.toggle('active', viceDeanActive);
                bHead.onclick = function() { switchMode('vice_dean'); };
              } else {
                bHead.textContent = 'رئيس القسم';
                bHead.classList.toggle('active', headActive);
                bHead.onclick = function() { switchMode('head'); };
              }
            }
            if (bHodIns) {
              bHodIns.classList.toggle('active', am === 'instructor');
              bHodIns.onclick = function() { switchMode('instructor'); };
            }
            if (bHodSup) {
              bHodSup.classList.toggle('active', am === 'supervisor');
              bHodSup.onclick = function() { switchMode('supervisor'); };
            }
          } else {
            const bIns = document.getElementById('btnActiveModeInstructor');
            const bSup = document.getElementById('btnActiveModeSupervisor');
            if (bIns) {
              bIns.classList.toggle('active', am === 'instructor');
              bIns.onclick = function() { switchMode('instructor'); };
            }
            if (bSup) {
              bSup.classList.toggle('active', am === 'supervisor');
              bSup.onclick = function() { switchMode('supervisor'); };
            }
          }
        } else {
          modeBanner.classList.add('d-none');
        }
      }

      const deptBanner = document.getElementById('adminDeptScopeBanner');
      const deptSel = document.getElementById('adminDeptScopeSelect');
      const showDevHints = document.querySelector('meta[name="show-dev-hints"]')?.getAttribute('content') === '1';
      const deptDevHint = document.getElementById('adminDeptScopeDevHint');
      const deptHelpBtn = document.getElementById('adminDeptScopeHelpBtn');
      const deptEmptyWarn = document.getElementById('adminDeptScopeEmptyWarn');
      const deptScopeLabel = document.getElementById('adminDeptScopeLabelText');

      function updateAdminDeptScopeLabel(scopeObj, selectEl) {
        if (!deptScopeLabel) return;
        if (scopeObj && scopeObj.id != null) {
          const code = (scopeObj.code || '').trim();
          const name = (scopeObj.name_ar || '').trim() || 'قسم';
          deptScopeLabel.textContent = 'نطاق العرض: ' + (code ? (code + ' — ') : '') + name;
        } else if (selectEl && selectEl.selectedIndex >= 0 && !selectEl.value) {
          deptScopeLabel.textContent = 'نطاق العرض: كل الأقسام';
        } else {
          deptScopeLabel.textContent = 'نطاق العرض: كل الأقسام';
        }
      }

      async function refreshAdminDeptScopeEmptyWarn() {
        if (!deptEmptyWarn || !deptSel || !deptSel.value) {
          if (deptEmptyWarn) deptEmptyWarn.classList.add('d-none');
          return;
        }
        try {
          const stResp = await fetch('/auth/admin_department_scope/status', {
            credentials: 'include',
            cache: 'no-store',
            headers: { 'Accept': 'application/json' }
          });
          const stJson = await stResp.json().catch(function () { return null; });
          if (stResp.ok && stJson && stJson.scoped && stJson.is_empty) {
            deptEmptyWarn.classList.remove('d-none');
          } else {
            deptEmptyWarn.classList.add('d-none');
          }
        } catch (_e) {
          deptEmptyWarn.classList.add('d-none');
        }
      }

      if (showDevHints) {
        if (deptDevHint) deptDevHint.classList.remove('d-none');
        if (deptHelpBtn) {
          deptHelpBtn.classList.remove('d-none');
          const popHtml = (
            'يُعرض الطلاب عند تطابق <strong>قسم الطالب</strong> أو '
            + '<strong>برنامجه الحالي/الالتحاق</strong> ضمن القسم.<br>'
            + 'إن بقي النطاق فارغاً: شغّل <code>scripts/phase0_apply.py</code> '
            + 'أو راجع <code>department_id</code> و <code>current_program_id</code>.'
          );
          deptHelpBtn.setAttribute('data-bs-content', popHtml);
          if (window.bootstrap && typeof window.bootstrap.Popover !== 'undefined') {
            try { bootstrap.Popover.getOrCreateInstance(deptHelpBtn); } catch (_e) { /* ignore */ }
          }
        }
      }

      if (deptBanner && deptSel && canDeptScope && !isStudentUi && !isInstructorPortalMode() && !isSupervisorPortalModeNav()) {
        deptBanner.classList.remove('d-none');
        try {
          // مصدر نطاق العرض: مسار مخصص لكل أدوار التصفية (عميد/وكيل/…)،
          // مع احتياطي لقائمة الطلبة ثم كتالوج الكلية.
          async function fetchDeptScopeItems() {
            const urls = [
              '/auth/admin_department_scope/options',
              '/students/department/options',
              '/college/catalog/departments'
            ];
            for (let i = 0; i < urls.length; i++) {
              try {
                const dResp = await fetch(urls[i], {
                  credentials: 'include',
                  cache: 'no-store',
                  headers: { 'Accept': 'application/json' }
                });
                const dJson = await dResp.json().catch(function () { return null; });
                if (dResp.ok && dJson && Array.isArray(dJson.items) && dJson.items.length) {
                  return dJson.items;
                }
              } catch (_e) { /* try next */ }
            }
            return [];
          }
          const items = await fetchDeptScopeItems();
          deptSel.innerHTML = '';
          const optAll = document.createElement('option');
          optAll.value = '';
          optAll.textContent = 'كل الكلية (بدون تصفية قسم)';
          deptSel.appendChild(optAll);
          items.forEach(function (d) {
            const o = document.createElement('option');
            o.value = String(d.id);
            const label = (d.name_ar || d.label || '').trim();
            o.textContent = (d.code ? (d.code + ' — ') : '') + label;
            deptSel.appendChild(o);
          });
          if (!items.length) {
            const optWarn = document.createElement('option');
            optWarn.value = '';
            optWarn.disabled = true;
            optWarn.textContent = 'تعذّر تحميل قائمة الأقسام — حدّث الصفحة';
            deptSel.appendChild(optWarn);
          }
          const curScope = data.admin_department_scope;
          deptSel.value = (curScope && curScope.id != null) ? String(curScope.id) : '';
          updateAdminDeptScopeLabel(curScope, deptSel);
          await refreshAdminDeptScopeEmptyWarn();
          let lastDeptSelect = deptSel.value;
          deptSel.addEventListener('change', async function () {
            const v = deptSel.value;
            const csrf = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content') || '';
            const headers = {
              'Content-Type': 'application/json',
              'Accept': 'application/json',
              'X-Requested-With': 'XMLHttpRequest'
            };
            if (csrf) headers['X-CSRFToken'] = csrf;
            const body = v
              ? JSON.stringify({ department_id: parseInt(v, 10) })
              : JSON.stringify({ department_id: null });
            const pr = await fetch('/auth/admin_department_scope', {
              method: 'POST',
              credentials: 'include',
              cache: 'no-store',
              headers: headers,
              body: body
            });
            if (!pr.ok) {
              const j = await pr.json().catch(function () { return null; });
              alert((j && j.message) ? j.message : ('HTTP ' + pr.status));
              deptSel.value = lastDeptSelect;
              return;
            }
            lastDeptSelect = v;
            window.location.reload();
          });
        } catch (e) {
          console.error(e);
          deptSel.innerHTML = '<option value=\"\">تعذّر تحميل الأقسام</option>';
        }
      }

      if (isStudentUi) {
        // واجهة الطالب: بوابتي + تسجيلاتي + المزيد فقط (بدون قوائم الإدارة)
        enforceStudentNavShell();
      }

      // ضمان الجودة والاعتماد (بعد فلاتر الأدوار — لا يُخفى بـ d-none فقط)
      let showQualityMenu = showQualityDash || showSurveyAdmin || showIloCatalog || showDeptLoDash || showCollegeProfile || showProgramsPortal || showSurveysHub || showSurveysResults || showTermClosure;
      if (isStudentUi) showQualityMenu = false;
      if (useInstructorMore) showQualityMenu = false;
      if (showSupervisorPortalMenu && inSupervisorPortal) showQualityMenu = false;
      if (isSupervisorPortalModeNav() || role === 'supervisor') showQualityMenu = false;
      // trends + invites تستخدم نفس صلاحية نتائج الاستبيانات
      if (!showQualityMenu && !useInstructorMore && !inSupervisorPortal && role !== 'supervisor' && !isSupervisorPortalModeNav()) {
        const amQ = (data.active_mode || '').trim().toLowerCase();
        const hodHeadMode = role === 'head_of_department'
          && (amQ === '' || amQ === 'head' || amQ === 'hod' || amQ === 'department_head');
        const deanLeadMode = isDeanNav && (amQ === '' || amQ === 'dean');
        const viceDeanLeadMode = isViceDeanNav && (amQ === '' || amQ === 'vice_dean' || amQ === 'dean');
        showQualityMenu = (role === 'admin' || role === 'admin_main' || role === 'system_admin' || isLeadershipOpsMode()) || hodHeadMode || deanLeadMode || viceDeanLeadMode;
      }
      const wrapQuality = document.getElementById('navQualityAccreditationWrap');
      if (wrapQuality) {
        if (showQualityMenu) {
          wrapQuality.classList.remove('d-none');
          wrapQuality.classList.remove('d-none');
        } else {
          wrapQuality.classList.add('d-none');
          navHide(wrapQuality);
        }
      }
      // قائمة الأرشيف في الشريط الرئيسي
      (function applyArchivesMenuVisibility() {
        const wrapArchives = document.getElementById('navArchivesMenuWrap');
        if (!wrapArchives) return;
        if (isStudentUi || (showSupervisorPortalMenu && inSupervisorPortal) || role === 'supervisor' || isSupervisorPortalModeNav()) {
          wrapArchives.classList.add('d-none');
          navHide(wrapArchives);
          return;
        }
        const ids = [
          'navDeptArchive', 'navCollegeArchive', 'navArchiveShared', 'navDeptArchiveGuide',
          'navArchiveTermClosure', 'navArchiveScheduleVersions', 'navArchiveExamScheduleVersions',
        ];
        let any = false;
        ids.forEach(function (id) {
          const el = document.getElementById(id);
          if (el && !navIsHidden(el)) any = true;
        });
        if (any) {
          wrapArchives.classList.remove('d-none');
          wrapArchives.classList.remove('d-none');
        } else {
          wrapArchives.classList.add('d-none');
          navHide(wrapArchives);
        }
      })();
      // إخفاء عناوين المجموعات الفارغة في قائمة الجودة
      (function hideEmptyQaNavGroups() {
        const groups = ['overview', 'surveys', 'closure', 'accred', 'college'];
        groups.forEach(function(g) {
          const markers = document.querySelectorAll('[data-qa-group="' + g + '"]');
          let anyItem = false;
          markers.forEach(function(el) {
            if (el.classList.contains('dropdown-item') && !navIsHidden(el)) anyItem = true;
          });
          markers.forEach(function(el) {
            if (el.classList.contains('dropdown-item')) return;
            const li = el.closest('li') || el.parentElement;
            if (!li) return;
            navSetVisible(li, anyItem);
          });
        });
      })();

      // إخفاء قائمة Dropdown بالكامل إذا صارت كل عناصرها مخفية
      const skipAutoShow = new Set([
        'navQualityAccreditationWrap',
        'navArchivesMenuWrap',
        'navInstructorMoreWrap',
        'navAdminSettingsWrap',
        'navStudentPortalWrap',
        'navStudentRegistrationsWrap',
        'navStudentMoreWrap',
      ]);
      if (isStudentUi) {
        skipAutoShow.add('navStudentAffairsWrap');
        skipAutoShow.add('navFacultySupervisionWrap');
        skipAutoShow.add('navAdminSettingsWrap');
        skipAutoShow.add('navStudentMoreWrap');
        skipAutoShow.add('navAcademicRecordsMenuWrap');
        skipAutoShow.add('navDeptReportsMenuWrap');
        skipAutoShow.add('navPlanningMenuWrap');
        skipAutoShow.add('navQualityAccreditationWrap');
        skipAutoShow.add('navArchivesMenuWrap');
      }
      if (useInstructorMore) {
        skipAutoShow.add('navStudentAffairsWrap');
        skipAutoShow.add('navAcademicRecordsMenuWrap');
        skipAutoShow.add('navDeptReportsMenuWrap');
        skipAutoShow.add('navPlanningMenuWrap');
        skipAutoShow.add('navFacultySupervisionWrap');
        skipAutoShow.add('navAdminSettingsWrap');
        skipAutoShow.add('navQualityAccreditationWrap');
        skipAutoShow.add('navStudentMoreWrap');
        skipAutoShow.add('navStudentPortalWrap');
        skipAutoShow.add('navStudentRegistrationsWrap');
      }
      if (supervisorSlimNav || inSupervisorPortal) {
        skipAutoShow.add('navStudentAffairsWrap');
        skipAutoShow.add('navAcademicRecordsMenuWrap');
        skipAutoShow.add('navDeptReportsMenuWrap');
        skipAutoShow.add('navPlanningMenuWrap');
        skipAutoShow.add('navFacultySupervisionWrap');
        skipAutoShow.add('navAdminSettingsWrap');
        skipAutoShow.add('navQualityAccreditationWrap');
        skipAutoShow.add('navArchivesMenuWrap');
        skipAutoShow.add('navHodCourseDeliveryWrap');
        skipAutoShow.add('navDashboardWrap');
        skipAutoShow.add('navAnalyticsWrap');
      }
      document.querySelectorAll('.nav-item.dropdown').forEach(dd => {
        if (skipAutoShow.has(dd.id)) return;
        const items = dd.querySelectorAll('.dropdown-item');
        if (!items.length) return;
        const hasVisible = Array.from(items).some(it => !navIsHidden(it));
        if (!hasVisible) {
          navHide(dd);
        } else if (!skipAutoShow.has(dd.id) && !isStudentUi && !useInstructorMore && !supervisorSlimNav && !inSupervisorPortal) {
          dd.classList.remove('d-none');
          dd.classList.remove('d-none');
        }
      });

      if (isStudentUi) enforceStudentNavShell();
      else if (useInstructorMore) {
        enforceInstructorNavShell();
        applyInstructorConditionalExtras();
      }
      else if (supervisorSlimNav || (showSupervisorPortalMenu && inSupervisorPortal)) enforceSupervisorNavShell();

      // منع إعادة إظهار قوائم الأستاذ بعد الحلقة أعلاه (خلل سابق)
      if (!useInstructorMore) {
        ['navInstructorMoreWrap', 'navInstructorGradeDraftsWrap'].forEach(id => {
          const el = document.getElementById(id);
          if (el) navHide(el);
        });
        hideInstructorFlatNav();
      }
      // لا تخفِ بوابة المشرف عند شريط الإدارة — وضعان متنافيان
      if (isStaffOpsNav && !useInstructorMore && !supervisorSlimNav && !inSupervisorPortal) {
        ['navMyCoursesWrap', 'navSupervisorPortalWrap', 'navInstructorMoreWrap', 'navInstructorGradeDraftsWrap'].forEach(id => {
          const el = document.getElementById(id);
          if (el) navHide(el);
        });
        hideInstructorFlatNav();
      }

      // شريط الإدارة — موسع دائماً (شبكة على سطح المكتب، قائمة في الهامبرغر على الجوال)
      const STAFF_NAV_SECONDARY_BY_ROLE = {
        admin_main: [
          { wrapId: 'navAcademicRecordsMenuWrap', header: 'السجل الأكاديمي' },
          { wrapId: 'navDeptReportsMenuWrap', header: 'تقارير القسم' },
          { wrapId: 'navCatalogWrap', header: 'المقررات' },
          { wrapId: 'navFacultySupervisionWrap', header: 'الأساتذة والإشراف' },
          { wrapId: 'navAdminSettingsWrap', header: 'الإدارة والإعدادات' },
        ],
        head_of_department: [
          { wrapId: 'navAcademicRecordsMenuWrap', header: 'السجل الأكاديمي' },
          { wrapId: 'navDeptReportsMenuWrap', header: 'تقارير القسم' },
          { wrapId: 'navCatalogWrap', header: 'المقررات' },
          { wrapId: 'navFacultySupervisionWrap', header: 'الأساتذة والإشراف' },
          { wrapId: 'navAdminSettingsWrap', header: 'إعدادات القسم' },
        ],
        college_dean: [
          { wrapId: 'navAcademicRecordsMenuWrap', header: 'السجل الأكاديمي' },
          { wrapId: 'navDeptReportsMenuWrap', header: 'تقارير القسم' },
          { wrapId: 'navCatalogWrap', header: 'المقررات' },
          { wrapId: 'navFacultySupervisionWrap', header: 'الأساتذة والإشراف' },
          { wrapId: 'navAdminSettingsWrap', header: 'قيادة الكلية' },
        ],
        academic_vice_dean: [
          { wrapId: 'navAcademicRecordsMenuWrap', header: 'السجل الأكاديمي' },
          { wrapId: 'navDeptReportsMenuWrap', header: 'تقارير القسم' },
          { wrapId: 'navCatalogWrap', header: 'المقررات' },
        ],
      };
      const STAFF_NAV_SECONDARY_DEFAULT = [
        { wrapId: 'navAcademicRecordsMenuWrap', header: 'السجل الأكاديمي' },
        { wrapId: 'navDeptReportsMenuWrap', header: 'تقارير القسم' },
        { wrapId: 'navCatalogWrap', header: 'المقررات' },
        { wrapId: 'navFacultySupervisionWrap', header: 'الأساتذة والإشراف' },
        { wrapId: 'navQualityAccreditationWrap', header: 'ضمان الجودة والاعتماد' },
        { wrapId: 'navArchivesMenuWrap', header: 'الأرشيف' },
        { wrapId: 'navAdminSettingsWrap', header: 'الإدارة والإعدادات' },
      ];
      const EXPANDED_NAV_ORDER = {
        admin_main: [
          'navDashboardWrap', 'navAnalyticsWrap', 'navStudentAffairsWrap', 'navPlanningMenuWrap',
          'navAcademicRecordsMenuWrap', 'navDeptReportsMenuWrap', 'navCatalogWrap', 'navFacultySupervisionWrap',
          'navQualityAccreditationWrap', 'navArchivesMenuWrap', 'navAdminSettingsWrap',
        ],
        head_of_department: [
          'navDashboardWrap', 'navAnalyticsWrap', 'navHodCourseDeliveryWrap', 'navStudentAffairsWrap',
          'navPlanningMenuWrap', 'navAcademicRecordsMenuWrap', 'navDeptReportsMenuWrap', 'navCatalogWrap',
          'navQualityAccreditationWrap', 'navArchivesMenuWrap', 'navFacultySupervisionWrap', 'navAdminSettingsWrap',
        ],
        college_dean: [
          'navDashboardWrap', 'navAnalyticsWrap', 'navStudentAffairsWrap', 'navPlanningMenuWrap',
          'navAcademicRecordsMenuWrap', 'navDeptReportsMenuWrap', 'navCatalogWrap', 'navFacultySupervisionWrap',
          'navQualityAccreditationWrap', 'navArchivesMenuWrap', 'navAdminSettingsWrap',
        ],
        academic_vice_dean: [
          'navDashboardWrap', 'navAnalyticsWrap', 'navStudentAffairsWrap', 'navPlanningMenuWrap',
          'navAcademicRecordsMenuWrap', 'navDeptReportsMenuWrap', 'navCatalogWrap', 'navQualityAccreditationWrap', 'navArchivesMenuWrap',
        ],
      };
      const QUALITY_PRIMARY_ROLES = new Set([
        'admin_main', 'college_dean', 'academic_vice_dean', 'head_of_department',
      ]);
      const STAFF_NAV_ORDER_RESET_IDS = [
        'navDashboardWrap', 'navAnalyticsWrap', 'navHodCourseDeliveryWrap', 'navStudentAffairsWrap',
        'navPlanningMenuWrap', 'navAcademicRecordsMenuWrap', 'navDeptReportsMenuWrap', 'navCatalogWrap',
        'navFacultySupervisionWrap', 'navQualityAccreditationWrap', 'navArchivesMenuWrap',
        'navAdminSettingsWrap',
      ];
      const STAFF_NAV_ALL_OPS_WRAP_IDS = [
        'navDashboardWrap', 'navAnalyticsWrap', 'navHodCourseDeliveryWrap', 'navStudentAffairsWrap',
        'navPlanningMenuWrap', 'navAcademicRecordsMenuWrap', 'navDeptReportsMenuWrap', 'navCatalogWrap',
        'navFacultySupervisionWrap', 'navQualityAccreditationWrap', 'navArchivesMenuWrap',
        'navAdminSettingsWrap',
      ];
      function getExpandedNavRoleKey() {
        if (role === 'head_of_department') {
          const am = activeModeNav;
          if (am === 'head' || am === 'hod' || am === 'department_head' || am === '')
            return 'head_of_department';
          return '';
        }
        if (role === 'college_dean' && isLeadershipOpsMode()) return 'college_dean';
        if (role === 'academic_vice_dean' && isLeadershipOpsMode()) return 'academic_vice_dean';
        if (role === 'admin_main' || role === 'system_admin' || role === 'admin') return 'admin_main';
        return '';
      }
      function getStaffNavSecondary() {
        const key = getExpandedNavRoleKey();
        return (key && STAFF_NAV_SECONDARY_BY_ROLE[key])
          ? STAFF_NAV_SECONDARY_BY_ROLE[key]
          : STAFF_NAV_SECONDARY_DEFAULT;
      }
      function applyQualityNavTier(roleKey) {
        const wrapQuality = document.getElementById('navQualityAccreditationWrap');
        if (!wrapQuality) return;
        if (QUALITY_PRIMARY_ROLES.has(roleKey)) {
          wrapQuality.setAttribute('data-nav-tier', 'primary');
        } else {
          wrapQuality.setAttribute('data-nav-tier', 'secondary');
        }
      }
      function resetExpandedNavOrder() {
        STAFF_NAV_ORDER_RESET_IDS.forEach(id => {
          const el = document.getElementById(id);
          if (el) el.removeAttribute('data-nav-order');
        });
      }
      function applyExpandedNavOrder(roleKey) {
        resetExpandedNavOrder();
        if (!roleKey) return;
        const order = EXPANDED_NAV_ORDER[roleKey];
        if (!order) return;
        order.forEach((wrapId, idx) => {
          const el = document.getElementById(wrapId);
          if (el) el.setAttribute('data-nav-order', String(idx + 1));
        });
        // أخفِ أي قائمة تشغيل ليست ضمن ترتيب الدور (مثل الأساتذة للوكيلة)
        const allowed = new Set(order);
        STAFF_NAV_ALL_OPS_WRAP_IDS.forEach(id => {
          if (allowed.has(id)) return;
          if (id === 'navHodCourseDeliveryWrap' && roleKey !== 'head_of_department') return;
          const el = document.getElementById(id);
          if (!el) return;
          // لا تُخفِ قوائم مخفية أصلاً بسبب الصلاحية؛ فقط غير المسموح في ترتيب الدور
          if (id === 'navFacultySupervisionWrap' && roleKey === 'academic_vice_dean') {
            navHide(el);
          }
          if (id === 'navAdminSettingsWrap' && roleKey === 'academic_vice_dean') {
            navHide(el);
          }
        });
      }
      function reorderMenuByIds(menuId, orderedIds) {
        const menu = document.getElementById(menuId);
        if (!menu || !orderedIds || !orderedIds.length) return;
        const orderedLis = [];
        orderedIds.forEach(id => {
          const node = document.getElementById(id);
          if (!node) return;
          const li = node.closest('li') || (node.tagName === 'LI' ? node : null);
          if (!li || li.parentElement !== menu) return;
          orderedLis.push(li);
        });
        orderedLis.forEach(li => menu.appendChild(li));
        Array.from(menu.children).forEach(li => {
          if (orderedLis.indexOf(li) === -1) menu.appendChild(li);
        });
      }
      function applyRoleDropdownOrders(roleKey) {
        // السجل: تشغيل الدرجات فقط؛ التقارير في قائمة مستقلة
        if (roleKey === 'head_of_department') {
          reorderMenuByIds('academicRecordsMenuList', [
            'navHodFinalBatch', 'navGradeDrafts', 'navTranscript',
          ]);
          reorderMenuByIds('deptReportsMenuList', [
            'navDeptReportsHub', 'navDeptReportsHubDivider',
            'navPerformance', 'navElectivesReport', 'navRegistrationChangesReport',
            'navFailedCoursesReport', 'navNotRegisteredCoursesReport', 'navUncompletedCoursesReport',
            'navPrereqRegistrationReport',
            'navGradeCourseAudit', 'navCourseRegistrationReport',
          ]);
        } else if (roleKey === 'college_dean' || roleKey === 'academic_vice_dean' || roleKey === 'admin_main') {
          reorderMenuByIds('academicRecordsMenuList', [
            'navDeanFinalBatches', 'navGradeDrafts', 'navTranscript',
          ]);
          reorderMenuByIds('deptReportsMenuList', [
            'navDeptReportsHub', 'navDeptReportsHubDivider',
            'navPerformance', 'navElectivesReport', 'navRegistrationChangesReport',
            'navFailedCoursesReport', 'navNotRegisteredCoursesReport', 'navUncompletedCoursesReport',
            'navPrereqRegistrationReport',
            'navGradeCourseAudit', 'navCourseRegistrationReport',
          ]);
        }
        reorderMenuByIds('studentAffairsMenuList', [
          'navStudents', 'navRegistrations', 'navEnrollmentPlans', 'navRegistrationRequests',
          'navAddDropForms', 'navStudentAccountRequests',
          'navAttendance', 'navGraduates', 'navWithdrawnFiles',
        ]);
        if (roleKey === 'admin_main') {
          reorderMenuByIds('adminSettingsMenuList', [
            'navUsersAdmin', 'navAdminBackup', 'navDepartmentPolicyApprovals',
            'navProjectStatus', 'navAcademicRules', 'navCollegeCatalog', 'navCollegeSharedCatalog',
          ]);
        } else if (roleKey === 'college_dean') {
          reorderMenuByIds('adminSettingsMenuList', [
            'navUsersAdmin', 'navDepartmentPolicyApprovals', 'navAcademicRules', 'navProjectStatus',
          ]);
        } else if (roleKey === 'head_of_department') {
          reorderMenuByIds('adminSettingsMenuList', [
            'navUsersAdmin', 'navDepartmentPolicyHead', 'navCollegeSharedCatalog',
          ]);
        }
      }
      function staffWrapHasVisibleItems(wrapId) {
        const wrap = document.getElementById(wrapId);
        if (!wrap) return false;
        return Array.from(wrap.querySelectorAll('.dropdown-item')).some(it => !navIsHidden(it));
      }
      function revealStaffSecondaryWrap(wrapId) {
        if (!staffWrapHasVisibleItems(wrapId)) return;
        const wrap = document.getElementById(wrapId);
        if (!wrap || useInstructorMore || isStudentUi) return;
        wrap.classList.remove('d-none');
        wrap.classList.remove('d-none');
      }
      function revealStaffNavSecondaryList(secondaryList) {
        (secondaryList || []).forEach(({ wrapId }) => revealStaffSecondaryWrap(wrapId));
      }
      function navItemVisible(el) {
        if (!el) return false;
        if (el.classList.contains('d-none')) return false;
        if (navIsHidden(el)) return false;
        const cs = window.getComputedStyle(el);
        return cs.display !== 'none' && cs.visibility !== 'hidden';
      }
      /** يمنع تكرار التسمية: قصيرة فقط (وضع الموسع) */
      function applyNavLabelVisibility() {
        // الاعتماد على CSS (.nav-label-full / .nav-label-short) بدون element.style — STYLE_STRICT
        document.querySelectorAll('.app-navbar .nav-label-short').forEach(el => {
          el.hidden = false;
          el.classList.remove('d-none');
        });
        document.querySelectorAll('.app-navbar .nav-label-full').forEach(el => {
          el.hidden = true;
          el.classList.add('d-none');
        });
      }
      function applyStaffExpandedNav() {
        const navBar = document.querySelector('.app-navbar');
        if (!navBar) return;
        const roleKey = getExpandedNavRoleKey();
        const secondaryList = getStaffNavSecondary();
        applyQualityNavTier(roleKey);
        applyRoleDropdownOrders(roleKey);
        navBar.classList.remove('nav-staff-compact');
        resetExpandedNavOrder();
        revealStaffNavSecondaryList(secondaryList);
        if (QUALITY_PRIMARY_ROLES.has(roleKey)) {
          revealStaffSecondaryWrap('navQualityAccreditationWrap');
        }
        if (isStaffOpsNav && !useInstructorMore && !isStudentUi) {
          navBar.classList.add('nav-staff-expanded');
          applyExpandedNavOrder(roleKey);
        }
        applyNavLabelVisibility();
      }
      // كشف أولي للقوائم الثانوية ثم تثبيت الموسع
      if (isStaffOpsNav && !useInstructorMore && !isStudentUi) {
        revealStaffNavSecondaryList(getStaffNavSecondary());
        const rk0 = getExpandedNavRoleKey();
        applyQualityNavTier(rk0);
        if (QUALITY_PRIMARY_ROLES.has(rk0)) {
          revealStaffSecondaryWrap('navQualityAccreditationWrap');
        }
        applyStaffExpandedNav();
      }
      if (isStudentUi) enforceStudentNavShell();
      else if (useInstructorMore) {
        enforceInstructorNavShell();
        applyInstructorConditionalExtras();
      }
      else if (supervisorSlimNav || (showSupervisorPortalMenu && inSupervisorPortal)) enforceSupervisorNavShell();
      else hideStudentNavShell();

      // إعادة تطبيق الموسع بعد ضبط الغلاف حتى لا تُفقد أصناف الشبكة
      if (isStaffOpsNav && !useInstructorMore && !isStudentUi && !inSupervisorPortal && !supervisorSlimNav) {
        applyStaffExpandedNav();
      }

      // تفعيل الرابط الحالي (Active state) حسب المسار
      const path = (window.location.pathname || '/').toLowerCase();
      const map = [
        ['/my_courses','navMyCourses'],
        ['/enrollment_plans','navSupervisorPortal'],
        ['/supervisor_dashboard','navSupervisorPortal'],
        ['/academic_quality/supervisor/quality-hub','navSupervisorSurveys'],
        ['/academic_quality/surveys','navSupervisorSurveys'],
        ['/academic_quality/ilo/outcomes-map','navSupCollegeStory'],
        ['/supervisor_quality_report_page','navSupQualityReport'],
        ['/transcript_page','navSupTranscript'],
        ['/performance_report','navSupPerformance'],
        ['/supervisors/summary.pdf','navSupSummaryPdf'],
        ['/academic_quality/surveys','navSupSurveysFull'],
        ['/my_schedule','navInsMySchedule'],
        ['/my_exams','navInsMyExams'],
        ['/my_attendance','navInsMyAttendance'],
        ['/instructor_library','navInsLibrary'],
        ['/my_contact','navInsMyContact'],
        ['/schedule_form','navInsSchedule'],
        ['/academic_calendar_page','navInsCalendar'],
        ['/exams/department','navInsDeptExams'],
        ['/exams/midterms','navInsDeptExams'],
        ['/exams/finals','navInsDeptExams'],
        ['/attendance_export','navInsAttendance'],
        ['/grade_drafts','navInstructorGradeDrafts'],
        ['/grade_drafts','navGradeDrafts'],
        ['/course_delivery_hod_page','navHodCourseDeliveryTop'],
        ['/course_delivery_hod_page','navHodCourseDeliveryFaculty'],
        ['/course_pages_hod','navHodCoursePagesFaculty'],
        ['/dashboard','navDashboard'],
        ['/analytics','navAnalytics'],
        ['/add_drop_forms_page','navAddDropForms'],
        ['/add_drop_forms_page','navSupAddDropForms'],
        ['/registration_changes_report_page','navRegistrationChangesReport'],
        ['/academic_calendar_page','navAcademicCalendar'],
        ['/students_form','navStudents'],
        ['/graduates_page','navGraduates'],
        ['/courses_form','navCourses'],
        ['/courses_form','navStudentCoursesCatalog'],
        ['/courses_form','navInsCoursesCatalog'],
        ['/instructors_form','navInstructors'],
        ['/supervision_form','navSupervision'],
        ['/prereqs_form','navPrereqs'],
        ['/prereqs_form','navStudentPrereqs'],
        ['/prereqs_form','navInsPrereqs'],
        ['/prereqs_flowchart','navPrereqsFlowchart'],
        ['/prereqs_flowchart','navStudentPrereqsMap'],
        ['/prereqs_flowchart','navInsPrereqsMap'],
        ['/registrations_form','navRegistrations'],
        ['/withdrawn_file_list','navWithdrawnFiles'],
        ['/enrollment_plans','navEnrollmentPlans'],
        ['/schedule_form','navScheduleForm'],
        ['/attendance_export','navAttendance'],
        ['/my_attendance','navInsMyAttendance'],
        ['/exams/midterms','navExamsMidterms'],
        ['/exams/finals','navExamsFinals'],
        ['/exams/conflicts','navExamsConflicts'],
        ['/transcript_page','navTranscript'],
        ['/grade_drafts','navGradeDrafts'],
        ['/department_reports','navDeptReportsHub'],
        ['/not_registered_courses_report_page','navNotRegisteredCoursesReport'],
        ['/grade_course_mapping_audit_page','navGradeCourseAudit'],
        ['/course_registration_report_page','navCourseRegistrationReport'],
        ['/registration_review_report_page','navPrereqRegistrationReport'],
        ['/prereq_registration_report_page','navPrereqRegistrationReport'],
        ['/schedule_versions_page','navScheduleVersions'],
        ['/exam_schedule_versions_page','navExamScheduleVersions'],
        ['/performance_report','navPerformance'],
        ['/supervisor_dashboard','navSupervisorDashboard'],
        ['/course_closure_reports_page','navCourseClosureReports'],
        ['/faculty_scorecards_page','navFacultyScorecards'],
        ['/faculty_final_dossier_page','navFacultyFinalDossier'],
        ['/academic_quality/dashboard','navAcademicQuality'],
        ['/academic_quality/accreditation/map','navAccreditationMap'],
        ['/academic_quality/accreditation/map?scope=prog','navAccreditationMapProg'],
        ['/academic_quality/archive','navDeptArchive'],
        ['/academic_quality/college-archive','navCollegeArchive'],
        ['/academic_quality/archive/shared','navArchiveShared'],
        ['/academic_quality/archive/guide','navDeptArchiveGuide'],
        ['/academic_quality/assistant','navQualityAssistant'],
        ['/academic_quality/assistant/knowledge','navQualityKnowledge'],
        ['/academic_quality/survey_admin','navEvaluationSurveyAdmin'],
        ['/academic_quality/surveys','navSurveysHub'],
        ['/academic_quality/instructor/quality-hub','navInsQualityHub'],
        ['/academic_quality/assistant?mode=instructor','navInsQualityAssistant'],
        ['/academic_quality/surveys/fill','navInsQualityHub'],
        ['/academic_quality/ilo/outcomes-map','navInsIloCatalog'],
        ['/academic_quality/ilo/catalog','navInsIloCatalog'],
        ['/academic_quality/ilo/student/learning-outcomes','navInsStudentLo'],
        ['/academic_quality/surveys/results','navSurveysResults'],
        ['/academic_quality/course_reports','navCourseQualityCollege'],
        ['/course_quality_college_page','navCourseQualityCollege'],
        ['/academic_quality/term_closure','navTermClosure'],
        ['/term_ops','navTermOps'],
        ['/term_offerings','navTermOfferings'],
        ['/academic_quality/surveys/completion','navSurveysCompletion'],
        ['/academic_quality/surveys/trends','navSurveysTrends'],
        ['/academic_quality/surveys/invites','navSurveysInvites'],
        ['/my_portal','navStudentPortal'],
        ['/my_schedule','navStudentSchedule'],
        ['/my_exams','navStudentExams'],
        ['/my_transcript','navStudentTranscript'],
        ['/my_announcements','navStudentAnnouncements'],
        ['/my_requests','navStudentRequests'],
        ['/academic_quality/student/identity','navStudentIdentity'],
        ['/students/evaluations','navStudentEvaluations'],
        ['/academic_quality/surveys','navStudentSurveys'],
        ['/academic_quality/ilo/student/learning-outcomes','navStudentLearningOutcomes'],
        ['/academic_quality/student/progress','navStudentProgress'],
        ['/academic_quality/glossary','navStudentGlossary'],
        ['/my_registrations','navStudentRegistrations'],
        ['/academic_quality/college','navCollegeProfile'],
        ['/academic_quality/programs','navProgramsPortal'],
        ['/ilo_catalog_page','navIloCatalog'],
        ['/academic_quality/ilo/catalog','navIloCatalog'],
        ['/supervisor_quality_report_page','navSupervisorQualityReport'],
        ['/results','navResults'],
        ['/notifications_center','navNotificationsTop'],
        ['/users_admin','navUsersAdmin'],
        ['/student_account/approvals','navStudentAccountRequests'],
        ['/department_policy_head_page','navDepartmentPolicyHead'],
        ['/department_policy_approvals_page','navDepartmentPolicyApprovals'],
        ['/admin/project_status','navProjectStatus'],
        ['/admin/backup_page','navAdminBackup'],
        ['/academic_rules_page','navAcademicRules'],
        ['/college_catalog_page','navCollegeCatalog'],
        ['/college_catalog_page','navCollegeCatalogCourses'],
        ['/college_shared_catalog_page','navCollegeSharedCatalog'],
        ['/college_shared_catalog_page','navCollegeSharedCatalogCourses'],
      ];
      const urlScope = new URL(window.location.href).searchParams.get('scope') || '';
      const accredProgActive = path.startsWith('/academic_quality/accreditation/map') && urlScope === 'prog';
      map.forEach(([prefix, id])=>{
        if (prefix === '/academic_quality/accreditation/map?scope=prog') {
          if (!accredProgActive) return;
        } else if (prefix === '/academic_quality/accreditation/map') {
          if (accredProgActive) return;
        }
        if (path === prefix || (prefix !== '/' && path.startsWith(prefix.split('?')[0]))) {
          const el = document.getElementById(id);
          if (el) {
            el.classList.add('active');
            const qWrap = document.getElementById('navQualityAccreditationWrap');
            if (qWrap && qWrap.contains(el)) {
              const qToggle = qWrap.querySelector('.dropdown-toggle');
              if (qToggle) qToggle.classList.add('active');
            }
            const parentWrap = el.closest('.nav-item.dropdown');
            if (parentWrap) {
              const parentToggle = parentWrap.querySelector('.dropdown-toggle');
              if (parentToggle) parentToggle.classList.add('active');
            }
          }
        }
      });

      // تنبيه تغيير الجدول — غير حرج؛ يُحمَّل بعد اكتمال الشريط
      setTimeout(async () => {
      try {
        const metaResp = await fetch('/schedule/meta', { credentials: 'include' });
        const meta = await metaResp.json().catch(()=>null);
        const banner = document.getElementById('scheduleChangeBanner');
        const updatedEl = document.getElementById('scheduleUpdatedAt');
        const bannerLink = document.getElementById('scheduleChangeBannerLink');
        if (bannerLink) {
          bannerLink.setAttribute('href', role === 'student' ? '/my_schedule' : '/schedule_form');
        }
        if (banner && meta && meta.published && meta.changed_since_publish) {
          if (updatedEl) {
            const raw = meta.updated_at || '';
            let pretty = raw || '—';
            try {
              const dt = raw ? new Date(raw) : null;
              if (dt && !isNaN(dt.getTime())) {
                pretty = dt.toLocaleString('ar-LY', {
                  year: 'numeric', month: 'short', day: 'numeric',
                  hour: '2-digit', minute: '2-digit',
                });
              } else if (raw) {
                pretty = String(raw).replace('T', ' ').replace('Z', '').slice(0, 16);
              }
            } catch (_) {}
            updatedEl.textContent = pretty;
          }
          banner.classList.remove('d-none');
        } else if (banner) {
          banner.classList.add('d-none');
        }
        syncSystemAlertsStrip();
      } catch(e) {
        // تجاهل أي خطأ في عرض التنبيه
      }
      }, 0);
      window.showLoading = function() {
        var el = document.getElementById('loadingOverlay');
        if (el) { el.classList.add('active'); el.setAttribute('aria-hidden', 'false'); }
      };
      window.hideLoading = function() {
        var el = document.getElementById('loadingOverlay');
        if (el) { el.classList.remove('active'); el.setAttribute('aria-hidden', 'true'); }
      };
      if (typeof window.cleanupUiBlockers === 'function') window.cleanupUiBlockers();
      if (typeof window.initNavDropdowns === 'function') window.initNavDropdowns();
      document.documentElement.classList.remove('nav-shell-student-pending', 'nav-shell-instructor-pending', 'nav-shell-supervisor-pending');

      // Fallback: قوائم منسدلة يدوياً فقط إذا Bootstrap غير متاح
      try {
        if (!(window.bootstrap && typeof window.bootstrap.Dropdown !== 'undefined')) {
          const toggles = document.querySelectorAll('.navbar .dropdown-toggle');
          const closeAll = () => {
            document.querySelectorAll('.navbar .dropdown-menu.show').forEach(m => m.classList.remove('show'));
            document.querySelectorAll('.navbar .dropdown-toggle[aria-expanded="true"]').forEach(t => t.setAttribute('aria-expanded', 'false'));
          };
          toggles.forEach(toggle => {
            toggle.addEventListener('click', function(ev){
              ev.preventDefault();
              ev.stopPropagation();
              const menu = this.parentElement ? this.parentElement.querySelector('.dropdown-menu') : null;
              if(!menu) return;
              const isOpen = menu.classList.contains('show');
              closeAll();
              if(!isOpen){
                menu.classList.add('show');
                this.setAttribute('aria-expanded', 'true');
              }
            });
          });
          document.addEventListener('click', function(){ closeAll(); });
        }
      } catch(e) {
        // ignore dropdown fallback errors
      }
    } catch (error) {
      console.error('Auth check error:', error);
      // في حالة الخطأ، توجيه المستخدم لصفحة تسجيل الدخول
      if (window.location.pathname !== '/login') {
        window.location.href = '/login';
      }
    }
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', runNavAuthCheck);
  } else {
    runNavAuthCheck();
  }
