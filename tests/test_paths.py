"""Mixed Windows / UNC / MSYS / WSL / POSIX paths, the I/O-only path map and classification on both flavours."""
from __future__ import annotations

import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from vibeobservatory import classify as C
from vibeobservatory import paths as P
from vibeobservatory import resources as R
from vibeobservatory.config import CONFIG, Scope


class TestPathKinds(unittest.TestCase):
    def test_kind(self) -> None:
        self.assertEqual(P.kind(r"C:\work\a.py"), P.WINDOWS)
        self.assertEqual(P.kind("C:/work/a.py"), P.WINDOWS)
        self.assertEqual(P.kind(r"\\server\share\x"), P.UNC)
        self.assertEqual(P.kind(r"\\?\C:\work\x"), P.WINDOWS)
        self.assertEqual(P.kind("/c/work/x"), P.MSYS)
        self.assertEqual(P.kind("/mnt/c/work/x"), P.WSL)
        self.assertEqual(P.kind("/home/dev/x"), P.POSIX)
        self.assertEqual(P.kind("src/app.py"), P.RELATIVE)

    def test_norm_keeps_posix_and_flips_windows(self) -> None:
        self.assertEqual(P.norm("/home/dev/proj/a.py"), "/home/dev/proj/a.py")
        self.assertEqual(P.norm("/mnt/c/work/a.py"), "/mnt/c/work/a.py")
        self.assertEqual(P.norm("C:/work/a.py"), r"C:\work\a.py")
        self.assertEqual(P.norm("/c/work/a.py"), r"c:\work\a.py")
        self.assertEqual(P.norm(r"\\?\UNC\server\share\x"), r"\\server\share\x")

    def test_canonical_cross_matches_wsl_and_windows(self) -> None:
        self.assertEqual(P.canonical("/mnt/c/Work/A"), P.canonical(r"C:\work\a"))
        self.assertTrue(P.is_under("/mnt/c/work/notes/x.md", r"C:\Work\Notes"))
        self.assertTrue(P.is_under(r"C:\work\notes\x.md", "/mnt/c/work/notes"))
        self.assertFalse(P.is_under("/home/Dev/x", "/home/dev"))  # POSIX is case-sensitive
        self.assertTrue(P.is_under("/home/dev/x/y", "/home/dev"))
        self.assertFalse(P.is_under("/home/devops/x", "/home/dev"))
        self.assertTrue(P.is_under(r"C:\x", "C:\\"))

    def test_relative_join_split(self) -> None:
        self.assertEqual(P.relative_to(r"C:\work\proj\src\a.py", r"C:\Work\proj"), r"src\a.py")
        self.assertEqual(P.relative_to("/home/dev/proj/src/a.py", "/home/dev/proj"), "src/a.py")
        self.assertEqual(P.join("/home/dev/proj", "src/../lib/a.py"), "/home/dev/proj/lib/a.py")
        self.assertEqual(P.join(r"C:\work", r"src\a.py"), r"C:\work\src\a.py")
        self.assertEqual(P.split("/home/dev/a.py"), ("/home/dev", "a.py"))
        self.assertEqual(P.basename("/home/dev/proj/"), "proj")


