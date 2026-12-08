"""Hermetic privacy regressions for every transcript provider."""
import json
from unittest.mock import patch

import pytest

from vibeobservatory import classify, ingest_claude, ingest_codex, ingest_gemini
from vibeobservatory.config import CONFIG, Scope
from vibeobservatory.db import init_db
from vibeobservatory.store import Store


@pytest.mark.parametrize("provider", ["claude", "codex", "gemini", "gemini-late"])
@pytest.mark.parametrize("excluded", [False, True])
def test_ingester_scope_labels_and_exclusion(tmp_path, provider, excluded):
    cwd = r"C:\work\Clients\ExampleCompany\Project"
    path = tmp_path / "brain" / "demo" / ".system_generated" / "logs" / "transcript.jsonl"
    path.parent.mkdir(parents=True)
    con = init_db(tmp_path / "obs.sqlite")
    try:
        store = Store(con)
        if provider == "claude":
            row = {"type": "user", "cwd": cwd, "uuid": "u1", "message": {"content": "Test"}}
        elif provider == "codex":
            row = {"type": "session_meta", "payload": {"cwd": cwd}}
        else:
            row = {"type": "unknown"}
        path.write_text(json.dumps(row) + "\n", encoding="utf-8")
        with patch.object(CONFIG, "client_mode", "clear"), \
             patch.object(CONFIG, "scopes", [Scope(root=r"C:\work\Clients", kind="client", label_mode="label")]), \
             patch.object(CONFIG, "exclude_markers", ["ExampleCompany"] if excluded else []), \
             patch.object(classify, "label_hash", side_effect=lambda kind, name: f"{kind}-opaque"):
            if provider == "claude":
                ingest_claude.ingest_file(store, "test", str(path))
            elif provider == "codex":
                ingest_codex.ingest_file(store, str(path))
            else:
                if provider == "gemini-late":
                    with patch.object(ingest_gemini, "_summary_meta", return_value={}):
                        ingest_gemini.ingest_file(store, "test", str(path))
                with patch.object(ingest_gemini, "_summary_meta", return_value={"cwd": cwd}):
                    ingest_gemini.ingest_file(store, "test", str(path))
        session = con.execute("SELECT cwd, project_label, client_label FROM sessions").fetchone()
        if excluded:
            assert tuple(session) == ("<excluded>", "<excluded>", None)
        else:
            assert session["cwd"] == cwd
            assert session["client_label"] == "client-opaque"
            assert session["project_label"] == "Clients/client-opaque"
        assert "ExampleCompany" not in (session["client_label"] or "")
        assert "ExampleCompany" not in session["project_label"]
    finally:
        con.close()
