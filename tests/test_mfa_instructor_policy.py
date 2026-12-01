# -*- coding: utf-8 -*-
"""توسيع MFA للأساتذة خلف MFA_EXTRA_ROLES + MFA_INSTRUCTOR_POLICY."""
from pathlib import Path

from backend.core.mfa import (
    instructor_mfa_policy,
    intercept_login_mfa,
    role_requires_mfa,
    role_requires_mfa_hard,
)

ROOT = Path(__file__).resolve().parents[1]


def test_defaults_instructor_not_required(monkeypatch):
    monkeypatch.delenv("MFA_EXTRA_ROLES", raising=False)
    monkeypatch.setenv("MFA_INSTRUCTOR_POLICY", "off")
    assert role_requires_mfa("instructor") is False
    assert role_requires_mfa_hard("instructor") is False
    assert instructor_mfa_policy() == "off"


def test_soft_requires_role_but_not_hard(monkeypatch):
    monkeypatch.setenv("MFA_EXTRA_ROLES", "instructor")
    monkeypatch.setenv("MFA_INSTRUCTOR_POLICY", "soft")
    assert role_requires_mfa("instructor") is True
    assert role_requires_mfa_hard("instructor") is False


def test_hard_requires_both(monkeypatch):
    monkeypatch.setenv("MFA_EXTRA_ROLES", "instructor")
    monkeypatch.setenv("MFA_INSTRUCTOR_POLICY", "hard")
    assert role_requires_mfa("instructor") is True
    assert role_requires_mfa_hard("instructor") is True


def test_soft_login_sets_nag_flag(monkeypatch, app):
    monkeypatch.setenv("MFA_EXTRA_ROLES", "instructor")
    monkeypatch.setenv("MFA_INSTRUCTOR_POLICY", "soft")
    monkeypatch.setenv("MFA_ENFORCE", "1")
    monkeypatch.setenv("FLASK_ENV", "testing")

    def _no_totp(_u):
        return False, None

    monkeypatch.setattr("backend.core.mfa.user_mfa_state", _no_totp)
    ctx = {"canonical_user": "inst-x", "role": "instructor"}
    with app.app_context():
        app.config["TESTING"] = True
        out = intercept_login_mfa(ctx, totp_code="", wants_json=True)
    assert out is None
    assert ctx.get("_mfa_soft_nag") is True


def test_leadership_still_hard(monkeypatch):
    monkeypatch.delenv("MFA_EXTRA_ROLES", raising=False)
    monkeypatch.setenv("MFA_INSTRUCTOR_POLICY", "off")
    assert role_requires_mfa("head_of_department") is True
    assert role_requires_mfa_hard("college_dean") is True


def test_docker_compose_enables_instructor_mfa_hard():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "MFA_EXTRA_ROLES=${MFA_EXTRA_ROLES:-instructor}" in compose
    assert "MFA_INSTRUCTOR_POLICY=${MFA_INSTRUCTOR_POLICY:-hard}" in compose
