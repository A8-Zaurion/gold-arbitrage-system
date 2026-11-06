"""
上海金采样器：518880 跟踪的是上海金 Au99.99，不是 COMEX
同时采三个价，测 ETF 到底跟谁、跟得多快

用法：python probe_sge.py 70
产出：log/sge_YYYYMMDD.csv
"""
import csv
import datetime
import os
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(ROOT, "log")
os.makedirs(LOG_DIR, exist_ok=True)
CSV_PATH = os.path.join(LOG_DIR, "sge_%s.csv" % datetime.date.today().strftime("%Y%m%d"))

H = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://finance.sina.com.cn",
}

URL_SINA = "https://hq.sinajs.cn/list=SGE_AU9999,hf_GC"
URL_ETF = "https://qt.gtimg.cn/q=sh518880"


def _get(url):
    return urllib.request.urlopen(
        urllib.request.Request(url, headers=H), timeout=5
    ).read().decode("gbk", errors="replace")


def fetch_sina():
    """返回 (上海金价, 上海金时间, COMEX价, COMEX时间, 耗时)"""
    t0 = time.perf_counter()
    sge_p = sge_t = gc_p = gc_t = None
    try:
        txt = _get(URL_SINA)
        for line in txt.strip().split("\n"):
            if not line.strip():
                continue
            if "SGE_AU9999" in line:
                f = line.split('="')[1].rstrip('";').split(",")
                if len(f) >= 17:
                    sge_p = float(f[3])          # 现价
                    sge_t = f[16]                # "2026-11-06 10:19:28"
                    sge_t = sge_t[11:]           # -> "10:19:28"
            elif "hf_GC" in line:
                f = line.split('="')[1].rstrip('";').split(",")
                if len(f) > 6:
                    gc_p = float(f[0])
                    gc_t = f[6]
    except Exception:
        pass
    return sge_p, sge_t, gc_p, gc_t, (time.perf_counter() - t0) * 1000


def fetch_etf():
    """返回 (ETF价, 快照时间戳, 耗时)"""
    t0 = time.perf_counter()
    try:
        txt = _get(URL_ETF)
        for line in txt.split(";"):
            if '="' not in line:
                continue
            f = line.split('="')[1].rstrip('";').split("~")
            if len(f) < 33:
                continue
            return float(f[3]), f[30], (time.perf_counter() - t0) * 1000
    except Exception:
        pass
    return None, None, (time.perf_counter() - t0) * 1000


def main():
    minutes = float(sys.argv[1]) if len(sys.argv) > 1 else 60.0
    dur = minutes * 60
    print(f"三源采样 {minutes:.0f} 分钟 -> {CSV_PATH}")
    print("上海金 Au99.99 + 518880 ETF + COMEX 对照\n")

    pool = ThreadPoolExecutor(max_workers=2)
    t_start = time.time()
    rows = []

    is_new = (not os.path.exists(CSV_PATH)) or os.path.getsize(CSV_PATH) == 0
    fh = open(CSV_PATH, "a", newline="", encoding="utf-8")
    w = csv.writer(fh)
    if is_new:
        w.writerow(["ts", "sge_p", "sge_t", "etf_p", "etf_snap",
                    "gc_p", "gc_t", "lat_sina", "lat_etf"])
        print("新建日志")
    else:
        print("追加到已有日志")

    t_last, t_print = t_start, t_start
    try:
        while time.time() - t_start < dur:
            loop0 = time.perf_counter()
            f1 = pool.submit(fetch_sina)
            f2 = pool.submit(fetch_etf)
            sp, st, gp, gt, l1 = f1.result()
            ep, es, l2 = f2.result()
            now = time.time()

            if sp or ep or gp:
                w.writerow([f"{now:.3f}", sp or "", st or "", ep or "", es or "",
                            gp or "", gt or "", f"{l1:.0f}", f"{l2:.0f}"])
                fh.flush()
                rows.append((now, sp, st, ep, es, gp, gt))

            if now - t_last > 60:
                os.fsync(fh.fileno())
                t_last = now
            if now - t_print > 300:
                print(f"  [{(now - t_start) / 60:.0f}/{minutes:.0f} 分] {len(rows)} 条")
                t_print = now

            spent = time.perf_counter() - loop0
            if spent < 0.25:
                time.sleep(0.25 - spent)
    except KeyboardInterrupt:
        print("\n中断")
    finally:
        fh.flush()
        fh.close()
        pool.shutdown(wait=False)

    print(f"\n结束，{len(rows)} 条")
    analyze(rows)


