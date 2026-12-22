#!/bin/sh
set -eu

# The folder can move: find the project from this script's own location.
project_root="$(cd "$(dirname "$0")/.." && pwd)"
python="$project_root/job_alert_bot/.venv/bin/python"

# launchd keeps this small watcher alive. Once Telegram opens, it becomes
# the bot process so launchd can restart the bot if it exits unexpectedly.
while ! /usr/bin/pgrep -x Telegram >/dev/null 2>&1; do
    /bin/sleep 5
done

cd "$project_root"
exec "$python" -m job_alert_bot
