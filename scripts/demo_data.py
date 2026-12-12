"""Fictional dataset for screenshots and UI checks: invented projects, threads and paths, nothing real.

    python scripts/demo_data.py <empty-dir>

writes <dir>/data (Observatory data dir with its own config and database) and <dir>/t3 (a fake T3 database),
with timestamps relative to now. Then run a separate server on it:

    OBSERVATORY_DATA_DIR=<dir>/data OBSERVATORY_T3_DIR=<dir>/t3 python -m vibeobservatory serve --port 8799
"""
from __future__ import annotations

import json
import os
import random
import sqlite3
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

HOME = "/home/dev"
PROJECTS = {
    "atlas-api": f"{HOME}/projects/atlas-api",
    "orbit-web": f"{HOME}/projects/orbit-web",
    "ingest-pipeline": f"{HOME}/projects/ingest-pipeline",
    "docs-site": f"{HOME}/projects/docs-site",
    "infra": f"{HOME}/projects/infra",
}
PROFILES = [
    {"id": "demo-claude", "driver": "claude", "label": "Claude", "color": "#e8956b"},
    {"id": "demo-codex", "driver": "codex", "label": "Codex", "color": "#7aa2ff"},
    {"id": "demo-gemini", "driver": "gemini", "label": "Gemini", "color": "#5eead4"},
    {"id": "demo-claude-team", "driver": "claude", "label": "Claude Team", "color": "#f472b6"},  # quota only
]
MODELS = {"claude": "claude-opus-5-5", "codex": "gpt-6-codex", "gemini": "gemini-4-pro"}

NOW = datetime.now(timezone.utc)
rnd = random.Random(7)


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def ago(seconds: float) -> str:
    return iso(NOW - timedelta(seconds=seconds))


def demo_home(profile: dict) -> str:
    return f"{HOME}/.{profile['id'].removeprefix('demo-')}"


