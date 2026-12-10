"""Quota (T3 caches, Codex rollouts) and estimated cost at API prices."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from vibeobservatory import pricing, quota
from vibeobservatory.config import Config, Profile
from vibeobservatory.db import init_db
from vibeobservatory.store import Store

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def limits(checked: datetime, *windows: dict, credits: dict | None = None) -> dict:
    out = {"checkedAt": iso(checked), "windows": list(windows)}
    if credits is not None:
        out["resetCredits"] = credits
    return out


def win(kind: str, minutes: int | None, used: float, resets: datetime | None, wid: str = "x") -> dict:
    w = {"id": wid, "kind": kind, "label": kind.title(), "usedPercent": used}
    if minutes:
        w["windowDurationMins"] = minutes
    if resets:
        w["resetsAt"] = iso(resets)
    return w


class QuotaBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="quota-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        home_patch = patch("vibeobservatory.discovery.HOME", self.tmp / "user")
        home_patch.start()
        self.addCleanup(home_patch.stop)
        self.t3 = self.tmp / "t3home" / "userdata"
        self.caches = self.tmp / "t3home" / "caches"
        self.t3.mkdir(parents=True)
        self.caches.mkdir()
        self.codex = self.tmp / "codex"
        self.cfg = Config(data_dir=self.tmp / "data", t3_dir=self.t3, codex_home=self.codex, codex_extra_homes=[],
                          discover_t3=True, discover_standalone=False, discover_env=False)
        quota._ROLLOUTS.memo.clear()

    def instances(self, **inst: dict) -> None:
        (self.t3 / "settings.json").write_text(json.dumps({"providerInstances": inst}), encoding="utf-8")

    def cache(self, iid: str, doc) -> None:
        text = doc if isinstance(doc, str) else json.dumps(doc)
        (self.caches / f"{iid}.json").write_text(text, encoding="utf-8")
        quota._cache.data.clear()  # rewrites within one clock tick keep the mtime (and here the size)

    def collect(self) -> dict:
        return quota.collect(self.cfg, NOW)


class QuotaTests(QuotaBase):
    def test_no_quota_anywhere(self) -> None:
        self.assertEqual(self.collect()["accounts"], [])
        shutil.rmtree(self.caches)
        self.assertEqual(self.collect()["accounts"], [])

    def test_windows_classified_by_duration_not_id(self) -> None:
        self.instances(acct={"driver": "claudeAgent", "displayName": "Work", "accentColor": "#123456"})
        self.cache("acct", {"usageLimits": limits(
            NOW - timedelta(minutes=2),
            win("weird", 300, 23, NOW + timedelta(hours=2), wid="seven_day"),
            win("session", 10080, 40, NOW + timedelta(days=3), wid="five_hour"),
            win("monthly", None, 9.8, None),
        ), "auth": {"email": "someone@example.com", "token": "secret"}})
        acc = self.collect()["accounts"][0]
        self.assertEqual((acc["label"], acc["color"], acc["source"], acc["stale"]), ("Work", "#123456", "t3", False))
        self.assertEqual([w["kind"] for w in acc["windows"]], ["session", "weekly", "monthly"])
        self.assertEqual(acc["windows"][0]["remaining_percent"], 77.0)
        self.assertNotIn("example.com", json.dumps(self.collect()))
        self.assertNotIn("secret", json.dumps(self.collect()))

    def test_expired_window_has_no_current_percent(self) -> None:
        self.instances(acct={"driver": "claudeAgent"})
        self.cache("acct", {"usageLimits": limits(NOW - timedelta(minutes=5),
                                                  win("session", 300, 90, NOW - timedelta(minutes=1)))})
        w = self.collect()["accounts"][0]["windows"][0]
        self.assertTrue(w["expired"])
        self.assertIsNone(w["used_percent"])
        self.assertIsNone(w["remaining_percent"])

    def test_gemini_model_groups_ignore_window_order(self) -> None:
        windows = [
            win("weekly", 300, 11, NOW + timedelta(hours=2), wid="gemini-5h"),
            win("session", 10080, 22, NOW + timedelta(days=3), wid="gemini-weekly"),
            win("session", 300, 33, None, wid="3p-5h"),
            win("weekly", 10080, 44, None, wid="3p-weekly"),
        ]
        expected = [
            ("gemini", "session", 89.0), ("gemini", "weekly", 78.0),
            ("third_party", "session", 67.0), ("third_party", "weekly", 56.0),
        ]
        for driver in ("antigravity", "gemini"):
            for reverse in (False, True):
                with self.subTest(driver=driver, reverse=reverse):
                    self.instances(ag={"driver": driver})
                    self.cache("ag", {"usageLimits": limits(NOW, *(windows[::-1] if reverse else windows))})
                    acc = self.collect()["accounts"][0]
                    self.assertEqual(acc["driver"], "gemini")
                    actual = [(w["group"], w["kind"], w["remaining_percent"]) for w in acc["windows"]]
                    self.assertEqual(actual, expected[::-1] if reverse else expected)
                    third_party = [w for w in acc["windows"] if w["group"] == "third_party"]
                    self.assertTrue(all(w["resets_at"] is None and not w["expired"] for w in third_party))

    def test_gemini_unknown_or_missing_id_keeps_provider_label(self) -> None:
        self.instances(ag={"driver": "antigravity"})
        for wid in ("future-5h", None, 123, "gemini", "3p"):
            with self.subTest(wid=wid):
                window = win("session", 300, 25, None)
                window["label"] = "Future Models · 5-hour"
                if wid is None:
                    del window["id"]
                else:
                    window["id"] = wid
                self.cache("ag", {"usageLimits": limits(NOW, window)})
                w = self.collect()["accounts"][0]["windows"][0]
                self.assertIsNone(w["group"])
                self.assertEqual(w["label"], window["label"])
                self.assertEqual((w["kind"], w["remaining_percent"]), ("session", 75.0))

    def test_claude_and_codex_windows_have_no_group(self) -> None:
        self.instances(claude={"driver": "claudeAgent"}, codex={"driver": "codex"})
        for iid in ("claude", "codex"):
            self.cache(iid, {"usageLimits": limits(
                NOW, win("session", 300, 10, None, wid="gemini-5h"),
                win("weekly", 10080, 20, None, wid="3p-weekly"))})
        for acc in self.collect()["accounts"]:
            self.assertEqual([w["group"] for w in acc["windows"]], [None, None])
            self.assertEqual([w["kind"] for w in acc["windows"]], ["session", "weekly"])

    def test_old_reading_is_stale(self) -> None:
        self.instances(acct={"driver": "codex"})
        self.cache("acct", {"usageLimits": limits(NOW - timedelta(hours=3),
                                                  win("weekly", 10080, 10, NOW + timedelta(days=2)))})
        acc = self.collect()["accounts"][0]
        self.assertTrue(acc["stale"])
        self.assertEqual(acc["checked_at"], iso(NOW - timedelta(hours=3)))

    def test_account_without_usage_limits_and_corrupt_file(self) -> None:
        self.instances(ag={"driver": "antigravity", "displayName": "Antigravity"},
                       broken={"driver": "claudeAgent", "displayName": "Broken"},
                       off={"driver": "claudeAgent", "enabled": False},
                       acp={"driver": "acpRegistry"})
        self.cache("ag", {"driver": "antigravity", "auth": {"email": "x@example.com"}})
        self.cache("broken", "{not json")
        self.cache("off", {"usageLimits": limits(NOW, win("session", 300, 1, None))})
        self.cache("acp", {"usageLimits": {"checkedAt": iso(NOW), "windows": [], "unavailable": {"reason": "unsupported"}}})
        accs = {a["id"]: a for a in self.collect()["accounts"]}
        self.assertEqual(set(accs), {"gemini", "broken"})  # disabled and quota-less ACP instances are left out
        self.assertEqual(accs["gemini"]["label"], "Gemini")  # the provider name the app uses for its sessions
        for a in accs.values():
            self.assertEqual(a["windows"], [])
            self.assertIsNone(a["source"])

    def test_unavailable_reason_and_reset_credits(self) -> None:
        self.instances(a={"driver": "claudeAgent"}, b={"driver": "codex"})
        self.cache("a", {"usageLimits": {"checkedAt": iso(NOW), "windows": [], "unavailable": {"reason": "unsupported"}}})
        self.cache("b", {"usageLimits": limits(NOW, win("weekly", 10080, 41, NOW + timedelta(days=1)), credits={
            "availableCount": 2, "nextExpiresAt": iso(NOW + timedelta(days=4)), "nextCreditId": "id-1"})})
        accs = {a["id"]: a for a in self.collect()["accounts"]}
        self.assertEqual(accs["a"]["unavailable"], "unsupported")
        self.assertEqual(accs["b"]["reset_credits"], {"available": 2, "next_expires_at": iso(NOW + timedelta(days=4))})
        self.assertNotIn("id-1", json.dumps(accs))

    def test_profile_pin_gives_name_and_colour(self) -> None:
        self.instances(inst1={"driver": "claudeAgent", "displayName": "T3 name", "accentColor": "#000000",
                              "config": {"homePath": str(self.tmp / "home1")}})
        self.cfg.profiles = [Profile(id="work", driver="claude", home=str(self.tmp / "home1"), label="Work", color="#a3e635")]
        self.cache("inst1", {"usageLimits": limits(NOW, win("session", 300, 50, NOW + timedelta(hours=1)))})
        acc = self.collect()["accounts"][0]
        self.assertEqual((acc["id"], acc["label"], acc["color"]), ("work", "Work", "#a3e635"))
        self.cfg.profiles[0].enabled = False
        self.assertEqual(self.collect()["accounts"], [])

    def test_codex_rollout_fallback(self) -> None:
        day = self.codex / "sessions" / "2026" / "06" / "01"
        day.mkdir(parents=True)
        lines = [json.dumps({"timestamp": iso(NOW - timedelta(minutes=3)), "type": "event_msg", "payload": {
            "type": "token_count", "rate_limits": {
                "primary": {"used_percent": 12.0, "window_minutes": 300, "resets_at": int((NOW + timedelta(hours=1)).timestamp())},
                "secondary": {"used_percent": 30.0, "window_minutes": 10080, "resets_at": int((NOW - timedelta(minutes=1)).timestamp())},
            }}}), "{broken line"]
        (day / "rollout-2026-06-01T10-00-00-aaaa.jsonl").write_text("\n".join(lines), encoding="utf-8")
        self.instances(codex={"driver": "codex"})  # T3 instance without quota in its cache
        self.cache("codex", {"driver": "codex"})
        acc = self.collect()["accounts"][0]
        self.assertEqual(acc["source"], "codex_rollout")
        self.assertEqual([w["kind"] for w in acc["windows"]], ["session", "weekly"])
        self.assertEqual([w["group"] for w in acc["windows"]], [None, None])
        self.assertEqual(acc["windows"][0]["remaining_percent"], 88.0)
        self.assertTrue(acc["windows"][1]["expired"])
        # Same file, two hours later: the remembered reading expires too.
        later = quota.collect(self.cfg, NOW + timedelta(hours=2))["accounts"][0]
        self.assertIsNone(later["windows"][0]["used_percent"])
        # T3 data wins over the rollout when it has windows.
        self.cache("codex", {"usageLimits": limits(NOW, win("session", 300, 5, NOW + timedelta(hours=2)))})
        self.assertEqual(self.collect()["accounts"][0]["source"], "t3")


class PricingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="pricing-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = Config(data_dir=self.tmp / "data", t3_dir=self.tmp / "userdata")
        self.cfg.t3_dir.mkdir()
        (self.cfg.t3_dir / "settings.json").write_text("{}", encoding="utf-8")
        self.con = init_db(self.tmp / "o.sqlite")
        self.addCleanup(self.con.close)
        st = Store(self.con)
        st.upsert_session("c:1", "2026-06-01T10:00:00.000Z", provider="claude", profile="p", model="model-a")
        st.upsert_session("x:1", "2026-06-01T10:00:00.000Z", provider="codex", profile="codex", model="mystery")
        st.add_usage("c:1", "r1", "2026-06-01T10:00:00.000Z", "model-a", 1000, 10_000, 2000, 500, 0, 13_000)
        st.add_usage("c:1", "r2", "2026-06-01T10:01:00.000Z", "model-a", 1000, 300_000, 0, 500, 0, 301_000)
        st.add_usage("x:1", "r3", "2026-06-01T10:02:00.000Z", "mystery-high", 100, 0, 0, 10, 0, 100)
        self.con.commit()

    def rates(self, doc) -> None:
        f = self.tmp / "userdata" / pricing.RATES_FILE
        f.write_text(doc if isinstance(doc, str) else json.dumps({"fetchedAtMs": 1, "document": doc}), encoding="utf-8")

    def test_missing_file_hides_cost(self) -> None:
        out = pricing.by_model(self.con, self.cfg, "2026-01-01")
        self.assertFalse(out["pricing"]["available"])
        self.assertTrue(all("cost" not in r for r in out["by_model"]))

    def test_corrupt_file_hides_cost(self) -> None:
        self.rates("{oops")
        self.assertFalse(pricing.by_model(self.con, self.cfg, "2026-01-01")["pricing"]["available"])

    def test_cost_with_unpriced_model_and_tiers(self) -> None:
        self.rates({"model-a": {"input_cost_per_token": 1e-6, "output_cost_per_token": 1e-5,
                                "cache_read_input_token_cost": 1e-7, "cache_creation_input_token_cost": 2e-6,
                                "input_cost_per_token_above_200k_tokens": 2e-6,
                                "cache_read_input_token_cost_above_200k_tokens": 2e-7},
                    "azure/mystery": {"input_cost_per_token": 1, "output_cost_per_token": 1}})
        out = pricing.by_model(self.con, self.cfg, "2026-01-01")
        rows = {r["model"]: r for r in out["by_model"]}
        a = rows["model-a"]["cost"]
        self.assertAlmostEqual(a["input_tokens"], 1000 * 1e-6 + 1000 * 2e-6)
        self.assertAlmostEqual(a["cache_read_tokens"], 10_000 * 1e-7 + 300_000 * 2e-7)
        self.assertAlmostEqual(a["cache_write_tokens"], 2000 * 2e-6)
        self.assertAlmostEqual(a["output_tokens"], 1000 * 1e-5)  # no output tier: base rate for all
        self.assertIsNone(rows["mystery-high"]["cost"])  # reseller keys are never used: unpriced, not 0
        self.assertEqual(out["pricing"]["unpriced_models"], 1)
        self.assertAlmostEqual(out["pricing"]["total"], a["total"])

    def test_effort_suffix_and_first_party_prefix(self) -> None:
        self.rates({"openai/mystery": {"input_cost_per_token": 1e-6, "output_cost_per_token": 1e-6}})
        row = pricing.by_model(self.con, self.cfg, "2026-01-01")["by_model"]
        hit = next(r for r in row if r["model"] == "mystery-high")
        self.assertEqual(hit["rate_key"], "openai/mystery")
        self.assertAlmostEqual(hit["cost"]["total"], 110 * 1e-6)


if __name__ == "__main__":
    unittest.main()
