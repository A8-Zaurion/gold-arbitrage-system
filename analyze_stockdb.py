#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
用本地 stockdb（26GB LevelDB）做长周期价差检验
=================================================================
数据来源：C:\\Users\\44924\\Downloads\\free-stockdb-windows-v0.3.5-more-power\\stockdb
          （stockdb.exe 在 127.0.0.1:7899 常驻，直接走 SDK 读）

【能做什么】
518880 有 92299 根 1 分钟 K 线（2025-01-02 ~ 2026-09-18，约 385 个交易日）。
这个样本量足够回答三个问题：
  1. 价差会不会收敛（机制，逐日拆开看会不会某几天失效）
  2. 偏离 2 个 σ 之后，未来能拿回多少 α
  3. 1 分钟 K 线内部的波动有多大（反推秒级能捕捉的幅度上限）

【不能做什么】
库里只有 分钟k（OHLCV），没有盘口，也没有 tick 表，更没有 COMEX。
所以：
  - 不能复现「30 秒窗口 + 6 秒持有」的秒级策略
  - 基准只能用另一只黄金 ETF（518800 / 159934）配对
    —— 好处是两只都跟踪上海金，是同源配对，比 ETF vs COMEX 更干净
    —— 代价是它检验的是「同板块微结构价差」，不是原策略的金价基准

用法：python analyze_stockdb.py          # 首次会导出全量数据，约 2~4 分钟
      python analyze_stockdb.py --fast   # 只跑最近 60 个交易日
