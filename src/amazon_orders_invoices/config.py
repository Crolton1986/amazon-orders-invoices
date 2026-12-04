"""Runtime paths and settings, read from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    output_dir: Path
    headless: bool

    @property
    def storage_state_path(self) -> Path:
        """Saved Playwright browser session (cookies). Never commit this file."""
        return self.data_dir / "storage_state.json"

    @classmethod
    def from_env(cls) -> Settings:
        data_dir = Path(os.environ.get("AOI_DATA_DIR", ".data")).expanduser()
        output_dir = Path(os.environ.get("AOI_OUTPUT_DIR", "output")).expanduser()
        headless = os.environ.get("AOI_HEADLESS", "true").lower() not in {"0", "false", "no"}
        return cls(data_dir=data_dir, output_dir=output_dir, headless=headless)
