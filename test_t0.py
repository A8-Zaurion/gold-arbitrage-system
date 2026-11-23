#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
多标的技术指标对比测试（同一套信号，只换标的和成本）
=================================================================
目的：验证「换个成本更低的 T+0 标的，技术指标能不能翻身」。

逻辑：信号完全不变（MA交叉 / 多头排列 / 突破 / 放量 / 连跌反弹 / RSI超卖），
      只换标的和对应成本。如果换标的后净收益从 -0.02% 变成正数，
      说明是标的选错了；如果还是 -0.017%，说明指标本身没信息。

成本按每个标的的实际价格算：1 档 0.001 元 ÷ 价格 + 佣金 0.010%
  518880  9.009  → 0.0211%
  511380 13.406  → 0.0175%
  511090 119.31  → 0.0108%
  159985  2.299  → 0.0535%

用法：python test_t0.py 511380
      python test_t0.py            # 默认跑 511380 + 518880 对照
"""
import csv
import os
import sys

sys.path.insert(0, r"C:\Users\44924\Desktop\stockdb\pybao")
from stockdb import init            # noqa: E402

OUT = os.path.join("log", "min1")
COMM = 0.010                        # 佣金双边（万0.5 免五）
HOLDS = (3, 5, 10, 30)


def get_price_and_export(rd, code):
    """取最新价 + 导出 1 分钟数据（已存在则复用）"""
    os.makedirs(OUT, exist_ok=True)
    fn = os.path.join(OUT, "%s.csv" % code)
    price = 0.0
    try:
        d = list(rd.vals("日k", code, "*"))[-1]
        price = float(d["close"])
    except Exception:
        pass

    if os.path.exists(fn) and os.path.getsize(fn) > 100000:
        return fn, price

    print("  导出 %s 的 1 分钟数据..." % code)
    keys = list(rd.keys("分钟k", code, "*"))
    days = sorted(set(k.split(":")[2][:8] for k in keys))
    n = 0
    with open(fn, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["dt", "open", "high", "low", "close", "volume"])
        for i, d in enumerate(days):
            try:
                rows = list(rd.vals("分钟k", code, d + "*"))
            except Exception:
                continue
            for r in rows:
                try:
                    w.writerow([r["date"], r["open"], r["high"], r["low"],
                                r["close"], r["volume"]])
                    n += 1
                except KeyError:
                    continue
            if (i + 1) % 100 == 0:
                print("    ...%d/%d 天" % (i + 1, len(days)))
    print("  完成 %d 根" % n)
    return fn, price


def load(fn):
    rows = []
    for r in csv.DictReader(open(fn, encoding="utf-8")):
        try:
            s = str(int(r["dt"]))
            hm = s[8:12]
            if not ("0931" <= hm <= "1130" or "1301" <= hm <= "1500"):
                continue
            rows.append({"dt": s, "o": float(r["open"]), "h": float(r["high"]),
                         "l": float(r["low"]), "c": float(r["close"]),
                         "v": float(r["volume"])})
        except (ValueError, KeyError):
            continue
    rows.sort(key=lambda x: x["dt"])
    return rows


def sma(rows, i, n):
    if i + 1 < n:
        return None
    return sum(rows[j]["c"] for j in range(i - n + 1, i + 1)) / n


def signals(rows):
    out = {"MA5上穿MA10": [], "MA5>MA10>MA20": [], "突破前20分钟高": [],
           "放量上涨": [], "连跌3根反弹": [], "RSI<30超卖": []}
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
            out["连跌3根反弹"].append(i)
        g = l = 0.0
        for j in range(i - 5, i + 1):
            d = rows[j]["c"] - rows[j - 1]["c"]
            g += d if d > 0 else 0
            l += -d if d < 0 else 0
        if g + l > 0 and g / (g + l) * 100 < 30:
            out["RSI<30超卖"].append(i)
    return out


def run(rows, idxs, hold, cost):
    trades, last = [], -1
    for i in idxs:
        if i <= last:
            continue
        j = i + 1 + hold
        if j >= len(rows) or rows[j]["dt"][:8] != rows[i]["dt"][:8]:
            continue
        entry, exit_ = rows[i + 1]["o"], rows[j]["c"]
        if entry <= 0:
            continue
        gross = (exit_ / entry - 1) * 100
        trades.append(gross - cost)
        last = j
    return trades


def baseline(rows, hold, cost):
    out = []
    for i in range(25, len(rows) - hold - 1):
        j = i + 1 + hold
        if j >= len(rows) or rows[j]["dt"][:8] != rows[i]["dt"][:8]:
            continue
        entry, exit_ = rows[i + 1]["o"], rows[j]["c"]
        if entry > 0:
            out.append((exit_ / entry - 1) * 100 - cost)
    return out


def st(v):
    n = len(v)
    if not n:
        return (0, 0, 0)
    a = sum(v) / n
    sd = (sum((x - a) ** 2 for x in v) / n) ** 0.5
    return (n, a, a / (sd / n ** 0.5) if sd > 0 else 0)


def test(rd, code):
    fn, price = get_price_and_export(rd, code)
    if not os.path.exists(fn):
        print("  %s 无数据" % code)
        return
    rows = load(fn)
    if len(rows) < 5000:
        print("  %s 数据不足 %d" % (code, len(rows)))
        return
    cost = 0.001 / price * 100 + COMM if price > 0 else 0.022
    days = len(set(r["dt"][:8] for r in rows))
    print("\n" + "=" * 76)
    print("%s　价格 %.3f　成本 %.4f%%　%d 根 / %d 天" % (code, price, cost, len(rows), days))
    print("=" * 76)
    sig = signals(rows)

    print("  %-16s %6s" % ("信号", "笔数") +
          "".join("%11s" % ("%dmin" % h) for h in HOLDS))
    print("  " + "-" * 72)
    base = {}
    for h in HOLDS:
        bn, ba, _ = st(baseline(rows, h, cost))
        base[h] = ba
    print("  %-16s %6s" % ("【随机基线】", "-") +
          "".join("%10.4f%%" % base[h] for h in HOLDS))
    for name, idxs in sig.items():
        line = "  %-16s %6d" % (name, len(idxs))
        for h in HOLDS:
            tr = run(rows, idxs, h, cost)
            n, a, t = st(tr)
            line += "%10.4f%%" % a if n >= 30 else "%10s" % "—"
        print(line)
    print("\n  判读：净收益全部为负 = 指标无信息；出现正数且稳定 = 有戏")


def main():
    rd = init(host="127.0.0.1", port=7899, password="")
    codes = sys.argv[1:] or ["511380", "518880"]
    for c in codes:
        test(rd, c)


if __name__ == "__main__":
    main()
