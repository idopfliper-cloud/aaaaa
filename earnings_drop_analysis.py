#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ניתוח "קפיצה אחרי נפילת דוחות" ב-S&P 500
=========================================

מה הסקריפט עושה
---------------
בודק, על נתוני 5 השנים האחרונות מ-Yahoo Finance (yfinance), את ההתנהגות של מניות
S&P 500 ביום שאחרי (T+1) נפילה חדה ביום פרסום הדוח.

הגדרת האירוע
------------
מניה ב-S&P 500 שיורדת 10% או יותר ב"יום התגובה לדוח", מדידה מסגירה-לסגירה
(סגירת יום התגובה מול סגירת יום המסחר הקודם).

מיפוי חותמת-הזמן של הדוח ליום המסחר הרלוונטי (חשוב!)
----------------------------------------------------
`get_earnings_dates()` מחזיר חותמת-זמן (timestamp) עם שעה. אנחנו ממירים לאזור
הזמן America/New_York וקובעים את "יום התגובה":
  * דוח שמתפרסם *אחרי* סגירת המסחר (מ-16:00 ET והלאה, AMC) → התגובה מתרחשת
    ביום המסחר *הבא*.
  * דוח שמתפרסם *לפני* הפתיחה או במהלך היום (BMO/intraday, לפני 16:00 ET) →
    התגובה מתרחשת *באותו* יום מסחר.
  * חותמת ללא שעה אמיתית (חצות) → נחשבת כברירת-מחדל כ-BMO (אותו יום); מקרים
    כאלה מסומנים בעמודת time_known=False ב-CSV.

מה נבדק
-------
עבור כל אירוע נפילה (>=10%):
  * תשואת T+1 (סגירה של יום-אחרי-התגובה מול סגירת יום התגובה).
  * האם המניה עלתה (תשואה > 0%) או ירדה/נשארה שטוחה (<= 0%).
פילוח לפי גודל הנפילה: 10-15% , 15-20% , 20%+.

פלט
---
  * סטטיסטיקה כוללת (אחוז עלייה למחרת, אחוז ירידה, תשואה ממוצעת ב-T+1).
  * טבלת פילוח לפי שלושת הדליים (N, אחוז עלייה, תשואה ממוצעת).
  * קובץ CSV עם כל אירוע: טיקר, תאריך, גודל הנפילה, תשואת T+1.

שתי מגבלות חשובות (מודפסות גם בפלט)
-----------------------------------
1) הטיית הישרדות (Survivorship bias): רשימת ה-S&P 500 נלקחת מוויקיפדיה והיא
   ההרכב ה*נוכחי*. מניות שהוסרו מהמדד (מחיקה, מיזוג, קריסה) לא נכללות, ולכן
   התוצאה מוטה כלפי מעלה. טיפול נוח: להשתמש בהרכב היסטורי (point-in-time), למשל
   דרך הטבלה ההיסטורית בוויקיפדיה (עמודות ההוספות/הסרות) או ספק נתונים בתשלום.
   ניתן להזין רשימת טיקרים משלכם עם --tickers-file.
2) כיסוי תאריכי דוחות ב-yfinance לרוב חלקי (לא תמיד 5 שנים מלאות, ולעיתים
   חסרות שעות/מנות). הסקריפט מדווח כמה טיקרים כיסו דוחות וכמה אירועים נמצאו בפועל.

הרצה
----
    pip install -r requirements.txt
    python earnings_drop_analysis.py                 # כל ה-S&P 500 (איטי)
    python earnings_drop_analysis.py --limit 50       # 50 טיקרים ראשונים (לבדיקה)
    python earnings_drop_analysis.py --years 5 --sleep 0.7
