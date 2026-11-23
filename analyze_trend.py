#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
趋势跟随策略的真实检验（13 年日线，518880）
=================================================================
为什么测这个：
  前面的结论是「日内高频被成本锁死」，唯一有空间的是持有 3 天以上。
  518880 有 3198 根日线（2013-07-29 ~ 2026-09-18），13 年。

为什么必须做对照：
  2013 年 2.63 → 2026 年 8.95，黄金涨了 240%。
  在这段数据上，任何「做多」策略都会显得赚钱 —— 那是 β，不是本事。
  所以真正的判据只有一个：【策略收益 − 同区间无脑持有收益】= 超额。
  超额必须 > 双边成本 0.0221%，而且要在分年度检验里也站得住。

成本口径（左总真实费率）：
  佣金万 0.5 免五 → 单边 0.005%，双边 0.010%
  买卖价差 1 档 → 0.0121%（ETF 实测恒定）
  合计 0.0221% / 一笔完整交易
"""
import csv
import os

DATA = os.path.join("log", "day1", "518880.csv")
COST = 0.0221


def load():
    rows = []
    with open(DATA, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                rows.append({
                    "d": str(r["date"]),
                    "o": float(r["open"]), "h": float(r["high"]),
                    "l": float(r["low"]), "c": float(r["close"]),
                    "v": float(r["volume"]),
                })
            except (ValueError, KeyError):
                continue
    rows.sort(key=lambda x: x["d"])
    return rows


def ma(rows, i, n):
    if i + 1 < n:
        return None
    return sum(rows[j]["c"] for j in range(i - n + 1, i + 1)) / n


def signals(rows):
    """四种左总风格的入场信号（全部只用当日及之前的数据，无前视）"""
    out = {"ma5>ma20": [], "多头排列": [], "放量上涨": [], "突破20日高": []}
    for i in range(25, len(rows) - 1):
        c = rows[i]["c"]
        m5, m20 = ma(rows, i, 5), ma(rows, i, 20)
        m10 = ma(rows, i, 10)
        if m5 and m20 and c > m5 and m5 > m20:
            out["ma5>ma20"].append(i)
        if m5 and m10 and m20 and m5 > m10 > m20 and c > m5:
            out["多头排列"].append(i)
        v5 = sum(rows[j]["v"] for j in range(i - 4, i + 1)) / 5
        chg = c / rows[i - 1]["c"] - 1
        if v5 > 0 and rows[i]["v"] > v5 * 1.5 and chg > 0.01:
            out["放量上涨"].append(i)
        hi20 = max(rows[j]["h"] for j in range(i - 19, i))
        if c > hi20:
            out["突破20日高"].append(i)
    return out


def run(rows, idxs, hold):
    """次日开盘买、第 hold 天收盘卖（不重叠开仓）"""
    trades, last = [], -1
    for i in idxs:
        if i <= last:
            continue                      # 不重叠
        j = i + hold + 1                  # i+1 开盘买，i+hold+1 收盘卖？用 i+hold 收盘
        j = i + hold
        if j >= len(rows):
            break
        entry = rows[i + 1]["o"]          # 次日开盘价
        exit_ = rows[j]["c"]
        if entry <= 0:
            continue
        gross = (exit_ / entry - 1) * 100
        trades.append({"i": i, "gross": gross, "net": gross - COST,
                       "year": rows[i]["d"][:4]})
        last = j
    return trades


def baseline(rows, hold):
    """同期无脑持有：每个时点次日开盘买、hold 天后收盘卖，全部算一遍"""
    out = []
    for i in range(25, len(rows) - hold - 1):
        entry, exit_ = rows[i + 1]["o"], rows[i + hold]["c"]
        if entry > 0:
            out.append((exit_ / entry - 1) * 100)
    return out


def stat(v):
    if not v:
        return (0, 0, 0, 0)
    n = len(v)
    win = sum(1 for x in v if x > 0) / n * 100
    avg = sum(v) / n
    sd = (sum((x - avg) ** 2 for x in v) / n) ** 0.5
    t = avg / (sd / n ** 0.5) if sd > 0 else 0
    return (n, win, avg, t)


def main():
    rows = load()
    print("日线 %d 根：%s ~ %s" % (len(rows), rows[0]["d"], rows[-1]["d"]))
    years = (int(rows[-1]["d"][:4]) - int(rows[0]["d"][:4])) + 1
    total_ret = (rows[-1]["c"] / rows[0]["c"] - 1) * 100
    print("同期标的涨幅 %.1f%%（%d 年，年化约 %.1f%%）\n"
          % (total_ret, years, ((1 + total_ret / 100) ** (1 / years) - 1) * 100))

    sig = signals(rows)
    HOLDS = (3, 5, 10, 20)

    for hold in HOLDS:
        base = baseline(rows, hold)
        bn, bw, ba, bt = stat(base)
        print("=" * 74)
        print("持有 %d 天　　基准（任意时点买入）：n=%d 胜率 %.0f%% 均值 %+.3f%%"
              % (hold, bn, bw, ba))
        print("-" * 74)
        print("  %-12s %5s %7s %10s %10s %9s" %
              ("信号", "笔数", "胜率", "毛收益", "净收益", "超额vs基准"))
        for name, idxs in sig.items():
            tr = run(rows, idxs, hold)
            if len(tr) < 8:
                continue
            net = [t["net"] for t in tr]
            gross = [t["gross"] for t in tr]
            n, w, a, t = stat(net)
            print("  %-12s %5d %6.0f%% %9.3f%% %9.3f%% %8.3f%%  (t=%+.2f)"
                  % (name, n, w, sum(gross) / len(gross), a, a - ba, t))
        print()

    # ---- 分年度稳健性：只测最主流的「ma5>ma20 + 持5天」----
    print("=" * 74)
    print("分年度：ma5>ma20，持有 5 天（看是不是只在某几年有效）")
    tr = run(rows, sig["ma5>ma20"], 5)
    by = {}
    for t in tr:
        by.setdefault(t["year"], []).append(t["net"])
    base = baseline(rows, 5)
    byb = {}
    for i in range(25, len(rows) - 6):
        y = rows[i]["d"][:4]
        entry, exit_ = rows[i + 1]["o"], rows[i + 5]["c"]
        if entry > 0:
            byb.setdefault(y, []).append((exit_ / entry - 1) * 100)
    print("  %-6s %5s %8s %10s %10s %9s" % ("年", "笔数", "胜率", "净收益", "基准", "超额"))
    for y in sorted(by):
        v = by[y]
        b = byb.get(y, [])
        print("  %-6s %5d %7.0f%% %9.2f%% %9.2f%% %8.2f%%"
              % (y, len(v), sum(1 for x in v if x > 0) / len(v) * 100,
                 sum(v) / len(v), (sum(b) / len(b)) if b else 0,
                 sum(v) / len(v) - ((sum(b) / len(b)) if b else 0)))

    # ---- 累计净值 ----
    print("\n" + "=" * 74)
    print("累计净值（初始 1.0，每笔全仓，扣成本）")
    for name in ("ma5>ma20", "多头排列", "放量上涨", "突破20日高"):
        for hold in (5, 10):
            tr = run(rows, sig[name], hold)
            eq = 1.0
            for t in tr:
                eq *= (1 + t["net"] / 100)
            yrs = (int(rows[-1]["d"][:4]) - int(rows[-1]["d"][:4])) + 13
            print("  %-12s 持%2d天  %d 笔  →  %.3f 倍" % (name, hold, len(tr), eq))
    print("  对照：全程持有  →  %.3f 倍" % (rows[-1]["c"] / rows[0]["c"]))


if __name__ == "__main__":
    main()