def analyze(rows):
    if not rows:
        return

    def sec(t):
        if not t or len(t) < 6:
            return None
        try:
            p = t.replace(":", "")
            if len(p) >= 6:
                p = p[-6:]
            return int(p[:2]) * 3600 + int(p[2:4]) * 60 + int(p[4:6])
        except Exception:
            return None

    def in_session(s):
        return (34200 <= s <= 41400) or (46800 <= s <= 54000)

    data = []
    for ts, sp, st, ep, es, gp, gt in rows:
        ss = sec(st)
        e2 = sec(es[8:]) if es and len(es) >= 14 else None
        g2 = sec(gt)
        if ss is None or e2 is None or not in_session(e2):
            continue
        data.append((ss, sp, e2, ep, g2, gp))

    print(f"\n交易时段 {len(data)} 条")
    if len(data) < 50:
        print("数据不足")
        return

    sge = {}
    etfs = {}
    gcs = {}
    for ss, sp, e2, ep, g2, gp in data:
        if sp: sge[ss] = sp
        if ep: etfs[e2] = ep
        if gp and g2: gcs[g2] = gp

    def at(ser, sec_):
        cand = [x for x in ser if x <= sec_]
        return ser[cand[-1]] if cand else None

    gk = sorted(sge)
    ek = sorted(etfs)
    ck = sorted(gcs)

    print("\n" + "=" * 62)
    print("一、ETF 到底跟谁？（同向率 + β 回归）")
    print("=" * 62)
    print("%-10s%6s%9s%9s%9s%8s" % ("基准", "事件", "同向率", "β", "R²", "样本"))
    print("-" * 54)

    for label, gser, gkeys, th in [("上海金", sge, gk, 0.02), ("COMEX", gcs, ck, 0.02)]:
        events = []
        last = -999
        for t in gkeys:
            if t - last < 5:
                continue
            b = at(gser, t - 5)
            if not b:
                continue
            d = (gser[t] / b - 1) * 100
            if abs(d) >= th:
                events.append((t, d))
                last = t
        if len(events) < 5:
            print("%-10s 事件不足(%d)" % (label, len(events)))
            continue

        for lag in [3, 6, 9, 15]:
            xs, ys = [], []
            for t0, d in events:
                p0 = at(etfs, t0)
                p1 = at(etfs, t0 + lag)
                if not p0 or not p1:
                    continue
                xs.append(d)
                ys.append((p1 / p0 - 1) * 100)
            n = len(xs)
            if n < 5:
                continue
            same = sum(1 for i in range(n) if (xs[i] > 0) == (ys[i] > 0))
            mx = sum(xs) / n
            my = sum(ys) / n
            cov = sum((xs[i] - mx) * (ys[i] - my) for i in range(n)) / n
            vx = sum((x - mx) ** 2 for x in xs) / n
            vy = sum((y - my) ** 2 for y in ys) / n
            beta = cov / vx if vx else 0
            r2 = (cov * cov) / (vx * vy) if vx and vy else 0
            print("%-8s%2ds%6d%8.1f%%%+9.3f%9.3f%8d"
                  % (label if lag == 3 else "", lag, n, same / n * 100, beta, r2, n))
        print()

    print("=" * 62)
    print("二、ETF 相对上海金的偏离（真正该看的指标）")
    print("=" * 62)
    ratios = []
    for ss, sp, e2, ep, g2, gp in data:
        if sp and sp > 0 and ep:
            ratios.append(ep / sp)
    if len(ratios) > 20:
        mu = sum(ratios) / len(ratios)
        sd = (sum((x - mu) ** 2 for x in ratios) / len(ratios)) ** 0.5
        print(f"  比率(ETF价/上海金价) 均值 {mu:.8f}  标准差 {sd:.8f} ({sd / mu * 100:.4f}%)")
        print(f"  当前 {ratios[-1]:.8f}  z={(ratios[-1] - mu) / sd:+.2f}")


if __name__ == "__main__":
    main()
