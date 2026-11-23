#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
多尺度价差回测（17 个交易日 · 5 分钟粒度）
=================================================================
【这份脚本能做什么、不能做什么 —— 先说清楚】

不能做：验证「30 秒窗口 + 6 秒持有」的秒级策略净收益。
        免费公开渠道拿不到历史秒级数据：
          东财 kline klt=1 → 只返回当日
          腾讯 day/query   → 只返回当日
          腾讯 mkline m1   → 已下线（301/502）
          新浪分笔 GetBillList → 返回空
        1 分钟粒度比策略实际粒度粗 60 倍，硬套就是骗自己。

能做：把同一套价差逻辑整体放大，用 17 个交易日回答两个问题——
        1. 「价差偏离后会收敛」这个机制，是不是只在今天运气好？
        2. 把时间尺度拉长，α 的幅度会不会变厚？（决定「往长周期走」值不值）

数据源：
  标的 sh518880 黄金ETF —— 新浪 1/5 分钟 K 线（最多 22 天）
  基准 沪金主连 aum   —— 东财 5 分钟 K 线（最多 17 天）
  1 分钟尺度下 AU0 只给 2 天，样本太薄，所以主口径用 5 分钟。

为什么基准从 COMEX 换成沪金主连：
  518880 本来跟踪的是上海金（RESEARCH 自己测的：跟上海金 σ 0.0335%，
  跟 COMEX 0.855%，差 25 倍）。当初选 COMEX 是因为秒级更新频率，
  不是因为相关性强。放到分钟尺度，沪金主连是连续竞价的真实数据，才是对的选择。

用法：python backtest_minute.py            # 5 分钟主口径
      python backtest_minute.py 15         # 15 分钟（64 天，验证尺度敏感性）
