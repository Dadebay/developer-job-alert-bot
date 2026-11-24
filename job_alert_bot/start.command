#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
exec job_alert_bot/.venv/bin/python -m job_alert_bot
