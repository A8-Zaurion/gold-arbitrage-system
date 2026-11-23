#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
被动挂单（做市）成交率回测
=====================================
用今天的真实秒级价格（log/probe_*.csv，0.25 秒一条）模拟：
  信号触发 -> 挂买一价(etf-1档) -> 等价格砸下来
  收敛   -> 挂卖一价(etf+1档) -> 等价格涨上去
  6 秒不成交就撤单

回答唯一的问题：被动挂单到底能不能成交、成交后赚不赔。

注意（必须诚实）：
  1. 这份数据只有"最新成交价"，没有盘口，买一价用 etf-0.001 近似。
  2. 数据只有约 14 分钟有效交易时段（09:31-09:34、10:14-10:20），
     样本小，结论只能看方向，不能当定论。
  3. 触及挂单价 == 成交，是我们能做到的最乐观假设（真实还要排队）。
"""
import csv
import sys
import datetime
from collections import defaultdict

TICK = 0.001          # ETF 最小变动价位
COST = 0.010          # 佣金双边 %
COST_TAKE = 0.022     # 主动吃对手价：佣金 0.010 + 买卖各半档 0.012
WIN = 30              # 价差窗口（秒）
SD_WIN = 300          # mu/sigma 估计窗口（秒），原系统 1200 秒，样本短所以缩到 300
MIN_SD_N = 40         # 至少这么多个价差点
K_ENTRY = 2.0
K_EXIT = 0.3
LIMIT_WAIT = 6        # 限价单最多挂几秒
MAXHOLD = 60          # 最长持有
MODE = "passive"      # passive=挂买一卖一等对手；active=主动吃对手价立即成交


def load(path):
    """读采样文件，切成连续的段（断档超过 5 秒就断开），并剔除集合竞价

    兼容两种格式：
      probe_*.csv  列名 gold_p/etf_p    （早期手动采样，0.25 秒）
      ticks_*.csv  列名 comex/etf/bid/ask（引擎常驻落盘，0.5 秒，带盘口）
    """
    rows = []
    with open(path, encoding="utf-8") as f:
        rd = csv.DictReader(f)
        cols = rd.fieldnames or []
        if "etf_p" in cols:
            gcol, ecol = "gold_p", "etf_p"
        elif "etf" in cols:
            gcol, ecol = "comex", "etf"
        else:
            raise SystemExit("认不出列名：%s" % cols)

        for r in rd:
            if not r.get(ecol) or not r.get(gcol):
                continue
            try:
                ts = float(r["ts"])
                gold = float(r[gcol])
                etf = float(r[ecol])
            except (TypeError, ValueError):
                continue
            d = datetime.datetime.fromtimestamp(
                ts, datetime.timezone(datetime.timedelta(hours=8)))
            m = d.hour * 60 + d.minute
            # 只留连续竞价：9:30-11:30、13:00-15:00（集合竞价的价格不动，会造假信号）
            if not ((570 <= m < 690) or (780 <= m < 900)):
                continue
            rows.append((ts, gold, etf))
    rows.sort(key=lambda x: x[0])

    segs, cur = [], []
    for x in rows:
        if cur and x[0] - cur[-1][0] > 5:
            segs.append(cur)
            cur = []
        cur.append(x)
    if cur:
        segs.append(cur)
    return [s for s in segs if len(s) > 200]


def cn(ts):
    return datetime.datetime.fromtimestamp(
        ts, datetime.timezone(datetime.timedelta(hours=8))).strftime("%H:%M:%S")


def backtest(seg, tag):
    """在一段连续数据上跑被动挂单模拟"""
    N = len(seg)
    print("\n" + "=" * 66)
    print("段 %s：%s ~ %s，%d 个 tick，约 %.0f 分钟"
          % (tag, cn(seg[0][0]), cn(seg[-1][0]), N, (seg[-1][0] - seg[0][0]) / 60))

    # 预计算：每个 tick 的 30 秒前基准点索引
    base_idx = [None] * N
    j = 0
    for i in range(N):
        while j < i and seg[i][0] - seg[j][0] > WIN:
            j += 1
        # 找最接近 i-30秒 的点
        k = j
        while k + 1 < i and abs(seg[k + 1][0] - (seg[i][0] - WIN)) <= abs(seg[k][0] - (seg[i][0] - WIN)):
            k += 1
        if seg[i][0] - seg[k][0] >= WIN * 0.6:
            base_idx[i] = k

    # 逐 tick 状态机
    spread_hist = []          # [(ts, spread)]
    pos = None                # 持仓
    order = None              # 挂单
    waits = []

    signals = 0
    buy_filled = buy_miss = 0
    sell_filled = sell_miss = 0
    trades = []
    spread_samples = []

    for i in range(N):
        ts, gold, etf = seg[i]

        # 维护价差历史
        while spread_hist and spread_hist[0][0] < ts - SD_WIN:
            spread_hist.pop(0)

        if base_idx[i] is None:
            continue

        b = base_idx[i]
        g0, e0 = seg[b][1], seg[b][2]
        if e0 <= 0 or g0 <= 0:
            continue
        spread = ((etf / e0 - 1) - (gold / g0 - 1)) * 100
        # 先入历史再算 σ（与实盘 _sig_worker 一致）；样本不够也要接着攒
        spread_hist.append((ts, spread))
        spread_samples.append(spread)
        if len(spread_hist) < MIN_SD_N:
            continue
        sv = [x for _, x in spread_hist]
        mu = sum(sv) / len(sv)
        sd = (sum((x - mu) ** 2 for x in sv) / len(sv)) ** 0.5
        if sd <= 1e-9:
            continue
        z = (spread - mu) / sd

        # ---- 主动模式：信号一到，立刻按当前价成交（吃对手价）----
        if MODE == "active":
            if not pos:
                if z <= -K_ENTRY:
                    signals += 1
                    pos = {"t0": ts, "entry": etf, "g0": gold, "z0": z, "sell_tries": 0}
            else:
                held = ts - pos["t0"]
                if z >= -K_EXIT or held >= MAXHOLD:
                    gross = (etf / pos["entry"] - 1) * 100
                    trades.append({
                        "t0": pos["t0"], "t1": ts, "entry": pos["entry"], "exit": etf,
                        "z0": pos["z0"], "z1": z, "gross": gross,
                        "net": gross - COST_TAKE, "secs": ts - pos["t0"], "tries": 1,
                    })
                    pos = None
            continue

        # ---- 挂单中：等价格触及 ----
        if order:
            if order["side"] == "buy":
                if etf <= order["px"]:
                    buy_filled += 1
                    waits.append(ts - order["t0"])
                    pos = {"t0": ts, "entry": order["px"], "g0": gold,
                           "z0": order["z0"], "sell_tries": 0}
                    order = None
                elif ts - order["t0"] >= LIMIT_WAIT:
                    # 撤单；下一 tick 若信号还在会重新挂（现实中就是这样反复挂）
                    buy_miss += 1
                    order = None
            else:
                if etf >= order["px"]:
                    sell_filled += 1
                    p = order["pos"]
                    gross = (order["px"] / p["entry"] - 1) * 100
                    trades.append({
                        "t0": p["t0"], "t1": ts, "entry": p["entry"], "exit": order["px"],
                        "z0": p["z0"], "z1": z, "gross": gross, "net": gross - COST,
                        "secs": ts - p["t0"], "tries": p["sell_tries"] + 1,
                    })
                    pos = None
                    order = None
                elif ts - order["t0"] >= LIMIT_WAIT:
                    # 撤了重挂，最多试 3 次；再不行才市价强平（付 1 档滑点）
                    sell_miss += 1
                    order = None
                    p = pos
                    if p:
                        p["sell_tries"] += 1
                        if p["sell_tries"] >= 3 or ts - p["t0"] >= MAXHOLD:
                            gross = (etf / p["entry"] - 1) * 100
                            trades.append({
                                "t0": p["t0"], "t1": ts, "entry": p["entry"], "exit": etf,
                                "z0": p["z0"], "z1": z, "gross": gross,
                                "net": gross - COST - 0.012, "secs": ts - p["t0"],
                                "forced": True, "tries": p["sell_tries"],
                            })
                            pos = None

        # ---- 持仓：该平了就挂卖一 ----
        if pos and not order:
            held = ts - pos["t0"]
            if z >= -K_EXIT or held >= MAXHOLD:
                order = {"side": "sell", "px": etf + TICK, "t0": ts, "pos": pos}

        # ---- 空仓：信号触发挂买一 ----
        if not pos and not order and z <= -K_ENTRY:
            signals += 1
            order = {"side": "buy", "px": etf - TICK, "t0": ts, "z0": z}

    # ---- 汇总 ----
    n_buy = buy_filled + buy_miss
    n_sell = sell_filled + sell_miss
    print("信号触发        %d 次" % signals)
    print("买单  挂 %d  成 %d  成交率 %.0f%%"
          % (n_buy, buy_filled, buy_filled / n_buy * 100 if n_buy else 0))
    print("卖单  挂 %d  成 %d  成交率 %.0f%%"
          % (n_sell, sell_filled, sell_filled / n_sell * 100 if n_sell else 0))
    if waits:
        waits.sort()
        print("买单等待  中位 %.1fs  最长 %.1fs" % (waits[len(waits) // 2], waits[-1]))

    if trades:
        g = [t["gross"] for t in trades]
        n = [t["net"] for t in trades]
        win = sum(1 for x in n if x > 0)
        eq = 1.0
        for x in n:
            eq *= (1 + x / 100)
        print("\n完整交易 %d 笔" % len(trades))
        print("毛收益均值 %+.4f%%   净收益均值 %+.4f%%" % (sum(g) / len(g), sum(n) / len(n)))
        print("毛利为正 %d/%d   净利为正 %d/%d" % (sum(1 for x in g if x > 0), len(g), win, len(n)))
        print("净值 %.2f（%+.2f%%）" % (10000 * eq, (eq - 1) * 100))
        print("\n明细：")
        for t in trades:
            print("  %s->%s 买 %.3f 卖 %.3f  毛 %+.4f%%  净 %+.4f%%  %.0fs%s"
                  % (cn(t["t0"]), cn(t["t1"]), t["entry"], t["exit"],
                     t["gross"], t["net"], t["secs"], " [强平]" if t.get("forced") else ""))
    else:
        print("\n没有产生完整交易")

    if spread_samples:
        ss = sorted(spread_samples)
        print("\n30秒价差分布  中位 %+.4f%%  P5 %+.4f%%  P95 %+.4f%%"
              % (ss[len(ss) // 2], ss[int(len(ss) * 0.05)], ss[int(len(ss) * 0.95)]))


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else "log/probe_20261106.csv"
    if len(sys.argv) > 2:
        m = sys.argv[2].strip().lower()
        # take / active / market 都表示「按现价成交，吃对手价」；
        # 只有 passive 才是挂买一/卖一等对手。
        # 【修】原来只认 == "active"，传 take 会静默跑成被动挂单，
        #       回测结论和 README 写的命令对不上，白跑一遍还以为验证过了。
        MODE = "passive" if m.startswith("pass") else "active"
    if len(sys.argv) > 3:
        K_ENTRY = float(sys.argv[3])
    segs = load(path)
    print("载入 %s：%d 段连续数据   模式 = %s" % (path, len(segs), MODE))
    for i, s in enumerate(segs):
        backtest(s, str(i + 1))
