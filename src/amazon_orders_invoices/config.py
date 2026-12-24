"""Runtime paths and settings, read from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    output_dir: Path
    headless: bool
    browser_path: str | None = None
    signature: str | None = None  # stamped on invoices by `sign`; personal, never commit
    signature_style: str = "print"  # a key of signing.STYLES

    @property
    def ledger_path(self) -> Path:
        """Raw transactions from the last fetch."""
        return self.data_dir / "ledger.json"

    @property
    def documents_dir(self) -> Path:
        """Downloaded PDFs, before filing."""
        return self.data_dir / "documents"

    @property
    def originals_dir(self) -> Path:
        """Untouched copies of invoices, kept before signing."""
        return self.data_dir / "originals"

    @property
    def storage_state_path(self) -> Path:
        """Saved Playwright browser session (cookies). Never commit this file."""
        return self.data_dir / "storage_state.json"

    @classmethod
    def from_env(cls) -> Settings:
        load_dotenv()  # .env in the working directory; real env vars win
        data_dir = Path(os.environ.get("AOI_DATA_DIR", ".data")).expanduser()
        output_dir = Path(os.environ.get("AOI_OUTPUT_DIR", "output")).expanduser()
        headless = os.environ.get("AOI_HEADLESS", "true").lower() not in {"0", "false", "no"}
        browser_path = os.environ.get("AOI_BROWSER_PATH") or None
        signature = os.environ.get("AOI_SIGNATURE", "").strip() or None
        style = os.environ.get("AOI_SIGNATURE_STYLE", "").strip().lower() or "print"
        return cls(data_dir, output_dir, headless, browser_path, signature, style)
