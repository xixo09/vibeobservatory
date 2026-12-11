"""Quota parsing, native account boundaries and guarded asynchronous refresh."""
from __future__ import annotations

import json
import os
import subprocess
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from vibeobservatory import quota, settings
from vibeobservatory import quota_commands as commands
from vibeobservatory.config import Config, _apply
from vibeobservatory.discovery import Agent

NOW = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
REAL_RUN = commands.run_command


def usage(text):
    return {"local_command": "usage", "total_cost_usd": 0, "result": text}


@pytest.mark.parametrize("line,kind,used,reset", [
    ("Current session: 82% used · resets Dec 10, 8:50pm (UTC)", "session", 82, "2026-12-10T20:50:00.000Z"),
    ("Current session: 2% used · 24m of 5h · resets Dec 12, 2:20am (Europe/Paris)", "session", 2, "2026-12-12T01:20:00.000Z"),
    ("Current week (all models): 91% used · day 7 of 7 · resets Dec 12, 8pm (Europe/Paris)", "weekly", 91,
     "2026-12-12T19:00:00.000Z"),
    ("Current week (all models): 86% used · resets Dec 12, 8pm (UTC)", "weekly", 86, "2026-12-12T20:00:00.000Z"),
    (" Current week (Sonnet): 12.5% used • resets Dec 12, 2026, 20:00 (UTC) ", "weekly", 12.5, "2026-12-12T20:00:00.000Z"),
    ("Current session: 0% used - resets 1am (UTC)", "session", 0, "2026-12-11T01:00:00.000Z"),
    ("Additional window: 10% used · resets unknown", "other", 10, None),
])
def test_claude_formats(line, kind, used, reset):
    r = commands.parse_claude_usage(usage(line), NOW)
    w = r.windows[0]
    assert (w["kind"], w["used_percent"], w["resets_at"]) == (kind, used, reset)
    assert r.source == "claude_usage" and r.checked_at == quota._iso(NOW)


def test_claude_all_model_windows_and_invalid_format():
    text = "Intro\nCurrent session: 82% used · resets unknown\nCurrent week (all models): 86% used · resets unknown\nCurrent week (Sonnet): 30% used · resets unknown"
    assert len(commands.parse_claude_usage(usage(text), NOW).windows) == 3
    with pytest.raises(ValueError):
        commands.parse_claude_usage(usage("A different format"), NOW)


@pytest.mark.parametrize("doc", [{"result": "anything"}, {"local_command": "usage", "total_cost_usd": 0.1},
                                 {"local_command": "other", "total_cost_usd": 0},
                                 {"local_command": "usage", "total_cost_usd": False}])
def test_claude_rejects_nonlocal_or_billable_response(doc):
    with pytest.raises(commands.UnsafeUsage):
        commands.parse_claude_usage(doc, NOW)


def test_agy_structured_remaining_fraction():
    doc = {"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": [{"buckets": [
        {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.53, "name": "Weekly"},
        {"id": "3p-5h", "window": "5h", "remaining_fraction": 1, "name": "5h"},
    ]}]}}}
    r = commands.parse_agy_usage(doc, NOW)
    assert [(w["group"], w["kind"], w["used_percent"]) for w in r.windows] == [
        ("gemini", "weekly", 47), ("third_party", "session", 0)]
    with pytest.raises(ValueError):
        commands.parse_agy_usage({"status": "SUCCESS", "response": "text only"}, NOW)


@pytest.fixture
def account(tmp_path):
    home = tmp_path / "cli"
    home.mkdir()
    return quota.Account("one", "claude", "One", homes=[home], profiles=[{"id": "one", "home": str(home)}])


def activity(account, age=0):
    return [{"profile": "one", "home_source": str(account.homes[0] / "projects" / "session.jsonl"),
             "last_at": quota._iso(NOW - timedelta(seconds=age))}]


