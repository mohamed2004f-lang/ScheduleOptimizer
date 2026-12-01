/**
 * تهيئة رمز CSRF في window + ضمان وجود meta في <head>.
 * منفصل عن القالب لتوافق CSP (script-src nonce + 'self').
 */
(function () {
  var m = document.querySelector('meta[name="csrf-token"]');
  var t = m ? (m.getAttribute("content") || "") : "";
  window.__CSRF_TOKEN__ = t;
  if (
    m &&
    document.head &&
    m.parentNode !== document.head &&
    !document.head.querySelector('meta[name="csrf-token"]')
  ) {
    document.head.appendChild(m.cloneNode(true));
  }
})();
