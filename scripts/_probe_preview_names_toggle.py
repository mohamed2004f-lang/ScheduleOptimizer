# -*- coding: utf-8 -*-
from __future__ import annotations

import os
import sys
from urllib.parse import quote


def main() -> None:
    os.chdir("/app")
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")

    from app import app
    from backend.core.auth_constants import SESSION_KEY, SESSION_USER
    from backend.services.survey_analytics import can_preview_survey_respondent_names

    app.config["WTF_CSRF_ENABLED"] = False
    q = quote("ربيع 25-26")
    path = f"/academic_quality/surveys/export/package?semester={q}"

    for role, user in (
        ("head_of_department", "ADMIN-MECH-ENG"),
        ("admin_main", "admin-mohamed"),
        ("system_admin", "admin-mohamed"),
        ("college_dean", "admin-mohamed"),
    ):
        print("can_explicit", role, can_preview_survey_respondent_names(user_role=role))
        client = app.test_client()
        with client.session_transaction() as sess:
            sess[SESSION_KEY] = True
            sess[SESSION_USER] = user
            sess["username"] = user
            sess["user_role"] = role
            sess["role"] = role
        resp = client.get(path)
        html = resp.get_data(as_text=True)
        print(
            role,
            resp.status_code,
            {
                "btnNamesOn": 'id="btnNamesOn"' in html,
                "choose_names": "اختر تنسيق الأسماء" in html,
                "review_only": "راجع المحتوى ثم اطبع" in html,
                "forced_css": "أدوار بلا صلاحية" in html,
            },
        )


if __name__ == "__main__":
    main()