def test_refresh_is_async_throttled_and_persistent(tmp_path, account):
    cfg = Config(data_dir=tmp_path / "data", t3_dir=tmp_path / "no-t3", quota_commands_consent="accepted",
                 quota_commands=True, quota_command_interval_minutes=15)
    manager = commands.CommandManager(cfg.data_dir)
    with patch.object(commands.threading, "Thread") as thread:
        manager.select_and_schedule(cfg, account, None, activity(account), NOW)
        thread.assert_called_once()
        thread.return_value.start.assert_called_once()
        manager.running.clear()
        manager.select_and_schedule(cfg, account, None, activity(account), NOW + timedelta(minutes=14))
        assert thread.call_count == 1
        restarted = commands.CommandManager(cfg.data_dir)
        restarted.select_and_schedule(cfg, account, None, activity(account), NOW + timedelta(minutes=14))
        assert thread.call_count == 1
        restarted.select_and_schedule(cfg, account, None, activity(account), NOW + timedelta(minutes=15))
        assert thread.call_count == 2


@pytest.mark.parametrize("age,enabled,reading_age", [(86401, True, 3600), (0, False, 3600), (0, True, 120)])
def test_refresh_requires_stale_active_and_enabled(tmp_path, account, age, enabled, reading_age):
    cfg = Config(data_dir=tmp_path, t3_dir=tmp_path / "no-t3", quota_commands_consent="accepted", quota_commands=enabled)
    r = quota.Reading("claude_usage", quota._iso(NOW - timedelta(seconds=reading_age)), [
        quota.make_window("session", "Session", 300, 10, None, NOW)])
    manager = commands.CommandManager(tmp_path)
    with patch.object(commands.threading, "Thread") as thread:
        manager.select_and_schedule(cfg, account, r, activity(account, age), NOW)
        thread.assert_not_called()


def test_wrong_home_activity_does_not_refresh(account):
    rows = activity(account)
    rows[0]["home_source"] = str(account.homes[0].parent / "different" / "session.jsonl")
    assert not commands.active(account, rows, NOW)


def test_unsafe_usage_disables_account_and_reports_warning(tmp_path, account, monkeypatch):
    cfg = Config(data_dir=tmp_path, t3_dir=tmp_path / "no-t3", quota_commands_consent="accepted", quota_commands=True)
    manager = commands.CommandManager(tmp_path)
    manager.state[account.id] = {"attempt_at": quota._iso(NOW)}
    def unsafe(*args):
        raise commands.UnsafeUsage("unsafe")
    monkeypatch.setattr(commands, "run_command", unsafe)
    manager._worker(account, NOW, cfg)
    assert manager.warning(account) == "unsafe_claude_usage"
    with patch.object(commands.threading, "Thread") as thread:
        manager.select_and_schedule(cfg, account, None, activity(account), NOW + timedelta(hours=1))
        thread.assert_not_called()
    assert commands.CommandManager(tmp_path).state[account.id]["disabled"]


