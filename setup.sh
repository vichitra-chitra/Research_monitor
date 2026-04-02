#!/bin/bash
# setup.sh — One-time setup for Research Monitor
# Run: bash setup.sh

set -e

echo "=== Research Monitor Setup ==="

# 1. Python virtual environment
if [ ! -d "venv" ]; then
  python3 -m venv venv
  echo "✓ Created virtual environment"
fi

source venv/bin/activate
pip install --upgrade pip -q
pip install -r requirements.txt -q
echo "✓ Dependencies installed"

# 2. Create directories
mkdir -p state logs
echo "✓ Directories created"

# 3. .env check
if [ ! -f ".env" ]; then
  cp .env.template .env
  echo ""
  echo "⚠️  .env file created from template."
  echo "    Open .env and fill in:"
  echo "      ANTHROPIC_API_KEY"
  echo "      GMAIL_SENDER"
  echo "      GMAIL_APP_PASSWORD"
  echo ""
else
  echo "✓ .env already exists"
fi

# 4. Cron setup
echo ""
echo "=== Cron Scheduling (daily 07:00 Berlin time) ==="
echo ""
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CRON_CMD="0 5 * * * cd ${SCRIPT_DIR} && ${SCRIPT_DIR}/venv/bin/python main.py >> ${SCRIPT_DIR}/logs/cron.log 2>&1"
# Note: 07:00 Berlin = 05:00 UTC in summer (CEST) / 06:00 UTC in winter (CET)
# Using 05:00 UTC as a safe default; adjust as needed.

echo "Proposed cron entry (05:00 UTC = ~07:00 Berlin):"
echo ""
echo "  $CRON_CMD"
echo ""
read -p "Add this cron entry now? [y/N] " yn
if [[ "$yn" =~ ^[Yy]$ ]]; then
  (crontab -l 2>/dev/null; echo "$CRON_CMD") | crontab -
  echo "✓ Cron job added."
  echo "  Verify with: crontab -l"
else
  echo "  Skipped. Add manually with: crontab -e"
fi

echo ""
echo "=== Setup complete ==="
echo ""
echo "Next steps:"
echo "  1. Fill in .env with your API keys and Gmail credentials"
echo "  2. Edit sources.yaml to add your custom bookmarks"
echo "  3. Test: source venv/bin/activate && python main.py"
echo ""
