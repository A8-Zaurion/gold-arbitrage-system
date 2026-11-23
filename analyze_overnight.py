#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
隔夜金价 → ETF 开盘反映度检验（左总的核心想法）
=================================================================
左总的想法：
  「隔夜国际金价相对于昨天有涨跌，开盘马上买入，到达差值差不多时卖掉」

这个想法要成立，必须同时满足两条：
  ① ETF 开盘没有把隔夜金价变动反映完（存在未反映的部分）
  ② 这个未反映的部分，开盘后会被补回来

本脚本就测这两条。

数据：
  518880 的 1 分钟（本地 stockdb，384 天）
  COMEX 黄金日线（东财 101.GC00Y，600 根）

⚠ 已知的近似误差（必须说明，不能藏）：
  COMEX 日线的「d 日收盘」对应北京时间 d+1 日 06:00。
  A 股 d 日 15:00 收盘时，COMEX 已经从 06:00 交易到 15:00 ——
  这段时间的变动，A 股 d 日当天已经反映了，但我这里会算进「隔夜」里。
  所以「未反映部分」会被系统性高估。真实机会只会比这个更小。
  要完全准确需要 COMEX 的分钟数据，免费渠道拿不到历史。
"""
import csv
import os
import urllib.request
import json
from datetime import datetime

ETF_MIN = os.path.join("log", "min1", "518880.csv")
COMEX_CSV = os.path.join("log", "comex_daily.csv")
COST = 0.0221
HOLDS = (5, 15, 30, 60, 120)


def fetch_comex():
    """取 COMEX 日线，缓存到 CSV"""
    if os.path.exists(COMEX_CSV):
        rows = []
        for r in csv.DictReader(open(COMEX_CSV, encoding="utf-8")):
            rows.append((r["date"].replace("-", ""), float(r["close"])))
        return rows

    H = {"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"}
    url = ("https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=101.GC00Y"
           "&fields1=f1,f2,f3,f4,f5&fields2=f51,f52,f53,f54,f55,f56,f57"
           "&klt=101&fqt=0&end=20500101&lmt=600")
    d = json.loads(urllib.request.urlopen(
        urllib.request.Request(url, headers=H), timeout=25).read().decode())["data"]
    rows = []
    for k in d["klines"]:
        f = k.split(",")
        rows.append((f[0].replace("-", ""), float(f[2])))   # 日期, 收盘
    rows.sort(key=lambda x: x[0])
    with open(COMEX_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["date", "close"])
        w.writerows(rows)
    return rows


def load_etf():
    """按交易日切分 ETF 分钟数据"""
    days = {}
    for r in csv.DictReader(open(ETF_MIN, encoding="utf-8")):
        try:
            s = str(int(r["dt"]))
            hm = s[8:12]
            if not ("0931" <= hm <= "1130" or "1301" <= hm <= "1500"):
                continue
            days.setdefault(s[:8], []).append((s, float(r["open"]), float(r["close"])))
        except (ValueError, KeyError):
            continue
    for d in days:
        days[d].sort(key=lambda x: x[0])
    return days


def main():
    comex = fetch_comex()
    days = load_etf()
    dates = sorted(days)
    cmap = dict(comex)
    cdates = [d for d, _ in comex]
    print("ETF %d 天（%s ~ %s）　COMEX %d 天（%s ~ %s）\n"
          % (len(dates), dates[0], dates[-1], len(comex), cdates[0], cdates[-1]))

    # ---- 第一步：确认 COMEX 日线该往前挪几天来对齐 A 股开盘 ----
    print("对齐检验：COMEX 日线往前挪 N 天，与 ETF 开盘跳空的相关性")
    best = None
    for shift in (0, 1, 2, 3):
        xs, ys = [], []
        for i in range(2, len(dates)):
            d0, d1 = dates[i - 1], dates[i]
            try:
                if (datetime.strptime(d1, "%Y%m%d") -
                        datetime.strptime(d0, "%Y%m%d")).days > 5:
                    continue
            except ValueError:
                continue
            pc = days[d0][-1][2]
            op = days[d1][0][1]
            if pc <= 0 or op <= 0:
                continue
            # COMEX: d1 往前数 shift+1 和 shift+2 天收盘
            if d1 not in cmap:
                continue
            k = cdates.index(d1)
            if k - shift - 1 < 0 or k - shift < 0:
                continue
            c_now = cmap[cdates[k - shift]]
            c_prev = cmap[cdates[k - shift - 1]]
            if c_prev <= 0:
                continue
            xs.append((c_now / c_prev - 1) * 100)
            ys.append((op / pc - 1) * 100)
        if len(xs) < 100:
            continue
        mx = sum(xs) / len(xs)
        my = sum(ys) / len(ys)
        cov = sum((xs[i] - mx) * (ys[i] - my) for i in range(len(xs))) / len(xs)
        sx = (sum((x - mx) ** 2 for x in xs) / len(xs)) ** 0.5
        sy = (sum((y - my) ** 2 for y in ys) / len(ys)) ** 0.5
        corr = cov / (sx * sy) if sx > 0 and sy > 0 else 0
        beta = cov / (sx * sx) if sx > 0 else 0
        print("  shift=%d　n=%d　相关性 %.3f　β %.3f" % (shift, len(xs), corr, beta))
        if best is None or abs(corr) > abs(best[1]):
            best = (shift, corr, beta)

    if not best:
        print("对齐失败")
        return
    shift, corr, beta = best
    print("\n最优对齐 shift=%d（相关性 %.3f，β %.3f）\n" % (shift, corr, beta))

    # ---- 第二步：算「未反映部分」和「之后补了多少」----
    recs = []
    for i in range(2, len(dates)):
        d0, d1 = dates[i - 1], dates[i]
        try:
            if (datetime.strptime(d1, "%Y%m%d") -
                    datetime.strptime(d0, "%Y%m%d")).days > 5:
                continue
                continue
        except ValueError:
            continue
        if d1 not in cmap:
            continue
        k = cdates.index(d1)
        if k - shift - 1 < 0:
            continue
        pc = days[d0][-1][2]
        op = days[d1][0][1]
        if pc <= 0 or op <= 0:
            continue
        c_now, c_prev = cmap[cdates[k - shift]], cmap[cdates[k - shift - 1]]
        if c_prev <= 0:
            continue
        overnight = (c_now / c_prev - 1) * 100       # 隔夜金价变动
        gap = (op / pc - 1) * 100                    # ETF 开盘跳空
        # 未反映部分：金价涨了但 ETF 没涨够 → 正值代表「ETF 欠涨」
        unfilled = overnight - gap
        rec = {"d": d1, "y": d1[:4], "on": overnight, "gap": gap, "un": unfilled}
        rows = days[d1]
        for h in HOLDS:
            rec[h] = (rows[h][2] / op - 1) * 100 if h < len(rows) else None
        recs.append(rec)

    print("有效样本 %d 天" % len(recs))
    print("隔夜金价变动 均值 %+.3f%%　标准差 %.3f%%"
          % (sum(r["on"] for r in recs) / len(recs),
             (sum((r["on"] - sum(x["on"] for x in recs) / len(recs)) ** 2
                  for r in recs) / len(recs)) ** 0.5))
    print("开盘跳空     均值 %+.3f%%" % (sum(r["gap"] for r in recs) / len(recs)))
    print("未反映部分   均值 %+.3f%%　绝对值均值 %.3f%%"
          % (sum(r["un"] for r in recs) / len(recs),
             sum(abs(r["un"]) for r in recs) / len(recs)))

    # 按「未反映部分」分组（ETF 欠涨为正）
    print("\n" + "=" * 86)
    print("按「未反映部分」分组：ETF 欠涨越多，开盘买入后能补多少？")
    BUCK = [("< -1%", -99, -1), ("-1 ~ -0.5%", -1, -0.5), ("-0.5 ~ -0.2%", -0.5, -0.2),
            ("-0.2 ~ 0", -0.2, 0), ("0 ~ 0.2%", 0, 0.2), ("0.2 ~ 0.5%", 0.2, 0.5),
            ("0.5 ~ 1%", 0.5, 1), ("> 1%", 1, 99)]
    print("  %-14s %5s %10s" % ("欠涨区间", "n", "平均毛收益@30m"))
    print("  " + "-" * 40)
    for name, lo, hi in BUCK:
        sub = [r for r in recs if lo < r["un"] <= hi and r[30] is not None]
        if len(sub) < 5:
            continue
        avg = sum(r[30] for r in sub) / len(sub)
        print("  %-14s %5d %9.3f%%  %s"
              % (name, len(sub), avg, "补了" if avg > 0.02 else "没补"))

    # 重点：欠涨 > 0.5%（金价明显涨了、ETF 没跟上）的情况
    print("\n" + "=" * 86)
    print("重点：ETF「欠涨 > 0.5%」的日子（左总想抓的正是这种）")
    for th in (0.3, 0.5, 1.0):
        sub = [r for r in recs if r["un"] > th]
        if len(sub) < 5:
            print("  欠涨 >%.1f%%：样本仅 %d 天，做不了结论" % (th, len(sub)))
            continue
        print("\n  欠涨 >%.1f%%：%d 天" % (th, len(sub)))
        print("  %-10s" % "持有" + "".join("%11s" % ("%d分钟" % h) for h in HOLDS))
        line = "  %-10s" % "毛收益"
        for h in HOLDS:
            v = [r[h] for r in sub if r[h] is not None]
            line += "%10.3f%%" % (sum(v) / len(v)) if v else "%11s" % "—"
        print(line)
        line = "  %-10s" % "扣成本"
        for h in HOLDS:
            v = [r[h] for r in sub if r[h] is not None]
            line += "%10.3f%%" % (sum(v) / len(v) - COST) if v else "%11s" % "—"
        print(line)
        line = "  %-10s" % "收回欠涨"
        for h in HOLDS:
            v = [r[h] for r in sub if r[h] is not None]
            avg_un = sum(r["un"] for r in sub) / len(sub)
            line += "%10.0f%%" % (sum(v) / len(v) / avg_un * 100) if v and avg_un > 0 else "%11s" % "—"
        print(line)
        print("  （「收回欠涨」= 开盘后赚的占欠涨幅度的比例）")


if __name__ == "__main__":
    main()
