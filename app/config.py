import os

GITHUB_APP_ID = os.getenv("GITHUB_APP_ID", "")
WEBHOOK_SECRET = os.getenv("GITHUB_WEBHOOK_SECRET", "")
# Either a path to the PEM file, or the PEM itself in GITHUB_PRIVATE_KEY
# (literal "\n" sequences are accepted, for hosts that only take one-line env vars).
PRIVATE_KEY_PATH = os.getenv("GITHUB_PRIVATE_KEY_PATH", "./private-key.pem")
PRIVATE_KEY = os.getenv("GITHUB_PRIVATE_KEY", "")
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://fth:fth@localhost:5432/fth")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
GITHUB_API = os.getenv("GITHUB_API", "https://api.github.com")

# Stats thresholds
MIN_RUNS_FOR_FLAKE = int(os.getenv("MIN_RUNS_FOR_FLAKE", "5"))
QUARANTINE_MIN_LOWER_BOUND = float(os.getenv("QUARANTINE_MIN_LOWER_BOUND", "0.02"))
# A run attempt where at least this many tests failed and all of them passed on a re-run of the
# same commit is treated as an infrastructure outage, not flakiness. 0 disables.
OUTAGE_MIN_FAILURES = int(os.getenv("OUTAGE_MIN_FAILURES", "3"))

# Which workflow artifacts to search for JUnit XML (regex on the artifact name), and size caps.
ARTIFACT_NAME_PATTERN = os.getenv("ARTIFACT_NAME_PATTERN", r"(?i)junit|xunit|test|report|result|surefire")
MAX_ARTIFACT_BYTES = int(os.getenv("MAX_ARTIFACT_MB", "100")) * 1024 * 1024
MAX_REPORT_BYTES = int(os.getenv("MAX_REPORT_MB", "50")) * 1024 * 1024

# Feature switches
ENABLE_PR_COMMENTS = os.getenv("ENABLE_PR_COMMENTS", "true").lower() == "true"
ENABLE_QUARANTINE = os.getenv("ENABLE_QUARANTINE", "true").lower() == "true"

# Dashboard: HTTP Basic auth. If DASHBOARD_PASSWORD is empty the dashboard is disabled.
DASHBOARD_USER = os.getenv("DASHBOARD_USER", "admin")
DASHBOARD_PASSWORD = os.getenv("DASHBOARD_PASSWORD", "")

QUEUE_NAME = "fth"
