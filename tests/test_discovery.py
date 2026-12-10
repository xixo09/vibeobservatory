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
from vibeobservatory import discovery, ingest_codex
from vibeobservatory.config import Config, Profile, load_config
from vibeobservatory.discovery import _key, discover_agents, read_t3_runtime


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
        registry = mock.patch("vibeobservatory.config._registry_user_env", return_value=None)
        registry.start()
        self.addCleanup(registry.stop)
        home = mock.patch.object(discovery, "HOME", self.root / "user")
        home.start()
        self.addCleanup(home.stop)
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

    def test_claude_home_discovered_from_user_registry(self) -> None:
        with mock.patch("vibeobservatory.config._registry_user_env", return_value=str(self.home_a)):
            agents = discover_agents(self._config())
        self.assertEqual([(a.home, a.source) for a in agents], [(str(self.home_a), "env")])

    def _claude_tree(self, home: Path, marker: str = "settings.json") -> None:
        project = home / "projects" / "demo"
        project.mkdir(parents=True, exist_ok=True)
        (project / f"{home.name}.jsonl").touch()
        (home / marker).touch()

    def test_detected_homes_require_settings_and_direct_project_transcript(self) -> None:
        self._claude_tree(self.home_a)
        self._claude_tree(self.home_b, ".claude.json")
        missing_settings = self.root / "no-settings" / "projects" / "demo"
        missing_settings.mkdir(parents=True)
        (missing_settings / "session.jsonl").touch()
        no_transcripts = self.root / "no-transcripts"
        no_transcripts.mkdir()
        (no_transcripts / "settings.json").touch()
        deep = self.root / "deep"
        (deep / "projects" / "demo" / "nested").mkdir(parents=True)
        (deep / "projects" / "demo" / "nested" / "session.jsonl").touch()
        (deep / "settings.json").touch()
        self._claude_tree(self.root / "secrets")
        self._claude_tree(self.root / "wrapper" / "nested-home")
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.home_a)
        cfg = self._config()
        # Discovery reads installation keys from .claude.json, never settings, transcripts or credentials.
        original_open = Path.open

        def guarded_open(path, *args, **kwargs):
            if self.root in path.parents and path.name not in {"profile_ids.json", "settings.json", ".claude.json"}:
                self.fail(f"Unexpected content read: {path.name}")
            if path in {self.home_a / "settings.json", self.home_b / "settings.json"}:
                self.fail("Claude settings must only be checked for existence")
            return original_open(path, *args, **kwargs)

        with mock.patch.object(Path, "open", guarded_open):
            agents = discover_agents(cfg)
        self.assertEqual([(a.home, a.source) for a in agents],
                         [(str(self.home_a), "env"), (str(self.home_b), "detected")])
        cfg.discover_detected = False
        self.assertEqual([a.home for a in discover_agents(cfg)], [str(self.home_a)])

    def test_detected_default_glob_and_siblings_of_pins(self) -> None:
        user = self.root / "user"
        extra = user / ".claude-extra"
        unrelated = user / "unrelated"
        sibling = self.root / "profiles" / "extra"
        for home in (extra, unrelated, sibling):
            self._claude_tree(home)
        cfg = self._config({"discovery": {"t3": False, "standalone": False, "env": False},
                            "profiles": [{"id": "pinned", "home": str(sibling.parent / "main")}]})
        self.assertEqual({a.home for a in discover_agents(cfg)}, {str(extra), str(sibling), str(sibling.parent / "main")})

    def test_detected_path_mapping_keeps_agent_space_home(self) -> None:
        self._claude_tree(self.home_b)
        cfg = Config(data_dir=self.data, discover_t3=False, discover_standalone=False, discover_env=False,
                     profiles=[Profile(id="main", home="/agents/main")])
        with mock.patch.dict(os.environ, {"OBSERVATORY_PATH_MAP": f"/agents={self.root}"}):
            agents = discover_agents(cfg)
        self.assertIn("/agents/claude-b", [a.home for a in agents])

    def test_profile_ids_survive_t3_removal_and_installation(self) -> None:
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.home_a)
        for t3_first in (True, False):
            with self.subTest(t3_first=t3_first):
                cfg = Config(data_dir=self.root / f"ids-{t3_first}", t3_dir=self.t3,
                             discover_standalone=False, discover_detected=False, discover_t3=t3_first)
                _t3(self.t3, {"claudeWork": {"driver": "claudeAgent", "config": {"homePath": str(self.home_a)}}})
                first = discover_agents(cfg)[0]
                cfg.discover_t3 = not t3_first
                second = discover_agents(cfg)[0]
                self.assertEqual(first.id, second.id)
                self.assertEqual(first.id, "claudeWork" if t3_first else discovery.stable_id("claude", str(self.home_a)))
                self.assertEqual(second.instance_id, "" if t3_first else "claudeWork")
                cfg.discover_t3 = t3_first
                self.assertEqual(discover_agents(cfg)[0].id, first.id)

    def test_profile_ids_pins_override_without_replacing_original(self) -> None:
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.home_a)
        cfg = self._config()
        first = discover_agents(cfg)[0].id
        # Id-only pins must match the persisted id too.
        cfg.profiles = [Profile(id=first, label="Custom")]
        self.assertEqual(discover_agents(cfg)[0].label, "Custom")
        cfg.profiles = [Profile(id="override", home=str(self.home_a), enabled=False)]
        agent = discover_agents(cfg)[0]
        self.assertEqual((agent.id, agent.enabled), ("override", False))
        cfg.profiles = []
        self.assertEqual(discover_agents(cfg)[0].id, first)
        ids = json.loads((self.data / "profile_ids.json").read_text(encoding="utf-8"))
        self.assertEqual(ids[_key(str(self.home_a))], first)

    def test_profile_ids_initial_pin_is_persisted(self) -> None:
        cfg = self._config({"profiles": [{"id": "custom", "home": str(self.home_a)}]})
        cfg.profiles = []
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.home_a)
        self.assertEqual(discover_agents(cfg)[0].id, "custom")

    def test_profile_ids_atomic_and_no_write_without_change(self) -> None:
        cfg = self._config()
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.home_a)
        original_replace = os.replace

        def replace(src, dst):
            self.assertEqual(src.parent, self.data)
            self.assertEqual(json.loads(src.read_text(encoding="utf-8")),
                             {_key(str(self.home_a)): discovery.stable_id("claude", str(self.home_a))})
            original_replace(src, dst)

        with mock.patch.object(discovery.os, "replace", side_effect=replace) as replace_mock:
            discover_agents(cfg)
            before = (self.data / "profile_ids.json").stat().st_mtime_ns
            discover_agents(cfg)
            replace_mock.assert_called_once()
        self.assertEqual(before, (self.data / "profile_ids.json").stat().st_mtime_ns)
        self.assertEqual(list(self.data.glob(".profile_ids.*.tmp")), [])

    def test_profile_ids_corrupt_or_unwritable_and_read_only(self) -> None:
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.home_a)
        cfg = Config(data_dir=self.data, t3_dir=self.t3, discover_standalone=False, discover_detected=False)
        file = self.data / "profile_ids.json"
        for content in ("invalid json", "[]", '{"bad": 42}'):
            with self.subTest(content=content):
                file.write_text(content, encoding="utf-8")
                self.assertEqual(len(discover_agents(cfg)), 1)
                self.assertIn(_key(str(self.home_a)), json.loads(file.read_text(encoding="utf-8")))
        cfg.data_dir = self.root / "read-only-missing"
        self.assertEqual(len(discover_agents(cfg, persist_ids=False)), 1)
        self.assertFalse(cfg.data_dir.exists())
        cfg.data_dir = self.data
        before = file.read_bytes()
        cfg.profiles = [Profile(id="other", home=str(self.home_b))]
        with mock.patch.object(discovery.os, "replace", side_effect=PermissionError), self.assertLogs(discovery.log):
            self.assertEqual(len(discover_agents(cfg)), 2)
        self.assertEqual(file.read_bytes(), before)
        self.assertEqual(list(self.data.glob(".profile_ids.*.tmp")), [])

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
