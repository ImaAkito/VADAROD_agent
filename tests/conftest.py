import pytest

from agent import plans, taxes


@pytest.fixture(autouse=True)
def _tax_store(tmp_path, monkeypatch):
    """Налоговые профили — во временный файл: тесты не трогают data/ и не зависят от запущенного приложения."""
    monkeypatch.setattr(taxes, "STORE", tmp_path / "tax_profiles.json")
    monkeypatch.setattr(plans, "STORE", tmp_path / "plans.json")
