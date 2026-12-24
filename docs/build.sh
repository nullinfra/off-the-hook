#!/bin/sh
# Turns docs/source/*.html into the PDFs next to this script. Needs Chromium or Chrome.
set -e
cd "$(dirname "$0")"
browser=$(command -v chromium || command -v chromium-browser || command -v google-chrome)
for page in source/*.html; do
  "$browser" --headless --disable-gpu --no-pdf-header-footer \
    --print-to-pdf="$(basename "$page" .html).pdf" "file://$PWD/$page" 2>/dev/null
done
