"""Data-dir resolution, config.json schema 1 (and pre-schema keys), injection/reload and profile pins."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vibeobservatory import config as cfgmod
from vibeobservatory.config import CONFIG, load_config, set_config
from vibeobservatory.discovery import discover_agents, stable_id


def _write(d: Path, data: dict) -> None:
    (d / "config.json").write_text(json.dumps(data), encoding="utf-8")


class TestConfig(unittest.TestCase):
    def test_claude_config_dir_from_registry_and_process_precedence(self) -> None:
        with mock.patch.dict(os.environ), mock.patch.object(cfgmod, "_registry_user_env", return_value="/srv/claude") as reg:
            os.environ.pop("CLAUDE_CONFIG_DIR", None)
            self.assertEqual(cfgmod.claude_config_dir(), str(Path("/srv/claude")))
            reg.assert_called_once_with("CLAUDE_CONFIG_DIR")
            reg.reset_mock()
            os.environ["CLAUDE_CONFIG_DIR"] = "/srv/claude-work"
            self.assertEqual(cfgmod.claude_config_dir(), str(Path("/srv/claude-work")))
            reg.assert_not_called()

    def test_claude_config_dir_missing_and_detection_toggle(self) -> None:
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ):
            os.environ.pop("CLAUDE_CONFIG_DIR", None)
            with mock.patch.object(cfgmod, "_registry_user_env", return_value=None):
                self.assertIsNone(cfgmod.claude_config_dir())
            self.assertTrue(load_config(td, discover=False).discover_detected)
            _write(Path(td), {"discovery": {"detected": False}})
            self.assertFalse(load_config(td, discover=False).discover_detected)

    def test_data_dir_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ, {"OBSERVATORY_DATA_DIR": td}):
                self.assertEqual(cfgmod.resolve_data_dir(), Path(td))
            self.assertEqual(cfgmod.resolve_data_dir(td), Path(td))
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OBSERVATORY_DATA_DIR", None)
            with mock.patch.object(cfgmod, "ROOT", Path(tempfile.gettempdir()) / "no-such-checkout"):
                self.assertTrue(str(cfgmod.resolve_data_dir()).endswith("vibeobservatory"))

    def test_generic_defaults_have_no_personal_rules(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = load_config(td, discover=False)
        self.assertEqual(cfg.scopes, [])
        self.assertEqual(cfg.vault_roots, [])
        self.assertEqual(cfg.state_files, [])
        self.assertEqual(cfg.project_roots, [])
        self.assertEqual(cfg.db_path, Path(td) / "observatory.sqlite")

    def test_schema1_and_legacy_keys(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _write(Path(td), {
                "schema_version": 1,
                "scopes": [{"root": "/srv/clients", "kind": "client", "label_mode": "label", "name": "Clients"}],
                "state_files": ["STATE.md"], "vault_roots": ["/srv/notes"],
                "profiles": [{"id": "work", "driver": "claude", "home": "/srv/claude-work", "label": "Work"}],
            })
            cfg = load_config(td, discover=False)
            self.assertEqual(cfg.client_roots, ["/srv/clients"])
            self.assertEqual(cfg.scopes[0].label_mode, "label")
            self.assertEqual(cfg.profiles[0].id, "work")
            _write(Path(td), {"client_roots": ["/srv/c"], "private_roots": ["/srv/p"],
                              "claude_profiles": {"old": "/srv/claude-old"}, "profile_label": {"old": "Old"}})
            legacy = load_config(td, discover=False)
            self.assertEqual(legacy.client_roots, ["/srv/c"])
            self.assertEqual(legacy.private_roots, ["/srv/p"])
            self.assertEqual((legacy.profiles[0].id, legacy.profiles[0].label), ("old", "Old"))

    def test_dotenv_from_data_dir_does_not_override(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / ".env").write_text("OBS_TEST_A=1\nOBS_TEST_B='two'\n# c\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"OBS_TEST_A": "keep"}):
                cfgmod.load_dotenv(Path(td))
                self.assertEqual(os.environ["OBS_TEST_A"], "keep")
                self.assertEqual(os.environ["OBS_TEST_B"], "two")
                os.environ.pop("OBS_TEST_B", None)

    def test_set_config_in_place_and_reload(self) -> None:
        saved = load_config(CONFIG.data_dir, discover=False)
        saved.__dict__.update({k: v for k, v in CONFIG.__dict__.items()})
        before = id(CONFIG)
        try:
            with tempfile.TemporaryDirectory() as td:
                _write(Path(td), {"state_files": ["NOTES.md"]})
                new = load_config(td, discover=False)
                set_config(new)
                self.assertEqual(id(CONFIG), before)
                self.assertEqual(CONFIG.state_files, ["NOTES.md"])
                self.assertFalse(cfgmod.maybe_reload())
                _write(Path(td), {"state_files": ["OTHER.md"]})
                os.utime(Path(td) / "config.json", (CONFIG.config_mtime + 5, CONFIG.config_mtime + 5))
                with mock.patch.object(cfgmod, "resolve_agents", lambda c: None):
                    self.assertTrue(cfgmod.maybe_reload())
                self.assertEqual(CONFIG.state_files, ["OTHER.md"])
        finally:
            set_config(saved)

    def test_non_object_and_corrupt_config_fail_closed_and_recover_on_save(self) -> None:
        from vibeobservatory import quota_commands, server, settings

        from .asgi_util import http

        saved = load_config(CONFIG.data_dir, discover=False)
        saved.__dict__.update({k: v for k, v in CONFIG.__dict__.items()})
        try:
            for raw in ("[]", "null", '"x"', "123", "{corrupt"):
                with self.subTest(raw=raw), tempfile.TemporaryDirectory() as td:
                    ddir = Path(td)
                    (ddir / "config.json").write_text(raw, encoding="utf-8")
                    cfg = load_config(ddir, discover=False)
                    self.assertEqual(cfg.loaded_from, "")
                    self.assertIsNone(cfg.quota_commands_consent)
                    self.assertFalse(quota_commands.commands_enabled(cfg))
                    cfg.discover_t3 = cfg.discover_standalone = cfg.discover_env = cfg.discover_detected = False
                    set_config(cfg)
                    with mock.patch.object(settings, "discover_agents", return_value=[]):
                        status, _, body = http(
                            server.app, "PUT", "/api/settings",
                            body=json.dumps({"quota_commands_consent": "declined"}).encode("utf-8"),
                            headers={"host": "127.0.0.1:8765", "origin": "http://127.0.0.1:8765",
                                     "content-type": "application/json"},
                        )
                    self.assertEqual(status, 200, body)
                    self.assertEqual(json.loads(body)["quota_commands_consent"], "declined")
                    corrupt_files = list(ddir.glob("config.json.corrupt-*"))
                    self.assertEqual(len(corrupt_files), 1)
                    self.assertEqual(corrupt_files[0].read_text(encoding="utf-8"), raw)
                    self.assertFalse((ddir / "config.json.bak").exists())
                    reloaded = json.loads((ddir / "config.json").read_text(encoding="utf-8"))
                    self.assertEqual(reloaded["schema_version"], cfgmod.SCHEMA_VERSION)
                    self.assertEqual(reloaded["quota_commands_consent"], "declined")
        finally:
            set_config(saved)


class TestDiscoveryPins(unittest.TestCase):
    def test_pins_dedup_and_stable_ids(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "claude-a"
            home.mkdir()
            alias = Path(td) / "Claude-A"  # same folder on case-insensitive filesystems
            _write(Path(td), {"discovery": {"t3": False, "standalone": False, "env": True, "detected": False},
                              "profiles": [{"id": "Pinned", "driver": "claude", "home": str(home), "label": "A"}]})
            with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(alias if os.name == "nt" else home)}):
                cfg = load_config(td)
                agents = discover_agents(cfg)
            claude = [a for a in agents if a.driver == "claude"]
            self.assertEqual([a.id for a in claude], ["Pinned"])
            self.assertEqual(cfg.claude_profiles, {"Pinned": home})
            self.assertEqual(cfg.profile_label["Pinned"], "A")
        sid = stable_id("claude", "/srv/x")
        self.assertTrue(sid.startswith("claude-") and sid == stable_id("claude", "/srv/x/"))


class TestWindowlessStreams(unittest.TestCase):
    def test_none_streams_get_devnull(self):
        """pythonw.exe leaves sys.stdout/stderr as None; the CLI replaces them so logging cannot crash."""
        import logging
        import sys

        from vibeobservatory.__main__ import _ensure_std_streams
        with mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None):
            _ensure_std_streams()
            try:
                self.assertIsNotNone(sys.stdout)
                self.assertIsNotNone(sys.stderr)
                logging.StreamHandler(sys.stderr).emit(logging.makeLogRecord({"msg": "ok"}))
            finally:
                sys.stdout.close()
                sys.stderr.close()


if __name__ == "__main__":
    unittest.main()
