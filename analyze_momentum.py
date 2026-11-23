#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
横截面动量检验（ETF 池子，避免单资产择时的陷阱）
=================================================================
前面测出来：单资产「趋势择时」在 518880 上是负贡献
（14 年全程持有 3.43 倍，所有择时策略最高 2.20 倍）。

所以换一个完全不同的思路：不猜时机，只选谁最强。
  每 20 个交易日调仓一次
  从池子里选出过去 20 日涨幅最前的 N 只，等权持有 20 天
  对照 = 同一时点等权持有整个池子

判据只有一个：动量组合 − 等权池子 = 超额。
只有超额显著为正，而且分年度站得住，才算找到东西。

用法：python analyze_momentum.py            # 首次会下载池子数据
      python analyze_momentum.py --rebuild  # 强制重新下载
"""
import csv
import os
import sys

sys.path.insert(0, r"C:\Users\44924\Desktop\stockdb\pybao")
from stockdb import init            # noqa: E402

POOL_DIR = os.path.join("log", "etfpool")
COST = 0.0221                       # 一次完整交易成本（%）
TOPN = 5                            # 持有最强 N 只
HOLD = 20                           # 调仓周期（交易日）
LOOKBACK = 20                       # 动量回看（交易日）
MIN_DAYS = 400                      # 少于这么多天的不入池（保证有足够历史）


POOL = ["510300", "510500", "510050", "510880", "512880", "512690",
        "512170", "515030", "512660", "512010", "159928", "159915",
        "518880", "159920", "512800", "512000", "512760", "515790",
        "159995", "512480", "511260", "511010", "159949", "513100"]


def build_pool(rd, n=60):
    """用固定的主流 ETF 列表（流动性最好的一批，避免全市场扫描的噪声）"""
    return [c for c in POOL]


def _to_dict(r):
    """rd.get 返回的可能是 QueryResult，取其内部 dict"""
    if isinstance(r, dict):
        return r
    try:
        v = list(r)
        return v[0] if v and isinstance(v[0], dict) else None
    except Exception:
        return None


def download(rd, codes):
    """下载池子里的日线，存 CSV"""
    os.makedirs(POOL_DIR, exist_ok=True)
    data = {}
    for i, c in enumerate(codes):
        fn = os.path.join(POOL_DIR, "%s.csv" % c)
        if os.path.exists(fn) and os.path.getsize(fn) > 2000:
            rows = []
            for r in csv.DictReader(open(fn, encoding="utf-8")):
                rows.append({"d": r["date"], "c": float(r["close"])})
            data[c] = rows
            continue
        try:
            raw = list(rd.vals("日k", c, "*"))
        except Exception:
            continue
        rows = []
        for r in raw:
            try:
                rows.append({"d": str(r["date"]), "c": float(r["close"])})
            except (KeyError, ValueError):
                continue
        if len(rows) < MIN_DAYS:
            continue
        rows.sort(key=lambda x: x["d"])
        with open(fn, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["date", "close"])
            for r in rows:
                w.writerow([r["d"], r["c"]])
        data[c] = rows
        if (i + 1) % 10 == 0:
            print("    ...%d/%d" % (i + 1, len(codes)))
    print("  实际入池 %d 只（历史够长）" % len(data))
    return data


def main():
    rd = init(host="127.0.0.1", port=7899, password="")
    codes = build_pool(rd)
    if not codes:
        print("池子为空")
        return
    data = download(rd, codes)
    if len(data) < 10:
        print("有效标的不足")
        return

    # 建立统一交易日轴
    alld = sorted(set(r["d"] for c in data for r in data[c]))
    alld = [d for d in alld if d >= "20200101"]      # ETF 大量上市之后
    print("\n交易日轴 %d 天：%s ~ %s，标的 %d 只"
          % (len(alld), alld[0], alld[-1], len(data)))

    # 转成 {code: {date: close}}
    px = {c: {r["d"]: r["c"] for r in data[c]} for c in data}

    def ret(c, d0, d1):
        a, b = px[c].get(d0), px[c].get(d1)
        if not a or not b or a <= 0:
            return None
        return (b / a - 1) * 100

    # 每 HOLD 天调仓
    mom_r, eq_r, dates = [], [], []
    for i in range(LOOKBACK, len(alld) - HOLD, HOLD):
        d_now, d_past, d_next = alld[i], alld[i - LOOKBACK], alld[min(i + HOLD, len(alld) - 1)]
        # 动量排序
        cand = []
        for c in data:
            r = ret(c, d_past, d_now)
            if r is not None:
                cand.append((r, c))
        if len(cand) < TOPN + 3:
            continue
        cand.sort(reverse=True)
        top = [c for _, c in cand[:TOPN]]
        # 未来收益
        nxt = [ret(c, d_now, d_next) for c in top]
        nxt = [x - COST for x in nxt if x is not None]      # 扣调仓成本
        if not nxt:
            continue
        mom_r.append(sum(nxt) / len(nxt))
        # 等权基准（池子里所有有数据的）
        allr = [ret(c, d_now, d_next) for c in data]
        allr = [x for x in allr if x is not None]
        eq_r.append(sum(allr) / len(allr) if allr else 0)
        dates.append(d_now)

    if len(mom_r) < 10:
        print("调仓次数不足：%d" % len(mom_r))
        return

    print("\n" + "=" * 70)
    print("调仓 %d 次（每 %d 个交易日一次，持最强 %d 只）" % (len(mom_r), HOLD, TOPN))
    print("=" * 70)

    def cum(v):
        e = 1.0
        for x in v:
            e *= (1 + x / 100)
        return e

    def st(v):
        n = len(v)
        a = sum(v) / n
        sd = (sum((x - a) ** 2 for x in v) / n) ** 0.5
        return (n, sum(1 for x in v if x > 0) / n * 100, a,
                a / (sd / n ** 0.5) if sd > 0 else 0)

    n, w, a, t = st(mom_r)
    n2, w2, a2, t2 = st(eq_r)
    print("  动量组合   次数%3d  胜率%3.0f%%  单次均值%+.3f%%  t=%+.2f  累计 %.3f 倍"
          % (n, w, a, t, cum(mom_r)))
    print("  等权基准   次数%3d  胜率%3.0f%%  单次均值%+.3f%%  t=%+.2f  累计 %.3f 倍"
          % (n2, w2, a2, t2, cum(eq_r)))
    print("  超额       %+.3f%% / 次" % (a - a2))

    # 分年度
    print("\n  分年度超额：")
    by = {}
    for d, m, e in zip(dates, mom_r, eq_r):
        by.setdefault(d[:4], []).append(m - e)
    print("  %-6s %5s %10s" % ("年", "次数", "超额/次"))
    for y in sorted(by):
        v = by[y]
        print("  %-6s %5d %9.3f%%" % (y, len(v), sum(v) / len(v)))
    pos = sum(1 for y in by if sum(by[y]) / len(by[y]) > 0)
    print("  正超额年份：%d / %d" % (pos, len(by)))


if __name__ == "__main__":
    main()
