"""台股 短線 / 波段 選股程式

用法:
  python3 screener.py scan       # 今日選股(短線 + 波段)
  python3 screener.py backtest   # 回測兩種策略(扣除手續費與證交稅)
  python3 screener.py report     # 產生手機版網頁 docs/index.html

資料來源:
  - 證交所 OpenAPI:取得今日上市股票清單,依成交值挑出流動性最好的前 N 檔
  - yfinance:下載歷史股價(還原權息)
"""
import datetime as dt
import html
import os
import sys

import pandas as pd
import requests
import yfinance as yf

# ===================== 可調整參數 =====================
TOP_N = 200            # 只看成交值前 N 名的上市股票(流動性篩選)
COST = 0.00585         # 來回交易成本:手續費 0.1425% x2 + 證交稅 0.3%

SHORT = dict(
    vol_mult=1.5,          # 今日量 > 5 日均量的幾倍
    break_days=10,         # 突破近幾日高點
    ret_min=0.02,          # 今日漲幅下限
    ret_max=0.07,          # 今日漲幅上限(避免追太高)
    close_pos=0.8,         # 收盤位置在當日區間的 80% 以上
    min_avg_vol=1_000_000, # 20 日均量下限(股數,1,000 張 = 1,000,000 股)
    hold=3,                # 回測持有天數
)
SWING = dict(
    near_high=0.03,        # 收盤距 20 日高點 3% 以內
    min_avg_vol=1_000_000,
    hold=10,               # 回測持有天數
)
# =====================================================


def get_universe(top_n=TOP_N):
    url = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
    r = requests.get(url, timeout=30)
    r.raise_for_status()
    df = pd.DataFrame(r.json())
    df = df[df["Code"].str.fullmatch(r"\d{4}")]       # 只留 4 碼個股
    df = df[~df["Code"].str.startswith("00")]         # 排除 ETF
    df["TradeValue"] = pd.to_numeric(df["TradeValue"], errors="coerce")
    df = df.sort_values("TradeValue", ascending=False).head(top_n)
    return dict(zip(df["Code"], df["Name"]))


def download(codes, period):
    out = {}
    tickers = [c + ".TW" for c in codes]
    for i in range(0, len(tickers), 50):
        chunk = tickers[i:i + 50]
        data = yf.download(chunk, period=period, group_by="ticker",
                           auto_adjust=True, progress=False, threads=True)
        for t in chunk:
            try:
                d = data[t] if isinstance(data.columns, pd.MultiIndex) else data
                d = d.dropna(subset=["Close"])
            except KeyError:
                continue
            if len(d) > 80:
                out[t[:-3]] = d
        print(f"  已下載 {min(i + 50, len(tickers))}/{len(tickers)}")
    return out


def short_signal(d, p=SHORT):
    """短線:量增突破"""
    c, h, l, v = d["Close"], d["High"], d["Low"], d["Volume"]
    ret = c.pct_change()
    rng = (h - l).replace(0, float("nan"))
    pos = (c - l) / rng
    sig = (
        (v > p["vol_mult"] * v.rolling(5).mean().shift(1))
        & (c > h.rolling(p["break_days"]).max().shift(1))
        & ret.between(p["ret_min"], p["ret_max"])
        & (pos >= p["close_pos"])
        & (v.rolling(20).mean() >= p["min_avg_vol"])
        & (c > c.rolling(20).mean())
    )
    return sig.fillna(False)


def swing_signal(d, p=SWING):
    """波段:均線多頭 + 接近 20 日高點 + 量能放大"""
    c, v = d["Close"], d["Volume"]
    ma5, ma20, ma60 = (c.rolling(n).mean() for n in (5, 20, 60))
    sig = (
        (c > ma20) & (c > ma60)
        & (ma5 > ma20) & (ma20 > ma60)
        & (ma60 > ma60.shift(5))
        & (c >= c.rolling(20).max() * (1 - p["near_high"]))
        & (v > v.rolling(20).mean())
        & (v.rolling(20).mean() >= p["min_avg_vol"])
    )
    return sig.fillna(False)


STRATEGIES = [
    ("短線(量增突破)", short_signal, SHORT["hold"]),
    ("波段(多頭靠近高點)", swing_signal, SWING["hold"]),
]


def find_hits(data, names):
    results = {}
    for label, fn, _ in STRATEGIES:
        rows = []
        for code, d in data.items():
            if fn(d).iloc[-1]:
                c, v = d["Close"], d["Volume"]
                rows.append({
                    "代號": code,
                    "名稱": names[code],
                    "收盤": round(float(c.iloc[-1]), 2),
                    "漲幅%": round(float(c.pct_change().iloc[-1]) * 100, 2),
                    "量比": round(float(v.iloc[-1] / v.rolling(5).mean().shift(1).iloc[-1]), 2),
                })
        results[label] = (pd.DataFrame(rows).sort_values("量比", ascending=False)
                          if rows else pd.DataFrame())
    last_day = max(d.index[-1] for d in data.values()).date()
    return results, last_day


def scan(names):
    print("下載歷史資料中...")
    data = download(list(names), "1y")
    results, last_day = find_hits(data, names)
    for label, res in results.items():
        print(f"\n=== {label} | 資料日期 {last_day} | 共 {len(res)} 檔 ===")
        if res.empty:
            print("今天沒有符合條件的股票")
        else:
            print(res.to_string(index=False))
            res.to_csv(f"result_{label[:2]}_{dt.date.today():%Y%m%d}.csv",
                       index=False, encoding="utf-8-sig")


