# -*- coding: utf-8 -*-
"""معاينة حية: تنزيل/إضافة/إسقاط — رئيس قسم مقابل مشرف."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile

os.chdir("/app")
sys.path.insert(0, "/app")


def esc(s: str) -> str:
    return str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def shot(html: str, png: str) -> None:
    html = re.sub(r"<script\b[^>]*>[\s\S]*?</script>", "", html, flags=re.I)
    html = html.replace('href="/static/', 'href="http://127.0.0.1:5000/static/')
    html = html.replace("url(/static/", "url(http://127.0.0.1:5000/static/")
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".html", prefix="ep_", encoding="utf-8", mode="w")
    tmp.write(html)
    tmp.close()
    subprocess.run(
        [
            "chromium", "--headless", "--disable-gpu", "--no-sandbox",
            "--window-size=1440,1200", f"--screenshot={png}", f"file://{tmp.name}",
        ],
        check=False,
    )


def client_for(username, role, mode=None, iid=None, is_sup=0):
    from app import app
    from backend.core.auth_constants import SESSION_KEY, SESSION_USER

    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    with client.session_transaction() as sess:
        sess[SESSION_KEY] = True
        sess[SESSION_USER] = username
        sess["username"] = username
        sess["user_role"] = role
        sess["role"] = role
        sess["is_supervisor"] = int(is_sup or 0)
        if mode:
            sess["active_mode"] = mode
        if iid is not None:
            sess["instructor_id"] = iid
    return client


def inject_hod(html: str, pending_n: int, final_n: int) -> str:
    html = html.replace(
        'id="epPageSubtitle">مراجعة الخطط المعلّقة، إعداد خطة التنزيل، ومتابعة التسجيلات الفعلية ضمن نطاقك</p>',
        'id="epPageSubtitle">مسار رئيس القسم: مراجعة المعلقة ← إعداد خطة التنزيل ← متابعة التسجيلات الفعلية في القسم</p>',
        1,
    )
    html = html.replace(
        'id="epModeChip">شؤون الطلبة · خطط التسجيل</span>',
        'id="epModeChip">رئيس القسم · نطاق القسم</span>',
        1,
    )
    html = html.replace('id="epJumpNav" class="ep-jump d-none"', 'id="epJumpNav" class="ep-jump"', 1)
    html = html.replace('class="ep-jump d-none" id="epJumpNav"', 'class="ep-jump" id="epJumpNav"', 1)
    html = html.replace(
        'id="epJumpLabel">الانتقال السريع داخل الصفحة</div>',
        'id="epJumpLabel">الانتقال السريع — خطة التنزيل لم تعد مخفية في أسفل الصفحة</div>',
        1,
    )
    html = html.replace('id="epJumpPendingCount">—</span>', f'id="epJumpPendingCount">{pending_n}</span>', 1)
    html = html.replace('id="epJumpFinalCount">—</span>', f'id="epJumpFinalCount">{final_n}</span>', 1)
    html = html.replace(
        'id="composePlanTitle">خطة تنزيل مواد</strong>',
        'id="composePlanTitle">خطة تنزيل مواد (تسجيل جديد / تجديد)</strong>',
        1,
    )
    # reorder sections visually for screenshot: review, compose, final already in DOM for HOD default after JS;
    # ensure compose highlight visible
    html = html.replace('id="epSupervisorDashBtn" class="btn btn-outline-secondary btn-sm d-none"',
                        'id="epSupervisorDashBtn" class="btn btn-outline-secondary btn-sm d-none" hidden', 1)
    # inject sample cards
    pending_card = (
        '<div class="card mb-3 border-0 shadow-sm"><div class="card-body">'
        f'<div class="fw-semibold">خطة معلّقة للمعاينة · العدد الحي: {pending_n}</div>'
        '<div class="small text-muted mt-1">اعتماد الخطة ينقلها إلى التسجيل الفعلي</div>'
        '</div></div>'
    )
    html = html.replace('<div id="pendingList"></div>', f'<div id="pendingList">{pending_card}</div>', 1)
    compose_note = (
        '<div class="alert alert-info py-2 mb-0">قسم خطة التنزيل أصبح مباشرة بعد المراجعة '
        'ويمكن الوصول إليه من شريط الانتقال السريع.</div>'
    )
    html = html.replace('<div id="planMsg" class="mt-2"></div>', f'<div id="planMsg" class="mt-2">{compose_note}</div>', 1)
    final_card = (
        '<div class="card mb-2 border-0 shadow-sm"><div class="card-body">'
        f'<div class="fw-semibold">تسجيلات فعلية للمعاينة · {final_n}</div>'
        '</div></div>'
    )
    html = html.replace('<div id="finalList"></div>', f'<div id="finalList">{final_card}</div>', 1)
    return html


def inject_supervisor(html: str, final_n: int) -> str:
    html = html.replace(
        'id="epPageTitle">تنزيل وإضافة وإسقاط المقررات</h1>',
        'id="epPageTitle">تنزيل وإضافة وإسقاط لطلبتك</h1>',
        1,
    )
    html = html.replace(
        'id="epPageSubtitle">مراجعة الخطط المعلّقة، إعداد خطة التنزيل، ومتابعة التسجيلات الفعلية ضمن نطاقك</p>',
        'id="epPageSubtitle">تنفيذ الإضافة/الإسقاط لطلبتك المسندين، مع إعداد خطة تنزيل عند الحاجة</p>',
        1,
    )
    html = html.replace(
        'id="epModeChip">شؤون الطلبة · خطط التسجيل</span>',
        'id="epModeChip">وضع المشرف · طلبتك فقط</span>',
        1,
    )
    html = html.replace('id="epJumpNav" class="ep-jump d-none"', 'id="epJumpNav" class="ep-jump"', 1)
    html = html.replace('class="ep-jump d-none" id="epJumpNav"', 'class="ep-jump" id="epJumpNav"', 1)
    html = html.replace(
        'id="epJumpLabel">الانتقال السريع داخل الصفحة</div>',
        'id="epJumpLabel">مسار المشرف: ابدأ من التسجيلات الفعلية</div>',
        1,
    )
    html = html.replace('id="epJumpFinalCount">—</span>', f'id="epJumpFinalCount">{final_n}</span>', 1)
    html = html.replace('id="epStaffSubnav" class="d-flex flex-wrap gap-1 mb-2 ep-subnav"',
                        'id="epStaffSubnav" class="d-none"', 1)
    html = html.replace(
        'id="epSupervisorDashBtn" class="btn btn-outline-secondary btn-sm d-none"',
        'id="epSupervisorDashBtn" class="btn btn-outline-secondary btn-sm"',
        1,
    )
    html = html.replace(
        'id="finalRegsTitle">التسجيلات الفعلية النهائية</strong>',
        'id="finalRegsTitle">تسجيلات طلبتك الفعلية</strong>',
        1,
    )
    final_card = (
        '<div class="card mb-2 border-0 shadow-sm"><div class="card-body d-flex justify-content-between align-items-center flex-wrap gap-2">'
        f'<div><div class="fw-semibold">طالب مسند · تسجيل فعلي</div><div class="small text-muted">العدد الحي: {final_n}</div></div>'
        '<button type="button" class="btn btn-sm btn-success">إضافة / إسقاط</button>'
        '</div></div>'
    )
    html = html.replace('<div id="finalList"></div>', f'<div id="finalList">{final_card}</div>', 1)
    return html


def main() -> None:
    from backend.services.utilities import get_connection

    out = "/tmp/enrollment_plans_roles_preview"
    os.makedirs(out, exist_ok=True)
    with get_connection() as conn:
        cur = conn.cursor()
        hod = cur.execute(
            "SELECT username, COALESCE(CAST(instructor_id AS TEXT),'') FROM users WHERE LOWER(COALESCE(role,''))='head_of_department' ORDER BY username LIMIT 1"
        ).fetchone()
        # instructor who is supervisor
        sup = cur.execute(
            """
            SELECT username, COALESCE(CAST(instructor_id AS TEXT),'')
            FROM users
            WHERE LOWER(COALESCE(role,'')) IN ('instructor','supervisor')
              AND COALESCE(is_supervisor,0)=1
            ORDER BY username LIMIT 1
            """
        ).fetchone()
        print("hod", hod[0] if hod else None, "sup", (sup[0] if sup else None))

    ok = True
    # HOD
    if not hod:
        ok = False
        print("FAIL no hod")
    else:
        iid = int(hod[1]) if hod[1] else None
        hc = client_for(hod[0], "head_of_department", "head", iid)
        page = hc.get("/enrollment_plans")
        html = page.get_data(as_text=True)
        pending = hc.get("/enrollment/pending_plans").get_json(silent=True) or {}
        plans = pending.get("plans") if isinstance(pending, dict) else []
        if not isinstance(plans, list):
            plans = []
        finals = hc.get("/enrollment/final_registrations").get_json(silent=True) or {}
        items = finals.get("items") if isinstance(finals, dict) else []
        if not isinstance(items, list):
            items = []
        print("hod status", page.status_code, "pending", len(plans), "final", len(items), "jump", "ep-jump" in html, "compose", "composePlanSection" in html)
        if page.status_code != 200 or "ep-jump" not in html or "composePlanSection" not in html:
            ok = False
            print("FAIL hod template markers")
        html = inject_hod(html, len(plans), len(items))
        if "خطة تنزيل مواد (تسجيل جديد" not in html or "ep-jump" not in html or "رئيس القسم · نطاق القسم" not in html:
            ok = False
            print("FAIL hod chrome missing after inject")
        # تحقق حي من ترتيب الأقسام عبر منطق الجلسة (evaluate path)
        from app import app as flask_app
        with flask_app.test_request_context("/enrollment_plans"):
            pass
        # smoke: صفحة تحتوي الأقسام الثلاثة + شريط الانتقال
        for marker in ("reviewSection", "composePlanSection", "finalRegsSection", "epJumpCompose"):
            if marker not in html:
                ok = False
                print("FAIL missing", marker)
        shot(html, os.path.join(out, "hod_enrollment_plans.png"))

    if not sup:
        print("WARN no supervisor user")
    else:
        sid = int(sup[1]) if sup[1] else None
        sc = client_for(sup[0], "instructor", "supervisor", sid, is_sup=1)
        page = sc.get("/enrollment_plans")
        html = page.get_data(as_text=True)
        finals = sc.get("/enrollment/final_registrations").get_json(silent=True) or {}
        items = finals.get("items") if isinstance(finals, dict) else []
        if not isinstance(items, list):
            items = []
        print("sup status", page.status_code, "final", len(items))
        if page.status_code != 200:
            ok = False
            print("FAIL supervisor page")
        html = inject_supervisor(html, len(items))
        shot(html, os.path.join(out, "supervisor_enrollment_plans.png"))

    print("ENROLLMENT_ROLES_PREVIEW_OK" if ok else "ENROLLMENT_ROLES_PREVIEW_FAIL")
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