def test_command_has_no_shell_secrets_or_stdin(tmp_path, account, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-placeholder")
    monkeypatch.setenv("CODEX_HOME", "different-home")
    mock = Mock(return_value=subprocess.CompletedProcess([], 0, json.dumps(usage(
        "Current session: 10% used · resets unknown")), ""))
    cfg = Config(data_dir=tmp_path, t3_dir=tmp_path / "no-t3", quota_commands_consent="accepted")
    with patch.object(commands.shutil, "which", return_value=str(tmp_path / "claude.exe")), \
            patch.object(commands.subprocess, "run", mock):
        r = REAL_RUN(account, cfg, NOW)
    args, kwargs = mock.call_args
    assert "--no-session-persistence" in args[0] and args[0][1:3] == ["-p", "/usage"]
    assert args[0][-3:] == ["--settings", '{"disableAllHooks":true}', "--strict-mcp-config"]
    assert kwargs["shell"] is False and kwargs["timeout"] == 30
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert "ANTHROPIC_API_KEY" not in kwargs["env"] and "CODEX_HOME" not in kwargs["env"]
    assert kwargs["env"]["CLAUDE_CONFIG_DIR"] == str(account.homes[0])
    assert r.windows[0]["used_percent"] == 10


def test_account_grouping_salt_and_codex_homes(tmp_path, monkeypatch):
    cfg = Config(data_dir=tmp_path / "data", t3_dir=tmp_path / "no-t3", discover_t3=False, antigravity_homes={})
    agents = []
    for name, uuid in [("first", "test-account-a"), ("second", "test-account-a"), ("third", "test-account-b")]:
        home = tmp_path / name
        home.mkdir()
        (home / ".claude.json").write_text(json.dumps({"oauthAccount": {"accountUuid": uuid,
                                                                       "emailAddress": "do-not-retain@example.invalid"}}))
        agents.append(Agent(name, "claude", str(home), label=name))
    agents += [Agent("codex", "codex", str(tmp_path / "codex-one")),
               Agent("codex", "codex", str(tmp_path / "codex-two"))]
    monkeypatch.setattr("vibeobservatory.discovery.discover_agents", lambda cfg: agents)
    result = quota.accounts(cfg)
    assert len(result) == 4 and len(result[0].homes) == 2 and len(result[0].profiles) == 2
    assert len({a.id for a in result}) == 4
    assert "test-account" not in json.dumps([asdict(a) for a in result], default=str)
    assert "do-not-retain" not in json.dumps([asdict(a) for a in result], default=str)
    cfg2 = Config(data_dir=tmp_path / "other")
    assert quota.claude_account_key(Path(agents[0].home), cfg) != quota.claude_account_key(Path(agents[0].home), cfg2)


def test_windows_and_wsl_do_not_merge_same_account(tmp_path, monkeypatch):
    cfg = Config(data_dir=tmp_path, discover_t3=False, antigravity_homes={})
    agents = [Agent("linux", "claude", "/home/test/.claude"), Agent("windows", "claude", "/mnt/c/test/.claude")]
    monkeypatch.setattr("vibeobservatory.discovery.discover_agents", lambda cfg: agents)
    monkeypatch.setattr(quota, "claude_account_key", lambda *args: "a" * 64)
    assert len(quota.accounts(cfg)) == 2


def test_fresh_t3_beats_newer_command_and_dedups_codex_home(tmp_path, monkeypatch):
    t3 = tmp_path / "t3" / "userdata"
    t3.mkdir(parents=True)
    caches = t3.parent / "caches"
    caches.mkdir()
    home = str(tmp_path / "codex")
    (t3 / "settings.json").write_text(json.dumps({"providerInstances": {"codex": {"driver": "codex", "config": {"homePath": home}}}}))
    (caches / "codex.json").write_text(json.dumps({"usageLimits": {"checkedAt": quota._iso(NOW - timedelta(minutes=10)),
        "windows": [{"kind": "session", "usedPercent": 20, "windowDurationMins": 300}]}}))
    cfg = Config(data_dir=tmp_path / "data", t3_dir=t3, antigravity_homes={}, quota_commands=True)
    agents = [Agent("codex", "codex", home, instance_id="codex"), Agent("codex", "codex", home)]
    monkeypatch.setattr("vibeobservatory.discovery.discover_agents", lambda cfg: agents)
    manager = commands.command_manager(cfg)
    manager.state["codex"] = {"reading": asdict(quota.Reading("codex_app_server", quota._iso(NOW), []))}
    with patch.object(manager, "select_and_schedule") as schedule:
        result = quota.collect(cfg, NOW)
        schedule.assert_not_called()
    assert len(result["accounts"]) == 1 and result["accounts"][0]["source"] == "t3"


def test_config_interval_defaults_and_settings(tmp_path):
    cfg = Config(data_dir=tmp_path, t3_dir=tmp_path / "no-t3")
    assert not commands.commands_enabled(cfg) and cfg.quota_command_interval_minutes == 10
    _apply(cfg, {"quota_commands_consent": "accepted", "quota_command_interval_minutes": 1, "quota_command_agy": False})
    assert cfg.quota_command_interval_minutes == 5 and not cfg.quota_command_agy
    with pytest.raises(ValueError):
        settings.SettingsIn(quota_command_interval_minutes=4)
    merged = settings.merge({}, settings.SettingsIn(quota_commands=False, quota_command_agy=False, quota_command_interval_minutes=12))
    assert merged["quota_command_interval_minutes"] == 12 and merged["quota_commands"] is False


def test_t3_does_not_block_consented_commands(tmp_path):
    t3 = tmp_path / "t3"
    t3.mkdir()
    (t3 / "settings.json").write_text("{}")
    cfg = Config(data_dir=tmp_path, t3_dir=t3, quota_commands_consent="accepted", quota_commands=True)
    assert commands.commands_enabled(cfg)


@pytest.mark.parametrize("t3_age,scheduled", [(timedelta(minutes=10), False), (timedelta(minutes=45), True)])
def test_stale_t3_reading_schedules_command(tmp_path, monkeypatch, t3_age, scheduled):
    cfg = Config(data_dir=tmp_path, t3_dir=tmp_path / "no-t3", quota_commands_consent="accepted", quota_commands=True)
    account = quota.Account("claude-a", "claude", "Claude", homes=[tmp_path / "home"], instance_id="claude")
    window = {"kind": "session", "label": "Session", "duration_mins": 300, "used_percent": 20.0,
              "remaining_percent": 80.0, "resets_at": None, "expired": False}
    t3 = Mock(read=lambda acc, now: quota.Reading("t3", quota._iso(NOW - t3_age), [window], observed=True))
    monkeypatch.setattr(quota, "sources", lambda cfg: [t3])
    monkeypatch.setattr(quota, "accounts", lambda cfg: [account])
    manager = commands.command_manager(cfg)
    with patch.object(manager, "select_and_schedule", return_value=None) as schedule:
        quota.collect(cfg, NOW)
    assert schedule.called is scheduled


def test_foreign_environment_never_runs_through_a_path_mapping(account):
    account.environment = "posix" if commands.os.name == "nt" else "windows"
    assert commands.command_home(account) is None


def test_shared_account_prefers_its_active_home(account):
    original = account.homes[0]
    account.homes.append(original.parent / "recent")
    rows = [{"home_source": str(account.homes[1] / "session.jsonl"), "last_at": quota._iso(NOW)}]
    selected = commands.preferred_account(account, rows)
    assert selected.homes[0] == account.homes[1]
    assert account.homes[0] == original


def test_quota_discovery_never_reads_orca_records(tmp_path, monkeypatch):
    cfg = Config(data_dir=tmp_path, discover_t3=False, discover_standalone=False, discover_env=False,
                 discover_detected=False, antigravity_homes={}, orchestrators_mode="manual", orchestrators_enabled=["orca"])
    def unexpected(*args):
        raise AssertionError("Orca records are not a quota source")
    monkeypatch.setattr("vibeobservatory.ingest_orca.H.read_db", unexpected)
    assert quota.accounts(cfg) == []


def test_individual_command_switches(tmp_path, account):
    cfg = Config(data_dir=tmp_path, t3_dir=tmp_path / "no-t3", quota_commands_consent="accepted",
                 quota_commands=True, quota_command_claude=False, quota_command_agy=True)
    assert not commands.query_allowed(cfg, account)
    account.driver = "gemini"
    assert commands.query_allowed(cfg, account)
    cfg.quota_command_agy = False
    assert not commands.query_allowed(cfg, account)


def test_failed_refresh_keeps_the_last_reading(tmp_path, account, monkeypatch):
    cfg = Config(data_dir=tmp_path, t3_dir=tmp_path / "no-t3", quota_commands_consent="accepted")
    manager = commands.CommandManager(tmp_path)
    reading = commands.parse_claude_usage(usage("Current session: 15% used · resets unknown"), NOW)
    manager.state[account.id] = {"attempt_at": quota._iso(NOW), "reading": asdict(reading)}
    def timeout(*args):
        raise subprocess.TimeoutExpired("claude", 30)
    monkeypatch.setattr(commands, "run_command", timeout)
    manager._worker(account, NOW, cfg)
    assert manager.warning(account) == "command_failed"
    assert manager._read(manager.state[account.id], NOW).windows[0]["used_percent"] == 15
    assert manager.state[account.id]["disabled"] is False


def test_agy_command_and_refresh_switch(tmp_path, account, monkeypatch):
    cfg = Config(data_dir=tmp_path, t3_dir=tmp_path / "no-t3", quota_commands_consent="accepted", quota_command_agy=False)
    account.driver = "gemini"
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    account.homes = [tmp_path / ".gemini" / "antigravity-cli"]
    manager = commands.CommandManager(tmp_path)
    with patch.object(commands.threading, "Thread") as thread:
        manager.select_and_schedule(cfg, account, None, activity(account), NOW)
        thread.assert_not_called()
        cfg.quota_command_agy = True
        manager.select_and_schedule(cfg, account, None, activity(account), NOW)
        thread.assert_called_once()
    doc = {"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": [{"buckets": [
        {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.9, "name": "5h"}]}]}}}
    with patch.object(commands.shutil, "which", return_value=str(tmp_path / "agy.exe")), \
            patch.object(commands.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, json.dumps(doc), "")) as run:
        result = REAL_RUN(account, cfg, NOW)
    assert run.call_args.args[0][1:] == ["usage", "--json"]
    assert result.source == "agy_usage" and result.windows[0]["used_percent"] == 10


