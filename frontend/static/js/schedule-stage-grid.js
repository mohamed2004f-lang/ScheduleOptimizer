/**
 * راسمات الجدول الجديدة:
 * - أسبوع شخصي: يوم | وقت | مقرر | أستاذ | قاعة (ما لديه فقط)
 * - مصفوفة أقسام علمية: يوم | وقت | 3 أعمدة تعبئة × (مقرر|أستاذ|قاعة)
 *   التوزيع: عمود مفضّل حسب المرحلة + RR داخل اليوم لنفس المرحلة + تفريغ الصف
 */
(function (global) {
  'use strict';

  const PACK_COLUMN_LABEL = 'مقررات دراسية';
  const BUCKETS = [
    { id: 'pack_1', label: PACK_COLUMN_LABEL },
    { id: 'pack_2', label: PACK_COLUMN_LABEL },
    { id: 'pack_3', label: PACK_COLUMN_LABEL },
  ];

  function esc(s) {
    return String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function escAttr(s) {
    return String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/"/g, '&quot;');
  }

  function daysList() {
    return global.SCHEDULE_DAYS || ['السبت', 'الأحد', 'الإثنين', 'الثلاثاء', 'الأربعاء', 'الخميس'];
  }

  function parseStartMinutes(timeStr) {
    const m = String(timeStr || '').trim().match(/(\d{1,2}):(\d{2})/);
    if (!m) return 0;
    return parseInt(m[1], 10) * 60 + parseInt(m[2], 10);
  }

  function sortTimes(times) {
    return Array.from(times).filter(Boolean).sort((a, b) => parseStartMinutes(a) - parseStartMinutes(b));
  }

  function canonicalDay(day) {
    if (typeof global.canonicalScheduleDayForGrid === 'function') {
      return global.canonicalScheduleDayForGrid(day);
    }
    return String(day || '').trim();
  }

  function inferLevelFromCourseCodeLocal(courseCode) {
    const code = String(courseCode || '').trim().toUpperCase();
    if (!code) return 0;
    if (typeof global.inferLevelFromCourseCode === 'function') {
      return Number(global.inferLevelFromCourseCode(code) || 0) || 0;
    }
    const m = code.match(/\d+/);
    if (!m) return 0;
    return parseInt(String(m[0])[0], 10) || 0;
  }

  function manualPackPreferIndex(row, columnCount) {
    const n = Math.max(1, Number(columnCount) || 3);
    const keys = ['pack_display_column', 'display_column', 'tg_display_column'];
    for (let i = 0; i < keys.length; i++) {
      const raw = row && row[keys[i]];
      if (raw === null || raw === undefined || raw === '') continue;
      const idx = Number(raw);
      if (Number.isFinite(idx) && idx >= 1 && idx <= n) return Math.floor(idx);
    }
    return null;
  }

  function stagePackPreferIndex(row) {
    const manual = manualPackPreferIndex(row, 3);
    if (manual != null) return manual;
    if (row && row.is_college_general) return 1;
    const level = inferLevelFromCourseCodeLocal((row && row.course_code) || '');
    if (level <= 1) return 1;
    if (level <= 3) return 2;
    return 3;
  }

  function coursePackSortKey(row) {
    const manual = manualPackPreferIndex(row, 3) != null ? 0 : 1;
    const prefer = stagePackPreferIndex(row);
    const isGen = row && row.is_college_general ? 0 : 1;
    const code = String((row && row.course_code) || '').trim().toUpperCase();
    const m = code.match(/\d+/);
    const num = m ? parseInt(m[0], 10) : 1e9;
    const name = String((row && row.course_name) || '').trim().toLowerCase();
    return [manual, prefer, isGen, num, code, name];
  }

  function comparePackSortKeys(a, b) {
    const ka = coursePackSortKey(a);
    const kb = coursePackSortKey(b);
    for (let i = 0; i < ka.length; i++) {
      if (ka[i] < kb[i]) return -1;
      if (ka[i] > kb[i]) return 1;
    }
    return 0;
  }

  function coursePackIdentity(row) {
    const code = String((row && row.course_code) || '').trim().toUpperCase();
    const name = String((row && row.course_name) || '').trim().toLowerCase();
    const group = String(
      (row && (row.group_code || row.group_code_label || row.teaching_group_id)) || ''
    ).trim().toUpperCase();
    if (code || name) return `${code}|${name}|${group}`;
    const sid = (row && (row.section_id || row.id)) || '';
    return `sid:${sid}`;
  }

  function stickyPackLookupKey(day, row) {
    const d = canonicalDay(day || (row && row.day) || '');
    return `${d}|${coursePackIdentity(row)}`;
  }

  /**
   * تثبيت عمود لكل مقرر داخل اليوم: بداية من عمود المرحلة + RR لنفس المرحلة.
   * المفتاح: يوم|هوية → pack_N
   */
  function buildStickyPackMap(rows, columnCount) {
    const n = Math.max(1, Number(columnCount) || 3);
    const byDay = {};
    (Array.isArray(rows) ? rows : []).forEach((row) => {
      const day = canonicalDay((row && row.day) || '');
      if (!day) return;
      if (!byDay[day]) byDay[day] = [];
      byDay[day].push(row);
    });
    const out = {};
    Object.keys(byDay).forEach((day) => {
      const reps = {};
      byDay[day].forEach((row) => {
        const kid = coursePackIdentity(row);
        if (!reps[kid]) reps[kid] = row;
      });
      const autoKids = [];
      Object.keys(reps)
        .sort((a, b) => comparePackSortKeys(reps[a], reps[b]))
        .forEach((kid) => {
          const manual = manualPackPreferIndex(reps[kid], n);
          if (manual != null) {
            out[`${day}|${kid}`] = `pack_${manual}`;
          } else {
            autoKids.push(kid);
          }
        });
      const byRank = { 1: [], 2: [], 3: [] };
      autoKids.forEach((kid) => {
        const rank = stagePackPreferIndex(reps[kid]);
        if (!byRank[rank]) byRank[rank] = [];
        byRank[rank].push(kid);
      });
      Object.keys(byRank).forEach((rankKey) => {
        const rank = Number(rankKey) || 1;
        const kids = byRank[rank] || [];
        const start = ((rank - 1) % n) + 1;
        kids.forEach((kid, i) => {
          const col = ((start - 1 + i) % n) + 1;
          out[`${day}|${kid}`] = `pack_${col}`;
        });
      });
    });
    return out;
  }

  /**
   * توزيع مقررات نفس الفترة: مفضّل sticky/مرحلة → تفريغ دائري → تكديس عند الامتلاء.
   * @returns {{ pack_1: Array, pack_2: Array, pack_3: Array }}
   */
  function assignPackDisplayColumns(courses, stickyMap, day) {
    const n = 3;
    const cols = { pack_1: [], pack_2: [], pack_3: [] };
    const sticky = stickyMap && typeof stickyMap === 'object' ? stickyMap : null;
    const ordered = (Array.isArray(courses) ? courses.slice() : []).sort(comparePackSortKeys);

    function preferIndex(row) {
      if (sticky) {
        const key = stickyPackLookupKey(day, row);
        const pref = sticky[key] || sticky[coursePackIdentity(row)];
        if (typeof pref === 'string' && pref.indexOf('pack_') === 0) {
          const idx = parseInt(pref.split('_')[1], 10);
          if (idx >= 1 && idx <= n) return idx;
        }
      }
      return stagePackPreferIndex(row);
    }

    ordered.forEach((row) => {
      const prefer = preferIndex(row);
      let placed = false;
      for (let offset = 0; offset < n; offset++) {
        const idx = ((prefer - 1 + offset) % n) + 1;
        const cid = `pack_${idx}`;
        if (!cols[cid].length) {
          cols[cid].push(row);
          placed = true;
          break;
        }
      }
      if (placed) return;
      let best = 1;
      for (let i = 2; i <= n; i++) {
        const len = cols[`pack_${i}`].length;
        const bestLen = cols[`pack_${best}`].length;
        const dist = (i - prefer + n) % n;
        const bestDist = (best - prefer + n) % n;
        if (len < bestLen || (len === bestLen && (dist < bestDist || (dist === bestDist && i < best)))) {
          best = i;
        }
      }
      cols[`pack_${best}`].push(row);
    });
    return cols;
  }

  /**
   * أوقات لكل يوم: من byDay إن وُجدت، وإلا من الصفوف فقط (لا تفرض كل أوقات الأسبوع).
   * @param {Array} rows
   * @param {Record<string, string[]>} byDay
   */
  function timesByDayFromRows(rows, byDay) {
    const map = {};
    daysList().forEach((d) => { map[d] = new Set(); });
    const bd = byDay && typeof byDay === 'object' ? byDay : {};
    Object.keys(bd).forEach((d) => {
      const cd = canonicalDay(d);
      if (!map[cd]) map[cd] = new Set();
      (bd[d] || []).forEach((t) => { if (t) map[cd].add(String(t).trim()); });
    });
    (rows || []).forEach((r) => {
      const d = canonicalDay(r && r.day);
      const t = String((r && r.time) || '').trim();
      if (!d || !t) return;
      if (!map[d]) map[d] = new Set();
      map[d].add(t);
    });
    const out = {};
    Object.keys(map).forEach((d) => {
      out[d] = sortTimes(map[d]);
    });
    return out;
  }

  function courseLabel(row) {
    const code = String((row && row.course_code) || '').trim();
    const nameOnly = courseDisplayName(row);
    if (code && nameOnly && nameOnly !== code) return `${code} — ${nameOnly}`;
    return nameOnly || code || '—';
  }

  /**
   * نص الخلية: اسم المقرر فقط.
   * كثير من صفوف الجدول تخزّن الاسم بصيغة «ME 204 — الاسم» فيزيل البادئة هنا.
   */
  function courseDisplayName(row) {
    let name = String((row && row.course_name) || '').trim();
    const code = String((row && row.course_code) || '').trim();
    if (code && name.toLowerCase().startsWith(code.toLowerCase())) {
      name = name.slice(code.length).replace(/^[\s\-—–:/|]+/u, '').trim();
    }
    // نمط شائع حتى بدون course_code: ME 204 — … أو GS201: …
    name = name.replace(/^[A-Za-z]{1,6}\s*-?\s*\d{2,4}[A-Za-z]?\s*[\-—–:/|]+\s*/u, '').trim();
    if (code && name.toLowerCase() === code.toLowerCase()) {
      name = '';
    }
    return name || '—';
  }

  /** رمز مجموعة التدريس (A/B…) أو '' للمجموعة الموحّدة. */
  function rowGroupCode(row) {
    const raw = String((row && (row.group_code || row.tg_group_code)) || '').trim();
    if (raw && raw !== '—' && raw !== '-' && raw.toLowerCase() !== 'all') {
      return raw.toUpperCase();
    }
    const gcl = String((row && row.group_code_label) || '').trim();
    if (gcl && gcl !== 'الكل' && gcl !== '—') return gcl.toUpperCase();
    const lbl = String((row && row.teaching_group_label) || '').trim();
    const m = lbl.match(/مجموعة\s+([A-Za-z0-9\u0600-\u06FF]+)/u);
    if (m && m[1] && m[1] !== 'الكل') return String(m[1]).toUpperCase();
    return '';
  }

  function isSplitGroupCode(code) {
    const c = String(code || '').trim();
    return !!c && c !== '—' && c !== '-' && c !== 'الكل';
  }

  function groupBadgeHtml(row, opts) {
    opts = opts || {};
    if (opts.hideGroupBadge) return '';
    const code = rowGroupCode(row);
    if (!isSplitGroupCode(code)) return '';
    return (
      `<span class="slot-group-badge" title="مجموعة ${escAttr(code)}">${esc(code)}</span>`
    );
  }

  /** حرف المجموعة → مسار 1 أو 2 (A→1، B→2، C→1…). */
  function earlyLaneFromGroupCode(code) {
    const c = String(code || '').trim().toUpperCase();
    const m = c.match(/^([A-Z])/);
    if (!m) return null;
    const idx = m[1].charCodeAt(0) - 64;
    if (idx < 1 || idx > 26) return null;
    return ((idx - 1) % 2) + 1;
  }

  /**
   * توزيع مقررات الكتلة الأولى على مسارين حسب الأقل ازدحاماً.
   * مجموعات A/B تُثبَّت على المسار حسب الحرف؛ الباقي يذهب للمسار الأقل عدداً.
   */
  function balanceEarlyStageLanes(courses) {
    const list = Array.isArray(courses) ? courses.slice() : [];
    const lanes = { 1: [], 2: [] };
    const rest = [];
    list.forEach((row) => {
      const hint = earlyLaneFromGroupCode(rowGroupCode(row));
      if (hint === 1 || hint === 2) lanes[hint].push(row);
      else rest.push(row);
    });
    rest.forEach((row) => {
      const lane = lanes[1].length <= lanes[2].length ? 1 : 2;
      lanes[lane].push(row);
    });
    return lanes;
  }

  function instructorCellHtml(row, opts) {
    opts = opts || {};
    // شارة المجموعة تُعرض ملاصقة لاسم المقرر — لا تُكرَّر عند الأستاذ
    const instOpts = Object.assign({}, opts, { hideGroupBadge: true });
    const primaryInst = String(row.instructor_primary || row.instructor || '').trim();
    const asstList = Array.isArray(row.assistant_names)
      ? row.assistant_names.map((n) => String(n || '').trim()).filter(Boolean)
      : [];
    // إن لم تُرسل القائمة: استخرج من instructor_display بعد «+ مساعد:»
    let assistants = asstList;
    if (!assistants.length) {
      const full = String(row.instructor_display || '').trim();
      const m = full.match(/\+\s*مساعد\s*:\s*(.+)$/);
      if (m && m[1]) {
        assistants = m[1].split(/\s*,\s*/).map((s) => s.trim()).filter(Boolean);
      }
    }
    const fullInst = String(row.instructor_display || primaryInst).trim();
    const gCode = rowGroupCode(row);
    const tipParts = [fullInst || primaryInst];
    if (isSplitGroupCode(gCode)) tipParts.push('مجموعة ' + gCode);
    const instTip = escAttr(tipParts.filter(Boolean).join(' — '));
    if (!primaryInst && !assistants.length) {
      return `<span class="slot-text slot-text--empty" title="">—</span>`;
    }
    const showAsstLine = instOpts.showAssistantLine !== false;
    const primaryHtml =
      `<span class="slot-text${primaryInst ? '' : ' slot-text--empty'}">${esc(primaryInst || '—')}</span>`;
    if (!showAsstLine || !assistants.length) {
      return `<span title="${instTip}">${primaryHtml}</span>`;
    }
    const asstLine = assistants.join('، ');
    return (
      `<span class="slot-inst-stack" title="${instTip}">` +
      `<span class="slot-inst-primary">${primaryHtml}</span>` +
      `<span class="slot-inst-asst">مساعد: ${esc(asstLine)}</span>` +
      `</span>`
    );
  }

  function courseTitleTip(row) {
    const primaryInst = String(row.instructor_primary || row.instructor || '').trim();
    const fullInst = String(row.instructor_display || primaryInst).trim();
    const gCode = rowGroupCode(row);
    return escAttr(
      [
        courseLabel(row),
        isSplitGroupCode(gCode) && ('مجموعة ' + gCode),
        row.room && ('قاعة: ' + row.room),
        fullInst && ('أستاذ: ' + fullInst),
      ]
        .filter(Boolean)
        .join(' — ')
    );
  }

  /** خلية المقرر فقط — نص عادي + شارة مجموعة (بلا تظليل ملون). */
  function renderCourseOnlyCell(row, opts) {
    opts = opts || {};
    const showManage = !!opts.showSlotManage;
    const titleTip = courseTitleTip(row);
    const badge = String(row.stage_badge || '').trim();
    const badgeHtml = badge
      ? `<span class="stage-badge stage-badge--${escAttr(badge === 'عام' ? 'general' : badge === 'قسم 2' ? 'y2' : 'other')}" aria-hidden="true"></span>`
      : '';
    const isOverlay = !!(row.is_overlay_general || (row.is_college_general && row.overlay_source));
    const groupBadge = groupBadgeHtml(row, opts);
    const display = esc(courseDisplayName(row));
    const titled =
      `<span class="slot-course-with-group">` +
      `<span class="slot-course-name">${display}</span>` +
      groupBadge +
      `</span>`;
    let courseCell;
    if (showManage && row.section_id && !row.is_college_general && !isOverlay) {
      courseCell =
        `<button type="button" class="course-btn course-btn--plain" data-section-id="${escAttr(row.section_id)}" title="${titleTip}">${titled}</button>${badgeHtml}`;
    } else if (showManage && (row.is_college_general || isOverlay)) {
      courseCell =
        `<span class="course-plain-label" title="${titleTip}">${titled}</span>${badgeHtml}`;
    } else {
      courseCell =
        `<span class="course-plain-label" title="${titleTip}">${titled}</span>${badgeHtml}`;
    }
    return `<div class="stage-col-item stage-col-item--course">${courseCell}</div>`;
  }

  /**
   * ثلاث خلايا جدول حقيقية (مقرر|أستاذ|قاعة) بحدود عمودية كاملة.
   * عدة مقررات في نفس التوقيت تُكدَّس داخل كل عمود بنفس الترتيب.
   */
  function renderBucketThreeTds(courses, day, time, bucketId, opts) {
    opts = opts || {};
    const list = Array.isArray(courses) ? courses : [];
    const base =
      `data-slot-day="${escAttr(day)}" data-slot-time="${escAttr(time)}" ` +
      `data-stage-bucket="${escAttr(bucketId)}"`;
    if (!list.length) {
      const empty = opts.showSlotManage
        ? '<span class="slot-placeholder">—</span>'
        : '';
      return (
        `<td class="stage-col stage-col--course time-slot-cell" ${base}>${empty}</td>` +
        `<td class="stage-col stage-col--inst time-slot-cell" ${base}>${empty}</td>` +
        `<td class="stage-col stage-col--room time-slot-cell" ${base}>${empty}</td>`
      );
    }
    let courseHtml = '';
    let instHtml = '';
    let roomHtml = '';
    list.forEach((row, i) => {
      const sep = i > 0 ? '<div class="stage-col-sep" aria-hidden="true"></div>' : '';
      courseHtml += sep + renderCourseOnlyCell(row, opts);
      instHtml += sep + `<div class="stage-col-item">${instructorCellHtml(row, opts)}</div>`;
      const room = String(row.room || '').trim();
      roomHtml +=
        sep +
        `<div class="stage-col-item"><span class="slot-text${room ? '' : ' slot-text--empty'}">${esc(room || '—')}</span></div>`;
    });
    return (
      `<td class="stage-col stage-col--course time-slot-cell" ${base}>${courseHtml}</td>` +
      `<td class="stage-col stage-col--inst time-slot-cell" ${base}>${instHtml}</td>` +
      `<td class="stage-col stage-col--room time-slot-cell" ${base}>${roomHtml}</td>`
    );
  }

  /**
   * خلية واحدة لكل مسار تعبئة (طباعة صفحة واحدة): مقرر + أستاذ + قاعة بشكل مضغوط.
   * يقلّل الأعمدة من 9 إلى 3 وارتفاع الصف مقارنة بالتكديس الثلاثي الكامل.
   */
  function renderOnePageSlot(row, opts) {
    opts = opts || {};
    const showAsst = !!opts.showAssistantLine;
    const primaryInst = String(
      row.instructor_primary || row.instructor || ''
    ).trim();
    const asst = showAsst
      ? String(row.instructor_assistant || row.assistant || '').trim()
      : '';
    const room = String(row.room || '').trim();
    const groupBadge = groupBadgeHtml(row, opts);
    const course =
      `<span class="onepage-course">` +
      `<span class="slot-course-name">${esc(courseDisplayName(row))}</span>` +
      groupBadge +
      `</span>`;
    let meta = esc(primaryInst || '—');
    if (asst) meta += ` + ${esc(asst)}`;
    if (room) meta += ` · ${esc(room)}`;
    else meta += ' · —';
    return (
      `<div class="onepage-slot">` +
      course +
      `<div class="onepage-meta">${meta}</div>` +
      `</div>`
    );
  }

  function renderBucketOneTd(courses, day, time, bucketId, opts) {
    opts = opts || {};
    const list = Array.isArray(courses) ? courses : [];
    const base =
      `data-slot-day="${escAttr(day)}" data-slot-time="${escAttr(time)}" ` +
      `data-stage-bucket="${escAttr(bucketId)}"`;
    if (!list.length) {
      const empty = opts.showSlotManage
        ? '<span class="slot-placeholder">—</span>'
        : '';
      return `<td class="stage-col stage-col--pack time-slot-cell" ${base}>${empty}</td>`;
    }
    let html = '';
    list.forEach((row, i) => {
      if (i > 0) html += '<div class="stage-col-sep" aria-hidden="true"></div>';
      html += renderOnePageSlot(row, opts);
    });
    return `<td class="stage-col stage-col--pack time-slot-cell" ${base}>${html}</td>`;
  }

  function renderCourseTriple(row, opts) {
    opts = opts || {};
    const showManage = !!opts.showSlotManage;
    const stacked = !!opts.stacked;
    const plain = opts.plainCourses !== false;
    const color = !plain && typeof opts.getCourseColor === 'function'
      ? opts.getCourseColor(row.course_name)
      : '';
    const primaryInst = String(
      row.instructor_primary || row.instructor || ''
    ).trim();
    const fullInst = String(
      row.instructor_display || primaryInst
    ).trim();
    const titleTip = courseTitleTip(row);
    const badge = String(row.stage_badge || '').trim();
    const badgeHtml = badge
      ? `<span class="stage-badge stage-badge--${escAttr(badge === 'عام' ? 'general' : badge === 'قسم 2' ? 'y2' : 'other')}" aria-hidden="true"></span>`
      : '';
    const isOverlay = !!(row.is_overlay_general || (row.is_college_general && row.overlay_source));
    const groupBadge = groupBadgeHtml(row, opts);
    const display = esc(courseDisplayName(row));
    const titled =
      `<span class="slot-course-with-group">` +
      `<span class="slot-course-name">${display}</span>` +
      groupBadge +
      `</span>`;
    let courseCell;
    if (plain) {
      if (showManage && row.section_id && !row.is_college_general && !isOverlay) {
        courseCell =
          `<button type="button" class="course-btn course-btn--plain" data-section-id="${escAttr(row.section_id)}" title="${titleTip}">${titled}</button>${badgeHtml}`;
      } else {
        courseCell = `<span class="course-plain-label" title="${titleTip}">${titled}</span>${badgeHtml}`;
      }
    } else if (showManage && row.section_id && !row.is_college_general && !isOverlay) {
      courseCell =
        `<button type="button" class="course-btn course-btn--col" style="background:${color};" data-section-id="${escAttr(row.section_id)}" title="${titleTip}">${titled}</button>${badgeHtml}`;
    } else if (showManage && (row.is_college_general || isOverlay)) {
      courseCell =
        `<span class="course-label-readonly" style="background:${color};" title="${titleTip}">${titled}</span>${badgeHtml}` +
        `<span class="stage-readonly-hint" title="مقرر اتجاه عام — للتنسيق مع رئيس الاتجاه العام">🔒</span>`;
    } else {
      courseCell =
        `<span class="course-pub-label course-pub-label--filled" style="background:${color};" title="${titleTip}">${titled}</span>${badgeHtml}`;
    }
    const room = String(row.room || '').trim();
    const stackClass = stacked ? ' slot-course-record--stacked' : '';
    const overlayClass = !plain && isOverlay ? ' slot-course-record--overlay-general' : '';
    return (
      `<div class="slot-course-record${stackClass}${overlayClass}">` +
      `<div class="slot-cell slot-cell--course">${courseCell}</div>` +
      `<div class="slot-cell slot-cell--inst">${instructorCellHtml(row, opts)}</div>` +
      `<div class="slot-cell slot-cell--room"><span class="slot-text${room ? '' : ' slot-text--empty'}">${esc(room || '—')}</span></div>` +
      `</div>`
    );
  }

  function renderEarlyBucketLanes(courses, opts) {
    const lanes = balanceEarlyStageLanes(courses);
    let html = '<div class="stage-early-lanes">';
    [1, 2].forEach((lane) => {
      html += `<div class="stage-early-lane" data-early-lane="${lane}"><div class="slot-aligned-rows">`;
      const list = lanes[lane] || [];
      html += list.length ? renderAlignedSlotCourses(list, opts) : emptyTriple(opts);
      html += '</div></div>';
    });
    html += '</div>';
    return html;
  }

  /** تكديس رأسي داخل خلية العمود (أعمدة العرض تتكفّل بالتوازي). */
  function renderAlignedSlotCourses(courses, opts) {
    opts = opts || {};
    const list = Array.isArray(courses) ? courses : [];
    if (!list.length) return emptyTriple(opts);
    let html = '';
    list.forEach((c, cidx) => {
      if (cidx > 0) html += '<div class="slot-record-fullsep"></div>';
      html += renderCourseTriple(c, opts);
    });
    return html;
  }

  function normalizeDisplayTracks(opts) {
    const raw = (opts && (opts.displayTracks || opts.display_tracks)) || [];
    if (!Array.isArray(raw) || !raw.length) return [];
    return raw
      .map((t, i) => {
        const index = Number(t && (t.index != null ? t.index : t.track_index));
        const idx = Number.isFinite(index) && index >= 1 ? Math.floor(index) : i + 1;
        const label = String((t && t.label) || `مجموعة ${idx}`).trim() || `مجموعة ${idx}`;
        return { index: idx, label };
      })
      .filter((t) => t.index >= 1)
      .sort((a, b) => a.index - b.index);
  }

  function rowDisplayColumn(row, tracksN) {
    const n = Number(row && row.display_column);
    if (!Number.isFinite(n) || n < 1) return 1;
    const max = Math.max(1, intOr(tracksN, 1));
    return Math.min(Math.floor(n), max);
  }

  function intOr(v, d) {
    const n = Number(v);
    return Number.isFinite(n) ? n : d;
  }

  function emptyTriple(opts) {
    opts = opts || {};
    // في وضع القراءة: خلية فارغة هادئة بدون شرطات مزعجة
    if (!opts.showSlotManage) {
      return `<div class="slot-course-record slot-course-record--empty slot-course-record--blank" aria-hidden="true"></div>`;
    }
    return (
      `<div class="slot-course-record slot-course-record--empty">` +
      `<div class="slot-cell slot-cell--course"><span class="slot-placeholder">—</span></div>` +
      `<div class="slot-cell slot-cell--inst"><span class="slot-placeholder">—</span></div>` +
      `<div class="slot-cell slot-cell--room"><span class="slot-placeholder">—</span></div>` +
      `</div>`
    );
  }

  function timeCellHtml(day, time, opts) {
    opts = opts || {};
    let html = `<td class="time-slot-time" data-slot-day="${escAttr(day)}" data-slot-time="${escAttr(time)}">`;
    html += `<div class="time-slot-time-stack">`;
    html += `<div class="time-slot-time-label">${esc(time)}</div>`;
    html += `<div class="slot-conflict-actions slot-conflict-actions--inline" data-conflict-day="${escAttr(day)}" data-conflict-time="${escAttr(time)}"></div>`;
    if (opts.showSlotManage) {
      html += `<button type="button" class="manage-courses-btn manage-courses-btn--time" data-manage-day="${escAttr(day)}" data-manage-time="${escAttr(time)}" title="إدارة مقررات هذا التوقيت">إدارة</button>`;
    }
    html += `</div></td>`;
    return html;
  }

  /**
   * خلية اليوم.
   * - المحرر (شاشة): صف لكل وقت بدون rowspan لتفادي تعارض sticky.
   * - الطباعة/المعاينة (printMode): rowspan يدمج اسم اليوم مرة واحدة لكل أوقاته.
   * @param {'start'|'cont'} role
   * @param {number} [rowSpan]
   */
  function dayHeaderCellHtml(day, opts, role, rowSpan) {
    opts = opts || {};
    const r = role === 'cont' ? 'cont' : 'start';
    if (r === 'cont') {
      return `<th class="day-header day-header--cont" data-day="${escAttr(day)}"><span class="visually-hidden">${esc(day)}</span></th>`;
    }
    let inner = `<div class="day-header-name">${esc(day)}</div>`;
    if (opts.showDayPeriodEdit) {
      inner += `<button type="button" class="btn btn-outline-primary btn-sm btn-edit-day-periods" data-day="${escAttr(day)}" title="تعديل فترات هذا اليوم">فترات</button>`;
    }
    const spanN = Math.max(1, Number(rowSpan) || 1);
    const rs = spanN > 1 ? ` rowspan="${spanN}"` : '';
    const mergeClass = spanN > 1 ? ' day-header--merged' : '';
    return `<th class="day-header day-header--start${mergeClass}" data-day="${escAttr(day)}"${rs}><div class="day-header-inner">${inner}</div></th>`;
  }

  function dayCellForRow(day, opts, idx, timesLen) {
    const merge = !!(opts && (opts.printMode || opts.mergeDayHeader));
    if (merge) {
      return idx === 0 ? dayHeaderCellHtml(day, opts, 'start', timesLen) : '';
    }
    return dayHeaderCellHtml(day, opts, idx === 0 ? 'start' : 'cont');
  }

  function buildPersonalWeeklyTimetableHtml(scheduleRows, opts) {
    opts = opts || {};
    const tracks = normalizeDisplayTracks(opts);
    if (opts.useDisplayTracks && tracks.length >= 1) {
      return buildDisplayTracksTimetableHtml(scheduleRows, Object.assign({}, opts, { displayTracks: tracks }));
    }
    const cleanClass = opts.showSlotManage ? '' : ' timetable--clean';
    const compactClass = opts.compact ? ' is-compact' : '';
    const rows = (scheduleRows || []).filter(
      (r) => r && String(r.day || '').trim() && String(r.time || '').trim()
    );
    const byDayTimes = timesByDayFromRows(rows, opts.byDay || {});
    const unionFallback = sortTimes(opts.unionSlots || []);
    if (opts.fillEmptyDays) {
      daysList().forEach((d) => {
        if (!(byDayTimes[d] || []).length && unionFallback.length) {
          byDayTimes[d] = unionFallback.slice();
        }
      });
    }
    const hasAnyTime = daysList().some((d) => (byDayTimes[d] || []).length);
    if (!rows.length && !hasAnyTime) {
      return '<div class="alert alert-info p-2 mb-0">لا توجد حصص في الجدول لهذا العرض.</div>';
    }
    const slotsMap = {};
    rows.forEach((row) => {
      const d = canonicalDay(row.day);
      const t = String(row.time || '').trim();
      const key = `${d}|${t}`;
      if (!slotsMap[key]) slotsMap[key] = [];
      slotsMap[key].push(row);
    });

    let html =
      `<table class="timetable timetable--personal${compactClass}${cleanClass}"><thead><tr>` +
      `<th class="day-header">اليوم</th><th class="time-header">الوقت</th>` +
      `<th class="sub-time-header sub-time-header--course">المقرر</th>` +
      `<th class="sub-time-header sub-time-header--inst">الأستاذ</th>` +
      `<th class="sub-time-header sub-time-header--room">القاعة</th>` +
      `</tr></thead><tbody>`;

    daysList().forEach((day) => {
      const times = byDayTimes[day] || [];
      if (!times.length) return;
      times.forEach((time, idx) => {
        const courses = slotsMap[`${day}|${time}`] || [];
        html += `<tr class="personal-time-row${idx === 0 ? ' is-day-start' : ''}">`;
        html += dayCellForRow(day, opts, idx, times.length);
        html += timeCellHtml(day, time, opts);
        html += `<td colspan="3" class="time-slot-cell slot-slot-block" data-slot-day="${escAttr(day)}" data-slot-time="${escAttr(time)}">`;
        html += '<div class="slot-aligned-rows">';
        html += renderAlignedSlotCourses(courses, opts);
        html += '</div></td></tr>';
      });
    });
    html += '</tbody></table>';
    return html;
  }

  /**
   * جدول الاتجاه العام: يوم | وقت | N أشرطة × (مقرر|أستاذ|قاعة).
   */
  function buildDisplayTracksTimetableHtml(scheduleRows, opts) {
    opts = opts || {};
    const tracks = normalizeDisplayTracks(opts);
    const trackList = tracks.length ? tracks : [{ index: 1, label: 'المجموعة A' }, { index: 2, label: 'المجموعة B' }];
    const tracksN = trackList.length;
    const cleanClass = opts.showSlotManage ? '' : ' timetable--clean';
    const compactClass = opts.compact ? ' is-compact' : '';
    const rows = (scheduleRows || []).filter(
      (r) => r && String(r.day || '').trim() && String(r.time || '').trim()
    );
    const byDayTimes = timesByDayFromRows(rows, opts.byDay || {});
    const unionFallback = sortTimes(opts.unionSlots || []);
    if (opts.fillEmptyDays) {
      daysList().forEach((d) => {
        if (!(byDayTimes[d] || []).length && unionFallback.length) {
          byDayTimes[d] = unionFallback.slice();
        }
      });
    }
    const hasAnyTime = daysList().some((d) => (byDayTimes[d] || []).length);
    if (!rows.length && !hasAnyTime) {
      return '<div class="alert alert-info p-2 mb-0">لا توجد حصص في الجدول لهذا العرض.</div>';
    }
    const slotsMap = {};
    rows.forEach((row) => {
      const d = canonicalDay(row.day);
      const t = String(row.time || '').trim();
      if (!d || !t) return;
      const col = rowDisplayColumn(row, tracksN);
      const key = `${d}|${t}|${col}`;
      if (!slotsMap[key]) slotsMap[key] = [];
      slotsMap[key].push(row);
    });

    let html =
      `<table class="timetable timetable--personal timetable--display-tracks${compactClass}${cleanClass}"><thead>` +
      `<tr><th rowspan="2" class="day-header">اليوم</th><th rowspan="2" class="time-header">الوقت</th>`;
    trackList.forEach((tr) => {
      html += `<th colspan="3" class="display-track-header" data-display-track="${escAttr(tr.index)}">${esc(tr.label)}</th>`;
    });
    html += '</tr><tr>';
    trackList.forEach(() => {
      html +=
        '<th class="sub-time-header sub-time-header--course">المقرر</th>' +
        '<th class="sub-time-header sub-time-header--inst">الأستاذ</th>' +
        '<th class="sub-time-header sub-time-header--room">القاعة</th>';
    });
    html += '</tr></thead><tbody>';

    daysList().forEach((day) => {
      const times = byDayTimes[day] || [];
      if (!times.length) return;
      times.forEach((time, idx) => {
        html += `<tr class="personal-time-row${idx === 0 ? ' is-day-start' : ''}">`;
        html += dayCellForRow(day, opts, idx, times.length);
        html += timeCellHtml(day, time, opts);
        trackList.forEach((tr) => {
          const courses = slotsMap[`${day}|${time}|${tr.index}`] || [];
          html += `<td colspan="3" class="time-slot-cell slot-slot-block display-track-cell" data-slot-day="${escAttr(day)}" data-slot-time="${escAttr(time)}" data-display-track="${escAttr(tr.index)}">`;
          html += '<div class="slot-aligned-rows">';
          html += renderAlignedSlotCourses(courses, opts);
          html += '</div></td>';
        });
        html += '</tr>';
      });
    });
    html += '</tbody></table>';
    return html;
  }

  /**
   * مصفوفة أعمدة تعبئة للأقسام التخصصية (3× مقرر|أستاذ|قاعة).
   * صف واحد لكل (يوم، وقت). في الطباعة: rowspan لاسم اليوم مرة واحدة لكل أوقاته.
   */
  function buildStageMatrixTimetableHtml(scheduleRows, opts) {
    opts = opts || {};
    const cleanClass = opts.showSlotManage ? '' : ' timetable--clean';
    const compactClass = opts.compact ? ' is-compact' : '';
    const rows = Array.isArray(scheduleRows) ? scheduleRows : [];
    const byDayTimes = timesByDayFromRows(rows, opts.byDay || {});
    const unionFallback = sortTimes(opts.unionSlots || []);
    const slotsMap = {};
    rows.forEach((row) => {
      const d = canonicalDay(row.day);
      const t = String(row.time || '').trim();
      if (!d || !t) return;
      const key = `${d}|${t}`;
      if (!slotsMap[key]) slotsMap[key] = [];
      slotsMap[key].push(row);
    });

    const isPrint = !!opts.printMode;
    const onePageLayout = !!opts.onePageLayout;
    const stageOpts = Object.assign({}, opts, {
      stacked: !!onePageLayout,
      plainCourses: true,
    });
    const tableExtra =
      (isPrint ? ' timetable--stages-print' : ' timetable--stages-ruled') +
      (onePageLayout ? ' timetable--stages-onepage' : '');
    const stickyMap = buildStickyPackMap(rows, BUCKETS.length);

    let html =
      `<table class="timetable timetable--stages${tableExtra}${compactClass}${cleanClass}">` +
      `<colgroup>` +
      `<col class="col-day" />` +
      `<col class="col-time" />`;
    if (onePageLayout) {
      BUCKETS.forEach(() => {
        html += `<col class="col-pack" />`;
      });
    } else {
      BUCKETS.forEach(() => {
        html +=
          `<col class="col-course" />` +
          `<col class="col-inst" />` +
          `<col class="col-room" />`;
      });
    }
    html += `</colgroup><thead>`;
    if (onePageLayout) {
      html +=
        `<tr>` +
        `<th class="day-header">اليوم</th>` +
        `<th class="time-header">الوقت</th>`;
      BUCKETS.forEach((b, i) => {
        html +=
          `<th class="stage-block-header stage-block-header--unified stage-block-header--pack" data-stage-bucket="${escAttr(b.id)}">` +
          esc('عمود ' + (i + 1)) +
          `</th>`;
      });
      html += '</tr>';
    } else {
      html +=
        `<tr>` +
        `<th rowspan="2" class="day-header">اليوم</th>` +
        `<th rowspan="2" class="time-header">الوقت</th>`;
      BUCKETS.forEach((b) => {
        html +=
          `<th colspan="3" class="stage-block-header stage-block-header--unified" data-stage-bucket="${escAttr(b.id)}">` +
          esc(b.label || PACK_COLUMN_LABEL) +
          `</th>`;
      });
      html += '</tr><tr>';
      BUCKETS.forEach((b) => {
        html +=
          `<th class="sub-time-header sub-time-header--course" data-stage-bucket="${escAttr(b.id)}">المقرر</th>` +
          `<th class="sub-time-header sub-time-header--inst" data-stage-bucket="${escAttr(b.id)}">الأستاذ</th>` +
          `<th class="sub-time-header sub-time-header--room" data-stage-bucket="${escAttr(b.id)}">القاعة</th>`;
      });
      html += '</tr>';
    }
    html += '</thead><tbody>';

    function appendStageTimeRow(day, time, idx, timesLen) {
      const isStart = idx === 0;
      const isEnd = idx === timesLen - 1;
      const rowClass =
        'stage-time-row' +
        (isStart ? ' is-day-start' : '') +
        (isEnd ? ' is-day-end' : '');
      html += `<tr class="${rowClass}">`;
      html += dayCellForRow(day, stageOpts, idx, timesLen);
      html += timeCellHtml(day, time, stageOpts);
      const packed = assignPackDisplayColumns(slotsMap[`${day}|${time}`] || [], stickyMap, day);
      BUCKETS.forEach((b) => {
        if (onePageLayout) {
          html += renderBucketOneTd(packed[b.id] || [], day, time, b.id, stageOpts);
        } else {
          html += renderBucketThreeTds(packed[b.id] || [], day, time, b.id, stageOpts);
        }
      });
      html += '</tr>';
    }

    let anyRow = false;
    daysList().forEach((day) => {
      let times = byDayTimes[day] || [];
      if (!times.length && unionFallback.length && opts.fillEmptyDays) {
        times = unionFallback.slice();
      }
      if (!times.length) return;
      anyRow = true;
      times.forEach((time, idx) => appendStageTimeRow(day, time, idx, times.length));
    });

    if (!anyRow) {
      const defTimes = unionFallback.length
        ? unionFallback
        : ['09:00-11:00', '11:00-12:00', '12:00-13:00'];
      const day0 = daysList()[0];
      defTimes.forEach((time, idx) => appendStageTimeRow(day0, time, idx, defTimes.length));
    }

    html += '</tbody></table>';
    return html;
  }

  /**
   * ملء أزرار التعارض على الصف من بيانات الطلبة/الأستاذ.
   * يرسم الشارات دائماً؛ الإظهار/الإخفاء يتم عبر CSS (hide-student-conflicts).
   */
  function paintConflictActions(rootEl, studentConflicts, instructorConflicts) {
    const root = rootEl || document;
    const studentList = Array.isArray(studentConflicts) ? studentConflicts : [];
    const instList = Array.isArray(instructorConflicts) ? instructorConflicts : [];

    function parseRange(v) {
      const s = String(v || '').trim();
      if (!s) return null;
      const parts = s.split(/[-–—/]/).map((x) => x.trim()).filter(Boolean);
      const toMin = (t) => {
        const m = String(t || '').match(/^(\d{1,2}):(\d{2})/);
        if (!m) return null;
        return Number(m[1]) * 60 + Number(m[2]);
      };
      if (parts.length >= 2) {
        let a = toMin(parts[0]);
        let b = toMin(parts[1]);
        if (a == null || b == null) return null;
        if (b < a) {
          const tmp = a;
          a = b;
          b = tmp;
        }
        return { start: a, end: b };
      }
      const a = toMin(s);
      return a == null ? null : { start: a, end: a };
    }

    function overlapRange(aStart, aEnd, cellTime) {
      const cell = parseRange(cellTime);
      const other =
        parseRange(`${aStart || ''}-${aEnd || ''}`) ||
        parseRange(aStart) ||
        parseRange(aEnd);
      if (!cell || !other) return false;
      return Math.max(cell.start, other.start) < Math.min(cell.end, other.end)
        || (cell.start === other.start && cell.end === other.end);
    }

    function slotMatchesCell(slot, day, time) {
      if (String(slot.day || '').trim() !== day) return false;
      const start = String(slot.start_time || '').trim();
      const end = String(slot.end_time || '').trim();
      const raw =
        String(slot.time || '').trim() ||
        (start && end ? `${start}-${end}` : start || end);
      if (raw && raw === time) return true;
      if (start || end) {
        if (overlapRange(start, end, time)) return true;
      }
      if (raw && overlapRange(raw, '', time)) return true;
      return false;
    }

    root.querySelectorAll('.slot-conflict-actions').forEach((box) => {
      const day = (box.getAttribute('data-conflict-day') || '').trim();
      const time = (box.getAttribute('data-conflict-time') || '').trim();
      let studentCount = 0;
      studentList.forEach((slot) => {
        if (!slotMatchesCell(slot, day, time)) return;
        const n = Array.isArray(slot.entries) ? slot.entries.length : 0;
        studentCount += n || 1;
      });

      let instHit = false;
      instList.forEach((c) => {
        if (String(c.day || '').trim() !== day) return;
        const start = c.start_time || '';
        const end = c.end_time || '';
        const raw = String(c.time || '').trim();
        if (overlapRange(start, end, time) || (raw && (raw === time || overlapRange(raw, '', time)))) {
          instHit = true;
        }
      });

      // مؤشر عام+قسم2 في نفس اللحظة (أي عمود تعبئة)
      let mixedGeneralDept = false;
      try {
        const cellSel =
          `.stage-col--course[data-slot-day="${CSS.escape(day)}"][data-slot-time="${CSS.escape(time)}"], ` +
          `.time-slot-cell[data-slot-day="${CSS.escape(day)}"][data-slot-time="${CSS.escape(time)}"]`;
        const cells = root.querySelectorAll(`${cellSel} .stage-badge--general`);
        const y2 = root.querySelectorAll(`${cellSel} .stage-badge--y2`);
        if (cells.length && y2.length) mixedGeneralDept = true;
      } catch (_e) {}

      const studentBadgeCount = studentCount > 0 || mixedGeneralDept
        ? (studentCount || (mixedGeneralDept ? 1 : 0))
        : 0;
      let html = '';
      if (studentBadgeCount > 0) {
        html += `<button type="button" class="btn btn-sm btn-danger conflict-row-btn" data-conflict-kind="students" data-day="${escAttr(day)}" data-time="${escAttr(time)}">طلبة ${studentBadgeCount}</button>`;
      }
      if (instHit) {
        html += `<button type="button" class="btn btn-sm btn-warning conflict-row-btn" data-conflict-kind="instructor" data-day="${escAttr(day)}" data-time="${escAttr(time)}">أستاذ</button>`;
      }
      box.innerHTML = html;
      box.dataset.studentPayload = studentBadgeCount ? '1' : '';
      box.dataset.studentCount = String(studentBadgeCount || 0);
      const empty = !html;
      box.hidden = empty;
      box.classList.toggle('d-none', empty);
    });
  }

  /** إظهار/إخفاء حاويات التعارض حسب الشارات المرئية */
  function collapseScheduleActionRows(rootEl, hideStudentConflicts) {
    const root = rootEl || document;
    const hideStudents = !!hideStudentConflicts;
    root.querySelectorAll('.conflict-row-btn[data-conflict-kind="students"]').forEach((btn) => {
      btn.hidden = hideStudents;
      if (hideStudents) {
        btn.setAttribute('aria-hidden', 'true');
        btn.classList.add('d-none');
      } else {
        btn.removeAttribute('aria-hidden');
        btn.classList.remove('d-none');
      }
    });
    root.querySelectorAll('.slot-conflict-actions').forEach((box) => {
      const hasStudent = Number(box.dataset.studentCount || 0) > 0;
      const hasInstructor = !!box.querySelector('.conflict-row-btn[data-conflict-kind="instructor"]');
      const showBox = hasInstructor || (hasStudent && !hideStudents);
      box.hidden = !showBox;
      box.classList.toggle('d-none', !showBox);
    });
  }

  function fixStageDayHeaderRowspans() {
    /* لم يعد هناك rowspan على عمود اليوم */
  }

  global.SCHEDULE_STAGE_BUCKETS = BUCKETS;
  global.SCHEDULE_PACK_COLUMN_LABEL = PACK_COLUMN_LABEL;
  global.buildPersonalWeeklyTimetableHtml = buildPersonalWeeklyTimetableHtml;
  global.buildStageMatrixTimetableHtml = buildStageMatrixTimetableHtml;
  global.scheduleTimesByDayFromRows = timesByDayFromRows;
  global.paintScheduleConflictActions = paintConflictActions;
  global.collapseScheduleActionRows = collapseScheduleActionRows;
  global.fixStageDayHeaderRowspans = fixStageDayHeaderRowspans;
  global.scheduleRowGroupCode = rowGroupCode;
  global.balanceEarlyStageLanes = balanceEarlyStageLanes;
  global.earlyLaneFromGroupCode = earlyLaneFromGroupCode;
  global.assignPackDisplayColumns = assignPackDisplayColumns;
  global.buildStickyPackMap = buildStickyPackMap;
  global.coursePackIdentity = coursePackIdentity;
  global.stagePackPreferIndex = stagePackPreferIndex;
  global.manualPackPreferIndex = manualPackPreferIndex;
})(typeof window !== 'undefined' ? window : globalThis);
