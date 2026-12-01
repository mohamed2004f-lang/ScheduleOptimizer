#!/usr/bin/env python3
"""جرد سمات style= في قوالب frontend/templates — تصنيف للتحويل الآمن."""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "frontend" / "templates"
STYLE_RE = re.compile(r"""\sstyle=(["'])(.*?)\1""", re.I | re.S)


def classify(val: str) -> str:
    v = " ".join((val or "").split()).lower().rstrip(";")
    if not v:
        return "empty"
    if re.fullmatch(r"display\s*:\s*none", v):
        return "display_none"
    if "display" in v and "none" in v:
        return "display_none_mixed"
    if re.search(r"border-radius\s*:", v) and len(v) < 40:
        return "radius"
    if re.search(r"^(width|height|max-width|min-width)\s*:", v):
        return "box_size"
    if "color:" in v or "background" in v:
        return "color_bg"
    return "other"


def main() -> None:
    by_class: Counter[str] = Counter()
    by_file: Counter[str] = Counter()
    for path in sorted(ROOT.rglob("*.html")):
        text = path.read_text(encoding="utf-8", errors="ignore")
        for m in STYLE_RE.finditer(text):
            cls = classify(m.group(2))
            by_class[cls] += 1
            by_file[str(path.relative_to(ROOT))] += 1
    print("TOTAL", sum(by_class.values()))
    print("BY_CLASS")
    for k, n in by_class.most_common():
        print(f"  {k}: {n}")
    print("TOP_FILES")
    for k, n in by_file.most_common(25):
        print(f"  {n:4d}  {k}")


if __name__ == "__main__":
    main()
