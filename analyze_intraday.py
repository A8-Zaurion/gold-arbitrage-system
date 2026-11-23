#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
日内 T+0 技术指标检验（384 天 × 1 分钟，518880）
=================================================================
左总的想法：不看价差套利，改成按技术指标在日内快速做方向（T+0）。

为什么先在 1 分钟上测、而不是秒级：
  成本 0.0221% 是固定的（佣金万0.5双边 + 1档价差）。
  1 分钟 K 线的 σ 约 0.03~0.05%，成本占 40~70%。
  秒级 σ 只有 0.013%，成本占 170%。
  所以：1 分钟测不过关，秒级必然更差 —— 这是数学关系，不是经验之谈。

测试规则（全部可实盘执行，无前视）：
  信号在第 i 根收盘时成立 → 第 i+1 根开盘买入 → 第 i+1+N 根收盘卖出
  扣 0.0221% 双边成本
  不重叠开仓（平仓后才能开下一笔）

判据：
  ① 扣成本后均值 > 0
  ② 跑赢「任意时点买入」的基线
  ③ 分年度不能只有一两年为正
  三条缺一不可。
"""
import csv
import os

DATA = os.path.join("log", "min1", "518880.csv")
COST = 0.0221


def load():
    rows = []
    with open(DATA, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                s = str(int(r["dt"]))
                rows.append({
                    "dt": s,
                    "o": float(r["open"]), "h": float(r["high"]),
                    "l": float(r["low"]), "c": float(r["close"]),
                    "v": float(r["volume"]),
                })
            except (ValueError, KeyError):
                continue
    rows.sort(key=lambda x: x["dt"])
    # 只留连续竞价，并且日内不跨午休
    out = []
    for x in rows:
        hm = x["dt"][8:12]
        if "0931" <= hm <= "1130" or "1301" <= hm <= "1500":
            out.append(x)
    return out


def sma(rows, i, n):
    if i + 1 < n:
        return None
    return sum(rows[j]["c"] for j in range(i - n + 1, i + 1)) / n


def signals(rows):
    """六种常见日内信号（只用 i 及之前的数据）"""
    out = {
        "MA5上穿MA10": [], "MA5>MA10>MA20": [], "突破前20分钟高": [],
        "放量上涨": [], "连跌3根后反弹": [], "RSI<30超卖": [],
    }
    for i in range(25, len(rows) - 1):
        c = rows[i]["c"]
        m5, m10, m20 = sma(rows, i, 5), sma(rows, i, 10), sma(rows, i, 20)
        p5, p10 = sma(rows, i - 1, 5), sma(rows, i - 1, 10)
        if m5 and m10 and p5 and p10 and p5 <= p10 and m5 > m10:
            out["MA5上穿MA10"].append(i)
        if m5 and m10 and m20 and m5 > m10 > m20:
            out["MA5>MA10>MA20"].append(i)
        hi = max(rows[j]["h"] for j in range(i - 20, i))
        if c > hi:
            out["突破前20分钟高"].append(i)
        v5 = sum(rows[j]["v"] for j in range(i - 4, i + 1)) / 5
        if v5 > 0 and rows[i]["v"] > v5 * 1.5 and c > rows[i - 1]["c"]:
            out["放量上涨"].append(i)
        if all(rows[j]["c"] < rows[j - 1]["c"] for j in range(i - 2, i + 1)) \
                and c > rows[i - 1]["c"]:
            out["连跌3根后反弹"].append(i)
        # RSI(6)
        gains = losses = 0.0
        for j in range(i - 5, i + 1):
            d = rows[j]["c"] - rows[j - 1]["c"]
            if d > 0:
                gains += d
            else:
                losses -= d
        if gains + losses > 0 and gains / (gains + losses) * 100 < 30:
            out["RSI<30超卖"].append(i)
    return out


def run(rows, idxs, hold):
    """i+1 开盘买，i+1+hold 收盘卖（不重叠）"""
    trades, last = [], -1
    for i in idxs:
        if i <= last:
            continue
        j = i + 1 + hold
        if j >= len(rows):
            break
        # 隔日不算（日内 T+0 必须当天平）
        if rows[j]["dt"][:8] != rows[i]["dt"][:8]:
            continue
        entry, exit_ = rows[i + 1]["o"], rows[j]["c"]
        if entry <= 0:
            continue
        gross = (exit_ / entry - 1) * 100
        trades.append({"gross": gross, "net": gross - COST,
                       "y": rows[i]["dt"][:4], "d": rows[i]["dt"][:8]})
        last = j
    return trades


def baseline(rows, hold):
    """任意时点：下一根开盘买、hold 根后收盘卖，日内平。同样扣成本，才能和信号同类比较"""
    out = []
    for i in range(25, len(rows) - hold - 1):
        j = i + 1 + hold
        if j >= len(rows) or rows[j]["dt"][:8] != rows[i]["dt"][:8]:
            continue
        entry, exit_ = rows[i + 1]["o"], rows[j]["c"]
        if entry > 0:
            out.append((exit_ / entry - 1) * 100 - COST)
    return out


def st(v):
    n = len(v)
    if not n:
        return (0, 0, 0, 0)
    a = sum(v) / n
    sd = (sum((x - a) ** 2 for x in v) / n) ** 0.5
    return (n, sum(1 for x in v if x > 0) / n * 100, a,
            a / (sd / n ** 0.5) if sd > 0 else 0)


def main():
    rows = load()
    days = len(set(r["dt"][:8] for r in rows))
    print("1 分钟 K 线 %d 根，%d 个交易日\n" % (len(rows), days))
    sig = signals(rows)

    for hold in (3, 5, 10, 30):
        base = baseline(rows, hold)
        bn, bw, ba, bt = st(base)
        print("=" * 78)
        print("持有 %d 分钟　　基线(任意时点)：n=%d 胜率%.0f%% 均值%+.4f%%"
              % (hold, bn, bw, ba))
        print("-" * 78)
        print("  %-16s %6s %7s %10s %10s %10s %8s" %
              ("信号", "笔数", "胜率", "毛收益", "净收益", "超额", "t值"))
        for name, idxs in sig.items():
            tr = run(rows, idxs, hold)
            if len(tr) < 30:
                continue
            net = [t["net"] for t in tr]
            gross = [t["gross"] for t in tr]
            n, w, a, t = st(net)
            flag = "★" if (a > 0 and a - ba > 0 and t > 2) else ""
            print("  %-16s %6d %6.0f%% %9.3f%% %9.3f%% %9.3f%% %7.2f %s"
                  % (name, n, w, sum(gross) / len(gross), a, a - ba, t, flag))
        print()

    # 分年度看最强的那个（持5分钟，多头排列代表趋势类）
    print("=" * 78)
    print("分年度：MA5>MA10>MA20，持有 5 分钟")
    tr = run(rows, sig["MA5>MA10>MA20"], 5)
    by = {}
    for t in tr:
        by.setdefault(t["y"], []).append(t["net"])
    print("  %-6s %6s %8s %11s" % ("年", "笔数", "胜率", "净收益/笔"))
    for y in sorted(by):
        v = by[y]
        print("  %-6s %6d %7.0f%% %10.4f%%"
              % (y, len(v), sum(1 for x in v if x > 0) / len(v) * 100,
                 sum(v) / len(v)))
    pos = sum(1 for y in by if sum(by[y]) / len(by[y]) > 0)
    print("  净收益为正的年份：%d / %d" % (pos, len(by)))


if __name__ == "__main__":
    main()