@pytest.mark.parametrize("consent", [None, "declined"])
def test_no_consent_never_starts_subprocess(tmp_path, account, consent):
    cfg = Config(data_dir=tmp_path, t3_dir=tmp_path / "no-t3", quota_commands_consent=consent,
                 quota_commands=True, quota_command_agy=True)
    manager = commands.CommandManager(tmp_path)
    manager.state[account.id] = {}
    with patch.object(commands.subprocess, "run") as run, patch.object(commands.threading, "Thread") as thread:
        manager.select_and_schedule(cfg, account, None, activity(account), NOW)
        manager._worker(account, NOW, cfg)  # even a previously queued worker is blocked
        with pytest.raises(ValueError):
            REAL_RUN(account, cfg, NOW)
        run.assert_not_called()
        thread.assert_not_called()
    assert not commands.commands_enabled(cfg)


def test_consent_migration_accept_and_revoke(tmp_path, account, monkeypatch):
    cfg = Config(data_dir=tmp_path, t3_dir=tmp_path / "no-t3")
    _apply(cfg, {"quota_commands": True, "quota_command_agy": True})
    assert cfg.quota_commands_consent is None and not cfg.quota_commands and not cfg.quota_command_agy
    monkeypatch.setattr(settings, "discover_agents", lambda *args, **kwargs: [])
    assert settings.view(cfg)["quota_commands_consent"] is None
    for data in ({}, {"quota_commands_consent": "declined"}):
        with pytest.raises(ValueError):
            settings.merge(data, settings.SettingsIn(quota_commands=True))
        with pytest.raises(ValueError):
            settings.merge(data, settings.SettingsIn(quota_command_agy=True))
    accepted = settings.merge({}, settings.SettingsIn(quota_commands_consent="accepted"))
    assert accepted["quota_commands"] and accepted["quota_command_agy"]
    _apply(cfg, accepted)
    assert commands.commands_enabled(cfg) and settings.view(cfg)["quota_commands"]
    declined = settings.merge(accepted, settings.SettingsIn(quota_commands_consent="declined"))
    assert declined["quota_commands"] is False and declined["quota_command_agy"] is False
    # Saved revocation blocks stale in-memory Config immediately.
    (tmp_path / "config.json").write_text(json.dumps(declined))
    assert not commands.commands_enabled(cfg)
    manager = commands.CommandManager(tmp_path)
    manager.state[account.id] = {}
    blocked = Mock()
    monkeypatch.setattr(commands, "run_command", blocked)
    manager._worker(account, NOW, cfg)
    blocked.assert_not_called()