"""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass, asdict
from datetime import datetime

import pandas as pd

try:
    import yfinance as yf
except ImportError:
    sys.exit("חסר yfinance. התקן עם:  pip install -r requirements.txt")


WIKI_SP500_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
MARKET_TZ = "America/New_York"
MARKET_CLOSE_HOUR = 16  # 16:00 ET. דוח מ-16:00 והלאה => התגובה למחרת (AMC)
DROP_THRESHOLD = -0.10  # נפילה של 10% ומעלה (מסגירה לסגירה)


# ---------------------------------------------------------------------------
# רשימת מניות S&P 500
# ---------------------------------------------------------------------------
def get_sp500_tickers() -> list[str]:
    """מושך את רשימת ה-S&P 500 הנוכחית מוויקיפדיה.

    מחזיר טיקרים בפורמט של Yahoo (BRK.B -> BRK-B).
    """
    tables = pd.read_html(WIKI_SP500_URL)
    df = tables[0]
    tickers = df["Symbol"].astype(str).str.strip().tolist()
    # Yahoo משתמש במקף במקום נקודה (BRK.B -> BRK-B, BF.B -> BF-B)
    tickers = [t.replace(".", "-") for t in tickers]
    return sorted(set(tickers))


# ---------------------------------------------------------------------------
# מיפוי חותמת-זמן של דוח ליום המסחר של התגובה
# ---------------------------------------------------------------------------
def resolve_reaction_day(ts: pd.Timestamp, trading_days: pd.DatetimeIndex):
    """ממפה חותמת-זמן של דוח ליום המסחר שבו מתרחשת התגובה.

    מחזיר (reaction_day, time_known) או (None, ...) אם לא נמצא יום מסחר מתאים.
      * AMC (>=16:00 ET)  -> יום המסחר הראשון *אחרי* תאריך הדוח.
      * BMO/intraday      -> יום המסחר הראשון *ב/אחרי* תאריך הדוח.
    """
    # trading_days הוא tz-naive (תאריכים בלבד). ננרמל את הדוח ל-ET ונשווה תאריכים.
    if ts.tzinfo is not None:
        ts_et = ts.tz_convert(MARKET_TZ)
    else:
        ts_et = ts.tz_localize(MARKET_TZ)

    # האם ידועה שעה אמיתית? yfinance לעיתים מחזיר חצות (00:00) כשאין שעה.
    time_known = not (ts_et.hour == 0 and ts_et.minute == 0)

    report_date = ts_et.normalize().tz_localize(None)
    is_amc = time_known and ts_et.hour >= MARKET_CLOSE_HOUR

    if is_amc:
        # יום המסחר הראשון *אחרי* תאריך הדוח
        later = trading_days[trading_days > report_date]
    else:
        # יום המסחר הראשון *ב/אחרי* תאריך הדוח
        later = trading_days[trading_days >= report_date]

    if len(later) == 0:
        return None, time_known
    return later[0], time_known


# ---------------------------------------------------------------------------
# אירוע בודד
# ---------------------------------------------------------------------------
@dataclass
class Event:
    ticker: str
    reaction_date: str      # יום המסחר של התגובה לדוח
    earnings_ts: str        # חותמת הזמן המקורית של הדוח
    time_known: bool        # האם השעה (BMO/AMC) הייתה ידועה
    drop_pct: float         # גודל הנפילה ביום הדוח (%, שלילי)
    t1_return_pct: float    # תשואת T+1 (%)
    t1_up: bool             # האם עלה ב-T+1


def analyze_ticker(ticker: str, years: int) -> tuple[list[Event], bool]:
    """מחזיר (רשימת אירועים, had_earnings_data) עבור טיקר בודד.

    had_earnings_data=True אם קיבלנו לפחות תאריך דוח אחד — לצורך דיווח כיסוי.
    """
    tk = yf.Ticker(ticker)

    # --- מחירים יומיים (מותאמים לספליט/דיבידנד כדי שספליט לא ייראה כ"נפילה") ---
    hist = tk.history(period=f"{years}y", interval="1d", auto_adjust=True)
    if hist is None or hist.empty or "Close" not in hist:
        return [], False

    close = hist["Close"].dropna()
    if len(close) < 3:
        return [], False

    # index tz-naive של ימי מסחר בלבד (yfinance מחזיר לרוב tz-aware; נסיר tz בבטחה)
    idx = pd.DatetimeIndex(close.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    close.index = idx.normalize()
    close = close[~close.index.duplicated(keep="last")].sort_index()
    trading_days = close.index

    # --- תאריכי דוחות ---
    # 4 רבעונים בשנה + מרווח ביטחון (מנות עתידיות + פרסומים כפולים) כדי לכסות
    # את מלוא חלון ה-years אחורה גם כשיש שורות עתידיות ברשימה.
    try:
        edf = tk.get_earnings_dates(limit=4 * years + 12)
    except Exception:
        edf = None
    if edf is None or edf.empty:
        return [], False

    had_earnings_data = True
    events: list[Event] = []
    seen_reaction_days: set[pd.Timestamp] = set()

    for ts in edf.index:
        if pd.isna(ts):
            continue
        reaction_day, time_known = resolve_reaction_day(pd.Timestamp(ts), trading_days)
        if reaction_day is None or reaction_day in seen_reaction_days:
            continue

        loc = trading_days.get_loc(reaction_day)
        # צריך יום קודם (לחישוב הנפילה) ויום אחרי (T+1)
        if loc == 0 or loc + 1 >= len(trading_days):
            continue

        prev_close = close.iloc[loc - 1]
        react_close = close.iloc[loc]
        next_close = close.iloc[loc + 1]
        if prev_close <= 0 or react_close <= 0:
            continue

        drop = react_close / prev_close - 1.0
        if drop > DROP_THRESHOLD:  # לא נפילה של 10%+
            continue

        seen_reaction_days.add(reaction_day)
        t1 = next_close / react_close - 1.0
        events.append(
            Event(
                ticker=ticker,
                reaction_date=reaction_day.strftime("%Y-%m-%d"),
                earnings_ts=str(ts),
                time_known=time_known,
                drop_pct=round(drop * 100, 2),
                t1_return_pct=round(t1 * 100, 2),
                t1_up=bool(t1 > 0),
            )
        )

    return events, had_earnings_data


# ---------------------------------------------------------------------------
# פילוח לדליים
# ---------------------------------------------------------------------------
def bucket_of(drop_pct: float) -> str:
    """drop_pct שלילי (למשל -12.3). מחזיר תווית דלי."""
    mag = -drop_pct  # גודל הנפילה כערך חיובי
    if mag >= 20:
        return "20%+"
    if mag >= 15:
        return "15-20%"
    return "10-15%"


BUCKET_ORDER = ["10-15%", "15-20%", "20%+"]


# ---------------------------------------------------------------------------
# דיווח
# ---------------------------------------------------------------------------
def print_report(df: pd.DataFrame, tickers_scanned: int, tickers_with_earnings: int) -> None:
    line = "=" * 70
    print("\n" + line)
    print("  S&P 500 — קפיצה אחרי נפילת דוחות (Post-earnings-drop bounce)")
    print(line)

    if df.empty:
        print("\nלא נמצאו אירועים העונים להגדרה. נסה טווח שנים אחר או בדוק כיסוי דוחות.")
        _print_limitations(tickers_scanned, tickers_with_earnings, 0)
        return

    n = len(df)
    up = int((df["t1_return_pct"] > 0).sum())
    down = n - up
    up_rate = up / n * 100
    down_rate = down / n * 100
    avg_t1 = df["t1_return_pct"].mean()
    med_t1 = df["t1_return_pct"].median()

    print(f"\nסה\"כ אירועי נפילה (>=10% ביום הדוח): {n}")
    print(f"\n--- סטטיסטיקה כוללת (T+1) ---")
    print(f"  אחוז מקרים שעלו למחרת (>0%):    {up_rate:5.1f}%  ({up}/{n})")
    print(f"  אחוז מקרים שירדו/שטוחים (<=0%): {down_rate:5.1f}%  ({down}/{n})")
    print(f"  תשואת T+1 ממוצעת:               {avg_t1:+.2f}%")
    print(f"  תשואת T+1 חציונית:              {med_t1:+.2f}%")

    print(f"\n--- פילוח לפי גודל הנפילה ---")
    header = f"  {'דלי':<8} {'N':>5} {'% עלייה למחרת':>16} {'תשואת T+1 ממוצעת':>18}"
    print(header)
    print("  " + "-" * (len(header) - 2))
    for b in BUCKET_ORDER:
        sub = df[df["bucket"] == b]
        if len(sub) == 0:
            print(f"  {b:<8} {0:>5} {'—':>16} {'—':>18}")
            continue
        b_up = (sub["t1_return_pct"] > 0).mean() * 100
        b_avg = sub["t1_return_pct"].mean()
        print(f"  {b:<8} {len(sub):>5} {b_up:>15.1f}% {b_avg:>+17.2f}%")

    _print_limitations(tickers_scanned, tickers_with_earnings, n)


def _print_limitations(tickers_scanned: int, tickers_with_earnings: int, n_events: int) -> None:
    print("\n--- כיסוי ומגבלות ---")
    print(f"  טיקרים שנסרקו:                  {tickers_scanned}")
    print(f"  טיקרים שהחזירו תאריכי דוחות:    {tickers_with_earnings}")
    print(f"  אירועים שנמצאו בפועל:           {n_events}")
    print("\n  מגבלה 1 — הטיית הישרדות: רשימת ה-S&P 500 היא ההרכב הנוכחי מוויקיפדיה.")
    print("            מניות שהוסרו מהמדד לא נכללות => התוצאה מוטה כלפי מעלה.")
    print("            טיפול: הרכב point-in-time היסטורי, או --tickers-file משלך.")
    print("  מגבלה 2 — כיסוי תאריכי דוחות ב-yfinance חלקי (לא תמיד 5 שנים מלאות,")
    print("            ולעיתים ללא שעה מדויקת). ראה time_known ב-CSV.")
    print("=" * 70)


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser(description="S&P 500 post-earnings-drop bounce analysis")
    ap.add_argument("--years", type=int, default=5, help="כמה שנים אחורה (ברירת מחדל 5)")
    ap.add_argument("--limit", type=int, default=None, help="הגבל למספר טיקרים (לבדיקה מהירה)")
    ap.add_argument("--sleep", type=float, default=0.6, help="השהיה בין טיקרים (שניות)")
    ap.add_argument("--out", type=str, default="earnings_drop_events.csv", help="קובץ CSV לפלט")
    ap.add_argument("--tickers-file", type=str, default=None,
                    help="קובץ טקסט עם טיקר בכל שורה (עוקף את רשימת ויקיפדיה; שימושי להרכב היסטורי)")
    args = ap.parse_args()

    if args.tickers_file:
        with open(args.tickers_file, encoding="utf-8") as f:
            tickers = [ln.strip().replace(".", "-") for ln in f if ln.strip()]
        print(f"נטענו {len(tickers)} טיקרים מ-{args.tickers_file}")
    else:
        print("מושך את רשימת ה-S&P 500 מוויקיפדיה...")
        tickers = get_sp500_tickers()
        print(f"נמצאו {len(tickers)} טיקרים.")

    if args.limit:
        tickers = tickers[: args.limit]
        print(f"מוגבל ל-{len(tickers)} טיקרים.")

    all_events: list[Event] = []
    tickers_with_earnings = 0
    t_start = time.time()

    for i, tk in enumerate(tickers, 1):
        try:
            events, had_earnings = analyze_ticker(tk, args.years)
        except Exception as e:
            print(f"  [{i}/{len(tickers)}] {tk}: שגיאה — {e}")
            continue

        if had_earnings:
            tickers_with_earnings += 1
        all_events.extend(events)

        if i % 25 == 0 or i == len(tickers):
            elapsed = time.time() - t_start
            print(f"  [{i}/{len(tickers)}] נסרקו | אירועים עד כה: {len(all_events)} "
                  f"| {elapsed:0.0f}s")

        if args.sleep:
            time.sleep(args.sleep)

    # בניית DataFrame
    if all_events:
        df = pd.DataFrame([asdict(e) for e in all_events])
        df["bucket"] = df["drop_pct"].apply(bucket_of)
        df = df.sort_values(["reaction_date", "ticker"]).reset_index(drop=True)
    else:
        df = pd.DataFrame(
            columns=["ticker", "reaction_date", "earnings_ts", "time_known",
                     "drop_pct", "t1_return_pct", "t1_up", "bucket"]
        )

    # שמירת CSV (טיקר, תאריך, גודל נפילה, תשואת T+1 — וגם עמודות עזר)
    csv_cols = ["ticker", "reaction_date", "drop_pct", "t1_return_pct",
                "bucket", "t1_up", "time_known", "earnings_ts"]
    df.to_csv(args.out, index=False, columns=[c for c in csv_cols if c in df.columns],
              encoding="utf-8-sig")
    print(f"\nנשמר CSV: {args.out}  ({len(df)} אירועים)")

    print_report(df, tickers_scanned=len(tickers),
                 tickers_with_earnings=tickers_with_earnings)


if __name__ == "__main__":
    main()
