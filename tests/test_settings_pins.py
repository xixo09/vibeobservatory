import unittest

from vibeobservatory import settings


def agent(id_: str, home: str, enabled: bool, driver: str = "codex") -> dict:
    return {"id": id_, "driver": driver, "home": home, "label": id_, "enabled": enabled}


class AgentPinsFollowTheirHome(unittest.TestCase):
    def test_agents_sharing_an_id_keep_separate_pins(self) -> None:
        # A T3 Codex instance and the standalone ~/.codex can both be called "codex".
        doc = {"profiles": [{"id": "codex", "driver": "codex", "home": "C:/agents/t3-codex", "label": "Codex"}]}
        out = settings.merge(doc, settings.SettingsIn(agents=[agent("codex", "C:/Users/me/.codex", False)]))
        pins = {p["home"]: p for p in out["profiles"]}
        self.assertNotIn("enabled", pins["C:/agents/t3-codex"])
        self.assertFalse(pins["C:/Users/me/.codex"]["enabled"])

    def test_same_home_updates_the_existing_pin(self) -> None:
        doc = {"profiles": [{"id": "codex", "driver": "codex", "home": "C:/agents/t3-codex", "label": "Codex"}]}
        out = settings.merge(doc, settings.SettingsIn(agents=[agent("codex", "C:/agents/t3-codex/", False)]))
        self.assertEqual(len(out["profiles"]), 1)
        self.assertFalse(out["profiles"][0]["enabled"])

    def test_pin_without_home_is_matched_by_id_and_gains_the_home(self) -> None:
        doc = {"profiles": [{"id": "work", "driver": "claude", "label": "Work"}]}
        out = settings.merge(doc, settings.SettingsIn(agents=[agent("work", "C:/agents/work", False, "claude")]))
        self.assertEqual(out["profiles"], [{"id": "work", "driver": "claude", "label": "work", "home": "C:/agents/work",
                                            "enabled": False}])


if __name__ == "__main__":
    unittest.main()