def test_accept_consent_preserves_explicit_false_switches(tmp_path, monkeypatch):
    merged = settings.merge({}, settings.SettingsIn(
        quota_commands_consent="accepted", quota_commands=True, quota_command_claude=False, quota_command_agy=True))
    assert merged["quota_commands_consent"] == "accepted"
    assert merged["quota_commands"] is True
    assert merged["quota_command_claude"] is False
    assert merged["quota_command_agy"] is True

    master_off = settings.merge({"quota_commands_consent": "declined"}, settings.SettingsIn(
        quota_commands_consent="accepted", quota_commands=False, quota_command_claude=True, quota_command_agy=False))
    assert master_off["quota_commands"] is False
    assert master_off["quota_command_claude"] is True
    assert master_off["quota_command_agy"] is False

    cfg = Config(data_dir=tmp_path, t3_dir=tmp_path / "no-t3", discover_t3=False,
                 discover_standalone=False, discover_env=False, discover_detected=False)
    monkeypatch.setattr(settings, "discover_agents", lambda *args, **kwargs: [])
    saved_view = settings.save(tmp_path, settings.SettingsIn(
        quota_commands_consent="accepted", quota_commands=True, quota_command_claude=False, quota_command_agy=True), cfg)
    assert saved_view["quota_commands_consent"] == "accepted"
    assert saved_view["quota_commands"] is True
    assert saved_view["quota_command_claude"] is False
    assert saved_view["quota_command_agy"] is True


