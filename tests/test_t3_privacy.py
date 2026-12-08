"""T3 project names follow the same privacy rule as thread titles (label mode, exclude markers)."""
from __future__ import annotations

import sqlite3
from unittest import mock

from vibeobservatory import ingest_t3
from vibeobservatory.config import CONFIG, Scope
from vibeobservatory.db import init_db

CLIENT_ROOT = r"C:\work\Clients\AcmeBank\core"
SECRET_ROOT = r"C:\work\TopSecretProj"
OPEN_ROOT = r"C:\work\Tools\observatory"


def _t3(path) -> None:
    c = sqlite3.connect(path)
    c.executescript(f"""
    CREATE TABLE projection_projects (project_id TEXT, title TEXT, workspace_root TEXT, archived_at TEXT,
                                      deleted_at TEXT, pinned_at TEXT);
    CREATE TABLE orchestration_v2_projection_threads (thread_id TEXT, title TEXT, provider_instance_id TEXT,
        created_at TEXT, archived_at TEXT, updated_at TEXT, deleted_at TEXT, payload_json TEXT, project_id TEXT);
    INSERT INTO projection_projects VALUES ('p1', 'AcmeBank Core Migration', '{CLIENT_ROOT}', NULL, NULL, NULL);
    INSERT INTO projection_projects VALUES ('p2', 'Hidden work', '{SECRET_ROOT}', NULL, NULL, NULL);
    INSERT INTO projection_projects VALUES ('p3', 'Observatory', '{OPEN_ROOT}', NULL, NULL, NULL);
    INSERT INTO orchestration_v2_projection_threads VALUES
        ('t1', 'Fix AcmeBank ledger', 'claude', '2026-12-08T10:00:00Z', NULL, '2026-12-08T10:00:00Z', NULL, '{{}}', 'p1'),
        ('t2', 'secret thing', 'claude', '2026-12-08T10:00:00Z', NULL, '2026-12-08T10:00:00Z', NULL, '{{}}', 'p2'),
        ('t3', 'Open work', 'claude', '2026-12-08T10:00:00Z', NULL, '2026-12-08T10:00:00Z', NULL, '{{}}', 'p3'),
        ('t4', 'Deleted thread', 'claude', '2026-12-08T10:00:00Z', NULL, '2026-12-08T10:00:00Z',
         '2026-12-08T11:00:00Z', '{{}}', 'p1');
    """)
    c.commit()
    c.close()


def _rows(con, sql):
    return {r[0]: tuple(r)[1:] for r in con.execute(sql)}


def test_label_mode_and_markers_hide_project_names_and_fix_existing_rows(tmp_path):
    _t3(tmp_path / "statev2.sqlite")
    con = init_db(tmp_path / "store.sqlite")
    # Rows an earlier release stored in clear.
    con.execute("INSERT INTO t3_projects VALUES ('p1', 'AcmeBank Core Migration', 0)")
    con.execute("INSERT INTO t3_threads (thread_id, title, project_title, project_root) VALUES"
                " ('t4', 'Fix AcmeBank ledger', 'AcmeBank Core Migration', ?)", (CLIENT_ROOT,))
    con.commit()
    scopes = [Scope(root=r"C:\work\Clients", kind="client", label_mode="label", name="Clients")]
    with mock.patch.multiple(CONFIG, scopes=scopes, client_mode="clear", exclude_markers=["TopSecretProj"],
                             t3_db=tmp_path / "statev2.sqlite", sqlite_read_mode="snapshot",
                             data_dir=tmp_path / "data"):
        ingest_t3.refresh(con)
        projects = _rows(con, "SELECT project_id, title FROM t3_projects")
        threads = _rows(con, "SELECT thread_id, title, project_title, project_root FROM t3_threads")
    dump = repr(projects) + repr(threads)
    for leak in ("AcmeBank", "TopSecretProj", "Hidden work", "secret thing"):
        assert leak not in dump, leak
    label = projects["p1"][0]
    assert label.startswith("client-")
    assert threads["t1"] == (None, label, None)
    assert projects["p2"] == ("<excluded>",)
    assert threads["t2"] == (None, "<excluded>", None)
    assert threads["t4"] == (None, label, None)  # deleted thread stored in clear before: hidden now
    # Unaffected projects keep their names.
    assert projects["p3"] == ("Observatory",)
    assert threads["t3"] == ("Open work", "Observatory", OPEN_ROOT)
    con.close()


def test_clear_mode_is_unchanged(tmp_path):
    _t3(tmp_path / "statev2.sqlite")
    con = init_db(tmp_path / "store.sqlite")
    scopes = [Scope(root=r"C:\work\Clients", kind="client", label_mode="clear", name="Clients")]
    with mock.patch.multiple(CONFIG, scopes=scopes, client_mode="clear", exclude_markers=[],
                             t3_db=tmp_path / "statev2.sqlite", sqlite_read_mode="snapshot",
                             data_dir=tmp_path / "data"):
        ingest_t3.refresh(con)
    projects = _rows(con, "SELECT project_id, title FROM t3_projects")
    threads = _rows(con, "SELECT thread_id, title, project_title, project_root FROM t3_threads")
    assert projects == {"p1": ("AcmeBank Core Migration",), "p2": ("Hidden work",), "p3": ("Observatory",)}
    assert threads["t1"] == ("Fix AcmeBank ledger", "AcmeBank Core Migration", CLIENT_ROOT)
    assert threads["t2"] == ("secret thing", "Hidden work", SECRET_ROOT)
    con.close()
