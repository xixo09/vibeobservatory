"""Per-machine Claude evidence, derived fleet projects and metadata-only home copy detection."""
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from vibeobservatory import discovery, local_registry, server, settings, tail
from vibeobservatory.config import Config, Profile
from vibeobservatory.db import init_db

from .asgi_util import http


@pytest.fixture
def setup(tmp_path, monkeypatch):
    home = tmp_path / "claude-main"
    home.mkdir()
    cfg = Config(data_dir=tmp_path / "data", t3_dir=tmp_path / "empty-t3", orca_dir=tmp_path / "orca",
                 herdr_dir=tmp_path / "herdr", claude_profiles={"main": home}, discover_t3=False,
                 discover_standalone=False, discover_env=False, discover_detected=False)
    monkeypatch.setattr(local_registry, "CONFIG", cfg)
    monkeypatch.setattr(server, "CONFIG", cfg)
    con = init_db(cfg.db_path)
    yield cfg, home, con
    con.close()


def session(con, sid, project="Demo", cwd="/work/demo", provider="claude", kind="main"):
    now = datetime.now(timezone.utc).isoformat()
    con.execute("INSERT INTO sessions (session_key,provider,profile,native_id,project_label,cwd,last_at,started_at,agent_kind)"
                " VALUES (?,?,?,?,?,?,?,?,?)", (f"{provider}:{sid}", provider, "main", sid, project, cwd, now, now, kind))
    con.commit()


def get_api(path):
    status, _, body = http(server.app, "GET", path, headers={"host": "127.0.0.1:8765"})
    assert status == 200, body
    return json.loads(body)


@pytest.mark.parametrize("marker", ["sessions", "session-env", "file-history", "history.jsonl"])
def test_each_local_marker_with_provenance_and_no_prompt_storage(setup, marker):
    cfg, home, con = setup
    session(con, "local-a")
    session(con, "synced-only")
    if marker == "history.jsonl":
        (home / marker).write_text(json.dumps({"sessionId": "local-a", "display": "NEVER_RETAIN_DISPLAY",
                                               "pastedContents": {"1": "NEVER_RETAIN_PASTE"}}) + "\n", encoding="utf-8")
    elif marker == "sessions":
        (home / marker).mkdir()
        (home / marker / "live.json").write_text(json.dumps({"sessionId": "local-a", "entrypoint": "cli"}), encoding="utf-8")
    else:
        (home / marker / "local-a").mkdir(parents=True)
        (home / marker / "not-a-directory").touch()
    local_registry.refresh(con)
    con.commit()
    row = con.execute("SELECT native_id,source,evidence FROM local_sessions").fetchone()
    assert tuple(row) == ("local-a", marker, "observed")
    data = get_api("/api/sessions?origin=local")
    assert [s["native_id"] for s in data["sessions"]] == ["local-a"]
    assert server.summaries(["claude:synced-only"])[0]["origin"] == "unknown"
    assert "NEVER_RETAIN" not in " ".join(con.iterdump())
    assert "NEVER_RETAIN" not in repr(local_registry.__dict__)


def test_history_incremental_partial_malformed_truncation_and_restart(setup):
    cfg, home, con = setup
    file = home / "history.jsonl"
    file.write_bytes(b'bad json\n[]\n{"sessionId": 42}\n{"sessionId":"one","display":"PRIVATE_TEXT"}\n')
    assert local_registry.refresh(con) == 1
    con.commit()
    with patch.object(tail, "_read", side_effect=AssertionError("unchanged history was reread")):
        assert local_registry.refresh(con) == 0
    with file.open("ab") as stream:
        stream.write(b'{"sessionId":"two","pastedContents":"PRIVATE_PASTE"}')
    local_registry.refresh(con)
    assert con.execute("SELECT COUNT(*) FROM local_sessions").fetchone()[0] == 1
    with file.open("ab") as stream:
        stream.write(b"\n")
    local_registry.refresh(con)
    con.commit()
    # Offsets survive a fresh collector connection; no process-global prompt cache.
    other = sqlite3.connect(cfg.db_path)
    other.row_factory = sqlite3.Row
    try:
        with patch.object(tail, "_read", side_effect=AssertionError("persisted offset ignored")):
            assert local_registry.refresh(other) == 0
    finally:
        other.close()
    file.write_bytes(b'{"sessionId":"three"}\n')
    local_registry.refresh(con)
    assert {r[0] for r in con.execute("SELECT native_id FROM local_sessions")} == {"one", "two", "three"}
    assert "PRIVATE_" not in " ".join(con.iterdump())


