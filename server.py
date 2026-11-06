# -*- coding: utf-8 -*-
"""
美股盘前盘后看板 - 本地服务
=================================
后台线程定时抓取新浪行情, 前端通过 /api/quotes 每秒拉取。
浏览器打开 http://127.0.0.1:8899/ 即可。

数据抓取逻辑复用同目录 monitor.py, 避免两套代码不同步。
"""

import datetime
import json
import os
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from zoneinfo import ZoneInfo

# ================================================================
# 行情抓取（原 monitor.py 的必要部分，已合并进来）
# ================================================================
NY = ZoneInfo("America/New_York")
CN = ZoneInfo("Asia/Shanghai")

API = "https://hq.sinajs.cn/list="
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://finance.sina.com.cn",
}


def session_of(dt_ny):
    """判断当前美东时段"""
    if dt_ny.weekday() >= 5:
        return "休市(周末)", False
    m = dt_ny.hour * 60 + dt_ny.minute
    if 240 <= m < 570:        # 04:00-09:30
        return "盘前", True
    if 570 <= m < 960:        # 09:30-16:00
        return "盘中", True
    if 960 <= m < 1200:       # 16:00-20:00
        return "盘后", True
    if m >= 1200 or m < 240:  # 20:00-04:00
        return "隔夜(无数据)", False
    return "休市", False


def parse_et(s, year):
    """解析 'Nov 04 06:20AM EST' -> 带纽约时区的 datetime"""
    if not s or not s.strip():
        return None
    core = s.strip().rsplit(" ", 1)[0]
    try:
        dt = datetime.datetime.strptime(f"{year} {core}", "%Y %b %d %I:%M%p")
        return dt.replace(tzinfo=NY)
    except Exception:
        return None


def load_watchlist(path):
    """解析股票池, 支持 [分组]; 分组名以「期货」「指数」开头决定接口类型"""
    if not os.path.exists(path):
        return []
    out, group, seen = [], "其他", set()
    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            if line.startswith("[") and line.endswith("]"):
                group = line[1:-1].strip()
                continue
            code = line.upper()
            if code in seen:
                continue
            seen.add(code)
            if group.startswith("期货"):
                kind = "future"
            elif group.startswith("指数"):
                kind = "index"
            else:
                kind = "stock"
            out.append({"group": group, "code": code, "kind": kind})
    return out


def _parse_gb(text):
    """解析 gb_ 前缀(个股/ETF/指数)"""
    out = {}
    for line in text.strip().split("\n"):
        if '="' not in line:
            continue
        code = line.split('="')[0].split("_")[-1].lstrip("$").upper()
        body = line.split('="')[1].rstrip('";')
        f = body.split(",")
        if len(f) < 27:
            continue
        try:
            out[code] = {
                "name": f[0],
                "last": float(f[1] or 0),
                "chg_pct": float(f[2] or 0),
                "open": float(f[5] or 0),
                "high": float(f[6] or 0),
                "low": float(f[7] or 0),
                "volume": float(f[10] or 0),
                "prev_close": float(f[26] or 0),
                "ext_price": float(f[21] or 0),
                "ext_chg_pct": float(f[22] or 0),
                "ext_chg": float(f[23] or 0),
                "ext_time": f[24],
                "close_time": f[25],
            }
        except (ValueError, IndexError):
            continue
    return out


def _parse_hf(text):
    """解析 hf_ 前缀(外盘期货)"""
    out = {}
    for line in text.strip().split("\n"):
        if '="' not in line:
            continue
        code = line.split('="')[0].split("_")[-1].upper()
        f = line.split('="')[1].rstrip('";').split(",")
        if len(f) < 14:
            continue
        try:
            last = float(f[0] or 0)
            prev = float(f[7] or 0)
            out[code] = {
                "name": (f[13] or code).strip(),
                "last": last,
                "prev_close": prev,
                "chg_pct": round((last - prev) / prev * 100, 3) if prev else 0.0,
                "open": float(f[8] or 0),
                "high": float(f[4] or 0),
                "low": float(f[5] or 0),
                "volume": 0.0,
                "time_cn": f[6],
                "date": f[12],
                "ext_price": 0.0, "ext_chg_pct": 0.0, "ext_chg": 0.0,
                "ext_time": "", "close_time": "",
            }
        except (ValueError, IndexError):
            continue
    return out


def fetch_multi(items, batch=60):
    """批量抓取, 自动区分个股/指数/期货, 返回 {code: dict}"""
    gb_codes = [it["code"] for it in items if it["kind"] != "future"]
    hf_codes = [it["code"] for it in items if it["kind"] == "future"]

    out = {}
    for i in range(0, len(gb_codes), batch):
        chunk = gb_codes[i:i + batch]
        params = ["gb_" + c.lower() for c in chunk]
        try:
            req = urllib.request.Request(API + ",".join(params), headers=HEADERS)
            txt = urllib.request.urlopen(req, timeout=15).read().decode("gbk", errors="replace")
            out.update(_parse_gb(txt))
        except Exception:
            pass

    for i in range(0, len(hf_codes), 30):
        chunk = hf_codes[i:i + 30]
        try:
            req = urllib.request.Request(
                API + ",".join("hf_" + c for c in chunk), headers=HEADERS)
            txt = urllib.request.urlopen(req, timeout=15).read().decode("gbk", errors="replace")
            out.update(_parse_hf(txt))
        except Exception:
            pass

    meta = {it["code"].lstrip("$"): it for it in items}
    for code, d in out.items():
        m = meta.get(code)
        if m:
            d["group"] = m["group"]
            d["kind"] = m["kind"]
    return out


PORT = 8899
_hits = {"gold": 0, "chart": 0, "account": 0, "quotes": 0}
POLL_INTERVAL = 0.8          # 后端抓取间隔(秒)
WATCHLIST_RELOAD = 10.0      # 股票池文件重载检查间隔(秒)

# 打包成 exe 后: index.html 内嵌在 _MEIPASS, watchlist/log 放在 exe 旁边方便用户改
if getattr(sys, "frozen", False):
    RES_DIR = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    ROOT = os.path.dirname(sys.executable)
else:
    RES_DIR = ROOT = os.path.dirname(os.path.abspath(__file__))

INDEX_HTML = os.path.join(RES_DIR, "index.html")
LOG_FILE = os.path.join(ROOT, "server.log")

_state = {
    "data": {},
    "ts": 0.0,
    "err": None,
    "items": [],
    "polls": 0,
    "fails": 0,
}
_lock = threading.Lock()
_running = True


def log(msg):
    line = f"[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n"
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass


def poller():
    """后台抓取线程"""
    wl_path = os.path.join(ROOT, "watchlist.txt")
    items = load_watchlist(wl_path)
    last_reload = time.time()

    while _running:
        # 周期性检查股票池是否被修改
        if time.time() - last_reload > WATCHLIST_RELOAD:
            last_reload = time.time()
            try:
                if os.path.getmtime(wl_path) >= last_reload - WATCHLIST_RELOAD:
                    new = load_watchlist(wl_path)
                    if new and new != items:
                        items = new
                        log(f"股票池已更新: {len(items)} 项")
            except Exception:
                pass

        if not items:
            time.sleep(2)
            continue

        try:
            data = fetch_multi(items)
            with _lock:
                _state["data"] = data
                _state["ts"] = time.time()
                _state["err"] = None
                _state["items"] = items
                _state["polls"] += 1
        except Exception as e:
            with _lock:
                _state["err"] = f"{type(e).__name__}: {e}"
                _state["fails"] += 1
            log(f"抓取失败: {_state['err']}")

        time.sleep(POLL_INTERVAL)


