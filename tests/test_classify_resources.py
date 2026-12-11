"""Unit tests for path/command classification and resource extraction heuristics."""
from __future__ import annotations

import unittest

from vibeobservatory import classify as C
from vibeobservatory import resources as R

PROJECT = r"C:\work\tools\observatory"


class TestClassify(unittest.TestCase):
    def test_command_paths_ignore_regex_and_powershell_expressions(self) -> None:
        for expression in (r"C:\[A-Za-z]", r"C:\work\vibeobservatory).LinkType",
                           r"C:\work\${name}", r"/c/[A-Za-z]", r"/c/work/(Get-Item)"):
            self.assertEqual(C.command_paths(expression), [], expression)
        self.assertEqual(C.command_paths(r"Get-Item 'C:\work\app.py'; cat /c/work/test.py"),
                         [r"C:\work\app.py", r"c:\work/test.py"])

    def test_quoted_paths_keep_their_closing_parenthesis(self) -> None:
        # 'C:\Program Files (x86)' was cut to '...(x86', which also slipped past the system-folder filter.
        cmd = r'Get-ChildItem -Path "C:\work\demo","C:\Program Files (x86)","C:\tools (old)" -Filter git.exe'
        self.assertEqual(R._command_paths(cmd), [r"C:\work\demo", r"C:\tools (old)"])

    def test_norm_variants(self) -> None:
        self.assertEqual(C.norm(r"\\?\C:\work\test.py"), r"C:\work\test.py")
        self.assertEqual(C.norm("/c/Users/dev/file.txt"), r"c:\Users\dev\file.txt")
        self.assertEqual(C.norm('"C:/work/foo"'), r"C:\work\foo")

    def test_category_for_path(self) -> None:
        cwd = PROJECT
        self.assertEqual(C.category_for_path(PROJECT + r"\CLAUDE.md", cwd), "instructions")
        self.assertEqual(C.category_for_path(PROJECT + r"\GEMINI.md", cwd), "instructions")
        self.assertEqual(C.category_for_path(PROJECT + r"\STATE.md", cwd), "state")
        self.assertEqual(C.category_for_path(PROJECT + r"\observatory\server.py", cwd), "project")
        self.assertEqual(C.category_for_path(r"C:\Users\dev\Notes\ideas\idea.md", cwd), "vault")
        self.assertEqual(C.category_for_path(r"C:\Users\dev\.agents\settings.json", cwd), "config")
        self.assertEqual(C.category_for_path(r"D:\Other\file.txt", cwd), "folder")

    def test_secret_redaction(self) -> None:
        redacted = C.redact_text("curl -H 'Authorization: Bearer secret_token_123456' https://api.example.com?api_key=abc123")
        self.assertNotIn("secret_token_123456", redacted)
        self.assertNotIn("abc123", redacted)
        self.assertIn("<redacted>", redacted)

    def test_mcp_category(self) -> None:
        self.assertEqual(C.mcp_category("t3-code", "delegate_task"), "agent")
        self.assertEqual(C.mcp_category("context7", "query-docs"), "mcp")
        self.assertEqual(C.mcp_category("brave", "web_search"), "internet")


class TestResources(unittest.TestCase):
    def test_split_drive_roots_and_project(self) -> None:
        cwd = PROJECT
        self.assertEqual(R._split(r"C:\\", cwd), ("folder", "C:", ""))
        self.assertEqual(R._split("C:", cwd), ("folder", "C:", ""))
        self.assertEqual(R._split(PROJECT + r"\frontend\src", cwd), ("project", cwd, r"frontend\src"))
        self.assertEqual(R._split("observatory", cwd), ("project", cwd, "observatory"))

    def test_skill_name_for_path(self) -> None:
        p = r"C:\Users\dev\.gemini\antigravity\builtin\skills\antigravity_guide\SKILL.md"
        self.assertEqual(R.skill_name_for_path(p), "antigravity_guide")
        self.assertEqual(R.skill_name_for_path(r"C:\Users\dev\.claude\skills\.system\foo\SKILL.md"), "foo")
        self.assertEqual(R.skill_name_for_path(r"C:\work\notes\README.md"), "")

    def test_command_family_and_intent(self) -> None:
        fam, prog = R.command_family("git diff --check")
        self.assertEqual(fam, "git")
        self.assertEqual(prog, "git")
        self.assertEqual(R.command_intent("git diff --check", fam), "verify")

        fam2, _ = R.command_family("npm run build")
        self.assertEqual(fam2, "node")
        self.assertEqual(R.command_intent("npm run build", fam2), "build")

        fam3, _ = R.command_family("python -m unittest discover -s tests")
        self.assertEqual(fam3, "python")
        self.assertEqual(R.command_intent("python -m unittest discover -s tests", fam3), "tests")

    def test_command_info_for_readable_labels(self) -> None:
        info = R.command_info('$b = "$env:TEMP\\x"; cd C:\\work\\api && pytest -q tests')
        self.assertEqual(info["intent"], "tests")
        self.assertEqual(info["family"], "python")
        self.assertEqual(info["prog"], "pytest")
        self.assertEqual(R.command_info("git status --short"), {"family": "git", "prog": "git", "intent": "git"})
        self.assertEqual(R.command_info("")["family"], "other")

    def test_shell_events_carry_command_info(self) -> None:
        import sqlite3
        import tempfile
        from pathlib import Path

        from vibeobservatory import server
        from vibeobservatory.db import init_db
        from vibeobservatory.store import Store

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        con = init_db(Path(tmp.name) / "obs.sqlite")
        sent: list[dict] = []
        store = Store(con, notify=sent.append)
        store.live = True
        store.add_event("claude:s1", "2026-12-08T10:00:00.000Z", "shell", "shell", "jsonl", "r1", target="npm run build")
        store.add_event("claude:s1", "2026-12-08T10:00:01.000Z", "file_read", "project", "jsonl", "r2", target="a.py")
        self.assertEqual(sent[0]["event"]["cmd"]["intent"], "build")
        self.assertNotIn("cmd", sent[1]["event"])
        con.row_factory = sqlite3.Row
        events = {e["kind"]: e for e in server._events(con, "claude:s1", 10)}
        self.assertEqual(events["shell"]["cmd"], {"family": "node", "prog": "npm", "intent": "build"})
        self.assertNotIn("cmd", events["file_read"])
        con.close()

    def test_agent_scripts_follow_config_roots(self) -> None:
        fam, item = R.command_family(r"python C:\Users\dev\.agents\hooks\notify.py --quiet")
        self.assertEqual((fam, item), ("agent_scripts", "notify.py"))


if __name__ == "__main__":
    unittest.main()
