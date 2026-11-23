#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
T+0 ETF 筛选：按「1 档成本 / 日振幅」找日内最有空间的标的
=================================================================
日内交易的生死线只有一个比值：

    成本占振幅的比例 = (1 档价差 + 佣金) / 日振幅

518880 实测：1 档 0.0121% ÷ 日振幅 0.85% = 1.4%
  → 一天全部的波动，只有 1.4% 能被成本吃掉，看起来还行；
  → 但实际能抓到的只是其中一小段（我测过技术指标只有 0.006% 的信息）。

所以这里筛的不是"能不能赚"，而是"哪个标的的波动相对成本足够大"。
价格越高的 ETF，1 档 0.001 元占价格的比例越小 → 成本越轻。
"""
import csv
import os
import sys

sys.path.insert(0, r"C:\Users\44924\Desktop\stockdb\pybao")
from stockdb import init            # noqa: E402

OUT = os.path.join("log", "t0pool")

# T+0 品种候选（跨境 / 商品 / 债券 / 货币）
CAND = {
    # 跨境（QDII，T+0）
    "513050": "中概互联网ETF", "513100": "纳指ETF", "513500": "标普500ETF",
    "513180": "恒生科技ETF", "513330": "恒生互联网ETF", "513520": "日经ETF",
    "513030": "德国ETF", "513080": "法国ETF", "159920": "恒生ETF",
    "159941": "纳指ETF(深)", "159866": "日经ETF(深)", "513880": "日经225ETF",
    # 商品（T+0）
    "518880": "黄金ETF", "518800": "黄金ETF国泰", "159934": "黄金ETF易方达",
    "159980": "有色ETF", "159981": "能源化工ETF", "159985": "豆粕ETF",
    "159975": "豆粕ETF(深)",
    # 债券（T+0）
    "511010": "国债ETF", "511260": "十年国债ETF", "511020": "活跃国债ETF",
    "511380": "可转债ETF", "511180": "上证可转债ETF", "511220": "城投债ETF",
    "511360": "短融ETF", "511090": "30年国债ETF", "511130": "30年国债指数ETF",
    # 货币（T+0，但波动极小，只做参照）
    "511990": "华宝添益", "511880": "银华日利",
}


def _to_dict(r):
    if isinstance(r, dict):
        return r
    try:
        v = list(r)
        return v[0] if v and isinstance(v[0], dict) else None
    except Exception:
        return None


def main():
    os.makedirs(OUT, exist_ok=True)
    rd = init(host="127.0.0.1", port=7899, password="")
    rows = []

    print("逐个取日线（近 60 日算振幅）...")
    for code, name in CAND.items():
        try:
            raw = list(rd.vals("日k", code, "*"))
        except Exception:
            continue
        if not raw or len(raw) < 40:
            continue
        recs = []
        for r in raw:
            try:
                d = str(r["date"])
                recs.append((d, float(r["high"]), float(r["low"]),
                             float(r["close"]), float(r["volume"])))
            except (KeyError, ValueError):
                continue
        recs.sort(key=lambda x: x[0])
        if len(recs) < 40:
            continue
        last = recs[-1]
        price = last[3]
        if price <= 0:
            continue
        # 近 60 日振幅均值（(high-low)/close）
        win = recs[-60:]
        amp = sum((h - l) / c for _, h, l, c, _ in win if c > 0) / len(win) * 100
        # 近 60 日平均成交额（volume * close 近似）
        amt = sum(v * c for _, _, _, c, v in win) / len(win)
        tick_pct = 0.001 / price * 100          # 1 档占价格
        comm = 0.010                            # 佣金双边（万0.5免五）
        cost = tick_pct + comm
        rows.append({
            "code": code, "name": name, "price": price,
            "tick": tick_pct, "cost": cost, "amp": amp,
            "ratio": cost / amp * 100 if amp > 0 else 999,
            "amt": amt, "days": len(recs), "last": last[0],
        })

    if not rows:
        print("没取到数据")
        return

    rows.sort(key=lambda x: x["ratio"])
    print("\n" + "=" * 96)
    print("按「成本 / 日振幅」从优到劣排序（ratio 越小，日内空间越大）")
    print("=" * 96)
    print("  %-8s %-18s %8s %9s %9s %9s %10s %8s"
          % ("代码", "名称", "价格", "1档成本", "总成本", "日振幅", "成本/振幅", "成交额亿"))
    print("  " + "-" * 92)
    for r in rows:
        flag = "★" if r["ratio"] < 8 and r["amp"] > 0.3 else (
            "△" if r["ratio"] < 20 else "×")
        print("  %-8s %-18s %8.3f %8.4f%% %8.4f%% %8.3f%% %8.1f%% %8.1f  %s"
              % (r["code"], r["name"][:16], r["price"], r["tick"], r["cost"],
                 r["amp"], r["ratio"], r["amt"] / 1e8, flag))

    # 存一份
    fn = os.path.join(OUT, "t0_rank.csv")
    with open(fn, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    print("\n已存 %s" % fn)
    print("★ = 成本占比 < 8% 且日均振幅 > 0.3%　△ = 尚可　× = 成本过重或波动过小")


if __name__ == "__main__":
    main()
