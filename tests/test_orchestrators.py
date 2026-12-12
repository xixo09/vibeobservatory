"""Synthetic harness metadata; never uses installed applications, accounts or real native ids."""
from __future__ import annotations

import builtins
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from vibeobservatory import discovery, ingest_herdr, ingest_orca, ingest_t3, pricing, quota, server, settings
from vibeobservatory import orchestrators as h
from vibeobservatory.config import CONFIG, Config, Scope, load_config
from vibeobservatory.db import init_db

TS = "2026-01-02T10:00:00.000+00:00"
EPOCH = datetime.fromisoformat(TS).timestamp()


@pytest.fixture
def setup(tmp_path, monkeypatch):
    cfg = Config(data_dir=tmp_path / "data", t3_dir=tmp_path / "t3", orca_dir=tmp_path / "orca", herdr_dir=tmp_path / "herdr",
                 discover_t3=False, discover_standalone=False, discover_env=False, discover_detected=False)
    for k in ("data_dir", "t3_dir", "t3_db", "orca_dir", "herdr_dir"):
        monkeypatch.setattr(CONFIG, k, getattr(cfg, k))
    monkeypatch.setattr(CONFIG, "orchestrators_mode", "auto")
    monkeypatch.setattr(CONFIG, "orchestrators_enabled", list(h.NAMES))
    con = init_db(cfg.db_path)
    yield cfg, con
    con.close()


def db(path, ddl, sql, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path)
    c.executescript(ddl)
    c.executemany(sql, rows)
    c.commit()
    c.close()


def session(con, sid="native-a", provider="claude", cwd="/unrelated/home", started=TS, entrypoint=None):
    con.execute("INSERT OR REPLACE INTO sessions (session_key,provider,native_id,cwd,started_at,last_at,entrypoint)"
                " VALUES (?,?,?,?,?,?,?)", (f"{provider}:{sid}", provider, sid, cwd, started, started, entrypoint))
    con.commit()


def herdr(cfg, panes=None):
    cfg.herdr_dir.mkdir(parents=True, exist_ok=True)
    f = cfg.herdr_dir / "session.json"
    f.write_text(json.dumps({"version": 3, "workspaces": [{"id": "space-a", "custom_name": "Demo",
        "worktree_space": {"repo_root": "/demo/repo", "checkout_path": "/demo/worktree", "label": "feature"},
        "tabs": [{"panes": panes or {"0": {"cwd": "/different/home", "managed_agent_kind": "claude",
             "agent_session": {"agent": "claude", "kind": "id", "value": "native-a", "source": "hook"}}}}]}]}), encoding="utf-8")
    os.utime(f, (EPOCH, EPOCH))
    return f


def orca_records(cfg):
    rows = []
    for provider, sid in (("claude", "native-a"), ("codex", "native-b")):
        record = {"provider": provider, "location": {"workspaceId": "repo-a::/demo/tree", "workspaceKind": "worktree"},
            "createdAt": EPOCH * 1000, "updatedAt": EPOCH * 1000,
            "accountHome": {"variable": "CLAUDE_CONFIG_DIR" if provider == "claude" else "CODEX_HOME", "path": f"/demo/{provider}-home"},
            "providerHandleChain": [{"kind": "created", "handle": {"sessionId" if provider == "claude" else "threadId": sid}}],
            "prompt": "NEVER_RETAIN_PROMPT", "env": {"PRIVATE_VAR": "NEVER_RETAIN_ENV"}}
        rows.append((f"orca-{provider}", json.dumps(record)))
    db(cfg.orca_dir / "agent-session-domain.db", "CREATE TABLE agent_session_records(session_id TEXT,record_json TEXT)",
       "INSERT INTO agent_session_records VALUES (?,?)", rows)