def test_local_marker_migration_preserves_existing_registry(tmp_path):
    path = tmp_path / "old.sqlite"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE local_sessions (native_id TEXT PRIMARY KEY,profile TEXT,host TEXT,entrypoint TEXT,"
                "first_seen TEXT,last_seen TEXT)")
    old.execute("INSERT INTO local_sessions(native_id,entrypoint) VALUES ('old','cli')")
    old.commit()
    old.close()
    con = init_db(path)
    try:
        assert tuple(con.execute("SELECT native_id,source,evidence,entrypoint FROM local_sessions").fetchone()) == (
            "old", "sessions", "observed", "cli")
    finally:
        con.close()


@pytest.mark.parametrize("endpoint", ["/api/agents", "/api/map"])
def test_fleet_without_t3_derives_projects_and_excludes_synced_sessions(setup, endpoint):
    cfg, home, con = setup
    for sid, label, cwd in (("one", "Demo", "/work/demo"), ("two", "Demo", "/work/demo"),
                            ("three", None, r"C:\work\other"), ("synced-only", "Foreign", "/work/foreign")):
        session(con, sid, label, cwd)
    for sid in ("one", "two", "three"):
        (home / "session-env" / sid).mkdir(parents=True)
    local_registry.refresh(con)
    con.commit()
    data = get_api(endpoint)
    assert not data["agents"]  # T3 threads are never fabricated.
    assert data["empty_state"] is None
    groups = {p["title"]: p for p in data["projects"]}
    assert {title: p["local_sessions"] for title, p in groups.items()} == {"Demo": 2, "other": 1}
    assert all(p["source"] == "local" and p["evidence"] == "inferred" for p in groups.values())
    assert {s["project_id"] for s in data["outside"]} == {p["id"] for p in groups.values()}
    assert len(data["outside"]) == 3


@pytest.mark.parametrize("harness", ["orca", "herdr"])
def test_workspace_context_preserved_in_fleet_and_map(setup, harness):
    cfg, home, con = setup
    session(con, "workspace-session")
    con.execute("INSERT INTO orchestrator_contexts(orchestrator,context_id,workspace,worktree,label) VALUES (?,?,?,?,?)",
                (harness, "space:0", "/repo/demo", "/trees/feature", "Feature space"))
    con.execute("INSERT INTO session_orchestrator_links(orchestrator,provider,native_id,context_id,relation,evidence,"
                "source,observed_at,local) VALUES (?,'claude','workspace-session','space:0','associated','observed',"
                "'fixture','2026-01-01',1)", (harness,))
    con.commit()
    for endpoint in ("/api/agents", "/api/map"):
        data = get_api(endpoint)
        local = data["outside"][0]
        assert local["workspace"]["worktree"] == "/trees/feature"
        assert local["workspace"]["evidence"] == "observed"
        assert harness.title() in local["project"] and "Feature space" in local["project"]
        assert local["project_id"] == data["projects"][0]["id"]


def test_repeated_project_labels_have_distinct_ids_for_distinct_directories(setup):
    cfg, home, con = setup
    for sid, cwd in (("one", "/work/one/demo"), ("two", "/work/two/demo")):
        session(con, sid, "Demo", cwd, provider="codex")
    projects = get_api("/api/agents")["projects"]
    assert len(projects) == 2
    assert projects[0]["title"] == projects[1]["title"] == "Demo"
    assert projects[0]["id"] != projects[1]["id"]


@pytest.mark.parametrize("endpoint", ["/api/agents", "/api/map"])
def test_empty_fleet_api_explains_available_sources(setup, endpoint):
    cfg, home, con = setup
    cfg.t3_dir.mkdir()  # An explicit but empty T3 directory is not a detection.
    cfg.herdr_dir.mkdir()
    (cfg.herdr_dir / "session.json").write_text("{}", encoding="utf-8")
    cfg.orca_dir.mkdir()
    (cfg.orca_dir / "agent-session-domain.db").touch()
    cfg.orchestrators_mode = "manual"
    cfg.orchestrators_enabled = ["herdr"]
    data = get_api(endpoint)
    assert data["empty_state"]["reason"] == "no_active_sessions"
    assert data["empty_state"]["sources"] == [
        {"id": "t3", "label": "T3 Code", "detected": False, "enabled": False},
        {"id": "orca", "label": "Orca", "detected": True, "enabled": False},
        {"id": "herdr", "label": "Herdr", "detected": True, "enabled": True}]


