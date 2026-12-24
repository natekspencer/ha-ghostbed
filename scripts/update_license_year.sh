#!/usr/bin/env bash
# Extend the LICENSE copyright to this year, as in "2026–2027".
set -euo pipefail

YEAR=$(date +"%Y")
PATTERN="s/(Copyright( \(c\)| ©)? ([0-9]{4}))(–[0-9]{4})?/\1–${YEAR}/"

if sed --version >/dev/null 2>&1; then
  sed -i -E "$PATTERN" LICENSE
else
  sed -i '' -E "$PATTERN" LICENSE
fi
# A range that starts and ends this year is just the year.
if sed --version >/dev/null 2>&1; then
  sed -i -E "s/${YEAR}–${YEAR}/$YEAR/" LICENSE
else
  sed -i '' -E "s/${YEAR}–${YEAR}/$YEAR/" LICENSE
fi
