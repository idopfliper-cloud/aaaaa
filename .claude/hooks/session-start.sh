#!/bin/bash
# מתקין את התלויות של הסקריפט (yfinance, pandas, lxml) בתחילת סשן Claude Code on the web,
# כדי שאפשר יהיה להריץ את earnings_drop_analysis.py ישירות.
# רץ בסינכרון — הסשן מתחיל רק אחרי שההתקנה מסתיימת (מבטיח שהתלויות מוכנות).
set -euo pipefail

# להתקין רק בסביבה מרוחקת (web). מקומית ההנחה היא שהמשתמש מנהל את התלויות בעצמו.
if [ "${CLAUDE_CODE_REMOTE:-}" != "true" ]; then
  exit 0
fi

cd "${CLAUDE_PROJECT_DIR:-.}"

if [ -f requirements.txt ]; then
  # אל תפיל את תחילת הסשן אם אין גישת רשת ל-PyPI — רק אזהרה.
  if ! python3 -m pip install --quiet --disable-pip-version-check -r requirements.txt; then
    echo "אזהרה: התקנת התלויות נכשלה (ככל הנראה אין גישת רשת ל-PyPI). הסשן ימשיך בכל זאת." >&2
  fi
fi