def test_t3_multiple_native_sessions_keep_the_existing_project(setup):
    cfg, home, con = setup
    cfg.t3_dir.mkdir()
    (cfg.t3_dir / "settings.json").write_text("{}", encoding="utf-8")  # T3 rows are shown only while T3 is detected.
    con.execute("INSERT INTO t3_projects(project_id,title,pinned) VALUES ('t3-project','T3 project',1)")
    con.execute("INSERT INTO t3_threads(thread_id,title,project_id,project_title,run_status)"
                " VALUES ('t3-thread','Example','t3-project','T3 project','completed')")
    for sid in ("older", "newer"):
        session(con, sid)
        con.execute("INSERT INTO t3_native(native_id,thread_id) VALUES (?,'t3-thread')", (sid,))
    con.commit()
    for endpoint in ("/api/agents", "/api/map"):
        data = get_api(endpoint)
        assert len(data["agents"]) == len(data["outside"]) == len(data["projects"]) == 1
        assert data["projects"][0]["id"] == data["outside"][0]["project_id"] == "t3-project"
        assert data["projects"][0]["pinned"]
        assert data["outside"][0]["project"] == "T3 project"


def claude_tree(home, ids, identity=None):
    project = home / "projects" / "demo"
    project.mkdir(parents=True)
    (home / "settings.json").touch()
    for sid in ids:
        (project / f"{sid}.jsonl").write_text("DO_NOT_READ_TRANSCRIPTS", encoding="utf-8")
    if identity:
        (home / ".claude.json").write_text(json.dumps({"userID": identity[0], "firstStartTime": identity[1],
                                                     "oauthAccount": {"token": "NEVER_RETAIN_ACCOUNT"}}), encoding="utf-8")
    (home / ".credentials.json").write_text("DO_NOT_READ_CREDENTIALS", encoding="utf-8")


@pytest.mark.parametrize("identity,overlap,skipped", [
    (("synthetic-installation", "2026-01-01"), 0, True),
    (("different-installation", "2026-01-01"), 10, False),
    (("synthetic-installation", "2026-02-01"), 10, False),
    (None, 9, True), (None, 8, False), (None, 0, False)])
def test_discovery_copies_identity_and_strict_overlap(tmp_path, monkeypatch, identity, overlap, skipped):
    original, candidate = tmp_path / "main", tmp_path / "main.bak"
    claude_tree(original, [f"shared-{i}" for i in range(10)], ("synthetic-installation", "2026-01-01"))
    claude_tree(candidate, [f"shared-{i}" for i in range(overlap)] + [f"unique-{i}" for i in range(10 - overlap)], identity)
    cfg = Config(data_dir=tmp_path / "data", t3_dir=tmp_path / "t3", discover_t3=False, discover_standalone=False,
                 discover_env=False, profiles=[Profile(id="primary", home=str(original))])
    monkeypatch.setattr(discovery, "HOME", tmp_path / "user")
    original_open = Path.open

    def guarded_open(path, *args, **kwargs):
        if path.name == ".credentials.json" or path.suffix == ".jsonl" or path.name == "settings.json":
            pytest.fail(f"Unexpected sensitive file read: {path.name}")
        return original_open(path, *args, **kwargs)

    with patch.object(Path, "open", guarded_open):
        agents = discovery.discover_agents(cfg)
        view = settings.view(cfg)
    assert (str(candidate) not in [a.home for a in agents]) == skipped
    reported = next(a for a in view["agents"] if a["home"] == str(candidate))
    assert reported["skipped"] == ("copy of primary" if skipped else None)
    assert reported["enabled"] is not skipped
    persisted = (cfg.data_dir / "profile_ids.json").read_text(encoding="utf-8")
    assert (discovery._key(str(candidate)) not in json.loads(persisted)) == skipped
    assert "NEVER_RETAIN_ACCOUNT" not in json.dumps(view) + persisted
    assert "synthetic-installation" not in json.dumps(view) + persisted


def test_detected_copy_never_displaces_explicit_home_even_if_sorted_first(tmp_path, monkeypatch):
    original, candidate = tmp_path / "z-main", tmp_path / "a-copy"
    for home in (original, candidate):
        claude_tree(home, ["same"], ("synthetic-id", "2026-01-01"))
    cfg = Config(data_dir=tmp_path / "data", discover_t3=False, discover_standalone=False, discover_env=False,
                 profiles=[Profile(id="main", home=str(original))])
    monkeypatch.setattr(discovery, "HOME", tmp_path / "user")
    assert [a.home for a in discovery.discover_agents(cfg)] == [str(original)]
