/**
 * مساعد ذكي عائم — صفحات الجودة + صفحات التشغيل للأستاذ/رئيس القسم/القيادة.
 * يشرح دور الصفحة وعملها واستخدامها ومشاكلها حسب سياق المسار الحالي.
 */
(function () {
  try {
    var path = (window.location && window.location.pathname) || '';
    if (window.__QA_FAB_LOADED) return;

    function isStudentShell() {
      if (document.querySelector('.nav-shell-student')) return true;
      var pending = document.querySelector('script[data-nav-shell="student"]');
      return !!pending;
    }

    function shouldShow(p) {
      if (!p || p === '/' || p.indexOf('/login') === 0) return false;
      if (p.indexOf('/academic_quality/assistant') === 0) return false;
      if (isStudentShell()) return false;
      if (p.indexOf('/student') === 0 || p.indexOf('/add_drop') === 0) return false;
      if (p.indexOf('/academic_quality/') === 0) return true;
      var prefixes = [
        '/my_courses',
        '/grade_drafts',
        '/attendance_export',
        '/dashboard',
        '/schedule',
        '/registration_requests',
        '/course_closure_reports',
        '/course_delivery_page',
        '/faculty_scorecards',
        '/department_policy',
        '/notifications',
        '/analytics',
        '/term_closure',
        '/term_ops',
        '/academic_calendar',
        '/results',
        '/exams_',
        '/college_catalog',
        '/enrollment_plans'
      ];
      for (var i = 0; i < prefixes.length; i++) {
        var pref = prefixes[i];
        if (p === pref || p.indexOf(pref) === 0) return true;
      }
      return false;
    }

    if (!shouldShow(path)) return;
    window.__QA_FAB_LOADED = true;

    var css = document.createElement('style');
    css.textContent = [
      '#qaFabBtn{position:fixed;bottom:1.1rem;inset-inline-start:1.1rem;z-index:1080;border-radius:999px;',
      'width:3.35rem;height:3.35rem;border:0;background:#003366;color:#fff;',
      'box-shadow:0 10px 28px rgba(0,51,102,.35);font-size:1.2rem;cursor:pointer;',
      'display:inline-flex;align-items:center;justify-content:center}',
      '#qaFabBtn:hover,#qaFabBtn:focus{background:#0b4a86;outline:2px solid #fff;outline-offset:2px}',
      '#qaFabPanel{position:fixed;bottom:5rem;inset-inline-start:1rem;z-index:1080;width:min(24rem,calc(100vw - 1.25rem));',
      'max-height:min(72vh,32rem);background:#fff;border:1px solid #d7dee8;border-radius:.85rem;',
      'box-shadow:0 14px 36px rgba(15,39,68,.22);display:none;flex-direction:column;overflow:hidden;font-size:.9rem}',
      '#qaFabPanel.open{display:flex}',
      '#qaFabHead{padding:.7rem .85rem;background:#f1f5f9;border-bottom:1px solid #e2e8f0;',
      'display:flex;justify-content:space-between;gap:.5rem;align-items:center;color:#0f2744}',
      '#qaFabBody{padding:.8rem;overflow:auto;min-height:9rem;white-space:pre-wrap;background:#f8fafc;color:#1a1a1a;line-height:1.45}',
      '#qaFabQuick{padding:.35rem .65rem 0;display:flex;flex-wrap:wrap;gap:.35rem;background:#fff}',
      '#qaFabFoot{padding:.65rem;border-top:1px solid #e2e8f0;display:grid;gap:.45rem;background:#fff}',
      '#qaFabFoot textarea{width:100%;min-height:3.4rem;resize:vertical}',
      '#qaFabLinks{padding:0 .65rem .65rem;display:flex;flex-wrap:wrap;gap:.35rem}',
      '@media (max-width:767.98px){',
      '#qaFabBtn{bottom:1rem;inset-inline-start:auto;inset-inline-end:1rem;width:3.5rem;height:3.5rem}',
      '#qaFabPanel{inset-inline:0.5rem;bottom:5.1rem;width:auto;max-width:none}',
      '}'
    ].join('');
    document.head.appendChild(css);

    function csrfHeaders() {
      var h = { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' };
      var token = (window.__CSRF_TOKEN__
        || (document.querySelector('meta[name="csrf-token"]') || {}).content
        || '').trim();
      if (token) {
        h['X-CSRFToken'] = token;
        h['X-CSRF-Token'] = token;
      }
      return h;
    }

    var btn = document.createElement('button');
    btn.id = 'qaFabBtn';
    btn.type = 'button';
    btn.title = 'المساعد الذكي';
    btn.setAttribute('aria-label', 'فتح المساعد الذكي');
    btn.setAttribute('aria-expanded', 'false');
    btn.innerHTML = '<i class="fa-solid fa-robot" aria-hidden="true"></i>';
    document.body.appendChild(btn);

    var panel = document.createElement('div');
    panel.id = 'qaFabPanel';
    panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-label', 'المساعد الذكي');
    panel.innerHTML = [
      '<div id="qaFabHead"><strong>المساعد الذكي</strong>',
      '<div class="d-flex gap-1">',
      '<a class="btn btn-sm btn-outline-primary" href="/academic_quality/assistant">صفحة كاملة</a>',
      '<button type="button" class="btn btn-sm btn-outline-secondary" id="qaFabClose">إغلاق</button>',
      '</div></div>',
      '<div id="qaFabBody">اسأل عن دور هذه الصفحة، عملها، كيف تستخدمها، أو المشاكل الشائعة…</div>',
      '<div id="qaFabQuick">',
      '<button type="button" class="btn btn-sm btn-primary" id="qaFabAboutPage">عن هذه الصفحة</button>',
      '<button type="button" class="btn btn-sm btn-outline-secondary" id="qaFabHowUse">كيف أستخدمها؟</button>',
      '<button type="button" class="btn btn-sm btn-outline-secondary" id="qaFabProblems">مشاكل وحلول</button>',
      '</div>',
      '<div id="qaFabLinks"></div>',
      '<div id="qaFabFoot">',
      '<select id="qaFabChannel" class="form-select form-select-sm" aria-label="نوع المساعدة">',
      '<option value="system_help" selected>مساعدة الصفحة/المنظومة</option>',
      '<option value="discuss">دردشة جودة</option>',
      '<option value="proofread">مدقق صياغة</option>',
      '<option value="proactive_alerts">تنبيهات الفصل</option>',
      '</select>',
      '<textarea id="qaFabNotes" class="form-control form-control-sm" placeholder="أو اكتب سؤالك…"></textarea>',
      '<button type="button" class="btn btn-primary btn-sm" id="qaFabSend">إرسال</button>',
      '</div>'
    ].join('');
    document.body.appendChild(panel);

    function setOpen(v) {
      panel.classList.toggle('open', !!v);
      btn.setAttribute('aria-expanded', v ? 'true' : 'false');
    }
    btn.addEventListener('click', function () { setOpen(!panel.classList.contains('open')); });
    panel.querySelector('#qaFabClose').addEventListener('click', function () { setOpen(false); });

    var history = [];

    async function sendWithNotes(notes, intentForce) {
      var notesVal = (notes || '').trim();
      var intent = intentForce || panel.querySelector('#qaFabChannel').value || 'system_help';
      if (!notesVal && intent !== 'proactive_alerts') {
        panel.querySelector('#qaFabBody').textContent = 'اكتب سؤالاً أولاً أو اضغط «عن هذه الصفحة».';
        return;
      }
      panel.querySelector('#qaFabBody').textContent = 'جاري التحليل…';
      panel.querySelector('#qaFabLinks').innerHTML = '';
      var sendBtn = panel.querySelector('#qaFabSend');
      sendBtn.disabled = true;
      try {
        var r = await fetch('/academic_quality/api/assistant/run', {
          method: 'POST',
          credentials: 'include',
          headers: csrfHeaders(),
          body: JSON.stringify({
            intent: intent,
            notes: notesVal,
            history: history.slice(-5),
            channel: 'fab',
            page_path: path
          })
        });
        var j = await r.json();
        if (!r.ok) {
          panel.querySelector('#qaFabBody').textContent = j.message || 'تعذّر الرد';
          return;
        }
        var lines = [];
        if (j.message_ar) lines.push(j.message_ar);
        if (j.knowledge_tag) lines.push('[' + j.knowledge_tag + ']');
        (j.bullets || []).forEach(function (b) { lines.push(String(b)); });
        if (j.llm_enrichment_ar) {
          lines.push('');
          lines.push('LLM اختياري:');
          lines.push(j.llm_enrichment_ar);
        }
        panel.querySelector('#qaFabBody').textContent = lines.join('\n') || 'لا محتوى في الرد.';
        var box = panel.querySelector('#qaFabLinks');
        (j.links || []).forEach(function (l) {
          var a = document.createElement('a');
          a.className = 'btn btn-outline-secondary btn-sm';
          a.href = l.href;
          a.textContent = l.label_ar || l.href;
          box.appendChild(a);
        });
        if (j.page_guide_key && window.PageGuide && typeof window.PageGuide.openKey === 'function') {
          try { window.PageGuide.openKey(j.page_guide_key); } catch (e) {}
        }
        if (notesVal) history.push({ role: 'user', text: notesVal });
        history.push({ role: 'assistant', text: lines.join('\n').slice(0, 1800) });
        panel.querySelector('#qaFabNotes').value = '';
      } catch (e) {
        panel.querySelector('#qaFabBody').textContent = 'خطأ اتصال';
      } finally {
        sendBtn.disabled = false;
      }
    }

    function send() {
      var notes = (panel.querySelector('#qaFabNotes').value || '').trim();
      sendWithNotes(notes);
    }

    panel.querySelector('#qaFabSend').addEventListener('click', send);
    panel.querySelector('#qaFabAboutPage').addEventListener('click', function () {
      panel.querySelector('#qaFabChannel').value = 'system_help';
      sendWithNotes('ما دور هذه الصفحة وما عملها وكيف تعمل؟', 'system_help');
    });
    panel.querySelector('#qaFabHowUse').addEventListener('click', function () {
      panel.querySelector('#qaFabChannel').value = 'system_help';
      sendWithNotes('كيف أستخدم هذه الصفحة خطوة بخطوة؟', 'system_help');
    });
    panel.querySelector('#qaFabProblems').addEventListener('click', function () {
      panel.querySelector('#qaFabChannel').value = 'system_help';
      sendWithNotes('ما المشاكل الشائعة في هذه الصفحة وكيف أحلها؟', 'system_help');
    });
    panel.querySelector('#qaFabNotes').addEventListener('keydown', function (e) {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        send();
      }
    });
  } catch (e) {
    /* لا تعطل الصفحة */
  }
})();
