"""
秒级采样器：测 A 股黄金 ETF(518880) 相对 COMEX 金价(GC) 的真实滞后

用法：
    python probe_second.py 40        # 采集 40 分钟

产出：
    probe_second.csv    原始采样（每轮一行）
    结束后自动分析：ETF 快照更新粒度 + 金价变动后 ETF 的跟随滞后

要点：
    - 两个源并行请求，Session 复用连接降低延迟
    - 分析一律用【行情时间戳】对齐，不用本地时间，避免把网络延迟算成滞后
    - 只统计 A 股开盘后（9:30 起）的数据
"""
import csv
import datetime
import os
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

try:
    import requests
    _SESS = requests.Session()
except ImportError:
    _SESS = None

ROOT = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(ROOT, "log")
os.makedirs(LOG_DIR, exist_ok=True)
CSV_PATH = os.path.join(LOG_DIR, "probe_%s.csv" % datetime.date.today().strftime("%Y%m%d"))

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://finance.sina.com.cn",
}

GOLD_URL = "https://hq.sinajs.cn/list=hf_GC"
ETF_URL = "https://qt.gtimg.cn/q=sh518880"

rows = []


def _get(url):
    if _SESS is not None:
        return _SESS.get(url, headers=HEADERS, timeout=5).content.decode("gbk", errors="replace")
    return urllib.request.urlopen(
        urllib.request.Request(url, headers=HEADERS), timeout=5
    ).read().decode("gbk", errors="replace")


def fetch_gold():
    """(价格, 行情时间HH:MM:SS, 耗时ms)"""
    t0 = time.perf_counter()
    try:
        txt = _get(GOLD_URL)
        ms = (time.perf_counter() - t0) * 1000
        for line in txt.strip().split("\n"):
            if "hf_GC" not in line:
                continue
            f = line.split('="')[1].rstrip('";').split(",")
            return float(f[0]), f[6], ms
    except Exception:
        pass
    return None, None, (time.perf_counter() - t0) * 1000


def fetch_etf():
    """(价格, 快照时间戳YYYYMMDDHHMMSS, 耗时ms)"""
    t0 = time.perf_counter()
    try:
        txt = _get(ETF_URL)
        ms = (time.perf_counter() - t0) * 1000
        for line in txt.split(";"):
            if '="' not in line:
                continue
            f = line.split('="')[1].rstrip('";').split("~")
            if len(f) < 33:
                continue
            return float(f[3]), f[30], ms
    except Exception:
        pass
    return None, None, (time.perf_counter() - t0) * 1000


def main():
    minutes = float(sys.argv[1]) if len(sys.argv) > 1 else 30.0
    dur = minutes * 60
    print(f"开始采样 {minutes:.0f} 分钟 -> {CSV_PATH}")
    print("并行请求金价 + ETF，目标间隔 0.25s\n")

    pool = ThreadPoolExecutor(max_workers=2)
    t_start = time.time()
    t_flush = t_start
    t_print = t_start

    is_new = (not os.path.exists(CSV_PATH)) or os.path.getsize(CSV_PATH) == 0
    fh = open(CSV_PATH, "a", newline="", encoding="utf-8")
    w = csv.writer(fh)
    if is_new:
        w.writerow(["ts", "gold_p", "gold_t", "etf_p", "etf_snap", "lat_gold", "lat_etf"])
    else:
        print("追加到已有日志，不清空")

    try:
        while time.time() - t_start < dur:
            loop0 = time.perf_counter()
            fg = pool.submit(fetch_gold)
            fe = pool.submit(fetch_etf)
            gp, gt, lg = fg.result()
            ep, es, le = fe.result()
            now = time.time()

            if gp is not None or ep is not None:
                w.writerow([f"{now:.3f}", gp or "", gt or "",
                            ep or "", es or "", f"{lg:.0f}", f"{le:.0f}"])
                fh.flush()          # 每行推到内核，中途随时可读
                rows.append((now, gp, gt, ep, es))

            if now - t_flush > 60:
                os.fsync(fh.fileno())   # 每 60 秒真正落盘一次
                t_flush = now

            if now - t_print > 300:
                print(f"  [{(now - t_start) / 60:.0f}/{minutes:.0f} 分] {len(rows)} 条")
                t_print = now

            spent = time.perf_counter() - loop0
            if spent < 0.25:
                time.sleep(0.25 - spent)
    except KeyboardInterrupt:
        print("\n手动中断")
    finally:
        fh.flush()
        fh.close()
        pool.shutdown(wait=False)

    print(f"\n采样结束：{len(rows)} 条")
    analyze()