"""
import csv
import json
import os
import sys
import urllib.request
import datetime

TZ = datetime.timezone(datetime.timedelta(hours=8))
H_SINA = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}
H_EM = {"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"}
CACHE = os.path.join("log", "min_cache")

SCALE = 5                    # 分钟粒度
WIN_MIN = 30                 # 价差窗口（分钟）—— 秒级是 30 秒，这里整体放大
HOLD_MIN = (10, 20, 30)      # 持有期（分钟）
COST = 0.0221                # 吃对手价总成本（%），与秒级同一口径


def _cache_path(name):
    os.makedirs(CACHE, exist_ok=True)
    return os.path.join(CACHE, name)


def fetch_etf(scale):
    """新浪 1/N 分钟 K 线（ETF）"""
    fn = _cache_path("etf_%d.json" % scale)
    if os.path.exists(fn):
        with open(fn, encoding="utf-8") as f:
            return json.load(f)
    url = ("https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService."
           "getKLineData?symbol=sh518880&scale=%d&ma=no&datalen=1023" % scale)
    raw = urllib.request.urlopen(
        urllib.request.Request(url, headers=H_SINA), timeout=25
    ).read().decode("utf-8", errors="replace")
    d = json.loads(raw)
    with open(fn, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)
    return d


def fetch_fut(scale):
    """东财沪金主连 1/N 分钟 K 线"""
    fn = _cache_path("fut_%d.json" % scale)
    if os.path.exists(fn):
        with open(fn, encoding="utf-8") as f:
            return json.load(f)
    url = ("https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=113.aum"
           "&fields1=f1,f2,f3,f4,f5&fields2=f51,f52,f53,f54,f55"
           "&klt=%d&fqt=0&end=20500101&lmt=6000" % scale)
    raw = urllib.request.urlopen(
        urllib.request.Request(url, headers=H_EM), timeout=25
    ).read().decode("utf-8")
    d = json.loads(raw)["data"]
    out = []
    for k in d["klines"]:
        f = k.split(",")
        out.append([f[0], float(f[2])])       # 时间, 收盘
    with open(fn, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    return out


def align(etf_raw, fut_raw):
    """按时间戳对齐，只留 A 股连续竞价时段"""
    fmap = {}
    for t, c in fut_raw:
        try:
            dt = datetime.datetime.strptime(t, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
        except ValueError:
            continue
        fmap[dt] = c
    out = []
    for r in etf_raw:
        try:
            dt = datetime.datetime.strptime(r["day"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=TZ)
            p = float(r["close"])
        except (KeyError, ValueError):
            continue
        m = dt.hour * 60 + dt.minute
        if not ((570 <= m < 690) or (780 <= m < 900)):
            continue
        g = fmap.get(dt)
        if g is None:
            continue
        out.append((dt, g, p))
    out.sort(key=lambda x: x[0])
    return out


def check_roll(rows):
    """检查沪金主连有没有换月跳空（主连拼接会在换月日跳一下）"""
    bad = []
    for i in range(1, len(rows)):
        if (rows[i][0] - rows[i - 1][0]).total_seconds() > 60 * 60 * 12:
            continue                     # 隔夜不算
        r = rows[i][1] / rows[i - 1][1] - 1
        if abs(r) > 0.02:
            bad.append((rows[i][0].strftime("%m-%d %H:%M"), r * 100))
    return bad


def analyze(rows, wbar, hbars, tag=None):
    """窗口 wbar 根、持有 hbars 根，算价差 z 与未来 α"""
    recs = []
    hist = []
    for i in range(wbar, len(rows)):
        t, g, p = rows[i]
        t0, g0, p0 = rows[i - wbar]
        # 窗口必须连续（不跨午休 / 不跨日）
        if (t - t0).total_seconds() > WIN_MIN * 60 * 1.35:
            continue
        if p0 <= 0 or g0 <= 0:
            continue
        spread = ((p / p0 - 1) - (g / g0 - 1)) * 100
        hist.append(spread)
        if len(hist) < 40:
            continue
        mu = sum(hist) / len(hist)
        sd = (sum((x - mu) ** 2 for x in hist) / len(hist)) ** 0.5
        if sd <= 1e-9:
            continue
        row = {"z": (spread - mu) / sd, "spread": spread, "t": t, "sd": sd}
        for h in hbars:
            j = i + h
            if j < len(rows) and (rows[j][0] - t).total_seconds() <= h * SCALE * 60 * 1.35:
                row[h] = ((rows[j][2] / p - 1) - (rows[j][1] / g - 1)) * 100
            else:
                row[h] = None
        recs.append(row)
    return recs


BUCKETS = [(-99, -3.0, "z ≤ -3.0σ"), (-3.0, -2.0, "-3.0 ~ -2.0"),
           (-2.0, -1.0, "-2.0 ~ -1.0"), (-1.0, 0.0, "-1.0 ~ 0"),
           (0.0, 1.0, "0 ~ +1.0"), (1.0, 2.0, "+1.0 ~ +2.0"),
           (2.0, 99, "z ≥ +2.0σ")]


def main():
    global SCALE
    if len(sys.argv) > 1:
        SCALE = int(sys.argv[1])
    wbar = max(2, WIN_MIN // SCALE)
    hbars = [max(1, h // SCALE) for h in HOLD_MIN]

    print("=" * 74)
    print("粒度 %d 分钟 · 价差窗口 %d 分钟(%d根) · 持有 %s 分钟"
          % (SCALE, WIN_MIN, wbar, HOLD_MIN))
    print("=" * 74)

    etf = fetch_etf(SCALE)
    fut = fetch_fut(SCALE)
    rows = align(etf, fut)
    if not rows:
        print("对齐失败：ETF %d 根 / 基准 %d 根" % (len(etf), len(fut)))
        return
    days = sorted(set(r[0].strftime("%Y-%m-%d") for r in rows))
    print("ETF %d 根 / 基准 %d 根 → 对齐后 %d 根，覆盖 %d 个交易日：%s ~ %s"
          % (len(etf), len(fut), len(rows), len(days), days[0], days[-1]))

    roll = check_roll(rows)
    if roll:
        print("⚠ 检测到 %d 处大幅跳变（可能是主连换月），前几处：%s"
              % (len(roll), roll[:3]))
    else:
        print("✓ 未检测到主连换月跳空")

    recs = analyze(rows, wbar, hbars)
    if not recs:
        print("样本不足")
        return

    sv = [r["spread"] for r in recs]
    mu = sum(sv) / len(sv)
    sd = (sum((x - mu) ** 2 for x in sv) / len(sv)) ** 0.5
    ss = sorted(sv)
    print("\n一、价差结构   n=%d   σ=%.4f%%   中位 %+.4f%%   P5 %+.4f%%   P95 %+.4f%%"
          % (len(recs), sd, ss[len(ss) // 2], ss[int(len(ss) * .05)], ss[int(len(ss) * .95)]))

    # 逐日 σ，看机制是否跨日稳定
    print("\n二、逐日价差 σ（看是不是只有某一天有效）")
    line = "   "
    for d in days:
        sub = [r["spread"] for r in recs if r["t"].strftime("%Y-%m-%d") == d]
        if len(sub) < 10:
            continue
        m = sum(sub) / len(sub)
        s = (sum((x - m) ** 2 for x in sub) / len(sub)) ** 0.5
        line += " %s:%.3f%%" % (d[5:], s)
        if len(line) > 70:
            print(line)
            line = "   "
    if line.strip():
        print(line)

    # 逐日 α（z<=-2 时），看会不会某天全亏
    print("\n三、z ≤ -2σ 时的未来 α，逐日拆开")
    print("  %-8s %5s" % ("日期", "n") + "".join("%11s" % ("α@%dmin" % h) for h in HOLD_MIN))
    for d in days:
        sub = [r for r in recs if r["t"].strftime("%Y-%m-%d") == d and r["z"] <= -2.0]
        if len(sub) < 2:
            continue
        line = "  %-8s %5d" % (d[5:], len(sub))
        for h in hbars:
            v = [r[h] for r in sub if r[h] is not None]
            line += "%10s" % ("%+.4f%%" % (sum(v) / len(v)) if v else "—")
        print(line)

    print("\n四、全样本 z 分桶 → 未来 α")
    print("  %-13s %6s" % ("z 桶", "n") +
          "".join("%11s" % ("α@%dmin" % h) for h in HOLD_MIN) + "%11s" % "最优净")
    print("  " + "-" * (21 + 11 * (len(HOLD_MIN) + 1)))
    for lo, hi, name in BUCKETS:
        sub = [r for r in recs if lo < r["z"] <= hi]
        if not sub:
            continue
        line = "  %-13s %6d" % (name, len(sub))
        best = None
        for h in hbars:
            v = [r[h] for r in sub if r[h] is not None]
            m = sum(v) / len(v) if v else None
            line += "%10s" % ("%+.4f%%" % m if m is not None else "—")
            if m is not None and (best is None or m > best):
                best = m
        line += "%10s" % ("%+.4f%%" % (best - COST) if best is not None else "—")
        print(line)

    # ---- 五、均值回归强度（用全样本，统计上比 z 分桶稳）----
    print("\n五、价差均值回归（全样本，不依赖极端值）")
    xs, ys = [], []
    for i in range(1, len(recs)):
        # 只连同一段（不跨午休/跨日）
        if (recs[i]["t"] - recs[i - 1]["t"]).total_seconds() > SCALE * 60 * 1.35:
            continue
        xs.append(recs[i - 1]["spread"])
        ys.append(recs[i]["spread"])
    if len(xs) > 30:
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        cov = sum((xs[i] - mx) * (ys[i] - my) for i in range(len(xs))) / len(xs)
        var = sum((x - mx) ** 2 for x in xs) / len(xs)
        phi = cov / var if var > 0 else 0
        import math
        half = (-math.log(2) / math.log(abs(phi))) if 0 < abs(phi) < 1 else None
        print("  AR(1) 自回归系数 φ = %.4f   (n=%d)" % (phi, len(xs)))
        if half:
            print("  均值回归半衰期   = %.1f 根 ≈ %.0f 分钟" % (half, half * SCALE))
        else:
            print("  均值回归半衰期   = 无法估计（φ 太接近 1 或为负）")
        print("  判读：φ 越接近 1 越说明价差几乎不回归；半衰期短于持有期才有套利空间。")

    print("\n  成本口径 %.4f%%（佣金 0.010 + 买卖价差 0.0121，与秒级同一口径）" % COST)
    print("  注意：这是 %d 分钟粒度的结果，不能直接外推到 6 秒持有的秒级策略。"
          % SCALE)


if __name__ == "__main__":
    main()
