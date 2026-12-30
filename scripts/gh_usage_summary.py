#!/usr/bin/env python3
"""Turn gh-usage.csv samples into GitHub usage per hour: core = REST calls, graphql = points.

GitHub resets each quota once an hour (the `reset` column). Within one reset window the
growth of `used` is the number of calls; across a reset we count the new window from 0.
"""

from __future__ import annotations

import csv
import sys
from collections import defaultdict
from datetime import datetime


def calls(rows: list[dict], kind: str) -> dict[str, int]:
    per_hour: dict[str, int] = defaultdict(int)
    previous = None
    for row in rows:
        used, reset = int(float(row[f"{kind}_used"])), row[f"{kind}_reset"]
        hour = datetime.fromtimestamp(float(row["time"])).strftime("%m-%d %H:00")
        if previous is None:
            delta = 0
        elif reset == previous[1]:
            delta = max(0, used - previous[0])
        else:
            delta = used  # new window started at 0
        per_hour[hour] += delta
        previous = (used, reset)
    return dict(per_hour)


def main(path: str) -> int:
    with open(path, encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    if len(rows) < 2:
        print("まだ 2 回以上の記録がありません")
        return 0
    core, graphql = calls(rows, "core"), calls(rows, "graphql")
    print("| 時刻 | core（回） | graphql（ポイント） |\n|---|---|---|")
    for hour in sorted(core):
        print(f"| {hour} | {core[hour]} | {graphql.get(hour, 0)} |")
    first, last = float(rows[0]["time"]), float(rows[-1]["time"])
    elapsed_hours = max((last - first) / 3600, 1 / 60)
    gaps = sum(1 for a, b in zip(rows, rows[1:]) if float(b["time"]) - float(a["time"]) > 1.5 * interval(rows))
    print(f"| 1 時間の平均 | {round(sum(core.values()) / elapsed_hours)} | {round(sum(graphql.values()) / elapsed_hours)} |")
    print(f"| 1 時間の最大 | {max(core.values())} | {max(graphql.values() or [0])} |")
    print(f"\n期間 {elapsed_hours:.1f} 時間・記録 {len(rows)} 回・抜け {gaps} 回（core は REST の回数、graphql は GitHub のポイント）")
    return 0


def interval(rows: list[dict]) -> float:
    """Typical gap between samples (median), to count missing ones."""
    gaps = sorted(float(b["time"]) - float(a["time"]) for a, b in zip(rows, rows[1:]))
    return gaps[len(gaps) // 2] if gaps else 300.0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: gh_usage_summary.py <gh-usage.csv>", file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1]))
