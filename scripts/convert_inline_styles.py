#!/usr/bin/env python3
"""تحويل سمات style= الثابتة في القوالب إلى utility classes (CSP STYLE_STRICT)."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "frontend" / "templates"
STYLE_RE = re.compile(r"""\sstyle=(["'])(.*?)\1""", re.I | re.S)

# قيم طبيعية → class (بعد توحيد المسافات وإزالة ; النهائية)
STATIC_MAP: dict[str, str] = {
    "width: 3rem; height: 3rem": "so-spinner-3",
    "width:3rem;height:3rem": "so-spinner-3",
    "font-size:0.65rem": "so-fs-65",
    "border-radius:0!important": "rounded-0-important",
    "border-radius:0 !important": "rounded-0-important",
    "width:7rem": "so-w-7rem",
    "width: 7rem": "so-w-7rem",
    "width:5rem": "so-w-5rem",
    "width: 5rem": "so-w-5rem",
    "width:4rem": "so-w-4rem",
    "width: 4rem": "so-w-4rem",
    "width:8rem": "so-w-8rem",
    "width: 8rem": "so-w-8rem",
    "width:14rem": "so-w-14rem",
    "width: 14rem": "so-w-14rem",
    "width:12rem": "so-w-12rem",
    "width: 12rem": "so-w-12rem",
    "width:11rem": "so-w-11rem",
    "width: 11rem": "so-w-11rem",
    "width:13rem": "so-w-13rem",
    "width: 13rem": "so-w-13rem",
    "width:9rem": "so-w-9rem",
    "width: 9rem": "so-w-9rem",
    "width:2rem": "so-w-2rem",
    "width: 2rem": "so-w-2rem",
    "width:2.5rem": "so-w-2_5rem",
    "width: 2.5rem": "so-w-2_5rem",
    "width:70px": "so-w-70",
    "width: 70px": "so-w-70",
    "width:60px": "so-w-60",
    "width: 60px": "so-w-60",
    "width:80px": "so-w-80",
    "width: 80px": "so-w-80",
    "width:160px": "so-w-160",
    "width: 160px": "so-w-160",
    "width:200px": "so-w-200",
    "width: 200px": "so-w-200",
    "width:64px;height:64px;border:2px solid #0d6efd;color:#0d6efd;font-weight:700;font-size:20px": "so-avatar-64",
    "height:6px": "so-h-6px",
    "height: 6px": "so-h-6px",
    "height:4rem": "so-h-4rem",
    "height: 4rem": "so-h-4rem",
    "height:1.5rem": "so-h-1_5rem",
    "height: 1.5rem": "so-h-1_5rem",
    "height:1.25rem": "so-h-1_25rem",
    "height: 1.25rem": "so-h-1_25rem",
    "width:5%": "so-w-5p",
    "width: 5%": "so-w-5p",
    "width:6%": "so-w-6p",
    "width: 6%": "so-w-6p",
    "width:7%": "so-w-7p",
    "width: 7%": "so-w-7p",
    "width:8%": "so-w-8p",
    "width: 8%": "so-w-8p",
    "width:9%": "so-w-9p",
    "width: 9%": "so-w-9p",
    "width:10%": "so-w-10p",
    "width: 10%": "so-w-10p",
    "width:11%": "so-w-11p",
    "width: 11%": "so-w-11p",
    "width:12%": "so-w-12p",
    "width: 12%": "so-w-12p",
    "width:14%": "so-w-14p",
    "width: 14%": "so-w-14p",
    "width:15%": "so-w-15p",
    "width: 15%": "so-w-15p",
    "width:18%": "so-w-18p",
    "width: 18%": "so-w-18p",
    "width:20%": "so-w-20p",
    "width: 20%": "so-w-20p",
    "width:22%": "so-w-22p",
    "width: 22%": "so-w-22p",
    "width:25%": "so-w-25p",
    "width: 25%": "so-w-25p",
    "width:28%": "so-w-28p",
    "width: 28%": "so-w-28p",
    "width:34%": "so-w-34p",
    "width: 34%": "so-w-34p",
    "width:35%": "so-w-35p",
    "width: 35%": "so-w-35p",
    "width:40%": "so-w-40p",
    "width: 40%": "so-w-40p",
    "width:0%": "so-w-0p",
    "width: 0%": "so-w-0p",
    "max-width:1100px": "so-max-1100",
    "max-width: 1100px": "so-max-1100",
    "max-width:1200px": "so-max-1200",
    "max-width: 1200px": "so-max-1200",
    "max-width:1280px": "so-max-1280",
    "max-width: 1280px": "so-max-1280",
    "max-width:720px": "so-max-720",
    "max-width: 720px": "so-max-720",
    "max-width:520px": "so-max-520",
    "max-width: 520px": "so-max-520",
    "max-width:420px": "so-max-420",
    "max-width: 420px": "so-max-420",
    "max-width:280px": "so-max-280",
    "max-width: 280px": "max-w-280",
    "max-width:220px": "so-max-220",
    "max-width: 220px": "so-max-220",
    "max-width:110px": "so-max-110",
    "max-width: 110px": "so-max-110",
    "max-width:80px": "so-max-80",
    "max-width: 80px": "so-max-80",
    "max-width:12rem": "so-max-12rem",
    "max-width: 12rem": "so-max-12rem",
    "max-width:16rem": "so-max-16rem",
    "max-width: 16rem": "so-max-16rem",
    "max-width:28rem": "so-max-28rem",
    "max-width: 28rem": "so-max-28rem",
    "max-width:100%;height:auto": "so-img-fluid-auto",
    "max-width: 100%; height: auto": "so-img-fluid-auto",
    "min-width:9rem": "so-min-9rem",
    "min-width: 9rem": "so-min-9rem",
    "min-width:10rem": "so-min-10rem",
    "min-width: 10rem": "so-min-10rem",
    "min-width:14rem": "so-min-14rem",
    "min-width: 14rem": "so-min-14rem",
    "min-width:16rem": "so-min-16rem",
    "min-width: 16rem": "so-min-16rem",
    "min-width:7rem": "so-min-7rem",
    "min-width: 7rem": "so-min-7rem",
    "min-width:14rem; flex:1": "so-flex-1-min14",
    "min-width:14rem;flex:1": "so-flex-1-min14",
    "min-width:280px;max-width:420px;flex:1": "so-flex-280-420",
    "font-size: 2rem; opacity: 0.8": "so-fs-2rem-muted",
    "font-size:2rem;opacity:0.8": "so-fs-2rem-muted",
    "font-size:18px": "so-fs-18",
    "font-size: 18px": "so-fs-18",
    "font-size:16px": "so-fs-16",
    "font-size: 16px": "so-fs-16",
    "font-size:0.75rem": "so-fs-75",
    "font-size:.75rem": "so-fs-75",
    "font-size: 0.75rem": "so-fs-75",
    "font-weight:600": "fw-semibold",
    "font-weight: 600": "fw-semibold",
    "cursor:pointer": "so-cursor-pointer",
    "cursor: pointer": "so-cursor-pointer",
    "pointer-events:none;opacity:.6": "so-pe-none-muted",
    "pointer-events: none; opacity: .6": "so-pe-none-muted",
    "pointer-events:none;opacity:0.6": "so-pe-none-muted",
    "white-space:pre-wrap": "so-pre-wrap",
    "white-space: pre-wrap": "so-pre-wrap",
    "text-align:center": "so-text-center",
    "text-align: center": "so-text-center",
    "text-align:right": "so-text-end",
    "text-align: right": "so-text-end",
    "background: #e9ecef": "so-bg-e9",
    "background:#e9ecef": "so-bg-e9",
    "margin:0 0 10px": "so-mb-10",
    "margin: 0 0 10px": "so-mb-10",
    "max-height:22rem;overflow:auto": "so-scroll-22rem",
    "max-height: 22rem; overflow: auto": "so-scroll-22rem",
    "max-height:220px;overflow:auto": "so-scroll-220",
    "max-height: 220px; overflow: auto": "so-scroll-220",
    "direction:rtl": "so-dir-rtl",
    "direction: rtl": "so-dir-rtl",
    "display:none !important": "d-none",
    "display: none !important": "d-none",
    "display:none": "d-none",
    "display: none": "d-none",
}


def norm(val: str) -> str:
    v = " ".join((val or "").split())
    # توحيد المسافات حول :
    v = re.sub(r"\s*:\s*", ":", v)
    v = re.sub(r"\s*;\s*", ";", v)
    return v.rstrip(";").strip()


def add_class(tag_open: str, cls: str) -> str:
    """أضف class إلى وسم HTML مفتوح (قبل style أو بدونه)."""
    m = re.search(r"""\bclass=(["'])(.*?)\1""", tag_open, re.I | re.S)
    if m:
        existing = m.group(2)
        if cls in existing.split():
            return tag_open
        q = m.group(1)
        new_class = f'class={q}{existing} {cls}{q}'
        return tag_open[: m.start()] + new_class + tag_open[m.end() :]
    # إدراج class بعد اسم الوسم
    return re.sub(r"^(<\w+)", rf'\1 class="{cls}"', tag_open, count=1)


def convert_base_nav_jinja(text: str) -> str:
    """استبدال style=display Jinja في base_nav بـ d-none شرطي."""
    # staff primary: visible when nstaff and not student/instructor shell
    text = re.sub(
        r'(<li class="nav-item(?:"| [^>]*)id="navDashboardWrap"[^>]*)\sstyle="display:\{% if nss or nis %\}none\{% elif nstaff %\}list-item\{% else %\}none\{% endif %\};"',
        lambda m: _ensure_dnone_class(m.group(1), "{% if nss or nis or not nstaff %}d-none{% endif %}"),
        text,
    )
    # generic patterns — process line by line for remaining jinja displays
    def staff_primary(m: re.Match) -> str:
        before = m.group(1)
        return _ensure_dnone_class(before, "{% if nss or nis or not nstaff %}d-none{% endif %}")

    text = re.sub(
        r'(<li\b[^>]*id="(?:navStudentAffairsWrap|navPlanningMenuWrap)"[^>]*)\sstyle="display:\{% if nss or nis %\}none\{% elif nstaff %\}list-item\{% else %\}none\{% endif %\};"',
        staff_primary,
        text,
    )

    def nis_show(m: re.Match) -> str:
        return _ensure_dnone_class(m.group(1), "{% if not nis %}d-none{% endif %}")

    text = re.sub(
        r'(<li\b[^>]*)\sstyle="display:\{% if nis %\}list-item\{% else %\}none\{% endif %\};"',
        nis_show,
        text,
    )

    def nss_show(m: re.Match) -> str:
        return _ensure_dnone_class(m.group(1), "{% if not nss %}d-none{% endif %}")

    text = re.sub(
        r'(<li\b[^>]*)\sstyle="display:\{% if nss %\}list-item\{% else %\}none\{% endif %\};"',
        nss_show,
        text,
    )

    # leftover display:none !important on instructor more
    text = re.sub(
        r'(<li class="nav-item dropdown d-none" id="navInstructorMoreWrap")\sstyle="display:none !important;"',
        r"\1",
        text,
    )
    return text


def _ensure_dnone_class(tag_open: str, jinja_cls: str) -> str:
    """أضف فئة Jinja شرطية إلى class الموجود."""
    m = re.search(r"""\bclass=(["'])(.*?)\1""", tag_open, re.I | re.S)
    if not m:
        return re.sub(r"^(<\w+)", rf'\1 class="{jinja_cls}"', tag_open, count=1)
    q = m.group(1)
    existing = m.group(2)
    # تجنب التكرار إن وُجدت بالفعل
    if "d-none" in existing and "{%" in existing:
        return tag_open
    new_class = f'class={q}{existing} {jinja_cls}{q}'
    return tag_open[: m.start()] + new_class + tag_open[m.end() :]


def convert_dynamic_width(text: str) -> tuple[str, int]:
    """width:{{ ... }}% → data-so-pct + so-pct-fill class."""
    n = 0

    def repl(m: re.Match) -> str:
        nonlocal n
        n += 1
        expr = m.group(1).strip()
        # نُرجع data attribute فقط — يُزال style بالكامل عبر الاستدعاء الخارجي إن أمكن
        return f'data-so-pct="{expr}"'

    # style="width:{{ x }}%" أو مع مسافات
    pattern = re.compile(
        r"""\sstyle=(["'])\s*width\s*:\s*(\{\{.*?\}\})\s*%\s*;?\s*\1""",
        re.I | re.S,
    )

    def full_repl(m: re.Match) -> str:
        nonlocal n
        n += 1
        expr = m.group(2).strip()
        return f' data-so-pct="{expr}"'

    text2, c = pattern.subn(full_repl, text)
    return text2, c


def convert_file(path: Path) -> tuple[int, int]:
    raw = path.read_text(encoding="utf-8")
    text = raw
    converted = 0
    skipped = 0

    if path.name == "base_nav.html":
        text = convert_base_nav_jinja(text)

    text, dyn = convert_dynamic_width(text)
    converted += dyn

    # مرر على كل style= من الخلف للأمام لتعديل الوسوم
    matches = list(STYLE_RE.finditer(text))
    for m in reversed(matches):
        val = m.group(2)
        key = norm(val)
        # مفاتيح بديلة بمسافات حول :
        key_spaced = " ".join(val.split()).rstrip(";").strip()
        cls = STATIC_MAP.get(key) or STATIC_MAP.get(key_spaced) or STATIC_MAP.get(norm(key_spaced))
        if not cls:
            # جرب بدون مسافات كلياً
            key2 = re.sub(r"\s+", "", key)
            for sk, sv in STATIC_MAP.items():
                if re.sub(r"\s+", "", sk) == key2:
                    cls = sv
                    break
        if not cls:
            skipped += 1
            continue

        # ابحث عن بداية الوسم
        start = m.start()
        tag_start = text.rfind("<", 0, start)
        if tag_start < 0:
            skipped += 1
            continue
        tag_open = text[tag_start:m.end()]
        # إن كان style جزءاً من وسم، أزل style وأضف class
        before_style = text[tag_start:start]
        after_style = text[m.end() : text.find(">", m.end()) + 1] if text.find(">", m.end()) >= 0 else ""
        # أبسط: استبدل فقط style=... بفراغ بعد إضافة class على المقطع قبل style
        new_before = add_class(before_style, cls)
        # إن كانت الفئة so-pct-fill من dynamic — تخطي
        text = text[:tag_start] + new_before + text[m.end() :]
        converted += 1

    # عناصر data-so-pct تحتاج class so-pct-fill
    def add_pct_class(m: re.Match) -> str:
        chunk = m.group(0)
        if "so-pct-fill" in chunk:
            return chunk
        # أضف class على الوسم الذي يحتوي data-so-pct
        return add_class(chunk, "so-pct-fill") if chunk.startswith("<") else chunk

    # مرر بسيط: لأي وسم فيه data-so-pct بدون so-pct-fill
    def fix_pct_tags(t: str) -> str:
        out = []
        i = 0
        while True:
            j = t.find("data-so-pct=", i)
            if j < 0:
                out.append(t[i:])
                break
            tag_start = t.rfind("<", 0, j)
            tag_end = t.find(">", j)
            if tag_start < 0 or tag_end < 0:
                out.append(t[i : j + 12])
                i = j + 12
                continue
            tag = t[tag_start : tag_end + 1]
            if "so-pct-fill" not in tag:
                # أدرج class
                tag = add_class(tag[: tag.find("data-so-pct=")].rstrip() + " ", "so-pct-fill")
                # add_class anticipates full open tag — redo properly
                open_part = t[tag_start:tag_end]
                # strip trailing incomplete
                open_part = t[tag_start:tag_end]
                tagged = add_class(open_part, "so-pct-fill")
                out.append(t[i:tag_start])
                out.append(tagged)
                out.append(">")
                i = tag_end + 1
            else:
                out.append(t[i:tag_end + 1])
                i = tag_end + 1
        return "".join(out)

    text = fix_pct_tags(text)

    if text != raw:
        path.write_text(text, encoding="utf-8")
    return converted, skipped


def main() -> None:
    total_c = total_s = 0
    for path in sorted(ROOT.rglob("*.html")):
        c, s = convert_file(path)
        if c or s:
            print(f"{path.relative_to(ROOT)}: converted={c} leftover_style_attrs≈{s}")
        total_c += c
        total_s += s
    print(f"TOTAL converted≈{total_c} (leftover counted per-pass≈{total_s})")


if __name__ == "__main__":
    main()