PAGE = """<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>每日選股</title>
<style>
:root{--bg:#f4f5f7;--card:#fff;--text:#1a1d21;--sub:#6b7280;--up:#e03131;--down:#2f9e44;--accent:#2563eb;--line:#e5e7eb}
@media (prefers-color-scheme:dark){:root{--bg:#0f1115;--card:#1a1d23;--text:#eef0f3;--sub:#9aa3b0;--up:#ff6b6b;--down:#51cf66;--accent:#6ea8fe;--line:#2a2f38}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font-family:-apple-system,BlinkMacSystemFont,"PingFang TC","Noto Sans TC",sans-serif;padding:max(16px,env(safe-area-inset-top)) 16px 40px}
.wrap{max-width:560px;margin:0 auto}
h1{font-size:22px;margin:8px 0 2px}
.meta{color:var(--sub);font-size:13px;margin-bottom:8px}
h2{font-size:17px;margin:26px 0 10px;display:flex;align-items:center;gap:8px}
.count{font-size:12px;font-weight:500;color:var(--accent);background:color-mix(in srgb,var(--accent) 14%,transparent);padding:2px 8px;border-radius:999px}
.list{display:flex;flex-direction:column;gap:10px}
.card{display:grid;grid-template-columns:1fr auto;gap:6px 12px;background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px;text-decoration:none;color:inherit}
.name{font-weight:600;font-size:16px}
.code{color:var(--sub);font-size:13px;margin-top:2px}
.right{text-align:right}
.price{font-size:18px;font-weight:600}
.chg{font-size:13px;margin-top:2px}
.up{color:var(--up)}.down{color:var(--down)}
.vol{grid-column:1/-1;font-size:12px;color:var(--sub);border-top:1px dashed var(--line);padding-top:8px}
.empty{color:var(--sub);background:var(--card);border:1px dashed var(--line);border-radius:14px;padding:18px;text-align:center;margin:0}
.note{margin-top:30px;color:var(--sub);font-size:12px;line-height:1.6}
</style></head><body><div class="wrap">
<h1>每日選股</h1>
<div class="meta">資料日期 __DATE__ ・ 更新於 __UPDATED__(台灣時間)</div>
__BODY__
<div class="note">條件:短線為量增突破,波段為均線多頭且接近 20 日高點。名單只是候選,不是買賣建議,下單前請自行確認 K 線、消息面並設定停損。點卡片可開啟 Yahoo 股市。</div>
</div></body></html>"""


def build_html(results, last_day):
    sections = ""
    for label, res in results.items():
        if res.empty:
            cards = '<p class="empty">今天沒有符合條件的股票</p>'
        else:
            cards = ""
            for _, r in res.iterrows():
                cls = "up" if r["漲幅%"] >= 0 else "down"  # 台股慣例:紅漲綠跌
                cards += (
                    f'<a class="card" href="https://tw.stock.yahoo.com/quote/{r["代號"]}" '
                    f'target="_blank" rel="noopener">'
                    f'<div><div class="name">{html.escape(str(r["名稱"]))}</div>'
                    f'<div class="code">{r["代號"]}</div></div>'
                    f'<div class="right"><div class="price {cls}">{r["收盤"]:,.2f}</div>'
                    f'<div class="chg {cls}">{r["漲幅%"]:+.2f}%</div></div>'
                    f'<div class="vol">量比 {r["量比"]:.2f} 倍</div></a>'
                )
        sections += (f'<h2>{html.escape(label)} <span class="count">{len(res)} 檔</span></h2>'
                     f'<div class="list">{cards}</div>')
    tw_now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    return (PAGE.replace("__DATE__", str(last_day))
                .replace("__UPDATED__", f"{tw_now:%m/%d %H:%M}")
                .replace("__BODY__", sections))


def report(names):
    print("下載歷史資料中...")
    data = download(list(names), "1y")
    results, last_day = find_hits(data, names)
    os.makedirs("docs", exist_ok=True)
    with open("docs/index.html", "w", encoding="utf-8") as f:
        f.write(build_html(results, last_day))
    print("已產生 docs/index.html")


def backtest(names):
    print("下載歷史資料中(3 年)...")
    data = download(list(names), "3y")
    for label, fn, hold in STRATEGIES:
        rets = []
        for code, d in data.items():
            sig = fn(d)
            first = sig & ~sig.shift(1, fill_value=False)  # 連續訊號只算第一天
            entry = d["Open"].shift(-1)                    # 隔天開盤進場
            exit_ = d["Close"].shift(-hold)                # 持有 hold 天後收盤出場
            r = (exit_ / entry - 1 - COST)[first].dropna()
            rets.extend(r.tolist())
        print(f"\n=== {label} | 持有 {hold} 天 | 已扣交易成本 ===")
        if not rets:
            print("沒有訊號")
            continue
        s = pd.Series(rets)
        print(f"訊號次數:{len(s)}")
        print(f"勝率:{(s > 0).mean() * 100:.1f}%")
        print(f"平均報酬:{s.mean() * 100:.2f}%  中位數:{s.median() * 100:.2f}%")
        print(f"最佳:{s.max() * 100:.1f}%  最差:{s.min() * 100:.1f}%")
    print("\n注意:回測未含停損、用的是『現在』的熱門股清單(有倖存者偏差),結果偏樂觀。")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "scan"
    universe = get_universe()
    print(f"取得流動性前 {len(universe)} 檔股票")
    if mode == "scan":
        scan(universe)
    elif mode == "backtest":
        backtest(universe)
    elif mode == "report":
        report(universe)
    else:
        print("用法:python3 screener.py scan | backtest | report")