def analyze():
    if not rows:
        print("没有数据")
        return

    def gold_sec(gt):
        try:
            h, m, s = gt.split(":")
            return int(h) * 3600 + int(m) * 60 + int(s)
        except Exception:
            return None

    def snap_sec(es):
        if not es or len(es) < 14:
            return None
        try:
            return int(es[8:10]) * 3600 + int(es[10:12]) * 60 + int(es[12:14])
        except Exception:
            return None

    def in_session(sec):
        """A股连续竞价：9:30-11:30, 13:00-15:00"""
        return (34200 <= sec <= 41400) or (46800 <= sec <= 54000)

    data = []
    for ts, gp, gt, ep, es in rows:
        gs = gold_sec(gt) if gt else None
        ss = snap_sec(es)
        if gs is None or ss is None or not in_session(ss):
            continue
        data.append((gs, gp, ss, ep))

    print(f"\n开盘后有效采样 {len(data)} 条")
    if len(data) < 30:
        print("  数据不足")
        return

    print("\n" + "=" * 58)
    print("一、ETF 快照更新粒度（验证是不是 3 秒）")
    print("=" * 58)
    snaps = []
    prev = None
    for gs, gp, ss, ep in data:
        if ss != prev:
            snaps.append(ss)
            prev = ss
    if len(snaps) > 2:
        gaps = [snaps[i] - snaps[i - 1] for i in range(1, len(snaps))]
        gaps = [g for g in gaps if 0 < g < 60]
        if gaps:
            gaps.sort()
            n = len(gaps)
            cnt = {}
            for g in gaps:
                cnt[g] = cnt.get(g, 0) + 1
            top = sorted(cnt.items(), key=lambda x: -x[1])[:5]
            print(f"  快照更新 {len(snaps)} 次")
            print(f"  间隔 中位 {gaps[n // 2]}s | P25 {gaps[n // 4]}s | P75 {gaps[3 * n // 4]}s | 最短 {gaps[0]}s")
            print("  最常见间隔: " + ", ".join(f"{k}s×{v}" for k, v in top))

    print("\n" + "=" * 58)
    print("二、金价变动后 ETF 的跟随（行情时间对齐）")
    print("=" * 58)

    gser = {}
    for gs, gp, ss, ep in data:
        gser[gs] = gp
    gk = sorted(gser)

    moves = []
    for i in range(1, len(gk)):
        pp = gser[gk[i - 1]]
        d = (gser[gk[i]] - pp) / pp * 100
        if abs(d) >= 0.005:
            moves.append((gk[i], d))
    print(f"  金价显著变动(>0.005%) {len(moves)} 次")
    if len(moves) < 10:
        print("  样本不足，延长采样再看")
        return

    eser = {}
    for gs, gp, ss, ep in data:
        eser[ss] = ep
    ek = sorted(eser)

    def etf_at(sec):
        cand = [x for x in ek if x <= sec]
        return eser[cand[-1]] if cand else None

    print("\n  %6s%12s%12s%12s" % ("滞后", "同向比例", "平均跟随", "跟随>50%"))
    print("  " + "-" * 44)
    for lag in [1, 2, 3, 5, 8, 10, 15, 20, 30, 60]:
        same = tot = strong = 0
        acc = 0.0
        for t0, d in moves:
            p0 = etf_at(t0)
            p1 = etf_at(t0 + lag)
            if not p0 or not p1:
                continue
            r = (p1 / p0 - 1) * 100
            tot += 1
            acc += r * (1 if d > 0 else -1)
            if (d > 0 and r > 0) or (d < 0 and r < 0):
                same += 1
            if abs(r) >= abs(d) * 0.5:
                strong += 1
        if tot < 5:
            continue
        print("  %5d秒%11.1f%%%11.4f%%%11.1f%%" % (lag, same / tot * 100, acc / tot, strong / tot * 100))

    # ------------------------------------------------------------
    # 三、大幅快速变动的事件研究（这才是能测出真实滞后的方法）
    # 原理：小幅波动被 ETF 一个价格档位(0.0119%)的噪音盖住，
    #       只有金价短时间大幅变动，才能看清 ETF 花多久追上来。
    # ------------------------------------------------------------
    print("\n" + "=" * 58)
    print("三、大幅变动后的追赶曲线（事件研究法）")
    print("=" * 58)

    def gold_at(sec):
        cand = [x for x in gk if x <= sec]
        return gser[cand[-1]] if cand else None

    for W, TH in [(5, 0.020), (10, 0.030), (20, 0.045)]:
        events = []
        last = -999
        for t in gk:
            if t - last < W:
                continue
            base = gold_at(t - W)
            if not base:
                continue
            chg = (gser[t] / base - 1) * 100
            if abs(chg) >= TH:
                events.append((t, chg))
                last = t

        if len(events) < 5:
            print(f"\n  [{W}秒内变动>{TH}%] 只有 {len(events)} 次事件，样本不足")
            continue

        print(f"\n  [{W}秒内金价变动 ≥{TH}%] 捕获 {len(events)} 次事件")
        print("  %6s%12s%12s%10s" % ("滞后", "ETF追赶%", "ETF变动%", "样本"))
        print("  " + "-" * 42)
        for lag in [3, 6, 9, 12, 15, 21, 30, 45, 60]:
            ratios = []
            rets = []
            for t0, d in events:
                p0 = etf_at(t0)
                p1 = etf_at(t0 + lag)
                if not p0 or not p1:
                    continue
                r = (p1 / p0 - 1) * 100
                # 同向计正
                r_signed = r if d > 0 else -r
                ratios.append(r_signed / abs(d) * 100)
                rets.append(r_signed)
            if len(ratios) < 3:
                continue
            print("  %5d秒%11.1f%%%11.4f%%%10d"
                  % (lag, sum(ratios) / len(ratios),
                     sum(rets) / len(rets), len(ratios)))


if __name__ == "__main__":
    main()
