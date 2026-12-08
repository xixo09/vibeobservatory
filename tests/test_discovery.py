"""T3 settings.json auto-discovery, stable profile ids, realpath dedup, CLI coexistence and no-T3 mode."""
from __future__ import annotations

import json
import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vibeobservatory import __main__ as main_module
from vibeobservatory import ingest_codex
from vibeobservatory.config import load_config
from vibeobservatory.discovery import discover_agents, read_t3_runtime


def _t3(dir_: Path, instances: dict, runtime: dict | None = None) -> None:
    dir_.mkdir(parents=True, exist_ok=True)
    (dir_ / "settings.json").write_text(json.dumps({"providerInstances": instances}), encoding="utf-8")
    if runtime is not None:
        (dir_ / "server-runtime.json").write_text(json.dumps(runtime), encoding="utf-8")


class TestT3Discovery(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.data = self.root / "data"
        self.data.mkdir()
        self.t3 = self.root / "t3"
        self.home_a = self.root / "claude-a"
        self.home_b = self.root / "claude-b"
        self.codex = self.root / "codex-home"
        for h in (self.home_a, self.home_b, self.codex):
            h.mkdir()
        self.env = mock.patch.dict(os.environ, {"CODEX_HOME": str(self.root / "no-codex")})
        self.env.start()
        os.environ.pop("CLAUDE_CONFIG_DIR", None)

    def tearDown(self) -> None:
        self.env.stop()
        self.td.cleanup()

    def _config(self, extra: dict | None = None):
        doc = {"t3_dir": str(self.t3), "discovery": {"t3": True, "standalone": False, "env": True},
               "codex_extra_homes": [], **(extra or {})}
        (self.data / "config.json").write_text(json.dumps(doc), encoding="utf-8")
        return load_config(self.data)

    def test_instances_ids_labels_colors(self) -> None:
        _t3(self.t3, {
            "claudeAgent": {"driver": "claudeAgent", "accentColor": "#d2eb25", "enabled": True,
                            "config": {"homePath": str(self.home_a)}},
            "claudeWork": {"driver": "claudeAgent", "displayName": "Claude Work", "accentColor": "#2563eb",
                           "enabled": False, "config": {"homePath": str(self.home_b)}},
            "codex": {"driver": "codex", "config": {"homePath": str(self.codex)}},
            "acpRegistry_x": {"driver": "acpRegistry", "displayName": "X", "enabled": True},
            "antigravity": {"driver": "antigravity", "displayName": "Antigravity", "enabled": True},
        }, runtime={"host": "127.0.0.1", "port": 3773, "origin": "http://127.0.0.1:3773", "ownerId": "secret-ish"})
        cfg = self._config()
        agents = {a.id: a for a in discover_agents(cfg)}
        self.assertEqual(set(agents), {"claudeAgent", "claudeWork", "codex"})
        self.assertEqual(agents["claudeWork"].label, "Claude Work")
        self.assertEqual(agents["claudeWork"].color, "#2563eb")
        self.assertFalse(agents["claudeWork"].t3_enabled)  # informative only: history is still read
        self.assertEqual(agents["claudeAgent"].label, "Claude")
        self.assertEqual(set(cfg.claude_profiles), {"claudeAgent", "claudeWork"})
        self.assertIn(self.codex, cfg.codex_extra_homes)
        self.assertEqual(cfg.profile_color["claudeAgent"], "#d2eb25")
        rt = read_t3_runtime(self.t3)
        self.assertEqual(rt, {"host": "127.0.0.1", "port": 3773, "origin": "http://127.0.0.1:3773"})

    def test_renaming_display_name_keeps_id_and_pins_win(self) -> None:
        inst = {"claudeWork": {"driver": "claudeAgent", "displayName": "Work", "config": {"homePath": str(self.home_b)}}}
        _t3(self.t3, inst)
        first = [a.id for a in discover_agents(self._config())]
        inst["claudeWork"]["displayName"] = "Renamed"
        _t3(self.t3, inst)
        self.assertEqual(first, [a.id for a in discover_agents(self._config())])
        pinned = self._config({"profiles": [{"id": "Legacy_id", "home": str(self.home_b), "label": "Mine",
                                             "scope": "personal"}]})
        agents = discover_agents(pinned)
        self.assertEqual([a.id for a in agents if a.driver == "claude"], ["Legacy_id"])
        self.assertEqual(pinned.profile_scope["Legacy_id"], "personal")

    def test_realpath_dedup_with_cli_env(self) -> None:
        _t3(self.t3, {"claudeWork": {"driver": "claudeAgent", "config": {"homePath": str(self.home_b)}}})
        alias = str(self.home_b).upper() if os.name == "nt" else str(self.home_b) + "/."
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": alias}):
            agents = [a for a in discover_agents(self._config()) if a.driver == "claude"]
        self.assertEqual(len(agents), 1)
        self.assertEqual(agents[0].source, "t3")

    def test_no_t3_installed(self) -> None:
        cfg = self._config({"discovery": {"t3": True, "standalone": False, "env": True}})
        self.assertEqual(discover_agents(cfg), [])
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.home_a)}):
            cfg = self._config()
            agents = discover_agents(cfg)
        self.assertEqual([(a.driver, a.source) for a in agents], [("claude", "env")])
        self.assertTrue(agents[0].id.startswith("claude-"))
        self.assertEqual(list(cfg.claude_profiles.values()), [self.home_a])

    def test_disabled_codex_home_is_not_read(self) -> None:
        codex = self.codex
        rollout = codex / "sessions" / "rollout-2026-01-01T00-00-00-66666666-6666-6666-6666-666666666666.jsonl"
        rollout.parent.mkdir(parents=True)
        rollout.write_text("{}", encoding="utf-8")

        def found(extra: dict) -> list[str]:
            with mock.patch.dict(os.environ, {"CODEX_HOME": str(codex)}):
                cfg = self._config(extra)
            with mock.patch.object(ingest_codex, "CONFIG", cfg):
                return [p for p in ingest_codex.discover() if p == str(rollout)]

        off = {"t3": False, "standalone": False, "env": False}
        pin = {"id": "codex", "driver": "codex", "home": str(codex)}
        on = {**off, "standalone": True}
        self.assertEqual(found({"discovery": on}), [str(rollout)])
        self.assertEqual(found({"discovery": on, "profiles": [{**pin, "enabled": False}]}), [])
        self.assertEqual(found({"discovery": off}), [])
        self.assertEqual(found({"discovery": off, "profiles": [pin]}), [str(rollout)])
        self.assertEqual(found({"discovery": off, "codex_home": str(codex)}), [str(rollout)])
        self.assertEqual(self._config({"discovery": off}).antigravity_homes, {})


class TestFirstRun(unittest.TestCase):
    def test_serve_creates_missing_data_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = load_config(Path(td) / "new" / "data", discover=False)
            root = logging.getLogger()
            before = list(root.handlers)
            try:
                with (mock.patch("vibeobservatory.config.CONFIG", cfg), mock.patch("uvicorn.run") as run,
                      mock.patch.dict(os.environ), mock.patch("sys.argv", ["vibeobservatory", "serve"])):
                    os.environ.pop("OBSERVATORY_LOG_FILE", None)
                    main_module.main()
                run.assert_called_once()
                self.assertTrue((Path(td) / "new" / "data" / "server.log").is_file())
            finally:
                for h in [h for h in root.handlers if h not in before]:
                    root.removeHandler(h)
                    h.close()


if __name__ == "__main__":
    unittest.main()
