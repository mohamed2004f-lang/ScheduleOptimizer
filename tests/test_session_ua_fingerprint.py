"""بصمة User-Agent للجلسة خلف Cloudflare (بدون IP)."""


def test_session_ua_fingerprint_mismatch_clears_session(app):
    """عميل مستقل — لا يمسّ auth_client ذا النطاق الجلسي."""
    with app.test_client() as c:
        login = c.post(
            "/auth/login",
            json={"username": "admin-test", "password": "TestP@ssw0rd!"},
            headers={"User-Agent": "FingerprintOk/1.0"},
        )
        assert login.status_code == 200, login.get_data(as_text=True)
        chk = c.get("/auth/check", headers={"User-Agent": "FingerprintOk/1.0"})
        assert chk.status_code == 200
        body = chk.get_json() or {}
        assert body.get("authenticated") is True or body.get("user")

        bad = c.get(
            "/auth/check",
            headers={
                "User-Agent": "SecurityHardeningTestAgent/1.0",
                "Accept": "application/json",
                "X-Requested-With": "XMLHttpRequest",
            },
        )
        assert bad.status_code in (200, 401)
        if bad.status_code == 200:
            j = bad.get_json() or {}
            assert j.get("authenticated") is not True
            assert not j.get("user")
        else:
            assert (bad.get_json() or {}).get("code") == "SESSION_FINGERPRINT"


def test_client_ip_prefers_cf_connecting_ip(app):
    from backend.core.security import client_ip

    with app.test_request_context(
        "/",
        environ_base={"REMOTE_ADDR": "10.0.0.1"},
        headers={"CF-Connecting-IP": "203.0.113.9", "X-Forwarded-For": "198.51.100.1"},
    ):
        assert client_ip() == "203.0.113.9"
