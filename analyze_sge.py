"""中途查看上海金采样结果"""
import csv
import os
import datetime
import probe_sge as P

ROOT = os.path.dirname(os.path.abspath(__file__))
path = os.path.join(ROOT, "log", "sge_%s.csv" % datetime.date.today().strftime("%Y%m%d"))

if not os.path.exists(path):
    raise SystemExit("还没有 sge 日志")

raw = list(csv.reader(open(path, encoding="utf-8")))
if len(raw) < 2:
    raise SystemExit("日志还没数据")

rows = []
for r in raw[1:]:
    if len(r) < 7:
        continue
    try:
        rows.append((
            float(r[0]),
            float(r[1]) if r[1] else None,
            r[2] or None,
            float(r[3]) if r[3] else None,
            r[4] or None,
            float(r[5]) if r[5] else None,
            r[6] or None,
        ))
    except ValueError:
        continue

print("日志 %d 条" % len(rows))
P.analyze(rows)
