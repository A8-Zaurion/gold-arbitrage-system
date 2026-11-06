"""
中途查看秒级采样结果（不打断正在运行的 probe_second.py）

用法：
    python analyze_second.py
"""
import csv
import os

import probe_second as P

ROOT = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(ROOT, "log")

# 取最新一份日志
cands = []
if os.path.isdir(LOG_DIR):
    cands = sorted(f for f in os.listdir(LOG_DIR) if f.startswith("probe_") and f.endswith(".csv"))
if not cands:
    raise SystemExit("log/ 下还没有采样日志，先运行 probe_second.py")
CSV_PATH = os.path.join(LOG_DIR, cands[-1])
print("分析日志:", cands[-1])

raw = list(csv.reader(open(CSV_PATH, encoding="utf-8")))
if len(raw) < 2:
    raise SystemExit("CSV 还没数据")

rows = []
for r in raw[1:]:
    if len(r) < 5:
        continue
    try:
        rows.append((
            float(r[0]),
            float(r[1]) if r[1] else None,
            r[2] or None,
            float(r[3]) if r[3] else None,
            r[4] or None,
        ))
    except ValueError:
        continue

P.rows = rows
print(f"读取 {len(rows)} 条采样")
P.analyze()
