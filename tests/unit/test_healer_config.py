import os

import pytest
from pydantic import ValidationError

from mendarr.config import Settings
from mendarr.healer.config import (
    ConfigFile,
    HealerConfig,
    parse,
    parse_duration,
    configured_locale,
    backend_order,
    default_backend,
    refresh_policy,
    webgl_enabled,
)


@pytest.mark.parametrize(
    ("raw", "secs"), [(90, 90), ("90", 90), ("90s", 90), ("5m", 300), ("2h", 7200), ("1d", 86400), ("1.5m", 90)]
)
def test_durations(raw, secs):
    assert parse_duration(raw) == secs


def test_bad_duration():
    with pytest.raises(ValueError):
        parse_duration("x")


def test_env_expansion(monkeypatch):
    monkeypatch.setenv("HOOK", "https://example.invalid/h")
    monkeypatch.delenv("NOPE", raising=False)
    cfg = parse("notify:\n  discord_webhook: ${HOOK}\n  webhook_url: ${NOPE}\n")
    assert cfg.notify.discord_webhook == "https://example.invalid/h"
    assert cfg.notify.webhook_url == ""


def test_agent_tier_off_and_durations():
    cfg = parse("escalation:\n  agent_tier: off\n  heal_windows: [5m, 1h]\n")
    assert cfg.escalation.agent_tier is False
    assert cfg.escalation.heal_windows == [300, 3600]
    assert parse("escalation:\n  agent_tier: on\n").escalation.agent_tier is True


def test_unknown_order_profile():
    with pytest.raises(ValidationError):
        parse("llm:\n  order: [ghost]\n")


def test_typo_key_fails():
    with pytest.raises(ValidationError):
        parse("healer:\n  enabeld: true\n")
    with pytest.raises(ValidationError):
        parse("domains:\n  a.org:\n    escalation:\n      heal_roundz: 1\n")


def test_for_domain_overrides():
    cfg = parse(
        "llm:\n  order: [a]\n  profiles:\n    a: {base_url: 'http://x/v1'}\n    b: {base_url: 'http://y/v1'}\n"
        "escalation:\n  heal_rounds: 3\n  agent_tier: on\n"
        "domains:\n  a.org:\n    enabled: false\n    llm_order: [b]\n    daily_rounds: 2\n"
        "    escalation: {heal_rounds: 1}\n"
    )
    pol = cfg.for_domain("a.org")
    assert not pol.enabled and pol.llm_order == ["b"] and pol.daily_rounds == 2
    assert pol.escalation.heal_rounds == 1 and pol.escalation.agent_tier is True
    other = cfg.for_domain("b.org")
    assert other.enabled and other.llm_order == ["a"] and other.escalation.heal_rounds == 3


def test_config_file_reload(tmp_path):
    path = tmp_path / "mendarr.yml"
    cf = ConfigFile(path)
    assert cf.get() == HealerConfig()
    path.write_text("healer:\n  poll_s: 3\n")
    assert cf.get().healer.poll_s == 3
    path.write_text("healer: [garbage")
    os.utime(path, (path.stat().st_mtime + 5, path.stat().st_mtime + 5))
    assert cf.get().healer.poll_s == 3


def test_refresh_policy(monkeypatch):
    monkeypatch.delenv("MENDARR_COOKIE_REFRESH_INTERVAL", raising=False)
    monkeypatch.delenv("MENDARR_COOKIE_REFRESH_IDLE_DAYS", raising=False)
    assert refresh_policy(Settings(), HealerConfig()) == (0.0, 7.0)
    env = Settings(cookie_refresh_interval="1h", cookie_refresh_idle_days=3)
    assert refresh_policy(env, HealerConfig()) == (3600.0, 3.0)
    cfg = parse("cookies: {refresh_interval: 90m, refresh_idle_days: 1}")
    assert cfg.cookies.refresh_interval == 5400
    assert refresh_policy(env, cfg) == (5400.0, 1.0)
    assert refresh_policy(env, parse("cookies: {refresh_interval: 0}"))[0] == 0.0
    assert refresh_policy(Settings(cookie_refresh_interval="1s"), HealerConfig())[0] == 10.0
    assert refresh_policy(Settings(cookie_refresh_interval="soon"), HealerConfig())[0] == 0.0


def test_refresh_timeout():
    assert HealerConfig().cookies.refresh_timeout == 60
    assert parse("cookies: {refresh_timeout: 2m}").cookies.refresh_timeout == 120
    with pytest.raises(ValueError):
        parse("cookies: {refresh_timeout: 5s}")


def test_default_backend(monkeypatch):
    monkeypatch.delenv("MENDARR_DEFAULT_BACKEND", raising=False)
    monkeypatch.delenv("DEFAULT_BACKEND", raising=False)
    assert default_backend(Settings(), HealerConfig()) == "camoufox"
    env = Settings(default_backend="obscura")
    assert default_backend(env, HealerConfig()) == "obscura"
    assert default_backend(env, parse("solver: {default_backend: patchright}")) == "patchright"
    assert default_backend(Settings(default_backend="chrome"), HealerConfig()) == "camoufox"
    with pytest.raises(ValueError):
        parse("solver: {default_backend: chrome}")


def test_solver_locale():
    assert configured_locale(HealerConfig()) is None
    for tag in ("en", "en-US", "zh-Hant-TW", "fil"):
        assert configured_locale(parse(f"solver: {{locale: {tag}}}")) == tag
    for bad in ("e", "en_US", "english-US", "en-", "en US"):
        with pytest.raises(ValueError):
            parse(f"solver: {{locale: {bad}}}")


def test_webgl_enabled():
    assert webgl_enabled(HealerConfig(), "a.org") is False
    assert webgl_enabled(parse("solver: {webgl: true}"), "a.org") is True
    on = parse("domains: {a.org: {webgl: true}}")
    assert webgl_enabled(on, "a.org") is True
    assert webgl_enabled(on, "b.org") is False
    off = parse("solver: {webgl: true}\ndomains: {a.org: {webgl: false}}")
    assert webgl_enabled(off, "a.org") is False
    assert webgl_enabled(off, "b.org") is True


def test_backend_order():
    assert backend_order(HealerConfig()) == ("camoufox", "patchright", "obscura")
    assert backend_order(parse("solver: {backend_order: [obscura, camoufox]}")) == ("obscura", "camoufox")
    for bad in ("[]", "[camoufox, camoufox]", "[chrome]"):
        with pytest.raises(ValueError):
            parse(f"solver: {{backend_order: {bad}}}")


def test_mended_window():
    assert parse("").healer.mended_window == 43200
    assert parse("healer:\n  mended_window: 6h\n").healer.mended_window == 21600