def build_payload():
    """组装给前端的 JSON"""
    now_ny = datetime.datetime.now(NY)
    now_cn = datetime.datetime.now(CN)
    session, alive = session_of(now_ny)

    with _lock:
        data = dict(_state["data"])
        items = list(_state["items"])
        ts = _state["ts"]
        err = _state["err"]

    rows = []
    for it in items:
        code = it["code"].lstrip("$")
        d = data.get(code)
        if not d:
            continue

        kind = it["kind"]

        if kind == "future":
            # 外盘期货: 字段本身就是实时连续报价, 无盘前/盘后之分
            # 注意 time_cn 是北京时间, 与美东时间不同, 前端需区分标注
            price, pct, base = d["last"], d["chg_pct"], d["prev_close"]
            stamp, lag, stale, ext = "北京 " + (d.get("time_cn") or ""), "实时", False, False

        elif kind == "index":
            # 指数不参与盘前交易。换日后新浪会把 f[2] 涨跌幅和 f[26] 基准
            # 都重置成当前价, 此时没有参考意义, 传 None 让前端显示 "—"
            price = d["last"]
            try:
                ok_ref = abs(float(d.get("prev_close") or 0) - price) > 0.001
            except (TypeError, ValueError):
                ok_ref = False
            if d.get("chg_pct") and ok_ref:
                pct, base = d["chg_pct"], d["prev_close"]
            else:
                pct, base = None, None
            # 盘前说"无盘前"，盘后/夜盘说"已收盘"，别一律写"无盘前"
            stamp = "无盘前" if session == "盘前" else "已收盘"
            lag, stale, ext = "—", False, False

        else:
            use_ext = d["ext_price"] > 0 and d["ext_time"] != d["close_time"]
            if use_ext:
                price, pct, base = d["ext_price"], d["ext_chg_pct"], d["last"]
            else:
                price, pct, base = d["last"], d["chg_pct"], d["prev_close"]

            et_dt = parse_et(d["ext_time"], now_ny.year)
            if session == "盘中":
                # 盘中是连续撮合, 直接算新鲜, 不用看盘前/盘后的成交时间戳
                lag, stale = "✓", False
            elif et_dt is None:
                lag, stale = "—", False
            else:
                lag_min = int((now_ny - et_dt).total_seconds() // 60)
                if lag_min <= 0:
                    lag, stale = "✓", False
                else:
                    lag, stale = f"{lag_min}m", lag_min > 2

            stamp, ext = d["ext_time"], use_ext

        rows.append({
            "s": code,
            "n": d["name"],
            "p": round(price, 4),
            "pc": round(pct, 3) if pct is not None else None,
            "b": round(base, 4) if base is not None else 0.0,
            "t": stamp,
            "lag": lag,
            "stale": stale,
            "ext": ext,
            "g": it["group"],
            "k": kind,
        })

    # 顶部「纳指」卡片: 优先用 NQ 期货(全天候交易, 夜盘也在动),
    # 拿不到期货才退回 IXIC 指数(夜盘/盘前是静止的昨收值)
    nasdaq = None
    fut = data.get("NQ")
    idx = data.get("IXIC")
    if fut and fut.get("last"):
        nasdaq = {
            "p": round(fut["last"], 2),
            "pc": round(fut["chg_pct"], 2),
            "src": "纳指期货",
            "live": True,
            "t": fut.get("time_cn", ""),
        }
    elif idx and idx.get("last"):
        nasdaq = {
            "p": round(idx["last"], 2),
            "pc": round(idx["chg_pct"], 2),
            "src": "纳指指数",
            "live": False,
            "t": "",
        }

    return {
        "ny": now_ny.strftime("%H:%M:%S"),
        "ny_zone": now_ny.strftime("%Z"),
        "bj": now_cn.strftime("%H:%M:%S"),
        "session": session,
        "alive": alive,
        "age": round(time.time() - ts, 1) if ts else -1,
        "err": err,
        "rows": rows,
        "stale_count": sum(1 for r in rows if r["stale"]),
        "nasdaq": nasdaq,
    }


# ---------------------------------------------------------------- 分时数据
# 期货走新浪 GlobalFuturesService(北京 07:00 起, 覆盖整个 CME 交易日)
# 个股/ETF 走腾讯 usMinute
_MINLINE_CACHE = {}
_MINLINE_TTL = 20.0
FUTURES = {"NQ", "ES", "YM", "CL", "GC", "SI", "HG"}


def _strip_wrapper(text):
    """去掉 jsonp 外壳 / 新浪的 /*<script>*/ 前缀 / var x= 赋值, 取出纯 JSON"""
    t = text.strip()
    if t.startswith("/*"):
        k = t.find("*/")
        if k != -1:
            t = t[k + 2:].strip()
    eq = t.find("=")
    if eq != -1:
        t = t[eq + 1:].strip()
    t = t.rstrip().rstrip(";").strip()
    if t.startswith("("):
        t = t[1:]
    if t.endswith(")"):
        t = t[:-1]
    return t.strip()


def fetch_minline(sym):
    """当日分时走势, 结果缓存 20 秒(分时数据本身 1 分钟才更新一次)"""
    sym = sym.upper()
    now = time.time()
    hit = _MINLINE_CACHE.get(sym)
    if hit and now - hit[0] < _MINLINE_TTL:
        return hit[1]

    if sym in FUTURES:
        url = ("https://stock2.finance.sina.com.cn/futures/api/jsonp.php/"
               f"var%20_N=/GlobalFuturesService.getGlobalFuturesMinLine?symbol={sym}")
        raw = urllib.request.urlopen(
            urllib.request.Request(url, headers=HEADERS), timeout=15
        ).read().decode("utf-8", errors="replace")
        obj = json.loads(_strip_wrapper(raw))
        ml = obj.get("minLine_1d") or []
        if not ml:
            raise ValueError("分时返回为空")

        # 第 1 条是完整行: [日期, 昨结, 交易所, "", "07:00", 价格, ... , 均价, ...]
        # 后续是简行:     ["07:01", 价格, "0", "0", 均价, ...]
        # 这个「均价」是累计成交均价(类似 VWAP), 期货日内最有用的那条线
        prev = float(ml[0][1])
        pts, avgs = [], []
        for i, row in enumerate(ml):
            if i == 0:
                t, p, a = row[4], row[5], row[8]
            else:
                t, p, a = row[0], row[1], row[4]
            try:
                pts.append([t, round(float(p), 3)])
                avgs.append(round(float(a), 3))
            except (TypeError, ValueError, IndexError):
                continue
        out = {"sym": sym, "kind": "future", "prev": round(prev, 3),
               "pts": pts, "avg": avgs}

    elif sym.startswith("SH") or sym.startswith("SZ"):
        # A股/ETF: 腾讯分时, 字段为 "HHMM 价格 累计量 累计额", 可用量额算真实 VWAP
        code = sym.lower()
        url = f"https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={code}"
        raw = urllib.request.urlopen(
            urllib.request.Request(url, headers=HEADERS), timeout=15
        ).read().decode("utf-8", errors="replace")
        obj = json.loads(_strip_wrapper(raw))
        node = ((obj.get("data") or {}).get(code) or {}).get("data") or {}
        rows = node.get("data") or []
        if not rows:
            raise ValueError("A股分时返回为空")
        # 开盘前腾讯会返回「上一个交易日」的分时, 必须拦掉, 否则基准价会对不上
        today = datetime.datetime.now(CN).strftime("%Y%m%d")
        if node.get("date") and node["date"] != today:
            raise ValueError(f"今日尚无分时（返回的是 {node['date']}）")

        pts, avgs = [], []
        for r in rows:
            parts = str(r).split()
            if len(parts) < 2:
                continue
            hhmm = parts[0]
            if len(hhmm) != 4:
                continue
            t = f"{hhmm[:2]}:{hhmm[2:]}"
            try:
                p_ = round(float(parts[1]), 3)
            except ValueError:
                continue
            if not ("09:30" <= t <= "11:30" or "13:00" <= t <= "15:00"):
                continue
            pts.append([t, p_])
            # VWAP = 累计成交额 / 累计成交量
            try:
                vol = float(parts[2]); amt = float(parts[3])
                avgs.append(round(amt / vol, 3) if vol > 0 else p_)
            except (ValueError, IndexError):
                avgs.append(p_)

        prev = 0.0
        for k in ("preclose", "pre_close", "yclose"):
            if node.get(k):
                try:
                    prev = float(node[k]); break
                except (TypeError, ValueError):
                    pass
        if not prev:
            try:
                q = _fetch_cn(code)
                prev = q["prev"] if q else 0.0
            except Exception:
                prev = 0.0
        out = {"sym": sym, "kind": "stock", "prev": round(prev, 3),
               "pts": pts, "avg": avgs}

    else:
        url = ("https://web.ifzq.gtimg.cn/appstock/app/usMinute/query"
               f"?_var=min_data_us{sym}&code=us{sym}")
        raw = urllib.request.urlopen(
            urllib.request.Request(url, headers=HEADERS), timeout=15
        ).read().decode("utf-8", errors="replace")
        obj = json.loads(_strip_wrapper(raw))
        node = ((obj.get("data") or {}).get(f"us{sym}") or {}).get("data") or {}
        rows = node.get("data") or []
        if not rows:
            raise ValueError("分时返回为空")

        prev = 0.0
        for k in ("preclose", "pre_close", "yclose"):
            if node.get(k):
                try:
                    prev = float(node[k])
                    break
                except (TypeError, ValueError):
                    pass

        pts = []
        for r in rows:
            parts = str(r).split()
            if len(parts) < 2:
                continue
            hhmm = parts[0]
            if len(hhmm) != 4:
                continue
            try:
                pts.append([f"{hhmm[:2]}:{hhmm[2:]}", round(float(parts[1]), 3)])
            except ValueError:
                continue
        out = {"sym": sym, "kind": "stock", "prev": round(prev, 3),
               "pts": pts, "avg": []}

    _MINLINE_CACHE[sym] = (now, out)
    return out


# ---------------------------------------------------------------- 黄金套利监控
def _fetch_cn(code):
    """A股实时行情（腾讯格式），返回 {name,p,prev,pc,t}"""
    url = "https://qt.gtimg.cn/q=" + code
    txt = urllib.request.urlopen(
        urllib.request.Request(url, headers=HEADERS), timeout=8
    ).read().decode("gbk", errors="replace")
    for line in txt.split(";"):
        if '="' not in line:
            continue
        f = line.split('="')[1].rstrip('";').split("~")
        if len(f) < 33:
            continue
        try:
            t = f[30] if len(f) > 30 else ""
            if len(t) == 14:          # 20261105161447 -> 16:14:47
                t = f"{t[8:10]}:{t[10:12]}:{t[12:14]}"
            return {
                "name": f[1],
                "p": float(f[3]),
                "prev": float(f[4]),
                "pc": float(f[32]) if f[32] else 0.0,
                "t": t,
                # 盘口五档（买1价/量 在 9/10，卖1价/量 在 19/20）
                "bid": float(f[9]) if f[9] else 0.0,
                "bid_vol": float(f[10]) if f[10] else 0.0,
                "ask": float(f[19]) if f[19] else 0.0,
                "ask_vol": float(f[20]) if f[20] else 0.0,
            }
        except (ValueError, IndexError):
            return None
    return None


def _cn_trading(now_cn):
    """A股连续竞价时段: 周一~五 9:30-11:30, 13:00-15:00"""
    if now_cn.weekday() >= 5:
        return False
    m = now_cn.hour * 60 + now_cn.minute
    return (570 <= m < 690) or (780 <= m < 900)


def build_gold():
    """金价 + 黄金ETF + 正常比率, 供前端算偏离"""
    now_cn = datetime.datetime.now(CN)
    out = {
        "bj": now_cn.strftime("%H:%M:%S"),
        "trading": _cn_trading(now_cn),
        "gold": None,
        "etf": None,
    }

    # COMEX 国际金价（唯一基准）
    try:
        req = urllib.request.Request(API + "hf_GC", headers=HEADERS)
        txt = urllib.request.urlopen(req, timeout=8).read().decode("gbk", errors="replace")
        d = _parse_hf(txt).get("GC")
        if d:
            out["gold"] = {"p": round(d["last"], 2), "pc": d["chg_pct"],
                           "t": d.get("time_cn", "")}
            out["pool"] = "COMEX 黄金"
    except Exception:
        pass

    # 518880 黄金ETF
    try:
        d = _fetch_cn("sh518880")
        if d:
            out["etf"] = {"p": round(d["p"], 3), "pc": round(d["pc"], 3),
                          "t": d.get("t", "")}
    except Exception:
        pass

    # 比率 = ETF 价 / 金价（日内汇率和升贴水视为常数）
    if out["gold"] and out["etf"] and out["gold"]["p"] > 0:
        out["ratio"] = round(out["etf"]["p"] / out["gold"]["p"], 8)
    return out


# ---------------------------------------------------------------- 模拟账本
ACCOUNT_FILE = os.path.join(ROOT, "account.json")
_acc_lock = threading.Lock()
FEE = 0.0002          # 单边成本：佣金万二（含滑点估算）


def _load_account():
    if os.path.exists(ACCOUNT_FILE):
        try:
            with open(ACCOUNT_FILE, "r", encoding="utf-8") as f:
                a = json.load(f)
                a.setdefault("init", 10000.0)
                a.setdefault("cash", 10000.0)
                a.setdefault("shares", 0)
                a.setdefault("trades", [])
                return a
        except Exception:
            pass
    return {"init": 10000.0, "cash": 10000.0, "shares": 0, "trades": []}


def _save_account(a):
    try:
        with open(ACCOUNT_FILE, "w", encoding="utf-8") as f:
            json.dump(a, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def account_snapshot():
    """账本快照（不含实时市值，前端用 gold 里的 ETF 价自己算）"""
    with _acc_lock:
        a = _load_account()

    # 统计已平仓交易的两种钱：偏离(alpha) / 趋势(beta)
    closed = [t["pair"] for t in a["trades"] if t.get("pair")]
    stat = {"n": len(closed), "dev": 0.0, "trend": 0.0, "fee": 0.0,
            "hold": 0.0, "win": 0}
    for c in closed:
        stat["dev"] += c["devPct"]
        stat["trend"] += c["trendPct"]
        stat["fee"] += c["feePct"]
        stat["hold"] += c["holdMin"]
        if c["devPct"] + c["trendPct"] - c["feePct"] > 0:
            stat["win"] += 1
    if closed:
        for k in ("dev", "trend", "fee", "hold"):
            stat[k] = round(stat[k] / len(closed), 4)
        stat["win"] = round(stat["win"] / len(closed) * 100, 1)

    return {
        "init": a["init"],
        "cash": round(a["cash"], 2),
        "shares": a["shares"],
        "trades": a["trades"][:20],
        "fee": FEE,
        "stat": stat,
    }


def do_trade(action, price, dev=None, gold=None):
    """action: buy / sell / reset；price=ETF价, gold=当前金价, dev=偏离度%"""
    with _acc_lock:
        a = _load_account()

        if action == "reset":
            a = {"init": 10000.0, "cash": 10000.0, "shares": 0, "trades": []}
            _save_account(a)
            return {"ok": True, "msg": "已重置为 10000"}

        if not price or price <= 0:
            return {"ok": False, "msg": "没有有效价格"}

        now = datetime.datetime.now(CN).strftime("%H:%M:%S")

        if action == "buy":
            if a["shares"] > 0:
                return {"ok": False, "msg": "已有持仓，先卖出"}
            lots = int(a["cash"] / (price * (1 + FEE)) / 100)
            sh = lots * 100
            if sh <= 0:
                return {"ok": False, "msg": "资金不足，买不了 1 手"}
            cost = sh * price * (1 + FEE)
            a["cash"] = round(a["cash"] - cost, 2)
            a["shares"] += sh
            a["trades"].insert(0, {"t": now, "act": "buy", "p": round(price, 3),
                                   "sh": sh, "amt": round(cost, 2), "gold": gold,
                                   "dev": round(dev, 3) if dev is not None else None})
            _save_account(a)
            return {"ok": True, "msg": f"买入 {sh} 份 @ {price:.3f}"}

        if action == "sell":
            if a["shares"] <= 0:
                return {"ok": False, "msg": "没有持仓"}
            sh = a["shares"]
            gain = sh * price * (1 - FEE)
            a["cash"] = round(a["cash"] + gain, 2)
            a["shares"] = 0
            # 配对最近一笔未平仓买入，把收益拆成「趋势钱 + 偏离钱」
            pair = None
            for prev in a["trades"]:
                if prev.get("act") == "buy" and not prev.get("closed"):
                    bp, bg = prev.get("p"), prev.get("gold")
                    if bp and bp > 0:
                        total_pct = (price / bp - 1) * 100
                        trend_pct = ((gold / bg - 1) * 100) if (gold and bg) else 0.0
                        fee_pct = FEE * 2 * 100
                        try:
                            t0 = datetime.datetime.strptime(prev["t"], "%H:%M:%S")
                            t1 = datetime.datetime.strptime(now, "%H:%M:%S")
                            hold = round((t1 - t0).total_seconds() / 60, 1)
                        except Exception:
                            hold = 0.0
                        pair = {
                            "buyT": prev["t"], "buyP": bp, "buyG": bg,
                            "sellT": now, "sellP": round(price, 3), "sellG": gold,
                            "holdMin": hold,
                            "totalPct": round(total_pct, 4),
                            "trendPct": round(trend_pct, 4),
                            "feePct": round(fee_pct, 4),
                            # 三者严格可加: 净收益 = 趋势钱 + 偏离钱 - 手续费
                            # 偏离钱 = 总收益 - 趋势钱（相对金价的超额，未扣费）
                            "devPct": round(total_pct - trend_pct, 4),
                            "netPct": round(total_pct - fee_pct, 4),
                            "buyDev": prev.get("dev"),
                            "sellDev": round(dev, 3) if dev is not None else None,
                        }
                        prev["closed"] = True
                    break

            a["trades"].insert(0, {"t": now, "act": "sell", "p": round(price, 3),
                                   "sh": sh, "amt": round(gain, 2), "gold": gold,
                                   "dev": round(dev, 3) if dev is not None else None,
                                   "pair": pair})
            _save_account(a)
            if pair:
                return {"ok": True, "msg": f"卖出 {sh} 份 @ {price:.3f} | "
                        f"偏离{pair['devPct']:+.3f}% 趋势{pair['trendPct']:+.3f}%"}
            return {"ok": True, "msg": f"卖出 {sh} 份 @ {price:.3f}"}

        return {"ok": False, "msg": "未知操作"}


# ================================================================
# 信号引擎（固化逻辑，不依赖 AI，无人值守）
#
# 逻辑：ETF 相对 COMEX 的【秒级价差】张开买入，收敛卖出
#   价差 = 过去30秒 (ETF涨幅 - COMEX涨幅)  ← 负值=ETF跑输金价
#   入场：价差 <= 均值 - 2.0σ
#   出场：价差 >= 均值 - 0.3σ（收敛）或持满60秒（超时）
#
# 回测依据（2026-11-06 上午 65 分钟秒级数据）：
#   价差回归率 100%，alpha +0.021%/笔，beta -0.004%/笔
#   成本 0.04% → 净 -0.023%/笔（成本过高，靠记录验证）
# ================================================================
SIG_WINDOW = 30        # 价差回看窗口（秒）
SIG_K_ENTRY = 2.5      # 入场：价差 <= mu - K*σ（回测 2.5σ 净 +0.0085%/笔，2.0σ 是 -0.0018%）
SIG_K_EXIT = 0.3       # 出场：价差 >= mu - K*σ（视为已收敛）
SIG_MAXHOLD = 60       # 最长持有（秒），到点无条件平仓
SIG_TICK = 0.5         # 采样间隔（秒）
SIG_KEEP = 1800        # tick 保留时长（秒）
SIG_SD_WIN = 1200      # σ 估计窗口（秒）
SIG_MIN_SD_N = 60      # 至少这么多价差点才敢交易
SIG_WARMUP = 120       # 启动预热（秒），σ 60个点即够，2分钟保守值
# ---- 成交方式（2026-11-06 16:47 按回测结果改回吃对手价）----
# 回测（今天真实 10 分钟秒级数据，backtest_passive.py）：
#   被动挂买一/卖一：成交率 0~67%，且逆向选择，2.0σ 净 -0.094%/笔
#   主动吃对手价  ：成交率 100%，2.5σ 净 +0.0085%/笔（4 笔）
# 结论：挂在买一/卖一 等对手来 = 只在最不利时成交，卖单根本挂不上。
# 所以改成"限价单挂对手价"：买单挂卖一价、卖单挂买一价，挂上即成交，
# 既有价格上限（不会吃穿），又不至于挂空。
ORDER_MODE = "take"    # take = 挂对手价立即成交；passive = 挂买一卖一等对手
COST_TAKE = 0.022      # 吃对手价：佣金 0.010% + 买卖各半档 0.012%
COST_LIMIT = 0.010     # 纯被动成交：只有佣金（实测不可行，保留备查）
COST_ROUND = 0.034     # 市价追单：佣金 0.010% + 1档滑点 0.024%（最差，已弃用）
SIG_LIMIT_WAIT = 6     # 限价单最多挂几秒，超过就撤（买单放弃 / 卖单市价强平）
DAILY_COST = 0.010     # 日级双边成本：万0.5佣金（持3天，集合竞价挂限价单）

_sig_lock = threading.Lock()
_sig = {
    "ticks": [],         # [(ts, comex, etf)]
    "spread_hist": [],   # [(ts, spread)] 用于估 mu/sigma
    "pos": None,
    "hist": [],
    "ok": 0,
    "fail": 0,
    "last_ok": 0.0,
    "err": None,
    "day": "",
    "cum": 1.0,
    "base": 10000.0,
    "wins": 0,
    "total": 0,
    "order": None,       # 挂单中：{side,px,t0,z0,...}，价格触及才成交
    "orders": 0,         # 累计挂单数（测成交率用）
    "fills": 0,          # 累计成交数
    "bid": 0.0,          # 买一价
    "ask": 0.0,          # 卖一价
    "ba": None,          # 当前买卖价差 %（做市要吃掉的就是这个）
    "ba_sum": 0.0,       # 价差累计（算全天均值）
    "ba_n": 0,
    "spread": None,
    "mu": 0.0,
    "sd": 0.0,
    "z": None,
    "ready": False,
    "t_start": 0.0,
}


def _sig_fetch():
    """一次采样：COMEX + ETF（含盘口），返回 (comex, etf, bid, ask) 或抛异常"""
    last = None
    for _ in range(3):
        try:
            req = urllib.request.Request(API + "hf_GC", headers=HEADERS)
            txt = urllib.request.urlopen(req, timeout=5).read().decode("gbk", errors="replace")
            d = _parse_hf(txt).get("GC")
            if d and d["last"] > 0:
                cmx = d["last"]
                e = _fetch_cn("sh518880")
                if e and e["p"] > 0:
                    return cmx, e["p"], e.get("bid") or 0.0, e.get("ask") or 0.0
            last = "COMEX 或 ETF 返回空"
        except Exception as ex:
            last = "%s: %s" % (type(ex).__name__, str(ex)[:60])
        time.sleep(0.2)
    raise RuntimeError(last or "抓取失败")


SIG_LOG_DIR = os.path.join(ROOT, "log")


def _sig_path():
    return os.path.join(SIG_LOG_DIR,
                        "signal_%s.jsonl" % datetime.datetime.now(CN).strftime("%Y%m%d"))


def _sig_persist(rec):
    """每笔平仓立即落盘，重启不丢"""
    try:
        os.makedirs(SIG_LOG_DIR, exist_ok=True)
        with open(_sig_path(), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _sig_restore():
    """启动时把当天已成交记录读回内存，重建累计净值"""
    try:
        fn = _sig_path()
        if not os.path.exists(fn):
            return 0
        recs = []
        with open(fn, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    recs.append(json.loads(line))
                except Exception:
                    continue
        if not recs:
            return 0
        recs.reverse()                       # 最新在前
        # 用每笔自己的成本口径重算净收益（限价 0.010 / 强平 0.034）
        for r in recs:
            if r.get("gross") is not None:
                c = r.get("cost", COST_ROUND)
                r["net"] = round(r["gross"] - c, 4)
        cum = 1.0
        for r in recs:
            cum *= (1 + r.get("net", 0) / 100.0)
        with _sig_lock:
            _sig["hist"] = recs[:60]
            _sig["cum"] = cum
            _sig["total"] = len(recs)
            _sig["wins"] = sum(1 for r in recs if r.get("net", 0) > 0)
            # 关键：标记成今天，否则 worker 的跨日逻辑会把刚恢复的记录清空
            _sig["day"] = datetime.datetime.now(CN).strftime("%Y-%m-%d")
        return len(recs)
    except Exception:
        return 0


def _sig_close(p, etf, cmx, z, now, why, cost=COST_LIMIT):
    """平仓记账：拆出 alpha(价差钱) / beta(趋势钱)
    etf = 实际成交价（限价成交就是挂单价，强平就是当时市价）
    cost = 这笔的实际成本口径（限价 0.010 / 市价强平 0.034）
    """
    gross = (etf / p["entry"] - 1) * 100
    beta = ((cmx / p["cmx"] - 1) * 100) if p["cmx"] else 0.0
    rec = {
        "t0": datetime.datetime.fromtimestamp(p["t0"], CN).strftime("%H:%M:%S"),
        "t1": datetime.datetime.fromtimestamp(now, CN).strftime("%H:%M:%S"),
        "entry": round(p["entry"], 3),
        "exit": round(etf, 3),
        "cmx": round(p["cmx"], 2),
        "z0": round(p["z0"], 2) if p.get("z0") is not None else None,
        "z1": round(z, 2) if z is not None else None,
        "gross": round(gross, 4),
        "alpha": round(gross - beta, 4),
        "beta": round(beta, 4),
        "cost": cost,
        "net": round(gross - cost, 4),
        "secs": round(now - p["t0"], 0),
        "why": why,
    }
    _sig["hist"].insert(0, rec)
    if len(_sig["hist"]) > 60:
        _sig["hist"] = _sig["hist"][:60]
    _sig["pos"] = None
    _sig_persist(rec)
    _sig["cum"] *= (1 + rec["net"] / 100.0)
    _sig["total"] += 1
    if rec["net"] > 0:
        _sig["wins"] += 1


_tick_lock = threading.Lock()
_tick_fh = None       # 采样落盘的文件句柄（见 _tick_log）
_tick_day = None


def _tick_log(ts, cmx, etf, bid, ask):
    """每次采样落盘（含盘口），盘后用来做真实回测。
    比 probe_second.py 更全：那个要手动跑，这个是引擎常驻，全天不断。
    """
    global _tick_fh, _tick_day
    try:
        day = datetime.datetime.now(CN).strftime("%Y%m%d")
        with _tick_lock:
            if _tick_day != day:
                if _tick_fh:
                    try:
                        _tick_fh.close()
                    except Exception:
                        pass
                fn = os.path.join(SIG_LOG_DIR, "ticks_%s.csv" % day)
                is_new = not os.path.exists(fn)
                _tick_fh = open(fn, "a", encoding="utf-8", newline="")
                if is_new:
                    _tick_fh.write("ts,bj,comex,etf,bid,ask\n")
                _tick_day = day
            bj = datetime.datetime.fromtimestamp(ts, CN).strftime("%H:%M:%S")
            _tick_fh.write("%.3f,%s,%.2f,%.3f,%.3f,%.3f\n"
                           % (ts, bj, cmx, etf, bid, ask))
            _tick_fh.flush()
    except Exception:
        pass


def _sig_worker():
    """后台线程：持续采样 + 价差判定 + 自动买卖"""
    while _running:
        t0 = time.time()
        try:
            cmx, etf, bid, ask = _sig_fetch()
            now = time.time()
            today = datetime.datetime.now(CN).strftime("%Y-%m-%d")
            _tick_log(now, cmx, etf, bid, ask)

            with _sig_lock:
                # 盘口：真实买卖价差是做市的毛利来源，必须记下来
                _sig["bid"], _sig["ask"] = bid, ask
                if bid > 0 and ask > 0 and ask > bid:
                    ba = (ask - bid) / etf * 100
                    _sig["ba"] = ba
                    _sig["ba_sum"] += ba
                    _sig["ba_n"] += 1

                if _sig["day"] != today:
                    # 换日：整盘归零，当天重新从 1 万本金算起（左总 2026-11-06 要求）
                    if _sig["day"]:
                        log("秒级引擎换日重置：%s -> %s（上一日 %d 笔已归档）"
                            % (_sig["day"], today, _sig["total"]))
                    _sig["day"] = today
                    _sig["hist"] = []
                    _sig["pos"] = None
                    _sig["order"] = None
                    _sig["cum"] = 1.0
                    _sig["base"] = 10000.0
                    _sig["wins"] = 0
                    _sig["total"] = 0
                    _sig["orders"] = 0
                    _sig["fills"] = 0
                    _sig["ba_sum"] = 0.0
                    _sig["ba_n"] = 0
                if not _sig["t_start"]:
                    _sig["t_start"] = now

                _sig["ticks"].append((now, cmx, etf))
                cutoff = now - SIG_KEEP
                while _sig["ticks"] and _sig["ticks"][0][0] < cutoff:
                    _sig["ticks"].pop(0)

                _sig["ok"] += 1
                _sig["fail"] = 0
                _sig["last_ok"] = now
                _sig["err"] = None

                # ---- 非交易时段：清空价差统计，不交易 ----
                # 休市时 ETF 不动、COMEX 照动，价差会变成纯金价走势 → 假信号
                trading_now = _cn_trading(datetime.datetime.now(CN))
                if not trading_now:
                    _sig["spread_hist"] = []
                    _sig["t_start"] = 0.0
                    _sig["ready"] = False
                    _sig["z"] = None
                    _sig["spread"] = None
                    _sig["order"] = None      # 休市撤掉所有挂单

                # ---- 算当前价差（30 秒窗口）----
                g0 = e0 = None
                for ts, c, e in _sig["ticks"]:
                    if ts >= now - SIG_WINDOW:
                        g0, e0 = c, e
                        break
                if trading_now and g0 and e0:
                    spread = ((etf / e0 - 1) - (cmx / g0 - 1)) * 100
                    _sig["spread"] = spread
                    _sig["spread_hist"].append((now, spread))
                    cut2 = now - SIG_SD_WIN
                    while _sig["spread_hist"] and _sig["spread_hist"][0][0] < cut2:
                        _sig["spread_hist"].pop(0)

                    # ---- 估 mu / sigma ----
                    sv = [x for _, x in _sig["spread_hist"]]
                    if len(sv) >= SIG_MIN_SD_N:
                        mu = sum(sv) / len(sv)
                        sd = (sum((x - mu) ** 2 for x in sv) / len(sv)) ** 0.5
                        _sig["mu"] = mu
                        _sig["sd"] = sd
                        if sd > 1e-9:
                            _sig["z"] = (spread - mu) / sd
                            _sig["ready"] = (now - _sig["t_start"] >= SIG_WARMUP)

                    if ORDER_MODE == "take":
                        # ===== 挂对手价：买吃卖一、卖吃买一，挂上即成交 =====
                        if _sig["pos"]:
                            p = _sig["pos"]
                            z = _sig["z"]
                            held = now - p["t0"]
                            if (z is not None and z >= -SIG_K_EXIT) or held >= SIG_MAXHOLD:
                                px = bid if bid > 0 else etf      # 卖出吃买一
                                _sig["orders"] += 1
                                _sig["fills"] += 1
                                _sig_close(p, px, cmx, z, now, "吃买一平仓", COST_TAKE)
                        else:
                            if _sig["ready"] and _sig["z"] is not None \
                                    and _sig["z"] <= -SIG_K_ENTRY:
                                px = ask if ask > 0 else etf      # 买入吃卖一
                                _sig["orders"] += 1
                                _sig["fills"] += 1
                                _sig["pos"] = {
                                    "t0": now, "entry": px, "cmx": cmx, "z0": _sig["z"],
                                    "start": datetime.datetime.fromtimestamp(now, CN).strftime("%H:%M:%S"),
                                    "wait": 0,
                                }
                    else:
                        # ===== 被动挂单（实测成交率低、逆向选择，保留备查）=====
                        # ---- 挂单中：只有价格触及限价才算成交 ----
                        od = _sig["order"]
                        if od:
                            hit = (etf <= od["px"]) if od["side"] == "buy" else (etf >= od["px"])
                            if hit:
                                _sig["order"] = None
                                _sig["fills"] += 1
                                # 被动挂单成交价就是挂单价（你排在队里，不享受穿价改善）
                                fill_px = od["px"]
                                if od["side"] == "buy":
                                    _sig["pos"] = {
                                        "t0": now, "entry": fill_px, "cmx": cmx, "z0": od["z0"],
                                        "start": datetime.datetime.fromtimestamp(od["t0"], CN).strftime("%H:%M:%S"),
                                        "wait": round(now - od["t0"], 1),
                                    }
                                else:
                                    _sig_close(od["pos"], fill_px, cmx, _sig["z"], now,
                                               "限价成交", COST_LIMIT)
                            elif now - od["t0"] >= SIG_LIMIT_WAIT:
                                _sig["order"] = None
                                if od["side"] == "sell":
                                    # 卖不掉才付滑点强平，兜底不留隔夜敞口
                                    _sig_close(od["pos"], etf, cmx, _sig["z"], now,
                                               "限价未成交-市价强平", COST_ROUND)
                                # 买单等不到 -> 撤单放弃这次信号，不计成交

                        # ---- 持仓：该平了就挂卖一价，等对手来接 ----
                        if _sig["pos"] and not _sig["order"]:
                            p = _sig["pos"]
                            z = _sig["z"]
                            held = now - p["t0"]
                            if (z is not None and z >= -SIG_K_EXIT) or held >= SIG_MAXHOLD:
                                px = ask if ask > 0 else etf      # 挂卖一，被动等买盘
                                _sig["order"] = {"side": "sell", "px": px, "t0": now, "pos": p,
                                                 "last": etf}
                                _sig["orders"] += 1

                        # ---- 空仓：信号触发就挂买一价，等对手砸给你 ----
                        if (not _sig["pos"]) and (not _sig["order"]) and _sig["ready"] \
                                and _sig["z"] is not None and _sig["z"] <= -SIG_K_ENTRY:
                            px = bid if bid > 0 else etf          # 挂买一，被动等卖盘
                            _sig["order"] = {"side": "buy", "px": px, "t0": now,
                                             "z0": _sig["z"], "last": etf}
                            _sig["orders"] += 1
        except Exception as ex:
            with _sig_lock:
                _sig["fail"] += 1
                _sig["err"] = "%s: %s" % (type(ex).__name__, str(ex)[:80])

        spent = time.time() - t0
        if spent < SIG_TICK:
            time.sleep(SIG_TICK - spent)


# ================================================================
# 日级趋势引擎（与秒级价差并行，独立记账）
#
# 逻辑：ETF 相对 COMEX 的【日级背离】z <= -1.2 -> 次日开盘买入，持 3 天
# 依据：397 天回测，51 次信号，胜率 71%，单次 +1.01%，t=3.00
#       这是唯一能做到 ~1%/笔 的策略（秒级价差天花板只有 0.04%）
#
# 执行：
#   14:50 计算当日 z 值；<= -1.5 记一条 pending 信号
#   下一个交易日首次采样时，用当时 ETF 价作为入场价（近似开盘买）
#   持满 3 个交易日 -> 用当时价平仓，拆 alpha/beta
# ================================================================
DAILY_K = -1.2
DAILY_HOLD = 3
ENABLE_DAILY = False   # 左总 2026-11-06 15:52：直接持黄金等于赌方向，不是套利，停用
DAILY_SD_WIN = 60
DAILY_AT = "14:50"
DAILY_FILE = os.path.join(ROOT, "daily_state.json")

_daily_lock = threading.Lock()
_daily = {
    "z": None, "mu": 0.0, "sd": 0.0, "ratio": None,
    "pending": [],      # 待执行信号
    "pos": None,        # 持仓
    "hist": [],         # 已平仓
    "last_calc": "",
    "err": None,
    "cum": 1.0,
    "base": 10000.0,
    "wins": 0,
    "total": 0,
}


def _daily_save():
    try:
        with open(DAILY_FILE, "w", encoding="utf-8") as f:
            json.dump(_daily, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def _daily_load():
    try:
        if os.path.exists(DAILY_FILE):
            with open(DAILY_FILE, "r", encoding="utf-8") as f:
                d = json.load(f)
            for k in _daily:
                if k in d:
                    _daily[k] = d[k]
    except Exception:
        pass


def _daily_series():
    """ETF 日线收盘 + COMEX 日线收盘"""
    u1 = ("http://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
          "CN_MarketData.getKLineData?symbol=sh518880&scale=240&ma=no&datalen=400")
    t1 = urllib.request.urlopen(
        urllib.request.Request(u1, headers=HEADERS), timeout=20
    ).read().decode("utf-8", errors="replace")
    E = {}
    for r in json.loads(t1):
        try:
            E[r["day"][:10]] = float(r["close"])
        except (KeyError, ValueError):
            pass

    u2 = ("https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20_N=/"
          "GlobalFuturesService.getGlobalFuturesDailyKLine?symbol=GC")
    t2 = urllib.request.urlopen(
        urllib.request.Request(u2, headers=HEADERS), timeout=20
    ).read().decode("utf-8", errors="replace")
    i = t2.find("(")
    j = t2.rfind(")")
    G = {}
    for r in json.loads(t2[i + 1:j]):
        try:
            if r.get("close"):
                G[str(r["date"])[:10]] = float(r["close"])
        except (KeyError, TypeError, ValueError):
            pass
    return E, G


def daily_calc():
    """算当日日级背离 z 值（ratio 用前一日 COMEX 收盘，避免前视）"""
    E, G = _daily_series()
    common = sorted(set(E) & set(G))
    if len(common) < DAILY_SD_WIN + 5:
        raise ValueError("日线样本不足")

    dates, ratios = [], []
    for k in range(1, len(common)):
        dates.append(common[k])
        ratios.append(E[common[k]] / G[common[k - 1]])

    # 若最后一天不是今天，用实时 ETF 价补今天
    today = datetime.datetime.now(CN).strftime("%Y-%m-%d")
    if dates and dates[-1] != today:
        cur = _fetch_cn("sh518880")
        if cur and cur["p"] > 0:
            dates.append(today)
            ratios.append(cur["p"] / G[dates[-2]])

    win = ratios[-DAILY_SD_WIN:]
    mu = sum(win) / len(win)
    sd = (sum((x - mu) ** 2 for x in win) / len(win)) ** 0.5
    z = (ratios[-1] - mu) / sd if sd > 1e-12 else 0.0
    return {"z": z, "mu": mu, "sd": sd, "ratio": ratios[-1],
            "dates": dates, "last_idx": len(dates) - 1}


def _daily_worker():
    """每分钟检查：14:50 算信号 / 处理 pending / 到期平仓"""
    _daily_load()

    # 启动先算一次，让看板立即有数（不写 last_calc，14:50 仍会正式计算）
    try:
        r0 = daily_calc()
        with _daily_lock:
            _daily["z"] = round(r0["z"], 3)
            _daily["mu"] = r0["mu"]
            _daily["sd"] = r0["sd"]
            _daily["ratio"] = r0["ratio"]
    except Exception as ex:
        with _daily_lock:
            _daily["err"] = "预热失败 %s" % str(ex)[:60]

    while _running:
        try:
            now = datetime.datetime.now(CN)
            key = now.strftime("%Y-%m-%d")
            hm = now.strftime("%H:%M")
            trading_now = _cn_trading(now)

            with _daily_lock:
                need_calc = (_daily["last_calc"] != key) and (hm >= DAILY_AT) and trading_now
                has_pending = bool(_daily["pending"])
                has_pos = _daily["pos"] is not None

            # 1) 处理 pending：用当前价入场（近似次日开盘买）
            if has_pending and trading_now:
                cur = _fetch_cn("sh518880")
                if cur and cur["p"] > 0:
                    with _daily_lock:
                        sig = _daily["pending"].pop(0)
                        _daily["pos"] = {
                            "signalDate": sig["date"],
                            "entryDate": key,
                            "entry": cur["p"],
                            "z": sig["z"],
                            "holdDays": 0,
                        }
                        _daily_save()

            # 2) 14:50 计算信号 / 检查到期
            if need_calc:
                r = daily_calc()
                with _daily_lock:
                    _daily["z"] = round(r["z"], 3)
                    _daily["mu"] = r["mu"]
                    _daily["sd"] = r["sd"]
                    _daily["ratio"] = r["ratio"]
                    _daily["last_calc"] = key
                    _daily["err"] = None
                    _daily_save()

                # 到期平仓
                with _daily_lock:
                    pos = dict(_daily["pos"]) if _daily["pos"] else None
                if pos and pos.get("entryDate") != key:
                    # 用日线索引差算持有交易日
                    idx = {d: i for i, d in enumerate(r["dates"])}
                    i0 = idx.get(pos["entryDate"])
                    i1 = r["last_idx"]
                    held = (i1 - i0) if (i0 is not None) else pos.get("holdDays", 0)
                    if held >= DAILY_HOLD:
                        cur = _fetch_cn("sh518880")
                        if cur and cur["p"] > 0:
                            gross = (cur["p"] / pos["entry"] - 1) * 100
                            # 趋势钱：COMEX 同期涨跌
                            E2, G2 = _daily_series()
                            gk = sorted(G2)
                            g0 = G2.get(pos["entryDate"]) or G2[gk[-1]]
                            g1 = G2[gk[-1]]
                            beta = (g1 / g0 - 1) * 100 if g0 else 0.0
                            rec = {
                                "sigDate": pos["signalDate"],
                                "entryDate": pos["entryDate"],
                                "exitDate": key,
                                "entry": round(pos["entry"], 3),
                                "exit": round(cur["p"], 3),
                                "z": pos["z"],
                                "held": held,
                                "gross": round(gross, 3),
                                "alpha": round(gross - beta, 3),
                                "beta": round(beta, 3),
                                "net": round(gross - DAILY_COST, 3),
                            }
                            with _daily_lock:
                                _daily["hist"].insert(0, rec)
                                _daily["hist"] = _daily["hist"][:40]
                                _daily["pos"] = None
                                _daily["cum"] *= (1 + rec["net"] / 100.0)
                                _daily["total"] += 1
                                if rec["net"] > 0:
                                    _daily["wins"] += 1
                                _daily_save()

                # 触发新信号
                with _daily_lock:
                    if r["z"] <= DAILY_K and _daily["pos"] is None \
                            and not _daily["pending"]:
                        _daily["pending"].append({"date": key, "z": round(r["z"], 3)})
                        _daily_save()
        except Exception as ex:
            with _daily_lock:
                _daily["err"] = "%s: %s" % (type(ex).__name__, str(ex)[:80])

        time.sleep(60)


def build_daily():
    """给前端：日级 z 值、信号、持仓、历史"""
    with _daily_lock:
        d = dict(_daily)
        d["hist"] = list(_daily["hist"][:20])
        d["pending"] = list(_daily["pending"])
        d["pos"] = dict(_daily["pos"]) if _daily["pos"] else None
    d["k"] = DAILY_K
    d["hold_days"] = DAILY_HOLD
    d["equity"] = round(d["base"] * d["cum"], 2)
    d["cum"] = round(d["cum"], 6)
    cur = None
    try:
        cur = _fetch_cn("sh518880")
    except Exception:
        pass
    d["etf"] = round(cur["p"], 3) if cur else None
    if d["pos"] and cur:
        d["pos"]["now"] = round((cur["p"] / d["pos"]["entry"] - 1) * 100, 3)
    return d


def build_signal():
    """给前端：价差、z 值、阈值、持仓、历史（含 alpha/beta 拆解）"""
    now = time.time()
    with _sig_lock:
        ticks = list(_sig["ticks"])
        pos = dict(_sig["pos"]) if _sig["pos"] else None
        hist = list(_sig["hist"][:20])
        ok, fail, last_ok, err = _sig["ok"], _sig["fail"], _sig["last_ok"], _sig["err"]
        cum, base0, wins, total = _sig["cum"], _sig["base"], _sig["wins"], _sig["total"]
        spread, mu, sd, z = _sig["spread"], _sig["mu"], _sig["sd"], _sig["z"]
        ready, t_start = _sig["ready"], _sig["t_start"]
        n_sd = len(_sig["spread_hist"])
        order = dict(_sig["order"]) if _sig["order"] else None
        if order and order.get("pos"):
            order.pop("pos", None)      # 别把持仓对象塞给前端
        n_orders, n_fills = _sig["orders"], _sig["fills"]
        bid, ask, ba = _sig["bid"], _sig["ask"], _sig["ba"]
        ba_avg = round(_sig["ba_sum"] / _sig["ba_n"], 4) if _sig["ba_n"] else None

    comex = ticks[-1][1] if ticks else None
    etf = ticks[-1][2] if ticks else None

    age = round(now - last_ok, 1) if last_ok else -1
    health = "ok" if (age >= 0 and age < 3) else ("stale" if age >= 3 else "none")

    warm = 0
    if t_start:
        warm = max(0, round(SIG_WARMUP - (now - t_start), 0))

    if pos and etf:
        pos["now"] = round((etf / pos["entry"] - 1) * 100, 4)
        pos["left"] = max(0, round(SIG_MAXHOLD - (now - pos["t0"]), 0))

    return {
        "spread": round(spread, 4) if spread is not None else None,
        "mu": round(mu, 4),
        "sd": round(sd, 4),
        "z": round(z, 2) if z is not None else None,
        "k_entry": SIG_K_ENTRY,
        "k_exit": SIG_K_EXIT,
        "ready": ready,
        "warm": warm,
        "n_sd": n_sd,
        "comex": round(comex, 2) if comex else None,
        "etf": round(etf, 3) if etf else None,
        "window": SIG_WINDOW,
        "maxhold": SIG_MAXHOLD,
        "cost": COST_ROUND,
        "pos": pos,
        "hist": hist,
        "n": len(hist),
        "age": age,
        "health": health,
        "trading": _cn_trading(datetime.datetime.now(CN)),
        "fail": fail,
        "err": err,
        "ticks": len(ticks),
        "cum": round(cum, 6),
        "equity": round(base0 * cum, 2),
        "base": base0,
        "wins": wins,
        "total": total,
        "order": order,
        "orders": n_orders,
        "fills": n_fills,
        "fill_rate": round(n_fills / n_orders * 100, 0) if n_orders else None,
        "cost_limit": COST_LIMIT,
        "cost_round": COST_ROUND,
        "cost_take": COST_TAKE,
        "order_mode": ORDER_MODE,
        "wait": SIG_LIMIT_WAIT,
        "bid": bid,
        "ask": ask,
        "ba": round(ba, 4) if ba is not None else None,
        "ba_avg": ba_avg,
    }


def build_chart():
    """金价与黄金ETF的分时走势（前端归一化后画对比线）"""
    out = {"gold": None, "etf": None, "bj": datetime.datetime.now(CN).strftime("%H:%M:%S")}
    try:
        g = fetch_minline("GC")
        out["gold"] = {"prev": g["prev"], "pts": g["pts"]}
    except Exception as e:
        out["goldErr"] = f"{type(e).__name__}: {str(e)[:80]}"
    try:
        e = fetch_minline("SH518880")
        out["etf"] = {"prev": e["prev"], "pts": e["pts"], "avg": e.get("avg") or []}
    except Exception as ex:
        out["etfErr"] = f"{type(ex).__name__}: {str(ex)[:80]}"
    return out


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, fmt, *args):
        pass  # 静音访问日志

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self):
        path = self.path.split("?")[0]
        if path != "/api/trade":
            self._send(404, '{"err":"not found"}')
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n).decode("utf-8") if n else "{}"
            req = json.loads(body or "{}")
            action = (req.get("action") or "").lower()
            price = float(req.get("price") or 0)
            dev = req.get("dev")
            dev = float(dev) if dev is not None else None
            gold = req.get("gold")
            gold = float(gold) if gold else None
            out = do_trade(action, price, dev, gold)
            self._send(200, json.dumps(out, ensure_ascii=False))
        except Exception:
            self._send(500, json.dumps({"ok": False, "err": traceback.format_exc()},
                                       ensure_ascii=False))

    def do_GET(self):
        path = self.path.split("?")[0]

        if path == "/api/quotes":
            try:
                payload = json.dumps(build_payload(), ensure_ascii=False)
                self._send(200, payload)
            except Exception:
                self._send(500, json.dumps({"err": traceback.format_exc()}, ensure_ascii=False))
            return

        if path == "/api/ping":
            self._send(200, json.dumps({"ok": True, "hits": dict(_hits)}).encode())
            return

        if path == "/api/minline":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            sym = (qs.get("s", ["NQ"])[0] or "NQ").upper()
            try:
                self._send(200, json.dumps(fetch_minline(sym), ensure_ascii=False))
            except Exception as e:
                self._send(200, json.dumps(
                    {"err": f"{type(e).__name__}: {str(e)[:150]}"}, ensure_ascii=False))
            return

        if path == "/api/chart":
            _hits["chart"] = _hits.get("chart", 0) + 1
            try:
                self._send(200, json.dumps(build_chart(), ensure_ascii=False))
            except Exception:
                self._send(500, json.dumps({"err": traceback.format_exc()}, ensure_ascii=False))
            return

        if path == "/api/account":
            _hits["account"] = _hits.get("account", 0) + 1
            self._send(200, json.dumps(account_snapshot(), ensure_ascii=False))
            return

        if path == "/api/daily":
            try:
                self._send(200, json.dumps(build_daily(), ensure_ascii=False))
            except Exception:
                self._send(500, json.dumps({"err": traceback.format_exc()}, ensure_ascii=False))
            return

        if path == "/api/signal":
            try:
                self._send(200, json.dumps(build_signal(), ensure_ascii=False))
            except Exception:
                self._send(500, json.dumps({"err": traceback.format_exc()}, ensure_ascii=False))
            return

        if path == "/api/gold":
            _hits["gold"] = _hits.get("gold", 0) + 1
            try:
                self._send(200, json.dumps(build_gold(), ensure_ascii=False))
            except Exception:
                self._send(500, json.dumps({"err": traceback.format_exc()}, ensure_ascii=False))
            return

        if path == "/trade":
            try:
                with open(os.path.join(os.path.dirname(INDEX_HTML), "trade.html"), "rb") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            except FileNotFoundError:
                self._send(404, "trade.html 不存在", "text/plain; charset=utf-8")
            return

        if path == "/gold":
            try:
                with open(os.path.join(os.path.dirname(INDEX_HTML), "gold.html"), "rb") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            except FileNotFoundError:
                self._send(404, "gold.html 不存在", "text/plain; charset=utf-8")
            return

        if path in ("/", "/index.html"):
            try:
                with open(INDEX_HTML, "rb") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            except FileNotFoundError:
                self._send(404, "index.html 不存在", "text/plain; charset=utf-8")
            return

        self._send(404, '{"err":"not found"}')


PID_FILE = os.path.join(ROOT, "server.pid")


def port_in_use(port):
    """Windows 的 SO_REUSEADDR 允许两个进程绑同一端口,
    会导致请求被两个实例轮流处理(表现为数据忽新忽旧、已删的接口还在)。
    所以绑定前先探一下端口有没有人监听。"""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.4)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    except Exception:
        return False
    finally:
        s.close()


def main():
    global _running
    log(f"===== 启动, 端口 {PORT} =====")

    if port_in_use(PORT):
        log(f"端口 {PORT} 已被占用, 拒绝重复启动")
        print(f"看板已在运行, 直接打开: http://127.0.0.1:{PORT}/")
        return 1

    t = threading.Thread(target=poller, daemon=True)
    t.start()

    # 信号引擎：固化逻辑，无人值守（先恢复当天记录）
    _n_restored = _sig_restore()
    if _n_restored:
        log("已恢复当天成交记录 %d 笔" % _n_restored)
    ts_ = threading.Thread(target=_sig_worker, daemon=True, name="signal")
    ts_.start()

    # 日级引擎已停用（左总 2026-11-06 15:52：直接持黄金=赌方向，不是套利）
    # 保留代码备查，不启动线程
    if ENABLE_DAILY:
        td_ = threading.Thread(target=_daily_worker, daemon=True, name="daily")
        td_.start()
        log("日级引擎: 背离 z<=%.1f -> 次日买, 持%d个交易日" % (DAILY_K, DAILY_HOLD))
    else:
        log("日级引擎已停用（只做秒级价差套利）")
    log("信号引擎: 价差%d秒窗口, 入场%.1fσ, 出场%.1fσ, 最长%d秒" %
        (SIG_WINDOW, SIG_K_ENTRY, SIG_K_EXIT, SIG_MAXHOLD))

    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError as e:
        log(f"端口 {PORT} 绑定失败: {e} (可能已有实例在运行)")
        print(f"端口 {PORT} 已被占用, 服务可能已在运行。")
        return 1

    # 记录 PID, 供停止脚本精确结束本进程(避免误杀其他 python 程序)
    try:
        with open(PID_FILE, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except Exception:
        pass

    print(f"看板已启动: http://127.0.0.1:{PORT}/")
    print("关闭此窗口即停止服务。")

    # 双击 exe 的场景: 自己把浏览器打开
    if getattr(sys, "frozen", False):
        import webbrowser

        def _open():
            try:
                webbrowser.open(f"http://127.0.0.1:{PORT}/")
            except Exception:
                pass

        threading.Timer(1.2, _open).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        _running = False
        httpd.server_close()
        try:
            if os.path.exists(PID_FILE):
                os.remove(PID_FILE)
        except Exception:
            pass
        log("===== 停止 =====")
    return 0


if __name__ == "__main__":
    sys.exit(main())
