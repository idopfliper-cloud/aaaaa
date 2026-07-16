#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
גרסת Google Colab — S&P 500 "קפיצה אחרי נפילת דוחות"
=====================================================
העתק את *כל* התוכן של הקובץ הזה לתא בודד ב-Google Colab ולחץ Run (▶).
אין צורך להתקין כלום מקומית — Colab רץ בדפדפן ויש בו אינטרנט.

מה זה עושה:
  1. מתקין yfinance / pandas / lxml
  2. מושך את רשימת ה-S&P 500 מוויקיפדיה
  3. לכל מניה: מזהה ימי-תגובה-לדוח עם נפילה של 10%+ (סגירה לסגירה),
     ממפה AMC/BMO ליום המסחר הנכון, ומחשב תשואת T+1
  4. מדפיס סטטיסטיקה כוללת + פילוח לדליים (10-15% / 15-20% / 20%+)
  5. מוריד CSV עם כל האירועים (earnings_drop_events.csv)

הגדרות (שנה אם תרצה בתחתית, בבלוק CONFIG):
  YEARS = 5        # כמה שנים אחורה
  LIMIT = None     # None = כל ה-S&P 500 (~20-40 דק'). לבדיקה מהירה שים 30.
  SLEEP = 0.5      # השהיה בין מניות (למניעת חסימות מ-Yahoo)
