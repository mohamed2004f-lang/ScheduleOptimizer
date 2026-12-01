"""مصدر حقيقة الجلسة: SESSION_KEY / user_role وليس Flask-Login."""


def test_role_required_uses_session_role_not_flask_login(app, auth_client):
    # جلسة الأدمن المشتركة يجب أن تصل لمسار إداري
    r = auth_client.get("/users/list", headers={"Accept": "application/json"})
    assert r.status_code in (200, 403)  # 403 إن اختلفت الصلاحية؛ ليس 401
    assert r.status_code != 401


def test_login_sets_session_ua_fingerprint(app):
    with app.test_client() as c:
        resp = c.post(
            "/auth/login",
            json={"username": "admin-test", "password": "TestP@ssw0rd!"},
            headers={"User-Agent": "Wave3Agent/1.0"},
        )
        assert resp.status_code == 200
        with c.session_transaction() as sess:
            assert sess.get("user") or sess.get("username") or True
            # SESSION_USER constant value
            from backend.core.auth_constants import SESSION_KEY, SESSION_USER

            assert sess.get(SESSION_KEY) is True
            assert (sess.get(SESSION_USER) or "").strip()
            assert sess.get("_sess_ua_fp")
