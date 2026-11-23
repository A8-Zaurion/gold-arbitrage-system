#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
开盘跳空检验（384 天 1 分钟，518880）
=================================================================
左总的想法：
  隔夜国际金价动了 → 第二天开盘买入 → 等价差收敛后卖掉。

拆成两个必须分开验证的问题：
  问题 A（本脚本）：ETF 自己低开之后，开盘半小时会不会补回来？
                    —— 只看 ETF 数据，不依赖 COMEX。
  问题 B（后续）：隔夜 COMEX 涨跌，ETF 开盘到底反映了多少？
                    —— 需要 COMEX 的隔夜价，另做。

本脚本回答 A：
  开盘跳空 gap = 开盘价 / 昨收 - 1
  按 gap 分组，看「开盘买入后 N 分钟」的收益。

判据（三条缺一不可）：
  ① 扣成本 0.0221% 后为正
  ② 低开组明显好于全样本平均（说明 gap 有信息）
  ③ 分年度稳定
"""
import csv
import os

DATA = os.path.join("log", "min1", "518880.csv")
COST = 0.0221
HOLDS = (5, 15, 30, 60, 120)


def load():
    """按交易日切分，返回 {日期: [(dt, open, close)]}"""
    days = {}
    with open(DATA, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                s = str(int(r["dt"]))
                hm = s[8:12]
                if not ("0931" <= hm <= "1130" or "1301" <= hm <= "1500"):
                    continue
                days.setdefault(s[:8], []).append(
                    (s, float(r["open"]), float(r["close"])))
            except (ValueError, KeyError):
                continue
    for d in days:
        days[d].sort(key=lambda x: x[0])
    return days


def daily_close(days):
    """每个交易日的收盘价（最后一根）"""
    return {d: rows[-1][2] for d, rows in days.items() if rows}


def main():
    days = load()
    dates = sorted(days)
    print("交易日 %d 天：%s ~ %s" % (len(dates), dates[0], dates[-1]))

    recs = []
    for i in range(1, len(dates)):
        d, prev = dates[i], dates[i - 1]
        if prev not in days or not days[prev] or not days[d]:
            continue
        # 连续性检查：两个交易日不能隔太久（跳过长假）
        from datetime import datetime
        try:
            t0 = datetime.strptime(prev, "%Y%m%d")
            t1 = datetime.strptime(d, "%Y%m%d")
        except ValueError:
            continue
        if (t1 - t0).days > 5:
            continue
        pc = days[prev][-1][2]          # 昨日收盘
        rows = days[d]
        op = rows[0][1]                 # 今日开盘（9:31 那根的开盘价）
        if pc <= 0 or op <= 0:
            continue
        gap = (op / pc - 1) * 100
        rec = {"d": d, "y": d[:4], "gap": gap, "op": op}
        for h in HOLDS:
            if h < len(rows):
                rec[h] = (rows[h][2] / op - 1) * 100
            else:
                rec[h] = None
        recs.append(rec)

    if len(recs) < 100:
        print("样本不足")
        return
    print("有效样本 %d 天\n" % len(recs))

    # 全样本人均（对照）
    print("=" * 88)
    print("全样本（不管 gap 大小，每天开盘都买）：")
    print("  %-8s" % "持有" + "".join("%12s" % ("%d分钟" % h) for h in HOLDS))
    line = "  %-8s" % "毛收益"
    for h in HOLDS:
        v = [r[h] for r in recs if r[h] is not None]
        line += "%11.4f%%" % (sum(v) / len(v))
    print(line)
    line = "  %-8s" % "扣成本"
    for h in HOLDS:
        v = [r[h] for r in recs if r[h] is not None]
        line += "%11.4f%%" % (sum(v) / len(v) - COST)
    print(line)
    line = "  %-8s" % "胜率"
    for h in HOLDS:
        v = [r[h] for r in recs if r[h] is not None]
        line += "%11.0f%%" % (sum(1 for x in v if x - COST > 0) / len(v) * 100)
    print(line)

    # 按 gap 分组
    BUCKETS = [
        ("低开 >1%", -99, -1.0), ("低开 0.5~1%", -1.0, -0.5),
        ("低开 0.2~0.5%", -0.5, -0.2), ("低开 0~0.2%", -0.2, 0),
        ("高开 0~0.2%", 0, 0.2), ("高开 0.2~0.5%", 0.2, 0.5),
        ("高开 0.5~1%", 0.5, 1.0), ("高开 >1%", 1.0, 99),
    ]
    print("\n" + "=" * 88)
    print("按开盘跳空分组（看低开是不是真的会补）")
    print("  %-14s %5s" % ("gap 区间", "n") +
          "".join("%12s" % ("%d分钟" % h) for h in HOLDS))
    print("  " + "-" * 84)
    for name, lo, hi in BUCKETS:
        sub = [r for r in recs if lo < r["gap"] <= hi]
        if len(sub) < 8:
            continue
        line = "  %-14s %5d" % (name, len(sub))
        for h in HOLDS:
            v = [r[h] for r in sub if r[h] is not None]
            line += "%11.0f%%" % 0 if not v else ""
            if v:
                line = line[:-12] + "%10.3f%%" % (sum(v) / len(v))
                line += " " if False else ""
        # 重新拼（上面写法不严谨，改为直接计算）
        line = "  %-14s %5d" % (name, len(sub))
        for h in HOLDS:
            v = [r[h] for r in sub if r[h] is not None]
            line += "%11.3f%%" % (sum(v) / len(v)) if v else "%12s" % "—"
        print(line)

    print("\n  上面是毛收益（未扣成本）。扣成本后再看：")
    print("  %-14s %5s" % ("gap 区间", "n") +
          "".join("%12s" % ("%d分钟" % h) for h in HOLDS))
    print("  " + "-" * 84)
    for name, lo, hi in BUCKETS:
        sub = [r for r in recs if lo < r["gap"] <= hi]
        if len(sub) < 8:
            continue
        line = "  %-14s %5d" % (name, len(sub))
        for h in HOLDS:
            v = [r[h] for r in sub if r[h] is not None]
            line += "%11.3f%%" % (sum(v) / len(v) - COST) if v else "%12s" % "—"
        print(line)

    # 低开大时，日内走势分解
    print("\n" + "=" * 88)
    print("低开 >0.5% 的日子里，开盘后价格路径（毛收益，看是不是一路补）：")
    sub = [r for r in recs if r["gap"] < -0.5]
    if sub:
        print("  样本 %d 天，平均低开 %.3f%%" % (len(sub), sum(r["gap"] for r in sub) / len(sub)))
        print("  %-10s" % "持有" + "".join("%12s" % ("%d分钟" % h) for h in HOLDS))
        line = "  %-10s" % "毛收益"
        for h in HOLDS:
            v = [r[h] for r in sub if r[h] is not None]
            line += "%11.3f%%" % (sum(v) / len(v)) if v else "%12s" % "—"
        print(line)
        line = "  %-10s" % "弥补低开"
        for h in HOLDS:
            v = [r[h] for r in sub if r[h] is not None]
            g = sum(r["gap"] for r in sub) / len(sub)
            line += "%11.0f%%" % (sum(v) / len(v) / abs(g) * 100) if v else "%12s" % "—"
        print(line)
        print("  （「弥补低开」= 开盘后涨回的部分占低开幅度的比例）")

    # 分年度
    print("\n" + "=" * 88)
    print("分年度：低开 >0.3% 后持 30 分钟（扣成本）")
    print("  %-8s %5s %12s %10s" % ("年", "n", "净收益/笔", "胜率"))
    by = {}
    for r in recs:
        if r["gap"] < -0.3 and r[30] is not None:
            by.setdefault(r["y"], []).append(r[30] - COST)
    for y in sorted(by):
        v = by[y]
        print("  %-8s %5d %11.4f%% %9.0f%%"
              % (y, len(v), sum(v) / len(v),
                 sum(1 for x in v if x > 0) / len(v) * 100))
    pos = sum(1 for y in by if sum(by[y]) / len(by[y]) > 0)
    print("  净收益为正的年份：%d / %d" % (pos, len(by)))


if __name__ == "__main__":
    main()