"""

import subprocess, sys

# --- 1) התקנת תלויות (עובד בתא Colab) ---
subprocess.run(
    [sys.executable, "-m", "pip", "install", "-q", "yfinance", "pandas", "lxml"],
    check=True,
)

import time
from dataclasses import dataclass, asdict
import pandas as pd
import yfinance as yf

WIKI_SP500_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
MARKET_TZ = "America/New_York"
MARKET_CLOSE_HOUR = 16
DROP_THRESHOLD = -0.10
BUCKET_ORDER = ["10-15%", "15-20%", "20%+"]


def get_sp500_tickers():
    tables = pd.read_html(WIKI_SP500_URL)
    tickers = tables[0]["Symbol"].astype(str).str.strip().tolist()
    tickers = [t.replace(".", "-") for t in tickers]
    return sorted(set(tickers))


def resolve_reaction_day(ts, trading_days):
    if ts.tzinfo is not None:
        ts_et = ts.tz_convert(MARKET_TZ)
    else:
        ts_et = ts.tz_localize(MARKET_TZ)
    time_known = not (ts_et.hour == 0 and ts_et.minute == 0)
    report_date = ts_et.normalize().tz_localize(None)
    is_amc = time_known and ts_et.hour >= MARKET_CLOSE_HOUR
    if is_amc:
        later = trading_days[trading_days > report_date]
    else:
        later = trading_days[trading_days >= report_date]
    if len(later) == 0:
        return None, time_known
    return later[0], time_known


@dataclass
class Event:
    ticker: str
    reaction_date: str
    earnings_ts: str
    time_known: bool
    drop_pct: float
    t1_return_pct: float
    t1_up: bool


def analyze_ticker(ticker, years):
    tk = yf.Ticker(ticker)
    hist = tk.history(period=f"{years}y", interval="1d", auto_adjust=True)
    if hist is None or hist.empty or "Close" not in hist:
        return [], False
    close = hist["Close"].dropna()
    if len(close) < 3:
        return [], False
    idx = pd.DatetimeIndex(close.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    close.index = idx.normalize()
    close = close[~close.index.duplicated(keep="last")].sort_index()
    trading_days = close.index
    try:
        edf = tk.get_earnings_dates(limit=4 * years + 12)
    except Exception:
        edf = None
    if edf is None or edf.empty:
        return [], False
    events = []
    seen = set()
    for ts in edf.index:
        if pd.isna(ts):
            continue
        reaction_day, time_known = resolve_reaction_day(pd.Timestamp(ts), trading_days)
        if reaction_day is None or reaction_day in seen:
            continue
        loc = trading_days.get_loc(reaction_day)
        if loc == 0 or loc + 1 >= len(trading_days):
            continue
        prev_close = close.iloc[loc - 1]
        react_close = close.iloc[loc]
        next_close = close.iloc[loc + 1]
        if prev_close <= 0 or react_close <= 0:
            continue
        drop = react_close / prev_close - 1.0
        if drop > DROP_THRESHOLD:
            continue
        seen.add(reaction_day)
        t1 = next_close / react_close - 1.0
        events.append(Event(
            ticker=ticker,
            reaction_date=reaction_day.strftime("%Y-%m-%d"),
            earnings_ts=str(ts),
            time_known=time_known,
            drop_pct=round(drop * 100, 2),
            t1_return_pct=round(t1 * 100, 2),
            t1_up=bool(t1 > 0),
        ))
    return events, True


def bucket_of(drop_pct):
    mag = -drop_pct
    if mag >= 20:
        return "20%+"
    if mag >= 15:
        return "15-20%"
    return "10-15%"


def run(years=5, limit=None, sleep=0.5, out="earnings_drop_events.csv"):
    print("מושך רשימת S&P 500 מוויקיפדיה...")
    tickers = get_sp500_tickers()
    print(f"נמצאו {len(tickers)} טיקרים.")
    if limit:
        tickers = tickers[:limit]
        print(f"מוגבל ל-{len(tickers)} טיקרים (בדיקה מהירה).")

    all_events, with_earnings, t0 = [], 0, time.time()
    for i, tk in enumerate(tickers, 1):
        try:
            events, had = analyze_ticker(tk, years)
        except Exception as e:
            print(f"  [{i}/{len(tickers)}] {tk}: שגיאה — {e}")
            continue
        if had:
            with_earnings += 1
        all_events.extend(events)
        if i % 25 == 0 or i == len(tickers):
            print(f"  [{i}/{len(tickers)}] אירועים עד כה: {len(all_events)} | {time.time()-t0:0.0f}s")
        if sleep:
            time.sleep(sleep)

    cols = ["ticker", "reaction_date", "earnings_ts", "time_known",
            "drop_pct", "t1_return_pct", "t1_up"]
    if all_events:
        df = pd.DataFrame([asdict(e) for e in all_events])
        df["bucket"] = df["drop_pct"].apply(bucket_of)
        df = df.sort_values(["reaction_date", "ticker"]).reset_index(drop=True)
    else:
        df = pd.DataFrame(columns=cols + ["bucket"])

    df.to_csv(out, index=False,
              columns=["ticker", "reaction_date", "drop_pct", "t1_return_pct",
                       "bucket", "t1_up", "time_known", "earnings_ts"],
              encoding="utf-8-sig")

    # ---- דוח ----
    print("\n" + "=" * 66)
    print("  S&P 500 — קפיצה אחרי נפילת דוחות (T+1)")
    print("=" * 66)
    if df.empty:
        print("לא נמצאו אירועים. נסה limit גדול יותר / years אחר.")
    else:
        n = len(df)
        up = int((df["t1_return_pct"] > 0).sum())
        print(f"\nסה\"כ אירועי נפילה (>=10% ביום הדוח): {n}")
        print(f"  % עלו למחרת (>0%):    {up/n*100:5.1f}%  ({up}/{n})")
        print(f"  % ירדו/שטוחים (<=0%): {(n-up)/n*100:5.1f}%  ({n-up}/{n})")
        print(f"  תשואת T+1 ממוצעת:     {df['t1_return_pct'].mean():+.2f}%")
        print(f"  תשואת T+1 חציונית:    {df['t1_return_pct'].median():+.2f}%")
        print("\n  --- פילוח לפי גודל הנפילה ---")
        print(f"  {'דלי':<8}{'N':>6}{'% עלייה':>12}{'תשואה ממוצעת':>16}")
        for b in BUCKET_ORDER:
            sub = df[df["bucket"] == b]
            if len(sub) == 0:
                print(f"  {b:<8}{0:>6}{'—':>12}{'—':>16}")
            else:
                print(f"  {b:<8}{len(sub):>6}{(sub['t1_return_pct']>0).mean()*100:>11.1f}%"
                      f"{sub['t1_return_pct'].mean():>+15.2f}%")
    print("\n  --- כיסוי ומגבלות ---")
    print(f"  טיקרים שנסרקו: {len(tickers)} | עם תאריכי דוחות: {with_earnings} | אירועים: {len(df)}")
    print("  מגבלה 1 (הטיית הישרדות): רשימת S&P 500 היא ההרכב הנוכחי מוויקיפדיה => הטיה כלפי מעלה.")
    print("  מגבלה 2 (כיסוי): תאריכי הדוחות ב-yfinance חלקיים (לא תמיד 5 שנים מלאות).")
    print("=" * 66)

    # הורדת ה-CSV בדפדפן (Colab)
    try:
        from google.colab import files
        files.download(out)
    except Exception:
        print(f"\nה-CSV נשמר בשם {out}")
    return df


# ================= CONFIG — שנה כאן אם תרצה =================
YEARS = 5
LIMIT = None    # לבדיקה מהירה (~2 דק') שים 30. None = כל ה-S&P 500.
SLEEP = 0.5
# ===========================================================

df = run(years=YEARS, limit=LIMIT, sleep=SLEEP)