def test_orca_records_native_links_homes_and_privacy(setup):
    cfg, con = setup
    orca_records(cfg)
    session(con)
    session(con, "native-b", "codex")
    before = {p.relative_to(cfg.orca_dir): (p.stat().st_mtime_ns, p.read_bytes()) for p in cfg.orca_dir.rglob("*") if p.is_file()}
    result = ingest_orca.refresh(con)
    assert result["links"] == 2
    assert {tuple(r) for r in con.execute("SELECT provider,native_id,evidence,relation,local FROM session_orchestrator_links")} == {
        ("claude", "native-a", "observed", "created", 1), ("codex", "native-b", "observed", "created", 1)}
    assert con.execute("SELECT worktree FROM orchestrator_contexts LIMIT 1").fetchone()[0] == "/demo/tree"
    assert len(ingest_orca.homes(cfg)) == 2
    assert {a.driver for a in discovery.candidates(cfg) if a.source == "orca"} == {"claude", "codex"}
    after = {p.relative_to(cfg.orca_dir): (p.stat().st_mtime_ns, p.read_bytes()) for p in cfg.orca_dir.rglob("*") if p.is_file()}
    assert before == after
    assert not list(cfg.data_dir.glob("harness-read-*"))
    assert "NEVER_RETAIN" not in repr(h._DB_CACHE)
    assert "NEVER_RETAIN" not in " ".join(con.iterdump())


def test_orca_identities_and_status_nul_key(setup):
    cfg, con = setup
    db(cfg.orca_dir / "agent-hooks" / "agent-identities.db", """
        CREATE TABLE identities(orca_session_id TEXT,agent TEXT,created_at INTEGER);
        CREATE TABLE provider_links(execution_host TEXT,wsl_distro TEXT,agent TEXT,provider_session_id TEXT,locator TEXT,orca_session_id TEXT);
        INSERT INTO identities VALUES ('identity-a','codex',1767348000000);
        """, "INSERT INTO provider_links VALUES (?,?,?,?,?,?)", [("local", None, "codex", "terminal-native", "unused", "identity-a")])
    value = {"paneKey": "panel-a", "worktreeId": "repo::/demo/tree", "tabId": "tab-a", "source": "codex",
        "agentPresence": {"agent": "codex", "session": "identity-a"}, "connectionId": None,
        "providerSession": {"id": "terminal-native", "cwd": "/home/demo"}, "receivedAt": EPOCH * 1000,
        "payload": {"state": "blocked", "prompt": "NEVER_RETAIN_PROMPT", "toolInput": "NEVER_RETAIN_ARGS"}}
    db(cfg.orca_dir / "agent-hooks" / "last-status.db", "CREATE TABLE rows(key TEXT,seq INTEGER,value TEXT)",
       "INSERT INTO rows VALUES (?,?,?)", [("entry\x00panel-a", 1, json.dumps(value)), ("unrelated", 2, "{}")])
    session(con, "terminal-native", "codex")
    ingest_orca.refresh(con)
    links = h.session_links(con, "codex", "terminal-native")
    assert {item["source"] for item in links} == {"provider_links", "last_status"}
    pane = next(item for item in links if item["source"] == "last_status")
    assert (pane["pane"], pane["state"], pane["worktree"]) == ("panel-a", "blocked", "/demo/tree")
    assert "NEVER_RETAIN" not in repr(h._DB_CACHE)


def test_herdr_observed_without_cwd_match_and_provider_collision(setup):
    cfg, con = setup
    herdr(cfg)
    session(con)
    session(con, provider="codex")
    ingest_herdr.refresh(con)
    assert len(h.session_links(con, "claude", "native-a")) == 1
    assert not h.session_links(con, "codex", "native-a")
    link = h.session_links(con, "claude", "native-a")[0]
    assert (link["evidence"], link["worktree"], link["cwd"], link["pane"]) == ("observed", "/demo/worktree", "/different/home", "0")


@pytest.mark.parametrize("count,expected", [(0, 0), (1, 1), (2, 0)])
def test_inferred_only_unique_candidate_and_retracted_on_ambiguity(setup, count, expected):
    cfg, con = setup
    herdr(cfg, {"0": {"cwd": "/demo/tree", "managed_agent_kind": "claude"}})
    for i in range(count):
        session(con, f"candidate-{i}", cwd="/demo/tree")
    ingest_herdr.refresh(con)
    rows = con.execute("SELECT evidence,local FROM session_orchestrator_links").fetchall()
    assert len(rows) == expected
    if expected:
        assert tuple(rows[0]) == ("inferred", 0)
        session(con, "extra", cwd="/demo/tree")
        ingest_herdr.refresh(con)
        assert not con.execute("SELECT 1 FROM session_orchestrator_links").fetchone()


