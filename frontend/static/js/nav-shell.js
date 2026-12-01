(function initNavShell() {
  var _dropdownInitTimer = null;
  var _dropdownInitRunning = false;

  function cleanupUiBlockers() {
    var lo = document.getElementById('loadingOverlay');
    if (lo) {
      lo.classList.remove('active');
      lo.setAttribute('aria-hidden', 'true');
    }
    document.querySelectorAll('.modal-backdrop').forEach(function (el) { el.remove(); });
    document.body.classList.remove('modal-open', 'so-modal-lock');
  }

  /**
   * إنشاء مثيلات Bootstrap Dropdown مرة واحدة فقط — بدون dispose/recreate.
   * dispose المتكرر أثناء إظهار/إخفاء عناصر الشريط يُدخل Popper في حلقة تجمّد الصفحة.
   */
  function initNavDropdownsNow() {
    if (_dropdownInitRunning) return;
    if (!window.bootstrap || typeof window.bootstrap.Dropdown === 'undefined') return;
    _dropdownInitRunning = true;
    try {
      document.querySelectorAll('.app-navbar [data-bs-toggle="dropdown"]').forEach(function (el) {
        try {
          if (bootstrap.Dropdown.getInstance(el)) return;
          bootstrap.Dropdown.getOrCreateInstance(el, { autoClose: true, display: 'static' });
        } catch (_e) { /* ignore */ }
      });
    } finally {
      _dropdownInitRunning = false;
    }
  }

  function initNavDropdowns() {
    if (_dropdownInitTimer) {
      clearTimeout(_dropdownInitTimer);
      _dropdownInitTimer = null;
    }
    _dropdownInitTimer = setTimeout(function () {
      _dropdownInitTimer = null;
      initNavDropdownsNow();
    }, 0);
  }

  window.cleanupUiBlockers = cleanupUiBlockers;
  window.initNavDropdowns = initNavDropdowns;

  function onReady() {
    cleanupUiBlockers();
    initNavDropdowns();
    if (typeof window.initTheme === 'function') window.initTheme();
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', onReady);
  } else {
    onReady();
  }
  window.addEventListener('load', function () {
    cleanupUiBlockers();
    initNavDropdowns();
  });
  window.addEventListener('pageshow', function () {
    cleanupUiBlockers();
    initNavDropdowns();
  });
})();
