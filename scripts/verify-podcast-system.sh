#!/bin/bash
set -e  # Exit on error
# Verifiser at podcast-klippe-systemet fungerer
# Bruk: bash verify-podcast-system.sh

echo "=========================================="
echo "  PODCAST SYSTEM VERIFIKASJON"
echo "=========================================="
echo ""

ERRORS=0

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
for command_name in ffmpeg ffprobe python3; do
    if ! command -v "$command_name" >/dev/null 2>&1; then
        echo "Mangler $command_name"
        ERRORS=$((ERRORS + 1))
    fi
done
for script in podcast-clipper.py daily-podcast-clips.sh podcast_signal.py podcast_media.py; do
    if [ ! -f "$SCRIPT_DIR/$script" ]; then
        echo "Mangler $script"
        ERRORS=$((ERRORS + 1))
    fi
done
if ! python3 -B "$SCRIPT_DIR/podcast-clipper.py" status; then
    ERRORS=$((ERRORS + 1))
fi
if [ "${1:-}" = "--local" ]; then
    exit "$ERRORS"
fi

# 5. Sjekk cron-job
echo ""
echo "✓ Sjekker cron-job..."
if openclaw cron list 2>/dev/null | grep -q "PODKAST.*Daglig klipp"; then
    echo "  ✅ Cron-job aktiv"
else
    echo "  ⚠️  Cron-job ikke funnet"
fi

# 6. Sjekk RSS-feed
echo ""
echo "✓ Sjekker RSS-feed..."
if python3 -B "$SCRIPT_DIR/podcast-clipper.py" fetch-latest >/dev/null 2>&1; then
    echo "  ✅ RSS-feed tilgjengelig"
else
    echo "  ❌ RSS-feed utilgjengelig"
    ERRORS=$((ERRORS+1))
fi

# Oppsummering
echo ""
echo "=========================================="
if [ $ERRORS -eq 0 ]; then
    echo "  ✅ Filkontrollene besto"
else
    echo "  ⚠️  $ERRORS FEIL FUNNET"
fi
echo "=========================================="
echo ""

exit $ERRORS