def test_inference_requires_time_and_unique_pane_and_never_overrides_id(setup):
    cfg, con = setup
    session(con, cwd="/demo/tree")
    for panes in (
        {"0": {"cwd": "/demo/tree", "managed_agent_kind": "claude"}, "1": {"cwd": "/demo/tree", "managed_agent_kind": "claude"}},
        {"0": {"cwd": "/demo/tree", "agent_session": {"agent": "claude", "kind": "id", "value": "not-imported"}}},
    ):
        herdr(cfg, panes)
        # Force the synthetic file signature to change even with the same timestamp and length.
        ingest_herdr._CACHE.clear()
        ingest_herdr.refresh(con)
        assert not h.session_links(con, "claude", "native-a")
    con.execute("DELETE FROM session_orchestrator_links")
    con.execute("UPDATE sessions SET started_at='2025-01-01T10:00:00Z'")
    herdr(cfg, {"0": {"cwd": "/demo/tree", "managed_agent_kind": "claude"}})
    ingest_herdr._CACHE.clear()
    ingest_herdr.refresh(con)
    assert not con.execute("SELECT 1 FROM session_orchestrator_links").fetchone()


def test_cache_mtime_change_and_no_runtime_open(setup, monkeypatch):
    cfg, con = setup
    orca_records(cfg)
    herdr(cfg)
    (cfg.orca_dir / "orca-runtime.json").write_text('{"authToken":"MUST_NOT_OPEN"}', encoding="utf-8")
    original = builtins.open

    def guarded(file, *args, **kwargs):
        assert Path(file).name != "orca-runtime.json"
        return original(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", guarded)
    ingest_orca.refresh(con)
    ingest_herdr.refresh(con)
    with patch.object(h.SqliteSource, "connect", side_effect=AssertionError("uncached DB read")), patch.object(Path, "read_text", side_effect=AssertionError("uncached JSON read")):
        ingest_orca.refresh(con)
        ingest_herdr.refresh(con)
    c = sqlite3.connect(cfg.orca_dir / "agent-session-domain.db")
    c.execute("UPDATE agent_session_records SET record_json=json_set(record_json,'$.providerHandleChain[0].handle.sessionId','changed-native') WHERE session_id='orca-claude'")
    c.commit()
    c.close()
    ingest_orca.refresh(con)
    assert h.session_links(con, "claude", "changed-native")


def test_selector_auto_manual_save_and_absence(setup, monkeypatch):
    cfg, con = setup
    assert not any(h.enabled(cfg, n) for n in h.NAMES)
    assert ingest_orca.refresh(con) == {"status": "disabled"}
    assert ingest_herdr.refresh(con) == {"status": "disabled"}
    assert ingest_t3.refresh(con)["t3"] == "missing"
    cfg.orca_dir.mkdir()
    assert not h.detected(cfg, "orca") and not h.enabled(cfg, "orca")
    (cfg.orca_dir / "agent-session-domain.db").touch()
    assert h.detected(cfg, "orca") and h.enabled(cfg, "orca")
    cfg.orchestrators_mode, cfg.orchestrators_enabled = "manual", ["herdr"]
    assert not h.enabled(cfg, "orca") and h.enabled(cfg, "herdr")
    monkeypatch.setattr(CONFIG, "orchestrators_mode", "manual")
    monkeypatch.setattr(CONFIG, "orchestrators_enabled", [])
    with patch.object(ingest_t3, "t3_source", side_effect=AssertionError("T3 opened")), patch.object(h, "read_db", side_effect=AssertionError("Orca opened")), patch.object(h, "read_json", side_effect=AssertionError("Herdr opened")):
        assert ingest_t3.refresh(con)["t3"] == "disabled"
        assert ingest_orca.refresh(con)["status"] == "disabled"
        assert ingest_herdr.refresh(con)["status"] == "disabled"
        assert not ingest_orca.homes(CONFIG)
    payload = settings.SettingsIn(orchestrators={"mode": "manual", "enabled": ["herdr"]})
    # No discovery of real profiles during the round-trip.
    (cfg.data_dir / "config.json").write_text(json.dumps({"discovery": {"t3": False, "standalone": False, "env": False, "detected": False}, "orca_dir": str(cfg.orca_dir), "herdr_dir": str(cfg.herdr_dir)}), encoding="utf-8")
    result = settings.save(cfg.data_dir, payload, cfg)
    assert result["orchestrators"]["enabled"] == ["herdr"]
    assert load_config(cfg.data_dir, discover=False).orchestrators_mode == "manual"
    with pytest.raises(ValidationError):
        settings.SettingsIn(orchestrators={"mode": "manual", "enabled": ["unknown"]})


def test_entrypoint_without_installation_api_origin_and_map(setup, monkeypatch):
    cfg, con = setup
    monkeypatch.setattr(CONFIG, "db_path", cfg.db_path)
    now = datetime.now(timezone.utc).isoformat()
    session(con, started=now, entrypoint="orca")
    session(con, "codex-native", "codex", started=now, entrypoint="orca_desktop")
    ingest_orca.refresh_entrypoints(con)
    assert server.session_detail("claude:native-a", limit=10)["session"]["orchestrators"][0]["evidence"] == "observed"
    assert server.session_detail("claude:native-a", limit=10)["session"]["origin"] == "unknown"
    herdr(cfg)
    ingest_herdr.refresh(con)
    assert server.session_detail("claude:native-a", limit=10)["session"]["origin"] == "local"
    summary = server.summaries(["claude:native-a"])[0]
    assert {item["orchestrator"] for item in summary["orchestrators"]} == {"orca", "herdr"}
    mapped = server.resource_map(minutes=60)["outside"]
    assert any(s["session_key"] == "claude:native-a" and s["orchestrators"] for s in mapped)


def test_disabled_t3_skips_discovery_prices_and_quota_cache(setup):
    cfg, con = setup
    cfg.t3_dir.mkdir()
    cfg.discover_t3 = True
    cfg.discover_standalone = cfg.discover_env = cfg.discover_detected = False
    cfg.orchestrators_mode, cfg.orchestrators_enabled = "manual", []
    with patch.object(discovery, "read_t3_settings", side_effect=AssertionError("T3 settings read")), \
            patch.object(pricing, "rates_path", side_effect=AssertionError("T3 rates read")), \
            patch.object(quota, "_t3_instances", side_effect=AssertionError("T3 instances read")), \
            patch.object(quota._cache, "load", side_effect=AssertionError("T3 quota read")):
        assert not discovery.candidates(cfg)
        assert pricing.load(cfg) is None
        assert not quota.accounts(cfg)
        assert quota.sources(cfg)[0].cached("some-account") is None


def test_disabled_t3_leaves_fleet_and_sessions(setup, monkeypatch):
    cfg, con = setup
    monkeypatch.setattr(CONFIG, "db_path", cfg.db_path)
    cfg.t3_dir.mkdir()
    (cfg.t3_dir / "settings.json").write_text("{}", encoding="utf-8")
    now = datetime.now(timezone.utc).isoformat()
    session(con, started=now)
    con.execute("UPDATE sessions SET agent_kind = 'main', source_file = ? WHERE session_key = 'claude:native-a'",
                (str(cfg.data_dir / "native-a.jsonl"),))
    con.execute("INSERT INTO t3_projects (project_id, title) VALUES ('project-a', 'Demo project')")
    con.execute("INSERT INTO t3_threads (thread_id, title, project_id, project_title, created_at)"
                " VALUES ('thread-a', 'Demo thread', 'project-a', 'Demo project', ?)", (now,))
    con.execute("INSERT INTO t3_native (native_id, thread_id) VALUES ('native-a', 'thread-a')")
    con.commit()
    fleet = server._fleet(60)
    assert [a["thread_id"] for a in fleet["agents"]] == ["thread-a"] and fleet["projects"]
    assert server.session_detail("claude:native-a", limit=10)["session"]["t3_thread_id"] == "thread-a"

    def stats_project():
        return {r["session_key"]: r["project"] for r in server.db().execute(server.STATS_SESSIONS_SQL)}["claude:native-a"]

    assert stats_project() == "Demo project"
    monkeypatch.setattr(CONFIG, "orchestrators_mode", "manual")
    monkeypatch.setattr(CONFIG, "orchestrators_enabled", [])
    fleet = server._fleet(60)
    assert not fleet["agents"] and "project-a" not in {p["id"] for p in fleet["projects"]}
    assert [s["session_key"] for s in fleet["outside"]] == ["claude:native-a"]
    detail = server.session_detail("claude:native-a", limit=10)["session"]
    assert detail["t3_thread_id"] is None and detail["project_id"].startswith("local:")
    assert stats_project() != "Demo project"


def link_context(con, harness, sid, context_id, worktree):
    con.execute("INSERT OR REPLACE INTO orchestrator_contexts(orchestrator,context_id,workspace,worktree,label)"
                " VALUES (?,?,?,?,NULL)", (harness, context_id, "/demo/repo", worktree))
    con.execute("INSERT INTO session_orchestrator_links(orchestrator,provider,native_id,context_id,relation,evidence,"
                "source,observed_at,local) VALUES (?,'claude',?,?,'associated','observed','fixture',?,1)",
                (harness, sid, context_id, TS))
    con.commit()


@pytest.mark.parametrize("harness", ["orca", "herdr"])
def test_disabled_orca_and_herdr_leave_fleet_sessions_and_detail(setup, monkeypatch, harness):
    cfg, con = setup
    monkeypatch.setattr(CONFIG, "db_path", cfg.db_path)
    now = datetime.now(timezone.utc).isoformat()
    session(con, started=now)
    con.execute("UPDATE sessions SET agent_kind = 'main' WHERE session_key = 'claude:native-a'")
    link_context(con, harness, "native-a", "ctx-a", "/demo/trees/feature")
    monkeypatch.setattr(CONFIG, "orchestrators_mode", "manual")
    monkeypatch.setattr(CONFIG, "orchestrators_enabled", [harness])
    # Only the orchestrator link makes this Claude session local, so it is in the fleet.
    fleet = server._fleet(60)
    assert [s["session_key"] for s in fleet["outside"]] == ["claude:native-a"]
    assert fleet["outside"][0]["workspace"]["orchestrator"] == harness
    listed = server.sessions(origin="local")["sessions"]
    assert [s["orchestrators"][0]["orchestrator"] for s in listed] == [harness]
    detail = server.session_detail("claude:native-a", limit=10)["session"]
    assert detail["orchestrators"] and h.LABELS[harness] in detail["project"]
    monkeypatch.setattr(CONFIG, "orchestrators_enabled", [])
    assert not server._fleet(60)["outside"]  # the link no longer marks the session as local
    assert not server.sessions(origin="local")["sessions"]
    listed = server.sessions()["sessions"]
    assert listed[0]["origin"] == "unknown" and not listed[0]["orchestrators"]
    detail = server.session_detail("claude:native-a", limit=10)["session"]
    assert not detail["orchestrators"] and "workspace" not in detail
    assert h.LABELS[harness] not in detail["project"]
    # The rows stay in the database; switching the orchestrator back on shows them again.
    assert con.execute("SELECT COUNT(*) FROM session_orchestrator_links").fetchone()[0] == 1
    monkeypatch.setattr(CONFIG, "orchestrators_enabled", [harness])
    assert server.session_detail("claude:native-a", limit=10)["session"]["orchestrators"]


@pytest.mark.parametrize("harness", ["orca", "herdr"])
def test_same_worktree_from_different_folders_is_one_project(setup, monkeypatch, harness):
    cfg, con = setup
    monkeypatch.setattr(CONFIG, "db_path", cfg.db_path)
    for sid, cwd in (("native-a", "/home/demo-user"), ("native-b", "/demo/trees/feature/sub")):
        session(con, sid, cwd=cwd)
        link_context(con, harness, sid, "ctx-" + sid, "/demo/trees/feature")
    listed = {s["native_id"]: s for s in server.sessions()["sessions"]}
    assert listed["native-a"]["project_id"] == listed["native-b"]["project_id"]
    assert listed["native-a"]["project"] == f"feature · {h.LABELS[harness]}"
    assert "demo-user" not in listed["native-a"]["project"]


def test_orca_resume_chain_and_wal_only_update(setup):
    cfg, con = setup
    orca_records(cfg)
    source = cfg.orca_dir / "agent-session-domain.db"
    writer = sqlite3.connect(source)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        ingest_orca.refresh(con)
        previous = h.stamp(source)
        record = {"provider": "claude", "location": {"workspaceId": "repo::/demo/tree"},
            "providerHandleChain": [
                {"reason": "created", "handle": {"sessionId": "chain-first", "environment": "NEVER_RETAIN_ENV"}},
                {"reason": "resumed", "handle": {"sessionId": "chain-resumed"}},
            ]}
        writer.execute("UPDATE agent_session_records SET record_json=? WHERE session_id='orca-claude'", (json.dumps(record),))
        writer.commit()
        assert h.stamp(source) == previous
        before = {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in cfg.orca_dir.iterdir() if p.is_file()}
        ingest_orca.refresh(con)
        after = {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in cfg.orca_dir.iterdir() if p.is_file()}
        assert before == after
        assert h.session_links(con, "claude", "chain-first")[0]["relation"] == "created"
        assert h.session_links(con, "claude", "chain-resumed")[0]["relation"] == "resumed"
        assert "NEVER_RETAIN" not in repr(h._DB_CACHE)
    finally:
        writer.close()


def test_no_inference_for_observed_session_or_invalid_native_hint(setup):
    cfg, con = setup
    session(con, cwd="/demo/tree")
    herdr(cfg, {"0": {"cwd": "/demo/tree", "managed_agent_kind": "claude"},
               "1": {"cwd": "/other/home", "agent_session": {"agent": "claude", "kind": "id", "value": "native-a"}}})
    ingest_herdr.refresh(con)
    assert [r[0] for r in con.execute("SELECT evidence FROM session_orchestrator_links")] == ["observed"]
    con.execute("DELETE FROM session_orchestrator_links")
    herdr(cfg, {"0": {"cwd": "/demo/tree", "managed_agent_kind": "claude", "agent_session": {"kind": "id", "value": "bad\nvalue"}}})
    ingest_herdr._CACHE.clear()
    ingest_herdr.refresh(con)
    assert not con.execute("SELECT 1 FROM session_orchestrator_links").fetchone()


def test_detected_requires_marker_file(setup):
    cfg, _con = setup
    for name in h.NAMES:
        h.data_path(cfg, name).mkdir(parents=True, exist_ok=True)
    for name in h.NAMES:
        assert not h.detected(cfg, name)
        assert not h.enabled(cfg, name)
    assert all(not item["detected"] and not item["enabled"] for item in h.view(cfg)["available"])
    assert all(not item["detected"] and not item["enabled"] for item in server._fleet_sources())
    for name, marker in (("t3", "settings.json"), ("orca", "agent-hooks/last-status.db"), ("herdr", "session.json")):
        path = h.data_path(cfg, name) / marker
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    for name in h.NAMES:
        assert h.detected(cfg, name)
        assert h.enabled(cfg, name)
    assert all(item["detected"] and item["enabled"] for item in h.view(cfg)["available"])
    assert all(item["detected"] and item["enabled"] for item in server._fleet_sources())


def test_unavailable_or_malformed_sources_degrade(setup):
    cfg, con = setup
    cfg.orca_dir.mkdir()
    cfg.herdr_dir.mkdir()
    assert ingest_orca.refresh(con) == {"status": "disabled"}
    assert ingest_herdr.refresh(con) == {"status": "disabled"}
    (cfg.orca_dir / "agent-session-domain.db").write_bytes(b"not a sqlite database")
    assert ingest_orca.refresh(con)["degraded"] == ["agent-session-domain.db"]
    f = herdr(cfg)
    f.write_text('{"version":4,"workspaces":[]}', encoding="utf-8")
    with pytest.raises(ValueError, match="unsupported Herdr"):
        ingest_herdr.read(cfg)


def test_herdr_new_native_session_does_not_replace_old_context(setup):
    cfg, con = setup
    herdr(cfg)
    ingest_herdr.refresh(con)
    herdr(cfg, {"0": {"cwd": "/new/home", "agent_session": {"kind": "id", "agent": "claude", "value": "native-new"}}})
    ingest_herdr._CACHE.clear()
    ingest_herdr.refresh(con)
    assert h.session_links(con, "claude", "native-a")[0]["cwd"] == "/different/home"
    assert h.session_links(con, "claude", "native-a")[0]["active"] == 0
    assert h.session_links(con, "claude", "native-new")[0]["active"] == 1


def test_orca_title_only_fills_sessions_without_one(setup):
    cfg, con = setup
    rows = []
    for provider, sid in (("codex", "native-b"), ("claude", "native-a")):
        rows.append((f"orca-{provider}", json.dumps({"provider": provider, "conversationName": f"Chat {provider}",
            "location": {"workspaceId": "repo-a::/demo/tree"}, "createdAt": EPOCH * 1000,
            "providerHandleChain": [{"kind": "created", "handle": {"sessionId" if provider == "claude" else "threadId": sid}}]})))
    db(cfg.orca_dir / "agent-session-domain.db", "CREATE TABLE agent_session_records(session_id TEXT,record_json TEXT)",
       "INSERT INTO agent_session_records VALUES (?,?)", rows)
    session(con, "native-b", "codex")
    session(con)
    con.execute("UPDATE sessions SET title='Own title' WHERE provider='claude'")
    ingest_orca.refresh(con)
    titles = dict(con.execute("SELECT provider,title FROM sessions"))
    assert titles == {"codex": "Chat codex", "claude": "Own title"}


def test_orca_title_is_not_shown_for_excluded_paths_or_labelled_clients(setup, monkeypatch):
    cfg, con = setup
    monkeypatch.setattr(CONFIG, "scopes", [Scope(root="/clients", kind="client", label_mode="label")])
    monkeypatch.setattr(CONFIG, "exclude_markers", ["HiddenProject"])
    rows = []
    for sid, tree in (("hidden", "/work/HiddenProject"), ("client", "/clients/ExampleClient/repo"), ("plain", "/work/demo")):
        rows.append((f"orca-{sid}", json.dumps({"provider": "codex", "conversationName": f"Chat {sid}",
            "location": {"workspaceId": f"repo::{tree}"}, "createdAt": EPOCH * 1000,
            "providerHandleChain": [{"kind": "created", "handle": {"threadId": sid}}]})))
    db(cfg.orca_dir / "agent-session-domain.db", "CREATE TABLE agent_session_records(session_id TEXT,record_json TEXT)",
       "INSERT INTO agent_session_records VALUES (?,?)", rows)
    session(con, "hidden", "codex", cwd="/home/user")  # a terminal that started in home: the worktree still counts
    session(con, "client", "codex", cwd="/clients/ExampleClient/repo")
    session(con, "plain", "codex", cwd="/work/demo")
    con.execute("UPDATE sessions SET scope='client' WHERE native_id='client'")
    ingest_orca.refresh(con)
    titles = dict(con.execute("SELECT native_id,title FROM sessions"))
    assert titles == {"hidden": None, "client": None, "plain": "Chat plain"}


@pytest.mark.parametrize("label,expected", [("demo", "demo · Herdr"), ("Demo", "demo · Herdr"),
                                            ("other", "demo · Herdr · other")])
def test_local_project_does_not_repeat_a_workspace_named_like_its_folder(label, expected):
    s = {"project_label": "demo", "cwd": "/work/demo",
         "orchestrators": [{"orchestrator": "herdr", "context_id": "c1", "label": label,
                            "workspace": None, "worktree": None, "evidence": "observed"}]}
    server._local_project(s)
    assert s["project"] == expected


def test_context_respects_client_labels_and_excluded_paths(setup, monkeypatch):
    cfg, con = setup
    monkeypatch.setattr(CONFIG, "scopes", [Scope(root="/clients", kind="client", label_mode="label")])
    labelled = h.context("panel-a", worktree="/clients/ExampleClient/repo", cwd="/clients/ExampleClient/repo", label="ExampleClient delivery")
    assert "ExampleClient" not in repr(labelled)
    monkeypatch.setattr(CONFIG, "exclude_markers", ["HiddenProject"])
    excluded = h.context("panel-b", worktree="/work/HiddenProject", cwd="/work/HiddenProject", label="HiddenProject")
    assert "HiddenProject" not in repr(excluded)


def test_inferred_link_survives_later_state_changes(setup):
    cfg, con = setup
    f = herdr(cfg, {"0": {"cwd": "/demo/tree", "managed_agent_kind": "claude"}})
    session(con, "only", cwd="/demo/tree")
    ingest_herdr.refresh(con)
    assert len(h.session_links(con, "claude", "only")) == 1
    os.utime(f, (EPOCH + 3600, EPOCH + 3600))  # Herdr rewrites session.json an hour later
    ingest_herdr.refresh(con)
    links = h.session_links(con, "claude", "only")
    assert len(links) == 1 and links[0]["evidence"] == "inferred"