def test_empty_t3_reading_schedules_command(tmp_path, account):
    cfg = Config(data_dir=tmp_path, t3_dir=tmp_path / "no-t3", quota_commands_consent="accepted", quota_commands=True)
    manager = commands.CommandManager(tmp_path)
    empty = quota.Reading("t3", quota._iso(NOW), [], unavailable="not_supported")
    with patch.object(commands.threading, "Thread") as thread:
        manager.select_and_schedule(cfg, account, empty, activity(account), NOW)
    thread.assert_called_once()


def test_new_consent_clears_unsafe_disable(tmp_path, account):
    manager = commands.CommandManager(tmp_path)
    manager.state[account.id] = {"disabled": True, "warning": "unsafe_claude_usage"}
    manager.clear_disabled()
    assert manager.state[account.id] == {"disabled": False, "warning": None}
    assert not commands.CommandManager(tmp_path).state[account.id]["disabled"]


def test_claude_account_key_keeps_only_account_uuid(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".claude.json").write_text(json.dumps({"oauthAccount": {"accountUuid": "u-1", "emailAddress": "x@example.com"},
                                                     "primaryApiKey": "placeholder"}))
    cfg = Config(data_dir=tmp_path / "data")
    with patch.object(quota.json, "load", wraps=quota.json.load) as load:
        key = quota.claude_account_key(home, cfg)
    assert key and len(key) == 64
    hook = load.call_args.kwargs["object_pairs_hook"]
    assert hook([("emailAddress", "x"), ("accountUuid", "u")]) == {"accountUuid": "u"}


def test_find_cli_falls_back_to_native_install_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(commands.shutil, "which", lambda name, path=None: None)
    monkeypatch.setattr(commands, "_registry_path", lambda: "")
    monkeypatch.setattr(commands.Path, "home", classmethod(lambda cls: tmp_path))
    assert commands.find_cli("claude") is None
    native = tmp_path / ".local" / "bin" / ("claude.exe" if os.name == "nt" else "claude")
    native.parent.mkdir(parents=True)
    native.write_text("")
    native.chmod(0o755)
    assert commands.find_cli("claude") == str(native)


def test_find_cli_reads_path_stored_after_server_start(tmp_path, monkeypatch):
    # An installer (e.g. agy) added its folder to the user PATH after the server started.
    folder = tmp_path / "agy" / "bin"
    folder.mkdir(parents=True)
    exe = folder / ("agy.exe" if os.name == "nt" else "agy")
    exe.write_text("")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setattr(commands, "_registry_path", lambda: str(folder))
    monkeypatch.setattr(commands.Path, "home", classmethod(lambda cls: tmp_path))
    assert Path(commands.find_cli("agy")).resolve() == exe.resolve()
