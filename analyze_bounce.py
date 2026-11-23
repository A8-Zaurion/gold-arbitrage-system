#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
报价噪声诊断（只读分析，不动业务逻辑）
=================================================================
回答一个问题：30 秒价差信号里，有多少是真实的定价偏离，
有多少只是 ETF 报价在买一/卖一之间跳动（bid-ask bounce）造成的假象。

三个检验：
  1. ETF 报价收益的一阶自相关
     bid-ask bounce 的教科书特征是「强负自相关」：成交价在买卖价之间来回弹，
     这一次偏高、下一次就偏低。
  2. Roll(1984) 隐含价差 = 2 * sqrt(-Cov(r_t, r_t-1))
     只用成交价序列就能反推出市场隐含的买卖价差。
     若隐含价差 ≈ 真实价差，说明报价跳动就是噪声主源；
     若隐含价差 ≈ 0，说明成交价序列干净，价差信号来自真实偏离。
  3. σ 分解：30 秒价差的方差，能被「1 档报价噪声」解释掉多少

支持两种输入：
  log/probe_*.csv   （ts,gold_p,etf_p,...  无盘口）
  log/ticks_*.csv   （ts,comex,etf,bid,ask 有盘口）

用法：
  python analyze_bounce.py log/probe_20261106.csv
  python analyze_bounce.py log/ticks_20261109.csv