"""
import csv
import os
import sys
import datetime

sys.path.insert(0, r"C:\Users\44924\Desktop\stockdb\pybao")
from stockdb import init            # noqa: E402

OUT = os.path.join("log", "min1")
PAIR_A = "518880"                   # 华安黄金ETF（原系统标的）
PAIR_B = "518800"                   # 国泰黄金ETF（配对基准）
REF = "159934"                      # 易方达黄金ETF（备用校验）

WIN = 30                            # 价差窗口（分钟）—— 秒级是 30 秒，整体放大 60 倍
HOLDS = (5, 10, 30)                 # 持有期（分钟）
COST = 0.0221                       # 吃对手价总成本（%）
TICK_PCT = 0.0121                   # 1 档 / 价格（518880 实测恒定）


def export(code, rd, day_filter=None):
    """把一只标的的全部 1 分钟 K 线导出成 CSV，已存在就复用"""
    os.makedirs(OUT, exist_ok=True)
    fn = os.path.join(OUT, "%s.csv" % code)
    if os.path.exists(fn) and os.path.getsize(fn) > 10000:
        print("  %s 已缓存" % code)
        return fn

    keys = list(rd.keys("分钟k", code, "*"))
    if not keys:
        print("  %s 无数据" % code)
        return None
    days = sorted(set(k.split(":")[2][:8] for k in keys))
    if day_filter:
        days = days[-day_filter:]
    print("  %s: %d 根 / %d 个交易日，开始导出..." % (code, len(keys), len(days)))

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
                w.writerow([r["date"], r["open"], r["high"], r["low"],
                            r["close"], r["volume"]])
                n += 1
            if (i + 1) % 60 == 0:
                print("    ...%d/%d 天, %d 根" % (i + 1, len(days), n))
    print("  %s 导出完成：%d 根" % (code, n))
    return fn


def load(fn):
    """读 CSV → [(datetime, close, high, low)]"""
    out = []
    with open(fn, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                s = str(int(r["dt"]))
                dt = datetime.datetime(int(s[:4]), int(s[4:6]), int(s[6:8]),
                                       int(s[8:10]), int(s[10:12])).replace(
                    tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
                out.append((dt, float(r["close"]), float(r["high"]), float(r["low"])))
            except (ValueError, KeyError):
                continue
    out.sort(key=lambda x: x[0])
    return out


def in_session(dt):
    m = dt.hour * 60 + dt.minute
    return (571 <= m <= 690) or (781 <= m <= 900)   # 9:31-11:30, 13:01-15:00


def align(a, b):
    """按分钟对齐两只标的"""
    mb = {x[0]: x for x in b}
    out = []
    for x in a:
        if not in_session(x[0]):
            continue
        y = mb.get(x[0])
        if y:
            out.append((x[0], y[1], x[1], x[2], x[3]))   # dt, base, close, high, low
    return out


def analyze(rows):
    """价差 z 分桶 → 未来 α"""
    recs, hist = [], []
    for i in range(WIN, len(rows)):
        t, g, p = rows[i][0], rows[i][1], rows[i][2]
        t0, g0, p0 = rows[i - WIN][0], rows[i - WIN][1], rows[i - WIN][2]
        # 窗口必须连续，不跨午休/跨日
        if (t - t0).total_seconds() > WIN * 60 * 1.35:
            continue
        if p0 <= 0 or g0 <= 0:
            continue
        spread = ((p / p0 - 1) - (g / g0 - 1)) * 100
        hist.append(spread)
        if len(hist) < 60:
            continue
        mu = sum(hist) / len(hist)
        sd = (sum((x - mu) ** 2 for x in hist) / len(hist)) ** 0.5
        if sd <= 1e-9:
            continue
        row = {"z": (spread - mu) / sd, "spread": spread, "t": t}
        for h in HOLDS:
            j = i + h
            if j < len(rows) and (rows[j][0] - t).total_seconds() <= h * 60 * 1.35:
                row[h] = ((rows[j][2] / p - 1) - (rows[j][1] / g - 1)) * 100
            else:
                row[h] = None
        recs.append(row)
    return recs


BUCKETS = [(-99, -3.0, "z ≤ -3.0σ"), (-3.0, -2.0, "-3.0 ~ -2.0"),
           (-2.0, -1.0, "-2.0 ~ -1.0"), (-1.0, 0.0, "-1.0 ~ 0"),
           (0.0, 1.0, "0 ~ +1.0"), (1.0, 2.0, "+1.0 ~ +2.0"),
           (2.0, 3.0, "+2.0 ~ +3.0"), (3.0, 99, "z ≥ +3.0σ")]


def main():
    fast = "--fast" in sys.argv
    lim = 60 if fast else None

    rd = init(host="127.0.0.1", port=7899, password="")
    print("导出数据（--fast=%s）" % fast)
    fa = export(PAIR_A, rd, lim)
    fb = export(PAIR_B, rd, lim)
    if not fa or not fb:
        print("数据缺失，退出")
        return

    A = load(fa)
    B = load(fb)
    rows = align(A, B)
    if not rows:
        print("对齐失败")
        return
    days = sorted(set(r[0].strftime("%Y-%m-%d") for r in rows))
    print("\n对齐后 %d 根，覆盖 %d 个交易日：%s ~ %s"
          % (len(rows), len(days), days[0], days[-1]))

    # ---- 一、1 分钟 K 线内部波动（反推秒级上限）----
    hl = sorted([(r[3] / r[4] - 1) * 100 for r in rows if r[4] > 0])
    if hl:
        print("\n一、518880 每分钟内的振幅（high-low），用来反推秒级能捕捉多少")
        print("   中位 %.4f%%   P90 %.4f%%   均值 %.4f%%"
              % (hl[len(hl) // 2], hl[int(len(hl) * .9)], sum(hl) / len(hl)))
        print("   → 一分钟内价格最大能走 %.4f%%，策略的 30 秒窗口只能吃到其中一部分"
              % hl[len(hl) // 2])

    recs = analyze(rows)
    if len(recs) < 100:
        print("样本不足")
        return
    sv = [r["spread"] for r in recs]
    mu = sum(sv) / len(sv)
    sd = (sum((x - mu) ** 2 for x in sv) / len(sv)) ** 0.5
    ss = sorted(sv)
    print("\n二、价差结构（%d 分钟窗口）n=%d  σ=%.4f%%  中位 %+.4f%%  P5 %+.4f%%  P95 %+.4f%%"
          % (WIN, len(recs), sd, ss[len(ss) // 2],
             ss[int(len(ss) * .05)], ss[int(len(ss) * .95)]))

    print("\n三、z 分桶 → 未来 α（成本 %.4f%%）" % COST)
    print("  %-13s %7s" % ("z 桶", "n") +
          "".join("%11s" % ("α@%dmin" % h) for h in HOLDS) + "%12s" % "最优净")
    print("  " + "-" * (23 + 11 * (len(HOLDS) + 1)))
    for lo, hi, name in BUCKETS:
        sub = [r for r in recs if lo < r["z"] <= hi]
        if not sub:
            continue
        line = "  %-13s %7d" % (name, len(sub))
        best = None
        for h in HOLDS:
            v = [r[h] for r in sub if r[h] is not None]
            m = sum(v) / len(v) if v else None
            line += "%10s" % ("%+.4f%%" % m if m is not None else "—")
            if m is not None and (best is None or m > best):
                best = m
        line += "%11s" % ("%+.4f%%" % (best - COST) if best is not None else "—")
        print(line)

    # ---- 四、逐月拆开，看机制会不会随时间衰减 ----
    print("\n四、z ≤ -2σ 时的 α，按月拆开（看会不会某几个月失效）")
    print("  %-8s %6s" % ("月份", "n") + "".join("%11s" % ("α@%dmin" % h) for h in HOLDS))
    months = sorted(set(r["t"].strftime("%Y-%m") for r in recs))
    for mo in months:
        sub = [r for r in recs if r["t"].strftime("%Y-%m") == mo and r["z"] <= -2.0]
        if len(sub) < 5:
            continue
        line = "  %-8s %6d" % (mo, len(sub))
        for h in HOLDS:
            v = [r[h] for r in sub if r[h] is not None]
            line += "%10s" % ("%+.4f%%" % (sum(v) / len(v)) if v else "—")
        print(line)

    # ---- 五、均值回归速度 ----
    xs, ys = [], []
    for i in range(1, len(recs)):
        if (recs[i]["t"] - recs[i - 1]["t"]).total_seconds() > 60 * 1.35:
            continue
        xs.append(recs[i - 1]["spread"])
        ys.append(recs[i]["spread"])
    if len(xs) > 100:
        import math
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        cov = sum((xs[i] - mx) * (ys[i] - my) for i in range(len(xs))) / len(xs)
        var = sum((x - mx) ** 2 for x in xs) / len(xs)
        phi = cov / var if var > 0 else 0
        print("\n五、均值回归  φ=%.4f" % phi, end="")
        if 0 < abs(phi) < 1:
            half = -math.log(2) / math.log(abs(phi))
            print("   半衰期 %.1f 分钟（≈%.1f 根）" % (half, half))
        else:
            print("   半衰期无法估计")


if __name__ == "__main__":
    main()
