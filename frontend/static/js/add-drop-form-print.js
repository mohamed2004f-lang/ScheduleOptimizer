/* أزرار طباعة/إغلاق نماذج الإسقاط والإضافة — ملف خارجي لتجاوز CSP على السكربت المضمّن */
(function () {
  function printForm(e) {
    if (e) {
      e.preventDefault();
      e.stopPropagation();
    }
    try {
      window.focus();
    } catch (_err) {}
    window.print();
    return false;
  }

  function closeForm(e) {
    if (e) {
      e.preventDefault();
      e.stopPropagation();
    }
    try {
      if (window.parent && window.parent !== window) {
        window.parent.postMessage({ type: "add-drop-print-close" }, "*");
      }
    } catch (_err) {}
    try {
      window.close();
    } catch (_err2) {}
    return false;
  }

  function bind() {
    var printBtn = document.getElementById("btnPrintForm");
    var closeBtn = document.getElementById("btnCloseForm");
    if (printBtn && !printBtn.getAttribute("data-adf-bound")) {
      printBtn.setAttribute("data-adf-bound", "1");
      printBtn.addEventListener("click", printForm);
    }
    if (closeBtn && !closeBtn.getAttribute("data-adf-bound")) {
      closeBtn.setAttribute("data-adf-bound", "1");
      closeBtn.addEventListener("click", closeForm);
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bind);
  } else {
    bind();
  }

  window.AddDropFormPrint = { print: printForm, close: closeForm, bind: bind };
})();
