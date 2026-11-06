# -*- coding: utf-8 -*-
"""
黄金套利 — 独立桌面看板（tkinter，不经过浏览器）

双击 启动看板.vbs 即可：
  1. 检测本地服务（127.0.0.1:8899），没有就后台拉起 server.py
  2. 弹出本窗口，每秒刷新
  3. 关窗口不会停服务（服务继续跑，成交记录照常写入）

数据来源：server.py 的 /api/signal（秒级价差）与 /api/daily（日级趋势）
"""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request

import tkinter as tk

BASE = "http://127.0.0.1:8899"
ROOT = os.path.dirname(os.path.abspath(__file__))

BG = "#0b0e14"
PANEL = "#141a24"
LINE = "#252d3a"
TXT = "#e6edf3"
DIM = "#6b7688"
FAINT = "#3d4757"
UP = "#ff4d4f"
DN = "#2ecc71"
GOLD = "#ffd666"
BLUE = "#5ac8fa"

F_CN = "Microsoft YaHei"
F_MONO = "Consolas"


def api(path, timeout=4):
    try:
        r = urllib.request.urlopen(BASE + path, timeout=timeout)
        return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def ensure_server():
    """服务没起就后台拉起（隐藏窗口）"""
    if api("/api/ping", 1.5):
        return True
    py = sys.executable
    for cand in (py, py.replace("python.exe", "pythonw.exe")):
        if os.path.exists(cand):
            py = cand
            break
    script = os.path.join(ROOT, "server.py")
    if not os.path.exists(script):
        return False
    try:
        flags = 0
        if os.name == "nt":
            flags = 0x08000000  # CREATE_NO_WINDOW
        subprocess.Popen([py, script], cwd=ROOT, creationflags=flags,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        return False
    for _ in range(40):
        time.sleep(0.25)
        if api("/api/ping", 1.0):
            return True
    return False


class Bar(tk.Canvas):
    """细进度条"""

    def __init__(self, master, height=8, **kw):
        super().__init__(master, height=height, bg=PANEL,
                         highlightthickness=0, bd=0, **kw)
        self._h = height
        self._pct = 0.0
        self._hot = False
        self.bind("<Configure>", lambda e: self._draw())

    def set(self, pct, hot=False):
        self._pct = max(0.0, min(100.0, pct))
        self._hot = hot
        self._draw()

    def _draw(self):
        self.delete("all")
        w = self.winfo_width() or 1
        h = self._h
        r = h / 2
        self.create_rectangle(0, 0, w, h, fill="#1a222e", outline="")
        fw = w * self._pct / 100.0
        if fw > 1:
            color = UP if self._hot else BLUE
            self.create_rectangle(0, 0, fw, h, fill=color, outline="")
        mx = w * 0.99
        self.create_rectangle(mx - 1, 0, mx + 1, h, fill=GOLD, outline="")


class Board:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("黄金套利")
        self.root.geometry("680x620")
        self.root.configure(bg=BG)
        self.root.minsize(600, 520)

        self.sig = None
        self.daily = None
        self.alive = False
        self._stop = False

        self._build()
        threading.Thread(target=self._poller, daemon=True).start()
        self.root.after(200, self._render)
        self.root.protocol("WM_DELETE_WINDOW", self._close)

    # ---------------------------------------------------------------- 布局
    def _build(self):
        top = tk.Frame(self.root, bg=BG)
        top.pack(fill="x", padx=14, pady=(12, 6))

        tk.Label(top, text="黄金套利", bg=BG, fg=TXT, font=(F_CN, 13, "bold")).pack(side="left")
        self.lb_state = tk.Label(top, text="连接中", bg=BG, fg=DIM, font=(F_CN, 9))
        self.lb_state.pack(side="left", padx=(10, 0))
        self.lb_clock = tk.Label(top, text="--:--:--", bg=BG, fg=DIM, font=(F_MONO, 10))
        self.lb_clock.pack(side="right")

        self.sig_box = self._card("秒级价差", "市价单口径")
        self.daily_box = self._card("日级趋势", "持 3 天")

        self.lb_foot = tk.Label(self.root, text="", bg=BG, fg=FAINT, font=(F_CN, 8))
        self.lb_foot.pack(side="bottom", anchor="w", padx=16, pady=(0, 8))

    def _card(self, title, tag):
        wrap = tk.Frame(self.root, bg=PANEL, highlightthickness=1,
                        highlightbackground=LINE)
        wrap.pack(fill="x", padx=14, pady=6, ipady=2)

        head = tk.Frame(wrap, bg=PANEL)
        head.pack(fill="x", padx=12, pady=(8, 2))
        tk.Label(head, text=title, bg=PANEL, fg=TXT,
                 font=(F_CN, 11, "bold")).pack(side="left")
        lb_tag = tk.Label(head, text=tag, bg="#1a2440", fg="#8ba4d9",
                          font=(F_CN, 8), padx=6, pady=1)
        lb_tag.pack(side="left", padx=8)
        lb_need = tk.Label(head, text="", bg=PANEL, fg=DIM, font=(F_CN, 8))
        lb_need.pack(side="right")

        mid = tk.Frame(wrap, bg=PANEL)
        mid.pack(fill="x", padx=12, pady=(2, 4))
        lb_val = tk.Label(mid, text="--", bg=PANEL, fg=DIM, font=(F_MONO, 24, "bold"))
        lb_val.pack(side="left")
        lb_sub = tk.Label(mid, text="", bg=PANEL, fg=DIM, font=(F_MONO, 10))
        lb_sub.pack(side="left", padx=(12, 0), pady=(8, 0))

        bar = Bar(wrap, height=8)
        bar.pack(fill="x", padx=12, pady=(2, 6))

        lb_acc = tk.Label(wrap, text="", bg=PANEL, fg=DIM, font=(F_MONO, 9))
        lb_acc.pack(anchor="w", padx=12)

        lb_list = tk.Label(wrap, text="", bg=PANEL, fg=DIM, font=(F_MONO, 9),
                           justify="left", anchor="w")
        lb_list.pack(fill="x", padx=12, pady=(3, 8))

        return dict(need=lb_need, val=lb_val, sub=lb_sub, bar=bar,
                    acc=lb_acc, list=lb_list, tag=lb_tag)

    # ---------------------------------------------------------------- 数据
    def _poller(self):
        while not self._stop:
            s = api("/api/signal")
            d = api("/api/daily")
            self.sig = s
            self.daily = d
            self.alive = bool(s)
            time.sleep(0.8)

    # ---------------------------------------------------------------- 渲染
    def _render(self):
        if self._stop:
            return
        try:
            self._draw_sig()
            self._draw_daily()
            self.lb_clock.config(text=time.strftime("%H:%M:%S"))
        except Exception:
            pass
        self.root.after(400, self._render)

    def _draw_sig(self):
        b = self.sig_box
        d = self.sig
        if not d:
            b["val"].config(text="连接失败", fg=UP, font=(F_CN, 12))
            b["sub"].config(text="")
            b["acc"].config(text="服务未响应，检查 server.log")
            b["list"].config(text="")
            b["bar"].set(0)
            self.lb_state.config(text="离线", fg=UP)
            return

        self.lb_state.config(
            text="盘中" if d.get("trading") else "休市",
            fg=DN if d.get("trading") else DIM)

        z = d.get("z")
        k = d.get("k_entry") or 2.0
        if z is None:
            if d.get("trading") is False:
                b["val"].config(text="休市", fg=DIM, font=(F_CN, 16))
            else:
                b["val"].config(text="预热 %ds" % int(d.get("warm") or 0),
                                fg=DIM, font=(F_CN, 13))
        else:
            col = UP if z <= -k else (BLUE if z <= -1 else DIM)
            b["val"].config(text="%+.2fσ" % z, fg=col, font=(F_MONO, 26, "bold"))

        sp = d.get("spread")
        b["sub"].config(text=("%+.3f%%" % sp) if sp is not None else "--")
        b["need"].config(
            text="入场 -%.1fσ / 出场 -%.1fσ　成本 %.3f%%"
                 % (k, d.get("k_exit", 0.3), d.get("cost", 0)))

        pct = 0 if z is None else max(0, min(100, (-z) / k * 100))
        b["bar"].set(pct, pct >= 100)

        base = d.get("base") or 10000
        eq = d.get("equity") or base
        pnl = eq - base
        tot = d.get("total") or 0
        wins = d.get("wins") or 0
        wr = (wins / tot * 100) if tot else 0
        b["acc"].config(
            text="虚拟盘 %.0f → %.2f  (%+.2f)   %d 笔  胜率 %.0f%%"
                 % (base, eq, pnl, tot, wr),
            fg=(UP if pnl >= 0 else DN))

        lines = []
        pos = d.get("pos")
        if pos:
            lines.append("持仓 %s 买入 %.3f  现 %+.3f%%  剩 %.0fs"
                         % (pos.get("start", ""), pos.get("entry", 0),
                            pos.get("now") or 0, pos.get("left") or 0))
        for r in (d.get("hist") or [])[:4]:
            lines.append("%s→%s  α%+.3f%%  β%+.3f%%  净%+.3f%%  %s"
                         % (r.get("t0", ""), r.get("t1", ""),
                            r.get("alpha", 0), r.get("beta", 0),
                            r.get("net", 0), r.get("why", "")))
        if not lines:
            lines.append("等价差张开到 -%.1fσ" % k)
        b["list"].config(text="\n".join(lines))

        age = d.get("age")
        self.lb_foot.config(
            text="数据延迟 %ss · σ=%.3f%% · 每 %.1fs 采样 · 记录 log/signal_日期.jsonl"
                 % (age if age is not None else "-",
                    d.get("sd") or 0, 0.5))

    def _draw_daily(self):
        b = self.daily_box
        d = self.daily
        if not d:
            b["val"].config(text="--", fg=DIM)
            return

        z = d.get("z")
        k = d.get("k") or -1.2
        if z is None:
            b["val"].config(text="--", fg=DIM, font=(F_MONO, 26, "bold"))
        else:
            col = UP if z <= k else (BLUE if z <= -0.6 else DIM)
            b["val"].config(text="%+.2fσ" % z, fg=col, font=(F_MONO, 26, "bold"))

        b["sub"].config(text="阈值 %.1fσ" % k)
        b["need"].config(
            text="持 %d 天　成本 %.3f%%　%s"
                 % (d.get("hold_days", 3), 0.010,
                    ("上次 " + str(d.get("last_calc"))[5:]) if d.get("last_calc")
                    else "14:50 自动计算"))

        pct = 0 if z is None else max(0, min(100, (-z) / abs(k) * 100))
        b["bar"].set(pct, pct >= 100)

        base = d.get("base") or 10000
        eq = d.get("equity") or base
        pnl = eq - base
        tot = d.get("total") or 0
        wins = d.get("wins") or 0
        wr = (wins / tot * 100) if tot else 0
        b["acc"].config(
            text="虚拟盘 %.0f → %.2f  (%+.2f)   %d 笔  胜率 %.0f%%"
                 % (base, eq, pnl, tot, wr),
            fg=(UP if pnl >= 0 else DN))

        lines = []
        pos = d.get("pos")
        if pos:
            lines.append("持仓 %s 买入 %.3f  现 %+.2f%%  持 %s 天"
                         % (pos.get("entryDate", ""), pos.get("entry", 0),
                            pos.get("now") or 0, pos.get("held", "?")))
        for p in (d.get("pending") or []):
            lines.append("★ 待执行信号 %s  z=%+.2f  → 下个交易日开盘买入"
                         % (p.get("date", ""), p.get("z", 0)))
        for r in (d.get("hist") or [])[:3]:
            lines.append("%s→%s %s天  α%+.2f%%  β%+.2f%%  净%+.2f%%"
                         % (r.get("entryDate", ""), r.get("exitDate", ""),
                            r.get("held", 0), r.get("alpha", 0),
                            r.get("beta", 0), r.get("net", 0)))
        if not lines:
            lines.append("无信号 · 等价差张开到 %.1fσ" % k)
        b["list"].config(text="\n".join(lines))

    def _close(self):
        self._stop = True
        self.root.destroy()

    def run(self):
        self.root.mainloop()


_lock_sock = None


def acquire_single():
    """单实例：占住 8898，已有窗口就拒绝再开一个"""
    global _lock_sock
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 8898))
        s.listen(1)
        _lock_sock = s
        return True
    except OSError:
        return False


if __name__ == "__main__":
    if not acquire_single():
        r = tk.Tk()
        r.withdraw()
        from tkinter import messagebox
        messagebox.showinfo("黄金套利", "看板已经在运行了，请找到刚才那个窗口。")
        r.destroy()
        sys.exit(0)
    if not ensure_server():
        r = tk.Tk()
        r.withdraw()
        from tkinter import messagebox
        messagebox.showerror("黄金套利", "服务启动失败，请查看 server.log")
        r.destroy()
        sys.exit(1)
    Board().run()
