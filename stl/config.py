"""Settings, loaded from .env. Every secret stays in .env, never in code."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DATA_DIR = ROOT / "data"
DB_PATH = Path(os.getenv("STL_DB", str(DATA_DIR / "speed_to_lead.db")))
SCREENSHOT_DIR = Path(os.getenv("STL_SCREENSHOTS", str(DATA_DIR / "screenshots")))

ALLO_API_KEY = os.getenv("ALLO_API_KEY", "").strip()
# The prospect's US number in Allo (E.164). Every callback and text lands here.
ALLO_US_NUMBER = os.getenv("ALLO_US_NUMBER", "").strip()

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "").strip()
LLM_MODEL = os.getenv("LLM_MODEL", "claude-opus-5-5").strip()
# Needed only for organization-level keys that are not scoped to a workspace.
ANTHROPIC_WORKSPACE_ID = os.getenv("ANTHROPIC_WORKSPACE_ID", "").strip()

GMAIL_ADDRESS = os.getenv("GMAIL_ADDRESS", "").strip()
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()

# Timezone used to display results (Miami).
LOCAL_TZ = "America/New_York"

# Fixed costs of the whole run (Allo number + AI receptionist add-on...), in USD.
# The report spreads them over the companies tested.

# Placeholder used only for local test pages (555-01xx numbers are fictional).
TEST_PHONE = "+13055550123"
TEST_EMAIL = "carter.test@example.com"
