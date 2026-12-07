import os
from datetime import date, timedelta
from dotenv import load_dotenv

load_dotenv()

PROJECT_ID = os.getenv("PROJECT_ID")
DATASET_ID = "ads_data"
META_ACCESS_TOKEN = os.getenv("META_ACCESS_TOKEN")
META_AD_ACCOUNT_ID = os.getenv("META_AD_ACCOUNT_ID")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

# ── MODE SWITCH ──────────────────────────────────────────────
# "test"   = fixed historical range below (for development)
# "weekly" = last full week, Monday to Sunday (for production)
MODE = "weekly"

TEST_TIME_RANGE = {
    "since": "2025-06-01",
    "until": "2025-08-31"
}

def get_time_range():
    """Returns (time_range_dict, period_type) based on MODE."""
    if MODE == "weekly":
        today = date.today()
        last_monday = today - timedelta(days=today.weekday() + 7)
        last_sunday = last_monday + timedelta(days=6)
        return (
            {"since": last_monday.isoformat(), "until": last_sunday.isoformat()},
            "weekly"
        )
    if MODE == "yesterday":
        y = date.today() - timedelta(days=1)
        return ({"since": y.isoformat(), "until": y.isoformat()}, "daily")
    return (TEST_TIME_RANGE, "custom")