class TestPathMap(unittest.TestCase):
    def test_parse_and_apply_longest_prefix(self) -> None:
        pairs = P.parse_path_map(r"C:\=/mnt/c;C:\Users\dev=/host/home")
        self.assertEqual(P.io_path(r"C:\Users\dev\.t3\userdata\statev2.sqlite", pairs).as_posix(),
                         "/host/home/.t3/userdata/statev2.sqlite")
        self.assertEqual(P.io_path(r"C:\data\x.db", pairs).as_posix(), "/mnt/c/data/x.db")

    def test_env_map_only_affects_io(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "agent-home"
            (target / "projects").mkdir(parents=True)
            with mock.patch.dict(os.environ, {"OBSERVATORY_PATH_MAP": f"/srv/agent-home={target}"}):
                P._env_map.cache_clear()
                self.assertTrue(P.io_path("/srv/agent-home/projects").is_dir())
                # Display never goes through the map.
                self.assertEqual(C.display_path("/srv/agent-home/projects/a.py"), "/srv/agent-home/projects/a.py")
            P._env_map.cache_clear()


class TestMixedClassification(unittest.TestCase):
    def setUp(self) -> None:
        self.patch = mock.patch.multiple(
            CONFIG, vault_roots=[r"C:\Users\dev\Notes", "/home/dev/notes"], state_files=["STATE.md"],
            scopes=[Scope(root="/home/dev/clients", kind="client", name="Clients"),
                    Scope(root=r"C:\work\clients", kind="client", name="Clients")],
            project_roots=[r"C:\work", "/home/dev/work"], config_roots=[])
        self.patch.start()

    def tearDown(self) -> None:
        self.patch.stop()

    def test_category_and_scope_posix(self) -> None:
        cwd = "/home/dev/work/app"
        self.assertEqual(C.category_for_path("/home/dev/work/app/src/a.py", cwd), "project")
        self.assertEqual(C.category_for_path("/home/dev/notes/idea.md", cwd), "vault")
        self.assertEqual(C.category_for_path("/mnt/c/Users/dev/Notes/idea.md", cwd), "vault")
        self.assertEqual(C.category_for_path("/opt/other/x.txt", cwd), "folder")
        self.assertEqual(C.category_for_path("/home/dev/work/app/STATE.md", cwd), "state")
        self.assertEqual(C.scope_for_path("/home/dev/clients/acme/repo", "work"), "client")
        self.assertEqual(C.client_name("/home/dev/clients/acme/repo"), "acme")
        self.assertEqual(C.project_label("/home/dev/clients/acme/repo"), "Clients/acme/repo")
        self.assertEqual(C.project_label("/home/dev/work/app"), "app")
        self.assertEqual(C.project_label(r"C:\work\tools\app"), "tools/app")

    def test_command_paths_mixed(self) -> None:
        found = C.command_paths("cat /home/dev/work/app/a.py C:/work/b.txt /c/work/c.txt > /dev/null && echo s/a/b/")
        self.assertIn("/home/dev/work/app/a.py", found)
        self.assertIn("C:/work/b.txt", found)
        self.assertIn(r"c:\work/c.txt", found)
        self.assertNotIn("/dev/null", found)
        self.assertFalse(any(p.startswith("/a") for p in found))
        self.assertEqual(C.command_paths("curl https://example.com/a/b"), [])

    def test_resource_split_posix_and_windows(self) -> None:
        self.assertEqual(R._split("/home/dev/work/app/src", "/home/dev/work/app"), ("project", "/home/dev/work/app", "src"))
        self.assertEqual(R._split("/opt/tools/bin", "/home/dev/work/app"), ("folder", "/", "opt/tools/bin"))
        self.assertEqual(R._split("/home/dev/notes/topic", ""), ("vault", "/home/dev/notes", "topic"))
        self.assertEqual(R._file_touch("/opt/tools/readme.md", "", "read"), ("folder", "/", "opt/tools", "readme.md"))
        self.assertEqual(R._split(r"C:\work\x", r"C:\other"), ("folder", "C:", "work\\x"))

    def test_command_file_touches_posix(self) -> None:
        files, cds = R.command_file_touches("cd /home/dev/work/app && cat src/a.py && rm -rf build/out", "/tmp")
        got = dict(files)
        self.assertEqual(got.get("/home/dev/work/app/build/out"), "write")
        self.assertIn(P.canonical("/home/dev/work/app"), cds)

    def test_agent_script_family_from_config_roots(self) -> None:
        with mock.patch.object(CONFIG, "config_roots", [r"C:\Users\dev\.agents"]):
            R._agent_script_rx.cache_clear()
            self.assertEqual(R.command_family(r"python C:\Users\dev\.agents\hooks\notify.py check")[1], "notify.py")
            self.assertEqual(R.command_family("python /c/Users/dev/.agents/hooks/notify.py")[1], "notify.py")
            self.assertEqual(R.command_family("bash ~/.claude/hooks/x.sh")[1], "x.sh")
        R._agent_script_rx.cache_clear()


class TestScopesFromConfig(unittest.TestCase):
    def test_label_mode_per_scope(self) -> None:
        scopes = [Scope(root=r"C:\work\clients", kind="client", label_mode="label", name="Clients")]
        with mock.patch.multiple(CONFIG, scopes=scopes, client_mode="clear"):
            C._client_patterns.cache_clear()
            label = C.project_label(r"C:\work\clients\acme\repo")
            self.assertTrue(label.startswith("Clients/client-"), label)
            self.assertNotIn("acme", C.redact_text(r"type C:\work\clients\acme\notes.md"))
            self.assertNotIn("acme", C.display_path(r"C:\work\clients\acme\repo\AGENTS.md"))
            self.assertTrue(C.display_path(r"C:\work\clients\acme\repo\AGENTS.md").endswith("AGENTS.md"))
        C._client_patterns.cache_clear()

    def test_scope_dataclass_display(self) -> None:
        s = Scope(root="/home/dev/clients", kind="client")
        self.assertEqual(s.display, "clients")
        self.assertEqual(replace(s, name="Clientes").display, "Clientes")


if __name__ == "__main__":
    unittest.main()


class AppScratchFolderTests(unittest.TestCase):
    def test_desktop_chats_without_project_have_no_project(self):
        for cwd in (r"C:\Users\demo\Documents\Codex\2026-12-11\porq",
                    "/Users/demo/Documents/Codex/2026-12-11/te/",
                    r"C:\Users\demo\AppData\Local\Claude-Data\claude_x\scratch-workspaces\a1\b2\scratch-2026-12-11-ca2bc9"):
            self.assertTrue(P.is_app_scratch(cwd), cwd)
            self.assertEqual(C.project_label(cwd), "—")

    def test_real_folders_keep_their_project(self):
        for cwd in (r"C:\work\Codex", r"C:\Users\demo\Documents\Codex", r"C:\Users\demo\Documents\Codex\2026-12-11",
                    r"C:\Users\demo\Documents\Codex\2026-12-11\porq\src", "/home/demo/code/app"):
            self.assertFalse(P.is_app_scratch(cwd), cwd)
            self.assertNotEqual(C.project_label(cwd), "—")