def setup(root: Path) -> tuple[Path, Path]:
    data, t3 = root / "data", root / "t3"
    for d in (data, t3):
        d.mkdir(parents=True, exist_ok=True)
    config = {
        "schema_version": 1,
        "discovery": {"t3": True, "standalone": False, "env": False, "detected": False},
        # Invented homes that do not exist: screens show them, so they must not reveal the machine's real paths.
        "profiles": [{**p, "home": demo_home(p)} for p in PROFILES],
        "vault_roots": [f"{HOME}/notes"],
        "project_roots": [f"{HOME}/projects"],
        "state_files": ["STATE.md"],
        "secrets_visible": True,
        "client_mode": "clear",
    }
    (data / "config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
    write_quota(root, t3)
    os.environ["OBSERVATORY_DATA_DIR"] = str(data)
    os.environ["OBSERVATORY_T3_DIR"] = str(t3)
    return data, t3


def write_quota(root: Path, t3: Path) -> None:
    """Fake T3 provider caches (`<t3 home>/caches/<id>.json`, only `usageLimits`) and model prices."""
    def window(kind: str, minutes: int | None, used: float, resets_in: float | None, label: str) -> dict:
        w = {"id": f"{kind}-window", "kind": kind, "label": label, "usedPercent": used}
        if minutes:
            w["windowDurationMins"] = minutes
        if resets_in is not None:
            w["resetsAt"] = iso(NOW + timedelta(seconds=resets_in))
        return w

    caches = root / "caches"
    caches.mkdir(exist_ok=True)
    # Quota is read only for real T3 provider instances: one per profile, on the profile's own home.
    drivers = {"claude": "claudeAgent", "codex": "codex", "gemini": "antigravity"}
    instances = {p["id"]: {"driver": drivers[p["driver"]], "displayName": p["label"], "accentColor": p["color"],
                           "config": {"homePath": demo_home(p)}} for p in PROFILES}
    (t3 / "settings.json").write_text(json.dumps({"providerInstances": instances}, indent=2), encoding="utf-8")
    quota = {
        "demo-claude": {"checkedAt": ago(90), "windows": [
            window("session", 300, 31, 2.6 * 3600, "Session"), window("weekly", 10080, 46, 3.2 * 86400, "Weekly"),
            window("monthly", None, 12, None, "Monthly spend")], "resetCredits": {"availableCount": 0}},
        "demo-claude-team": {"checkedAt": ago(2.5 * 3600), "windows": [
            window("session", 300, 64, 0.8 * 3600, "Session"), window("weekly", 10080, 28, 5.1 * 86400, "Weekly")],
            "resetCredits": {"availableCount": 1, "nextExpiresAt": iso(NOW + timedelta(days=2))}},
        "demo-codex": {"checkedAt": ago(140), "windows": [
            window("session", 300, 8, 4.1 * 3600, "Session"), window("weekly", 10080, 41, 1.6 * 86400, "Weekly")],
            "resetCredits": {"availableCount": 2, "nextExpiresAt": iso(NOW + timedelta(days=4))}},
    }
    for pid, limits in quota.items():
        (caches / f"{pid}.json").write_text(json.dumps({"usageLimits": limits}), encoding="utf-8")
    (caches / "demo-gemini.json").write_text(json.dumps({"driver": "antigravity"}), encoding="utf-8")  # no quota
    rates = {"claude-opus-5-5": {"input_cost_per_token": 4e-6, "output_cost_per_token": 2e-5,
                                 "cache_read_input_token_cost": 2e-7, "cache_creation_input_token_cost": 5e-6},
             "gpt-6-codex": {"input_cost_per_token": 1.5e-6, "output_cost_per_token": 1.2e-5,
                             "cache_read_input_token_cost": 1.5e-7}}  # gemini-4-pro left without a price
    (t3 / "usage-model-rates.json").write_text(json.dumps({"fetchedAtMs": int(NOW.timestamp() * 1000), "document": rates}),
                                               encoding="utf-8")


class Demo:
    def __init__(self, store, t3: sqlite3.Connection):
        self.store = store
        self.t3 = t3
        self.n = 0
        for name, root in PROJECTS.items():
            t3.execute("INSERT INTO projection_projects VALUES (?,?,?)", (name, name, root))
        for project_id, title in (("unused-lab", "Prototype lab"), ("archive-a", "Archive"), ("archive-b", "Archive")):
            t3.execute("INSERT INTO projection_projects VALUES (?,?,?)", (project_id, title, f"{HOME}/projects/{project_id}"))

    def ref(self) -> str:
        self.n += 1
        return f"toolu_demo_{self.n:05d}"

    def session(self, provider: str, project: str, start: float, **extra) -> str:
        native = extra.pop("native", None) or str(uuid.UUID(int=rnd.getrandbits(128)))
        key = extra.pop("key", None) or f"{provider}:{native}"
        profile = next(p["id"] for p in PROFILES if p["driver"] == provider)
        self.store.upsert_session(key, ago(start), provider=provider, profile=profile, native_id=native,
                                  entrypoint="t3-code", cwd=PROJECTS.get(project), project_label=project,
                                  model=MODELS[provider], **extra)
        return key

    def event(self, key: str, at: float, kind: str, category: str, target: str, chars: int = 0,
              error: bool = False, tool: str | None = None, detail: dict | None = None, ref: str | None = None) -> str:
        ref = ref or self.ref()
        self.store.add_event(key, ago(at), kind, category, "demo", f"{key}:{ref}", tool=tool, target=target,
                             tool_use_id=ref, detail=detail)
        if chars or error:
            self.store.set_tool_result(key, ref, chars, error, ago(max(0.5, at - 2)))
        self.store.upsert_session(key, ago(at))
        return ref

    def usage(self, key: str, provider: str, at: float, context: int, output: int) -> None:
        self.store.add_usage(key, f"r{self.ref()}", ago(at), MODELS[provider], 1200, int(context * 0.85), 900,
                             output, 0, context)

    def compaction(self, tid: str, started: float, done: float | None = None, before: int = 0, after: int = 0) -> None:
        """T3 turn item of a context compaction: running when `done` is None."""
        payload = {"startedAt": ago(started), "beforeTokenCount": before}
        if done is not None:
            payload.update(completedAt=ago(done), afterTokenCount=after)
        self.t3.execute("INSERT INTO orchestration_v2_projection_turn_items VALUES (?,?,?,?,?,?,?)",
                        (f"ti-{self.ref()}", tid, 1, "compaction", "running" if done is None else "completed",
                         ago(started if done is None else done), json.dumps(payload)))

    def thread(self, tid: str, project: str, title: str, provider: str, native: str, created: float, *,
               running: bool = False, pending: bool = False, max_tokens: int = 200_000, used: int = 0,
               delegated_from: str | None = None) -> None:
        payload = {"delegatedFrom": {"threadId": delegated_from}} if delegated_from else {}
        self.t3.execute("INSERT INTO orchestration_v2_projection_threads VALUES (?,?,?,?,?,NULL,?,NULL,?)",
                        (tid, project, title, next(p["id"] for p in PROFILES if p["driver"] == provider),
                         ago(created), ago(5), json.dumps(payload)))
        self.t3.execute("INSERT INTO orchestration_v2_projection_provider_threads VALUES (?,?,?)",
                        (tid, ago(5), json.dumps({"nativeThreadRef": {"nativeId": native},
                                                  "contextUsage": {"usedTokens": used, "maxTokens": max_tokens}})))
        self.t3.execute("INSERT INTO orchestration_v2_projection_provider_turns VALUES (?,?,?)",
                        (tid, "running" if running else "completed", ago(min(created, 600))))
        if pending:
            self.t3.execute("INSERT INTO orchestration_v2_projection_runtime_requests VALUES (?,?,?,?)",
                            (tid, "pending", ago(40), "command"))


def file_ev(d: Demo, key: str, at: float, project: str, rel: str, write: bool = False, chars: int = 2400) -> None:
    path = f"{PROJECTS[project]}/{rel}"
    cat = "state" if rel.endswith("STATE.md") else "project"
    d.event(key, at, "file_write" if write else "file_read", cat, path, chars, tool="Edit" if write else "Read")


def shell(d: Demo, key: str, at: float, command: str, description: str = "", code: int = 0, chars: int = 1800) -> None:
    d.event(key, at, "shell", "shell", command, chars, error=code != 0, tool="Bash",
            detail={"description": description, "exit_code": code})


def turn(d: Demo, key: str, provider: str, start: float, steps: list, base_ctx: int, project: str) -> None:
    """A user prompt, instructions, then the steps (callables or tuples) spread up to now."""
    d.event(key, start, "prompt", "user", "(prompt)")
    d.event(key, start - 1, "instructions", "instructions", f"{PROJECTS[project]}/AGENTS.md",
            detail={"chars": 5200})
    gap = (start - 8) / max(1, len(steps) - 1)
    at = start - 3
    ctx = base_ctx
    for i, step in enumerate(steps):
        step(at)
        if i % 2 == 0:
            ctx += rnd.randint(2500, 7000)
            d.usage(key, provider, at, ctx, rnd.randint(300, 1600))
        at -= gap


def build(root: Path) -> None:
    data, t3_dir = setup(root)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from vibeobservatory.db import backfill_session_stats, init_db
    from vibeobservatory.store import Store

    t3 = sqlite3.connect(str(t3_dir / "statev2.sqlite"))
    t3.executescript("""
        CREATE TABLE projection_projects (project_id TEXT PRIMARY KEY, title TEXT, workspace_root TEXT);
        CREATE TABLE orchestration_v2_projection_threads (thread_id TEXT PRIMARY KEY, project_id TEXT, title TEXT,
            provider_instance_id TEXT, created_at TEXT, archived_at TEXT, updated_at TEXT, deleted_at TEXT, payload_json TEXT);
        CREATE TABLE orchestration_v2_projection_provider_turns (thread_id TEXT, status TEXT, started_at TEXT);
        CREATE TABLE orchestration_v2_projection_runtime_requests (thread_id TEXT, status TEXT, created_at TEXT, kind TEXT);
        CREATE TABLE orchestration_v2_projection_provider_threads (thread_id TEXT, updated_at TEXT, payload_json TEXT);
        CREATE TABLE orchestration_v2_projection_subagents (thread_id TEXT, child_thread_id TEXT, origin TEXT,
            status TEXT, payload_json TEXT);
        CREATE TABLE orchestration_v2_projection_turn_items (turn_item_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL,
            ordinal INTEGER NOT NULL, type TEXT NOT NULL, status TEXT NOT NULL, updated_at TEXT NOT NULL, payload_json TEXT NOT NULL);
        CREATE INDEX orchestration_v2_projection_turn_items_thread_type_idx
            ON orchestration_v2_projection_turn_items(thread_id, type, status);
    """)
    con = init_db(data / "observatory.sqlite")
    d = Demo(Store(con), t3)

    # 1 · atlas-api: rate limiting, eight parallel subagents (five running, three finished).
    k1 = d.session("claude", "atlas-api", 1500, native="a1a1a1a1-0000-4000-8000-000000000001")
    d.thread("th-atlas-rate", "atlas-api", "Add rate limiting to the public API", "claude", "a1a1a1a1-0000-4000-8000-000000000001",
             1500, running=True, used=96_000)
    turn(d, k1, "claude", 1400, [
        lambda at: file_ev(d, k1, at, "atlas-api", "src/middleware/auth.py"),
        lambda at: d.event(k1, at, "file_search", "project", f"rate_limit @ {PROJECTS['atlas-api']}/src", 900, tool="Grep"),
        lambda at: file_ev(d, k1, at, "atlas-api", "src/config/settings.py"),
        lambda at: d.event(k1, at, "web_fetch", "internet", "https://datatracker.ietf.org/doc/html/rfc6585", 14000, tool="WebFetch"),
        lambda at: shell(d, k1, at, "pytest -q tests/test_auth.py", "Run the auth tests"),
        lambda at: d.event(k1, at, "mcp", "mcp", "github.list_pull_requests", 3200, tool="mcp__github__list_pull_requests",
                           detail={"server": "github", "tool": "list_pull_requests"}),
        lambda at: file_ev(d, k1, at, "atlas-api", "src/middleware/rate_limit.py", write=True),
        lambda at: d.event(k1, at, "file_read", "vault", f"{HOME}/notes/Patterns/Token bucket.md", 3100, tool="Read"),
    ], 38_000, "atlas-api")
    subs = [
        ("Explore: Map the auth middleware", True, 380), ("Explore: Find rate-limit settings", True, 360),
        ("Explore: Review the Redis client", True, 340), ("general-purpose: Draft token bucket tests", True, 300),
        ("general-purpose: Benchmark sliding window", True, 280), ("web-fetch: Read RFC 6585", False, 420),
        ("web-fetch: Read the Redis rate-limit pattern", False, 410), ("web-fetch: Read the gateway docs", False, 400),
    ]
    for i, (typ, running, start) in enumerate(subs):
        ref = d.event(k1, start + 2, "subagent", "agent", typ, 0 if running else 6000, tool="Agent")
        sk = d.session("claude", "atlas-api", start, key=f"{k1}/agent-{i:02d}", agent_kind="subagent",
                       parent_session_key=k1, parent_tool_use_id=ref, agent_type=typ)
        if typ.startswith("web-fetch"):
            url = ["https://datatracker.ietf.org/doc/html/rfc6585", "https://redis.io/docs/latest/develop/use/patterns/",
                   "https://developer.mozilla.org/docs/Web/HTTP/Status/429"][i - 5]
            d.event(sk, start - 20, "web_fetch", "internet", url, 22000, tool="WebFetch")
            d.usage(sk, "claude", start - 30, 18000, 2400)
            continue
        for j, rel in enumerate(["src/middleware/auth.py", "src/cache/redis_client.py", "tests/test_auth.py",
                                 "src/config/settings.py", "src/api/routes.py"][i % 3: i % 3 + 3]):
            file_ev(d, sk, start - 30 - j * 40, "atlas-api", rel)
        if "tests" in typ:
            file_ev(d, sk, 60, "atlas-api", "tests/test_rate_limit.py", write=True)
            shell(d, sk, 20, "pytest -q tests/test_rate_limit.py -x", "Run the new rate limit tests", code=1)
        if "Benchmark" in typ:
            shell(d, sk, 15, "python -m bench.sliding_window --requests 20000", "Benchmark the sliding window")
        d.usage(sk, "claude", 30, 24000 + i * 1500, 1800)

    # 2 · orbit-web: chart theme migration (Codex) with a delegated review thread (Claude).
    k2 = d.session("codex", "orbit-web", 2400, native="c2c2c2c2-0000-4000-8000-000000000002")
    d.thread("th-orbit-theme", "orbit-web", "Migrate dashboard charts to the new theme", "codex", "c2c2c2c2-0000-4000-8000-000000000002",
             2400, running=True, used=142_000, max_tokens=272_000)
    turn(d, k2, "codex", 1300, [
        lambda at: file_ev(d, k2, at, "orbit-web", "src/charts/theme.ts"),
        lambda at: file_ev(d, k2, at, "orbit-web", "src/charts/LineChart.tsx", write=True),
        lambda at: shell(d, k2, at, "cd /home/dev/projects/orbit-web && npx vitest run src/charts --reporter=dot"),
        lambda at: file_ev(d, k2, at, "orbit-web", "src/charts/BarChart.tsx", write=True),
        lambda at: shell(d, k2, at, "npm run build"),
        lambda at: d.event(k2, at, "delegation", "agent", "Claude · Audit chart colour contrast", 400, tool="t3.thread_launch"),
        lambda at: file_ev(d, k2, at, "orbit-web", "src/styles/tokens.css", write=True),
        lambda at: shell(d, k2, at, "git status --short"),
    ], 52_000, "orbit-web")
    k2b = d.session("claude", "orbit-web", 700, native="d2d2d2d2-0000-4000-8000-000000000003")
    d.thread("th-orbit-contrast", "orbit-web", "Audit chart colour contrast", "claude", "d2d2d2d2-0000-4000-8000-000000000003",
             700, running=True, used=41_000, delegated_from="th-orbit-theme")
    turn(d, k2b, "claude", 650, [
        lambda at: file_ev(d, k2b, at, "orbit-web", "src/styles/tokens.css"),
        lambda at: d.event(k2b, at, "web_fetch", "internet", "https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum", 9000, tool="WebFetch"),
        lambda at: shell(d, k2b, at, "node scripts/contrast-report.mjs --format table", "Measure contrast ratios"),
        lambda at: file_ev(d, k2b, at, "orbit-web", "docs/contrast-report.md", write=True),
    ], 21_000, "orbit-web")

    # 3 · ingest-pipeline: waiting for approval (Gemini).
    # A true subagent (unlike the launched contrast audit above). Its parent is waiting.
    wait_native = "c7c7c7c7-0000-4000-8000-000000000008"
    wait_key = d.session("codex", "docs-site", 420, native=wait_native)
    d.thread("th-docs-review", "docs-site", "Check guide examples", "codex", wait_native,
             420, running=True, used=24000)
    t3.execute("INSERT INTO orchestration_v2_projection_subagents VALUES (?,?,?,?,?)",
               ("th-docs-onboard", "th-docs-review", "app", "running", "{}"))
    file_ev(d, wait_key, 4, "docs-site", "content/guide/examples.md")
    k3 = d.session("gemini", "ingest-pipeline", 3000, native="e3e3e3e3-0000-4000-8000-000000000004")
    d.thread("th-ingest-flaky", "ingest-pipeline", "Fix the flaky CSV import test", "gemini", "e3e3e3e3-0000-4000-8000-000000000004",
             3000, pending=True, used=310_000, max_tokens=1_000_000)
    turn(d, k3, "gemini", 900, [
        lambda at: file_ev(d, k3, at, "ingest-pipeline", "pipeline/readers/csv_reader.py"),
        lambda at: shell(d, k3, at, "pytest tests/test_csv_import.py -k unicode -x", code=1),
        lambda at: file_ev(d, k3, at, "ingest-pipeline", "tests/fixtures/latin1.csv"),
        lambda at: file_ev(d, k3, at, "ingest-pipeline", "pipeline/readers/csv_reader.py", write=True),
        lambda at: shell(d, k3, at, "pytest tests/test_csv_import.py -x"),
    ], 180_000, "ingest-pipeline")

    # 4 · infra: idle after dependency updates (two finished subagents).
    k4 = d.session("claude", "infra", 5200, native="f4f4f4f4-0000-4000-8000-000000000005")
    d.thread("th-infra-deps", "infra", "Weekly dependency updates", "claude", "f4f4f4f4-0000-4000-8000-000000000005",
             5200, used=77_000)
    turn(d, k4, "claude", 1700, [
        lambda at: shell(d, k4, at, "npm outdated --json"),
        lambda at: d.event(k4, at, "web_search", "internet", "terraform aws provider 6.0 breaking changes", 5000, tool="WebSearch"),
        lambda at: file_ev(d, k4, at, "infra", "terraform/versions.tf", write=True),
        lambda at: shell(d, k4, at, "terraform plan -no-color", "Preview the provider upgrade"),
        lambda at: file_ev(d, k4, at, "infra", "STATE.md", write=True),
    ], 30_000, "infra")
    for i, typ in enumerate(["web-fetch: Read the provider changelog", "Explore: Find pinned modules"]):
        ref = d.event(k4, 1500 - i * 20, "subagent", "agent", typ, 5000, tool="Agent")
        sk = d.session("claude", "infra", 1490 - i * 20, key=f"{k4}/agent-{i:02d}", agent_kind="subagent",
                       parent_session_key=k4, parent_tool_use_id=ref, agent_type=typ)
        file_ev(d, sk, 1450 - i * 20, "infra", "terraform/modules/network/main.tf")
        d.usage(sk, "claude", 1440 - i * 20, 15000, 1200)

    # 5 · docs-site: idle.
    k5 = d.session("claude", "docs-site", 9000, native="a5a5a5a5-0000-4000-8000-000000000006")
    d.thread("th-docs-onboard", "docs-site", "Write the onboarding guide", "claude", "a5a5a5a5-0000-4000-8000-000000000006",
             9000, used=58_000)
    turn(d, k5, "claude", 1750, [
        lambda at: file_ev(d, k5, at, "docs-site", "content/guide/index.md"),
        lambda at: d.event(k5, at, "file_read", "vault", f"{HOME}/notes/Team/Onboarding checklist.md", 2600, tool="Read"),
        lambda at: file_ev(d, k5, at, "docs-site", "content/guide/getting-started.md", write=True),
        lambda at: shell(d, k5, at, "npm run lint:links", "Check the internal links"),
    ], 26_000, "docs-site")

    # 6 · atlas-api: a second thread that ended in an error (Codex).
    k6 = d.session("codex", "atlas-api", 7000, native="b6b6b6b6-0000-4000-8000-000000000007")
    d.thread("th-atlas-cold", "atlas-api", "Investigate slow cold starts", "codex", "b6b6b6b6-0000-4000-8000-000000000007",
             7000, used=120_000, max_tokens=272_000)
    turn(d, k6, "codex", 1200, [
        lambda at: file_ev(d, k6, at, "atlas-api", "src/app.py"),
        lambda at: shell(d, k6, at, "python -X importtime -c \"import app\" 2> importtime.log"),
        lambda at: file_ev(d, k6, at, "atlas-api", "importtime.log"),
        lambda at: shell(d, k6, at, "docker compose up -d --build api", code=1),
    ], 64_000, "atlas-api")
    t3.execute("UPDATE orchestration_v2_projection_provider_turns SET status = 'failed' WHERE thread_id = 'th-atlas-cold'")

    # Context compactions: one running now (T3 only), one finished a few minutes ago (T3 and the transcript).
    d.compaction("th-orbit-theme", 35, before=231_000)
    d.compaction("th-docs-onboard", 250, 190, before=400_000, after=20_000)
    d.event(k5, 191, "compaction", "instructions", "auto", tool="compact",
            detail={"trigger": "auto", "pre_tokens": 400_000, "post_tokens": 20_000})

    # History for Metrics and History: two weeks of closed sessions.
    for day in range(1, 15):
        for _ in range(rnd.randint(2, 5)):
            provider = rnd.choice(["claude", "claude", "codex", "gemini"])
            project = rnd.choice(list(PROJECTS))
            start = day * 86400 + rnd.randint(3600, 30000)
            key = d.session(provider, project, start, title=rnd.choice([
                "Tidy up the error handling", "Add pagination to the export", "Review the release notes",
                "Speed up the test suite", "Update the API reference", "Fix the date parsing bug"]))
            for j in range(rnd.randint(4, 12)):
                at = start - j * 90
                choice = rnd.random()
                if choice < 0.45:
                    file_ev(d, key, at, project, rnd.choice(["README.md", "src/main.py", "src/utils.ts", "docs/index.md"]),
                            write=choice < 0.12)
                elif choice < 0.75:
                    shell(d, key, at, rnd.choice(["pytest -q", "npm test", "git diff --stat", "ruff check ."]))
                elif choice < 0.9:
                    d.event(key, at, "web_fetch", "internet", "https://docs.python.org/3/library/datetime.html", 8000, tool="WebFetch")
                else:
                    d.event(key, at, "file_read", "vault", f"{HOME}/notes/Patterns/Retries.md", 2000, tool="Read")
                d.usage(key, provider, at, 30_000 + j * 6000, rnd.randint(400, 2600))

    # Older history for the «All» period (months on the chart): about ten months, two to four sessions a week,
    # with two quiet stretches so the gaps show.
    for day in range(15, 300):
        if 95 <= day < 140 or 200 <= day < 210 or rnd.random() > 0.45:
            continue
        provider = rnd.choice(["claude", "claude", "codex", "gemini"])
        project = rnd.choice(list(PROJECTS))
        start = day * 86400 + rnd.randint(3600, 30000)
        key = d.session(provider, project, start, title=rnd.choice([
            "Refactor the config loader", "Write migration notes", "Triage flaky tests", "Draft the changelog"]))
        for j in range(rnd.randint(3, 8)):
            at = start - j * 120
            if rnd.random() < 0.6:
                file_ev(d, key, at, project, rnd.choice(["README.md", "src/main.py", "docs/index.md"]), write=j == 0)
            else:
                shell(d, key, at, rnd.choice(["pytest -q", "npm test", "git log --oneline"]))
            d.usage(key, provider, at, 25_000 + j * 5000, rnd.randint(300, 2200))

    t3.commit()
    t3.close()
    d.store.refresh_stats(d.store.pop_touched())
    con.commit()
    backfill_session_stats(con)
    con.commit()
    con.close()
    print(f"demo data in {root}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    target = Path(sys.argv[1]).resolve()
    if target.exists() and any(target.iterdir()):
        sys.exit(f"{target} is not empty")
    build(target)
