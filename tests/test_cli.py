from pathlib import Path

import pytest
from typer.testing import CliRunner

from amazon_orders_invoices import __version__
from amazon_orders_invoices.cli import app
from amazon_orders_invoices.config import Settings

runner = CliRunner()


def test_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.stdout


def test_settings_from_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AOI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("AOI_OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.setenv("AOI_HEADLESS", "false")
    settings = Settings.from_env()
    assert settings.data_dir == tmp_path / "data"
    assert settings.output_dir == tmp_path / "out"
    assert settings.headless is False
    assert settings.storage_state_path == tmp_path / "data" / "storage_state.json"


def test_config_command() -> None:
    result = runner.invoke(app, ["config"])
    assert result.exit_code == 0
    assert "storage_state" in result.stdout
