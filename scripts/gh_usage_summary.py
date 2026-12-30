#!/usr/bin/env python3
"""Turn gh-usage.csv samples into calls per hour (core and graphql).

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
    print("| 時刻 | core | graphql |\n|---|---|---|")
    for hour in sorted(core):
        print(f"| {hour} | {core[hour]} | {graphql.get(hour, 0)} |")
    hours = max(1, len(core))
    print(f"| 1 時間の平均 | {sum(core.values()) // hours} | {sum(graphql.values()) // hours} |")
    print(f"| 1 時間の最大 | {max(core.values())} | {max(graphql.values() or [0])} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
