"""Never start real quota CLI commands in the test suite."""
import pytest

from vibeobservatory import quota_commands


@pytest.fixture(autouse=True)
def no_real_quota_commands(monkeypatch):
    def blocked(*args, **kwargs):
        raise ValueError("quota subprocess must be mocked in tests")
    monkeypatch.setattr(quota_commands, "run_command", blocked)
