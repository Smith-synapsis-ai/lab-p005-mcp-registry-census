#!/usr/bin/env python3
"""Consistency checks on the built data files. Exit 1 on any failure.

  python3 census/check.py [--repo .]

Checks: no gap days in daily.csv; it ends on the last complete UTC day;
cumulative columns equal the running sums; totals in latest.json agree with
daily.csv (plus the partial current day) and with publishers.csv.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import sys


def run(repo: str) -> list[str]:
    errs = []
    with open(os.path.join(repo, "data", "latest.json"), encoding="utf-8") as fh:
        lj = json.load(fh)
    with open(os.path.join(repo, "data", "daily.csv"), encoding="utf-8", newline="") as fh:
        daily = list(csv.DictReader(fh))
    with open(os.path.join(repo, "data", "publishers.csv"), encoding="utf-8", newline="") as fh:
        pubs = list(csv.DictReader(fh))

    dates = [dt.date.fromisoformat(r["date"]) for r in daily]
    for a, b in zip(dates, dates[1:]):
        if (b - a).days != 1:
            errs.append(f"gap or disorder in daily.csv between {a} and {b}")
    gen = dt.datetime.fromisoformat(lj["generated_at"].replace("Z", "+00:00"))
    if dates[-1] != gen.date() - dt.timedelta(days=1):
        errs.append(f"daily.csv ends {dates[-1]}, expected {gen.date() - dt.timedelta(days=1)}")
    if lj["last_complete_day"] != dates[-1].isoformat():
        errs.append("last_complete_day differs from the last row of daily.csv")

    for col, cum in (("new_servers", "cumulative_servers"), ("new_versions", "cumulative_versions"),
                     ("new_publishers", "cumulative_publishers")):
        run_sum = 0
        for r in daily:
            run_sum += int(r[col])
            if run_sum != int(r[cum]):
                errs.append(f"{cum} != running sum of {col} on {r['date']}")
                break
    for r in daily:
        types = sum(int(r["new_" + t]) for t in ("remote", "npm", "pypi", "oci", "mcpb", "other"))
        if types != int(r["new_servers"]):
            errs.append(f"package-type columns do not add up to new_servers on {r['date']}")
            break
        if int(r["new_servers"]) and r["top10_share_pct"] == "":
            errs.append(f"top10_share_pct missing on {r['date']}")
            break

    t = lj["totals"]
    tp = lj["today_partial"]
    last = daily[-1]
    if int(last["cumulative_servers"]) + tp["new_servers_so_far"] != t["servers"]:
        errs.append("totals.servers != cumulative_servers + today's partial new servers")
    if int(last["cumulative_versions"]) + tp["new_versions_so_far"] != t["versions"]:
        errs.append("totals.versions != cumulative_versions + today's partial new versions")
    if sum(t["servers_by_status"].values()) != t["servers"]:
        errs.append("servers_by_status does not add up to totals.servers")
    if len(pubs) != t["publishers"]:
        errs.append(f"publishers.csv has {len(pubs)} rows, totals.publishers is {t['publishers']}")
    if sum(int(p["servers"]) for p in pubs) != t["servers"]:
        errs.append("publishers.csv servers do not add up to totals.servers")
    if sum(int(p["versions"]) for p in pubs) != t["versions"]:
        errs.append("publishers.csv versions do not add up to totals.versions")
    w1 = lj["last_1_day"]
    if w1["new_servers"] != int(last["new_servers"]):
        errs.append("last_1_day.new_servers differs from the last row of daily.csv")
    w7 = lj["last_7_days"]
    if w7["new_servers"] != sum(int(r["new_servers"]) for r in daily[-7:]):
        errs.append("last_7_days.new_servers differs from daily.csv")
    return errs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=".")
    args = ap.parse_args(argv)
    errs = run(args.repo)
    for e in errs:
        print("FAIL:", e)
    if not errs:
        print("all checks passed")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