"""
import csv
import sys
import datetime
from statistics import mean

TICK = 0.001      # ETF 最小变动价位
WIN = 30          # 价差窗口（秒），与 server.py 的 SIG_WINDOW 一致
TZ = datetime.timezone(datetime.timedelta(hours=8))


def read_rows(path):
    """按列名自适应读取，统一成 [(ts, gold, etf, bid, ask)]"""
    out = []
    with open(path, encoding="utf-8") as f:
        rd = csv.DictReader(f)
        cols = rd.fieldnames or []
        if "etf_p" in cols:                    # probe 格式
            gold_col, etf_col = "gold_p", "etf_p"
        elif "etf" in cols:                    # 引擎 ticks 格式
            gold_col, etf_col = "comex", "etf"
        else:
            raise SystemExit("认不出列名：%s" % cols)

        has_ba = "bid" in cols and "ask" in cols
        for r in rd:
            try:
                ts = float(r["ts"])
                gold = float(r[gold_col])
                etf = float(r[etf_col])
            except (TypeError, ValueError, KeyError):
                continue
            if gold <= 0 or etf <= 0:
                continue
            bid = float(r["bid"]) if has_ba and r.get("bid") else 0.0
            ask = float(r["ask"]) if has_ba and r.get("ask") else 0.0
            d = datetime.datetime.fromtimestamp(ts, TZ)
            m = d.hour * 60 + d.minute
            # 只留连续竞价
            if not ((570 <= m < 690) or (780 <= m < 900)):
                continue
            out.append((ts, gold, etf, bid, ask))
    out.sort(key=lambda x: x[0])
    return out, has_ba


def split_segments(rows, gap=5.0):
    """断档超过 gap 秒就切段"""
    segs, cur = [], []
    for x in rows:
        if cur and x[0] - cur[-1][0] > gap:
            if len(cur) > 120:
                segs.append(cur)
            cur = []
        cur.append(x)
    if len(cur) > 120:
        segs.append(cur)
    return segs


def autocorr_and_roll(seg):
    """逐笔收益的一阶自相关 + Roll 隐含价差"""
    px = [x[2] for x in seg]
    ret = [(px[i] / px[i - 1] - 1) for i in range(1, len(px)) if px[i - 1] > 0]
    if len(ret) < 30:
        return None
    m = mean(ret)
    var = sum((x - m) ** 2 for x in ret) / len(ret)
    cov = sum((ret[i] - m) * (ret[i - 1] - m) for i in range(1, len(ret))) / (len(ret) - 1)
    ac = cov / var if var > 0 else 0.0
    # Roll: 若协方差为正（无反弹噪声）则隐含价差记 0
    roll = 2 * (-cov) ** 0.5 * 100 if cov < 0 else 0.0
    return {"n": len(ret), "ac1": ac, "roll_pct": roll,
            "tick_pct": TICK / mean(px) * 100}


def spread_stats(seg):
    """30 秒价差序列的 σ（与实盘同一口径）"""
    sv = []
    j = 0
    n = len(seg)
    for i in range(n):
        while j < i and seg[i][0] - seg[j][0] > WIN:
            j += 1
        # 找最接近 i-30 秒的点
        k = j
        while k + 1 < i and abs(seg[k + 1][0] - (seg[i][0] - WIN)) <= abs(seg[k][0] - (seg[i][0] - WIN)):
            k += 1
        if seg[i][0] - seg[k][0] < WIN * 0.6:
            continue
        g0, e0 = seg[k][1], seg[k][2]
        if g0 <= 0 or e0 <= 0:
            continue
        sv.append(((seg[i][2] / e0 - 1) - (seg[i][1] / g0 - 1)) * 100)
    if len(sv) < 30:
        return None
    m = mean(sv)
    sd = (sum((x - m) ** 2 for x in sv) / len(sv)) ** 0.5
    ss = sorted(sv)
    return {"n": len(sv), "mu": m, "sd": sd,
            "p5": ss[int(len(ss) * .05)], "p95": ss[int(len(ss) * .95)]}


def z_forward(seg, holds=(3, 6, 10, 30)):
    """核心检验：z 值分桶，看每个桶「未来 h 秒的 α」是多少。

    α = ETF 涨幅 − COMEX 涨幅，就是策略真正想赚的那部分钱。
    如果 z 越负、未来 α 越大 → 信号有预测力。
    最后一步看：最好那个桶的 α，够不够付 0.0221% 的成本。

    无前视：z 只用 t 之前 30 秒，α 用 t 之后 h 秒。
    """
    n = len(seg)
    ts = [x[0] for x in seg]
    # 索引查找：给定 t，找第一个 >= t 的下标
    import bisect

    recs = []
    j = 0
    hist = []
    for i in range(n):
        while j < i and ts[i] - ts[j] > WIN:
            j += 1
        k = j
        while k + 1 < i and abs(ts[k + 1] - (ts[i] - WIN)) <= abs(ts[k] - (ts[i] - WIN)):
            k += 1
        if ts[i] - ts[k] < WIN * 0.6:
            continue
        g0, e0 = seg[k][1], seg[k][2]
        if g0 <= 0 or e0 <= 0:
            continue
        spread = ((seg[i][2] / e0 - 1) - (seg[i][1] / g0 - 1)) * 100
        hist.append(spread)
        while hist and len(hist) > 2400:      # 最多留 1200 秒（0.5 秒/点）
            hist.pop(0)
        if len(hist) < 40:
            continue
        mu = mean(hist)
        sd = (sum((x - mu) ** 2 for x in hist) / len(hist)) ** 0.5
        if sd <= 1e-9:
            continue
        z = (spread - mu) / sd
        # 未来各持有期的 α
        row = {"z": z, "i": i}
        for h in holds:
            tgt = ts[i] + h
            k2 = bisect.bisect_left(ts, tgt)
            if k2 >= n:
                row[h] = None
                continue
            row[h] = ((seg[k2][2] / seg[i][2] - 1)
                      - (seg[k2][1] / seg[i][1] - 1)) * 100
        recs.append(row)
    return recs


BUCKETS = [(-99, -2.5, "z ≤ -2.5σ"), (-2.5, -2.0, "-2.5 ~ -2.0"),
           (-2.0, -1.5, "-2.0 ~ -1.5"), (-1.5, -1.0, "-1.5 ~ -1.0"),
           (-1.0, 0.0, "-1.0 ~ 0"), (0.0, 1.0, "0 ~ +1.0"),
           (1.0, 2.0, "+1.0 ~ +2.0"), (2.0, 99, "z ≥ +2.0σ")]


def print_buckets(recs, holds=(3, 6, 10, 30), tag=""):
    if not recs:
        print("  样本不足")
        return
    print("\n  %-14s %6s" % ("z 桶", "n") +
          "".join("%11s" % ("α@%ds" % h) for h in holds))
    print("  " + "-" * (22 + 11 * len(holds)))
    for lo, hi, name in BUCKETS:
        sub = [r for r in recs if lo < r["z"] <= hi]
        if not sub:
            continue
        line = "  %-14s %6d" % (name, len(sub))
        for h in holds:
            v = [r[h] for r in sub if r[h] is not None]
            line += "%10s" % ("%+.4f%%" % (sum(v) / len(v)) if v else "—")
        print(line)


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "log/probe_20261106.csv"
    rows, has_ba = read_rows(path)
    segs = split_segments(rows)
    print("文件 %s" % path)
    print("有效行 %d，连续段 %d 段，盘口字段 %s\n"
          % (len(rows), len(segs), "有" if has_ba else "无"))

    all_ac, all_roll, all_sd, all_tick = [], [], [], []
    print("%-4s %-22s %6s %9s %10s %10s" %
          ("段", "时间", "tick数", "一阶自相关", "Roll隐含价差", "30秒价差σ"))
    print("-" * 68)
    for i, seg in enumerate(segs, 1):
        ar = autocorr_and_roll(seg)
        sp = spread_stats(seg)
        t0 = datetime.datetime.fromtimestamp(seg[0][0], TZ).strftime("%H:%M:%S")
        t1 = datetime.datetime.fromtimestamp(seg[-1][0], TZ).strftime("%H:%M:%S")
        if ar and sp:
            print("%-4d %-22s %6d %9.4f %9.4f%% %9.4f%%"
                  % (i, "%s~%s" % (t0, t1), len(seg), ar["ac1"],
                     ar["roll_pct"], sp["sd"]))
            all_ac.append(ar["ac1"])
            all_roll.append(ar["roll_pct"])
            all_sd.append(sp["sd"])
            all_tick.append(ar["tick_pct"])

    if not all_sd:
        print("\n样本不足，无法判断")
        return

    ac = mean(all_ac)
    roll = mean(all_roll)
    sd = mean(all_sd)
    tick = mean(all_tick)

    # 1 档报价噪声对「30 秒涨幅」的理论贡献：
    #   成交价在买卖价之间随机位置 → 单次采样噪声 σ ≈ tick/2
    #   30 秒涨幅 = 两次独立采样之差 → σ ≈ (tick/2)*√2
    noise_sd = tick / 2 * (2 ** 0.5)
    share = (noise_sd / sd) ** 2 * 100 if sd > 0 else 0

    print("\n" + "=" * 68)
    print("一、ETF 报价收益一阶自相关        %+.4f" % ac)
    print("    （显著为负 = 成交价在买卖价之间来回弹，教科书级 bounce 特征）")
    print("二、Roll(1984) 隐含买卖价差        %.4f%%" % roll)
    print("    真实买卖价差（实测）           %.4f%%" % tick)
    if tick > 0:
        print("    隐含/真实                     %.0f%%" % (roll / tick * 100))
    print("三、30 秒价差 σ                    %.4f%%" % sd)
    print("    1 档报价噪声的理论贡献          %.4f%%  (tick/2 × √2)" % noise_sd)
    print("    → 噪声占方差                   %.0f%%" % share)
    print("=" * 68)

    # ---- 四、能不能赚钱：z 分桶 vs 未来 α ----
    cost = 0.0221           # 吃对手价总成本：佣金 0.010 + 买卖价差 0.0121
    print("\n四、z 值分桶 → 未来 α（扣除成本 %.4f%% 后还剩多少）" % cost)
    for i, seg in enumerate(segs, 1):
        t0 = datetime.datetime.fromtimestamp(seg[0][0], TZ).strftime("%H:%M:%S")
        t1 = datetime.datetime.fromtimestamp(seg[-1][0], TZ).strftime("%H:%M:%S")
        print("\n[段 %d] %s~%s" % (i, t0, t1))
        print_buckets(z_forward(seg))

    ok = 0
    print("\n判读：只有「z ≤ -2.5σ」那一行的 α 稳定超过 %.4f%%，策略才成立。" % cost)


if __name__ == "__main__":
    main()
