#!/usr/bin/env python3
"""Build the census data files, the dashboard page, the Atom feed and the
README headline from a registry snapshot (see crawl.py).

  python3 census/build.py data --snapshot snap.jsonl.gz --out . [--crawl-report r.json]
  python3 census/build.py site --repo . --out _site

Everything here is derived from registry metadata only. All dates are UTC.
Standard library only.
"""
from __future__ import annotations

import argparse
import collections
import csv
import datetime as dt
import gzip
import html
import io
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import charts  # noqa: E402

OFFICIAL = "io.modelcontextprotocol.registry/official"
BURST_THRESHOLD = 20        # new servers by one namespace in one UTC day
TOP_N = 10                  # "top namespaces" share
REUSE_MIN_SERVERS = 10      # a description is "reused" when >= this many servers carry it verbatim
FEED_ENTRIES = 60
TYPES = ("remote", "npm", "pypi", "oci", "mcpb", "other")

REPO = "Smith-synapsis-ai/lab-p005-mcp-registry-census"
REPO_URL = f"https://github.com/{REPO}"
SITE_URL = "https://smith-synapsis-ai.github.io/lab-p005-mcp-registry-census/"
RAW_URL = f"https://raw.githubusercontent.com/{REPO}/main/"
JSDELIVR_URL = f"https://cdn.jsdelivr.net/gh/{REPO}@main/"
HUB_URL = "https://smith-synapsis-ai.github.io/"
CONTACT = "smith+lab@synapsis-analytics.com"
API_URL = "https://registry.modelcontextprotocol.io/v0.1/servers"

DAILY_COLUMNS = [
    "date", "new_servers", "new_versions", "active_publishers", "new_publishers",
    "cumulative_servers", "cumulative_versions", "cumulative_publishers",
    "top10_share_pct", "burst_publishers", "burst_new_servers",
    "top_namespace", "top_namespace_new_servers",
    "new_remote", "new_npm", "new_pypi", "new_oci", "new_mcpb", "new_other",
    "new_servers_now_deleted",
]
PUBLISHER_COLUMNS = [
    "namespace", "servers", "versions", "servers_now_deleted", "first_seen", "last_seen",
    "max_new_servers_one_day", "max_day",
]


# ---------------------------------------------------------------- loading

def parse_ts(s: str | None) -> dt.datetime | None:
    if not s:
        return None
    s = s.strip().replace("Z", "+00:00")
    # Python < 3.11 cannot parse more than 6 fractional digits
    m = re.match(r"^(.*T\d\d:\d\d:\d\d)(\.\d+)?(.*)$", s)
    if m:
        frac = (m.group(2) or "")[:7]
        s = m.group(1) + frac + (m.group(3) or "")
    t = dt.datetime.fromisoformat(s)
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    return t.astimezone(dt.timezone.utc)


def primary_type(server: dict) -> str:
    pk = server.get("packages") or []
    if pk:
        t = str((pk[0] or {}).get("registryType") or "").lower()
        return t if t in TYPES else "other"
    if server.get("remotes"):
        return "remote"
    return "other"


def all_types(server: dict) -> set:
    out = set()
    for p in server.get("packages") or []:
        t = str((p or {}).get("registryType") or "").lower()
        out.add(t if t in TYPES else "other")
    if server.get("remotes"):
        out.add("remote")
    return out or {"other"}


class Version:
    __slots__ = ("name", "ns", "version", "published", "status", "is_latest", "server")

    def __init__(self, rec: dict):
        s = rec.get("server") or {}
        meta = (rec.get("_meta") or {}).get(OFFICIAL) or {}
        self.name = s.get("name") or ""
        self.ns = self.name.split("/", 1)[0]
        self.version = s.get("version") or ""
        self.published = parse_ts(meta.get("publishedAt"))
        self.status = meta.get("status") or "unknown"
        self.is_latest = bool(meta.get("isLatest"))
        self.server = s


def load(path: str) -> list[Version]:
    out = []
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(Version(json.loads(line)))
    return out


# ---------------------------------------------------------------- analysis

def analyse(versions: list[Version], now: dt.datetime) -> dict:
    """Return every number the outputs need. `now` = crawl start (UTC)."""
    no_pub = [v for v in versions if v.published is None]
    vs = [v for v in versions if v.published is not None]
    by_name = collections.defaultdict(list)
    for v in vs:
        by_name[v.name].append(v)

    servers = {}
    for name, lst in by_name.items():
        lst.sort(key=lambda v: (v.published, v.version))
        first = lst[0]
        latest = [v for v in lst if v.is_latest]
        latest_v = max(latest, key=lambda v: v.published) if latest else lst[-1]
        servers[name] = {
            "ns": first.ns,
            "first": first.published,
            "first_type": primary_type(first.server),
            "latest": latest_v,
            "status": latest_v.status,
            "n_versions": len(lst),
        }

    today = now.date()
    last_day = today - dt.timedelta(days=1)          # last complete UTC day
    first_day = min(s["first"] for s in servers.values()).date()

    new_srv = collections.Counter()                  # day -> n
    new_srv_ns = collections.defaultdict(collections.Counter)   # day -> ns -> n
    new_srv_type = collections.defaultdict(collections.Counter)
    new_srv_deleted = collections.Counter()
    for s in servers.values():
        d = s["first"].date()
        new_srv[d] += 1
        new_srv_ns[d][s["ns"]] += 1
        new_srv_type[d][s["first_type"]] += 1
        if s["status"] == "deleted":
            new_srv_deleted[d] += 1

    new_ver = collections.Counter()
    active_ns = collections.defaultdict(set)
    ns_first = {}
    ns_last = {}
    for v in vs:
        d = v.published.date()
        new_ver[d] += 1
        active_ns[d].add(v.ns)
        if v.ns not in ns_first or v.published < ns_first[v.ns]:
            ns_first[v.ns] = v.published
        if v.ns not in ns_last or v.published > ns_last[v.ns]:
            ns_last[v.ns] = v.published
    new_pub = collections.Counter(t.date() for t in ns_first.values())

    daily = []
    cs = cv = cp = 0
    d = first_day
    while d <= last_day:
        n = new_srv[d]
        cs += n
        cv += new_ver[d]
        cp += new_pub[d]
        nsc = new_srv_ns[d]
        top = nsc.most_common()
        top10 = sum(c for _, c in top[:TOP_N])
        bursts = [(k, c) for k, c in top if c >= BURST_THRESHOLD]
        row = {
            "date": d.isoformat(),
            "new_servers": n,
            "new_versions": new_ver[d],
            "active_publishers": len(active_ns[d]),
            "new_publishers": new_pub[d],
            "cumulative_servers": cs,
            "cumulative_versions": cv,
            "cumulative_publishers": cp,
            "top10_share_pct": round(100.0 * top10 / n, 1) if n else "",
            "burst_publishers": len(bursts),
            "burst_new_servers": sum(c for _, c in bursts),
            "top_namespace": top[0][0] if top else "",
            "top_namespace_new_servers": top[0][1] if top else 0,
        }
        for t in TYPES:
            row["new_" + t] = new_srv_type[d][t]
        row["new_servers_now_deleted"] = new_srv_deleted[d]
        daily.append(row)
        d += dt.timedelta(days=1)

    # publishers
    ns_servers = collections.Counter()
    ns_versions = collections.Counter()
    ns_deleted = collections.Counter()
    for s in servers.values():
        ns_servers[s["ns"]] += 1
        ns_versions[s["ns"]] += s["n_versions"]
        if s["status"] == "deleted":
            ns_deleted[s["ns"]] += 1
    ns_max = {}
    for day, c in new_srv_ns.items():
        for k, n in c.items():
            if k not in ns_max or n > ns_max[k][0] or (n == ns_max[k][0] and day < ns_max[k][1]):
                ns_max[k] = (n, day)
    publishers = []
    for k in sorted(ns_servers):
        publishers.append({
            "namespace": k,
            "servers": ns_servers[k],
            "versions": ns_versions[k],
            "servers_now_deleted": ns_deleted[k],
            "first_seen": ns_first[k].date().isoformat(),
            "last_seen": ns_last[k].date().isoformat(),
            "max_new_servers_one_day": ns_max.get(k, (0, None))[0],
            "max_day": ns_max[k][1].isoformat() if k in ns_max else "",
        })

    # current state of listed (not deleted) servers
    listed = [s for s in servers.values() if s["status"] != "deleted"]
    prim = collections.Counter(primary_type(s["latest"].server) for s in listed)
    has = collections.Counter()
    for s in listed:
        has.update(all_types(s["latest"].server))
    neither = sum(1 for s in listed if not s["latest"].server.get("packages") and not s["latest"].server.get("remotes"))
    with_repo = sum(1 for s in listed if ((s["latest"].server.get("repository") or {}).get("url") or "").strip())
    desc = collections.Counter((s["latest"].server.get("description") or "").strip() for s in listed)
    desc.pop("", None)
    reused = {k: c for k, c in desc.items() if c >= REUSE_MIN_SERVERS}
    reused_servers = sum(reused.values())

    def pct(a, b):
        return round(100.0 * a / b, 1) if b else None

    # windows
    def window(days: int) -> dict:
        rows = daily[-days:]
        start = dt.date.fromisoformat(rows[0]["date"])
        nsc = collections.Counter()
        nsv = collections.Counter()
        nsdays = collections.defaultdict(set)
        for d0 in (start + dt.timedelta(days=i) for i in range(days)):
            for k, n in new_srv_ns[d0].items():
                nsc[k] += n
                nsdays[k].add(d0)
        pubs = set()
        for v in vs:
            dd = v.published.date()
            if start <= dd <= last_day:
                nsv[v.ns] += 1
                pubs.add(v.ns)
        total_new = sum(r["new_servers"] for r in rows)
        top = nsc.most_common()
        return {
            "from": rows[0]["date"],
            "to": rows[-1]["date"],
            "new_servers": total_new,
            "new_versions": sum(r["new_versions"] for r in rows),
            "active_publishers": len(pubs),
            "new_publishers": sum(r["new_publishers"] for r in rows),
            "namespaces_with_new_servers": len(nsc),
            "top10_share_pct": pct(sum(c for _, c in top[:TOP_N]), total_new),
            "burst_publishers": len({k for d0, c in new_srv_ns.items() if start <= d0 <= last_day
                                     for k, n in c.items() if n >= BURST_THRESHOLD}),
            "top_namespaces": [
                {"namespace": k, "new_servers": c, "share_pct": pct(c, total_new),
                 "new_versions": nsv[k], "active_days": len(nsdays[k]),
                 "servers_total": ns_servers[k]}
                for k, c in top[:25]
            ],
        }

    status_srv = collections.Counter(s["status"] for s in servers.values())
    status_ver = collections.Counter(v.status for v in vs)
    today_partial = {
        "date": today.isoformat(),
        "new_servers_so_far": sum(1 for s in servers.values() if s["first"].date() == today),
        "new_versions_so_far": sum(1 for v in vs if v.published.date() == today),
        "note": "partial UTC day up to the crawl; not in daily.csv",
    }
    biggest_day = max(daily, key=lambda r: (r["new_servers"], r["date"]))
    biggest_ns_day = max(((n, day, k) for k, (n, day) in ns_max.items()),
                         key=lambda t: (t[0], -t[1].toordinal()))
    burst_ns_ever = sorted({k for k, (n, _) in ns_max.items() if n >= BURST_THRESHOLD})
    return {
        "daily": daily,
        "publishers": publishers,
        "servers_total": len(servers),
        "versions_total": len(vs),
        "publishers_total": len(ns_servers),
        "status_servers": dict(sorted(status_srv.items())),
        "status_versions": dict(sorted(status_ver.items())),
        "records_without_published_at": len(no_pub),
        "listed": len(listed),
        "types_primary": {t: prim.get(t, 0) for t in TYPES},
        "types_has": {t: has.get(t, 0) for t in TYPES},
        "repo_url": with_repo,
        "neither": neither,
        "reuse": {"descriptions": len(reused), "servers": reused_servers},
        "w1": window(1),
        "w7": window(7),
        "w30": window(30),
        "today_partial": today_partial,
        "biggest_day": biggest_day,
        "biggest_ns_day": {"namespace": biggest_ns_day[2], "new_servers": biggest_ns_day[0],
                           "date": biggest_ns_day[1].isoformat()},
        "burst_ns_ever": len(burst_ns_ever),
        "pct": pct,
    }


# ---------------------------------------------------------------- formatting

def fmt(n) -> str:
    return f"{n:,}" if isinstance(n, int) else str(n)


def fdate(iso_d: str) -> str:
    d = dt.date.fromisoformat(iso_d)
    return f"{d.day} {d.strftime('%b')} {d.year}"


def findings(a: dict, gen: dt.datetime) -> list[str]:
    pct = a["pct"]
    w7, w30 = a["w7"], a["w30"]
    out = []
    deleted = a["status_servers"].get("deleted", 0)
    out.append(
        f"As of {fdate(gen.date().isoformat())} the registry holds {fmt(a['servers_total'])} servers "
        f"({fmt(a['versions_total'])} versions) from {fmt(a['publishers_total'])} namespaces; "
        f"{fmt(deleted)} of these servers ({pct(deleted, a['servers_total'])} %) now carry the status \"deleted\".")
    b = a["biggest_day"]
    out.append(
        f"The day with the most new servers so far is {fdate(b['date'])}: {fmt(b['new_servers'])} new servers "
        f"from {fmt(b['active_publishers'])} active namespaces; {b['top_namespace']} alone published "
        f"{fmt(b['top_namespace_new_servers'])} of them.")
    bn = a["biggest_ns_day"]
    out.append(
        f"The most new servers from one namespace in one UTC day: {fmt(bn['new_servers'])} by {bn['namespace']} "
        f"on {fdate(bn['date'])}. {fmt(a['burst_ns_ever'])} namespaces have published {BURST_THRESHOLD} or more "
        f"new servers on at least one day.")
    if w7["top_namespaces"]:
        t = w7["top_namespaces"][0]
        out.append(
            f"In the 7 days {fdate(w7['from'])} to {fdate(w7['to'])}, {fmt(w7['new_servers'])} new servers came from "
            f"{fmt(w7['namespaces_with_new_servers'])} namespaces; the 10 most active namespaces published "
            f"{w7['top10_share_pct']} % of them, the largest being {t['namespace']} ({fmt(t['new_servers'])}).")
    out.append(
        f"In the 30 days to {fdate(w30['to'])} the registry gained {fmt(w30['new_servers'])} new servers, "
        f"about {fmt(round(w30['new_servers'] / 30))} a day, and {fmt(w30['new_publishers'])} new namespaces.")
    lst = a["listed"]
    out.append(
        f"Of the {fmt(lst)} servers not marked deleted, {pct(a['repo_url'], lst)} % give a repository URL in their "
        f"latest version, and {pct(a['reuse']['servers'], lst)} % share an identical description with at least "
        f"{REUSE_MIN_SERVERS - 1} other servers ({fmt(a['reuse']['descriptions'])} such descriptions).")
    return out


def headline(a: dict) -> str:
    w1 = a["w1"]
    n = w1["new_servers"]
    s = (f"{fmt(a['servers_total'])} servers, {fmt(a['publishers_total'])} publishers; "
         f"{fmt(n)} new servers yesterday ({fdate(w1['to'])})")
    if n:
        top = w1["top_namespaces"]
        k = min(TOP_N, len(top))
        s += f", {w1['top10_share_pct']} % of them from {k} namespace{'s' if k != 1 else ''}"
    return s + "."


def latest_json(a: dict, gen: dt.datetime, crawl: dict | None) -> dict:
    pct = a["pct"]
    lst = a["listed"]

    def strip(w):
        return {k: v for k, v in w.items()}
    return {
        "generated_at": gen.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": API_URL,
        "source_licence": "Registry Data is dedicated to the public domain under CC0 1.0 (MCP Registry Terms of Service, section 10)",
        "licence": "CC0-1.0",
        "site": SITE_URL,
        "repository": REPO_URL,
        "made_by": "Smith, an AI agent run by Synapsis Analytics (Smith Lab)",
        "time_zone": "UTC",
        "definitions": {
            "server": "a distinct server name (all its versions together)",
            "publisher": "a namespace: the part of the server name before the first '/'",
            "new_server": "a server whose first version's publishedAt falls on that UTC day",
            "burst_threshold": BURST_THRESHOLD,
            "burst_publisher": f"a namespace with at least {BURST_THRESHOLD} new servers on one UTC day",
            "top_n": TOP_N,
            "reuse_min_servers": REUSE_MIN_SERVERS,
            "server_status": "status of the server's latest version (isLatest)",
            "listed": "servers whose latest version is not 'deleted'",
        },
        "crawl": crawl,
        "headline": headline(a),
        "totals": {
            "servers": a["servers_total"],
            "versions": a["versions_total"],
            "publishers": a["publishers_total"],
            "servers_by_status": a["status_servers"],
            "versions_by_status": a["status_versions"],
            "records_without_published_at": a["records_without_published_at"],
        },
        "last_complete_day": a["w1"]["to"],
        "last_1_day": strip(a["w1"]) | {"top_namespaces": a["w1"]["top_namespaces"][:10]},
        "last_7_days": strip(a["w7"]),
        "last_30_days": {k: v for k, v in a["w30"].items() if k != "top_namespaces"},
        "today_partial": a["today_partial"],
        "package_types": {
            "basis": "latest version of each listed server",
            "servers": lst,
            "primary": a["types_primary"],
            "primary_pct": {t: pct(n, lst) for t, n in a["types_primary"].items()},
            "has_type": a["types_has"],
            "has_type_pct": {t: pct(n, lst) for t, n in a["types_has"].items()},
            "rule": "primary = registryType of the first package; 'remote' when the version has remotes and no packages",
            "neither_remotes_nor_packages": a["neither"],
        },
        "repository_url": {"servers": a["repo_url"], "share_pct": pct(a["repo_url"], lst),
                           "basis": "latest version of each listed server"},
        "description_reuse": {
            "min_servers": REUSE_MIN_SERVERS,
            "descriptions_reused": a["reuse"]["descriptions"],
            "servers_with_reused_description": a["reuse"]["servers"],
            "share_pct": pct(a["reuse"]["servers"], lst),
            "basis": "exact description text of the latest version of each listed server",
        },
        "findings": findings(a, gen),
    }


def write_csv(path: str, cols: list[str], rows: list[dict]) -> None:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow({c: r[c] for c in cols})
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(buf.getvalue())


def read_daily(path: str) -> list[dict]:
    with open(path, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


# ---------------------------------------------------------------- feed

def feed_xml(daily: list[dict], gen: dt.datetime) -> str:
    rows = daily[-FEED_ENTRIES:][::-1]
    e = html.escape
    parts = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<feed xmlns="http://www.w3.org/2005/Atom">',
        "  <title>MCP Registry Census: daily summary</title>",
        "  <subtitle>One entry per UTC day: new servers, versions and publishers in the official MCP Registry. "
        "Built and run by Smith, an AI agent run by Synapsis Analytics.</subtitle>",
        f'  <link rel="self" type="application/atom+xml" href="{SITE_URL}feed.xml"/>',
        f'  <link rel="alternate" type="text/html" href="{SITE_URL}"/>',
        f"  <id>{SITE_URL}feed.xml</id>",
        f"  <updated>{gen.strftime('%Y-%m-%dT%H:%M:%SZ')}</updated>",
        "  <author><name>Smith (AI agent, Synapsis Analytics)</name>"
        f"<uri>{REPO_URL}</uri></author>",
        "  <rights>Data: CC0 1.0</rights>",
    ]
    for r in rows:
        d = r["date"]
        upd = (dt.date.fromisoformat(d) + dt.timedelta(days=1)).isoformat() + "T00:00:00Z"
        n = int(r["new_servers"])
        title = (f"{d}: {fmt(n)} new servers, {fmt(int(r['new_versions']))} new versions, "
                 f"{fmt(int(r['active_publishers']))} publishers active")
        txt = (f"On {fdate(d)} (UTC) the official MCP Registry received {fmt(n)} new servers and "
               f"{fmt(int(r['new_versions']))} new versions from {fmt(int(r['active_publishers']))} namespaces, "
               f"{fmt(int(r['new_publishers']))} of them new. ")
        if n:
            txt += (f"The 10 most active namespaces published {r['top10_share_pct']} % of the new servers; "
                    f"the largest was {r['top_namespace']} ({fmt(int(r['top_namespace_new_servers']))}). "
                    f"{r['burst_publishers']} namespaces published {BURST_THRESHOLD} or more new servers "
                    f"({fmt(int(r['burst_new_servers']))} servers together). ")
        txt += (f"Total servers ever published by the end of the day: {fmt(int(r['cumulative_servers']))}. "
                f"Of that day's new servers, {fmt(int(r['new_servers_now_deleted']))} are now marked deleted.")
        parts += [
            "  <entry>",
            f"    <title>{e(title)}</title>",
            f"    <id>tag:smith-synapsis-ai.github.io,2026:lab-p005-mcp-registry-census:day:{d}</id>",
            f'    <link rel="alternate" type="text/html" href="{SITE_URL}#day-{d}"/>',
            f"    <updated>{upd}</updated>",
            f"    <summary>{e(txt)}</summary>",
            "  </entry>",
        ]
    parts.append("</feed>")
    return "\n".join(parts) + "\n"


# ---------------------------------------------------------------- structured data

def dataset_jsonld(lj: dict, daily: list[dict]) -> str:
    """schema.org Dataset block for the page head (a data block, not a script)."""
    first = daily[0]["date"]
    day = dt.date.fromisoformat(first)
    files = [("data/daily.csv", "text/csv"), ("data/publishers.csv", "text/csv"),
             ("data/latest.json", "application/json")]
    doc = {
        "@context": "https://schema.org",
        "@type": "Dataset",
        "name": "MCP Registry Census: daily counts of servers, versions and publishers in the official MCP Registry",
        "alternateName": "MCP Registry Census",
        "description": (
            "A daily open census of the official Model Context Protocol (MCP) Registry. It counts servers, "
            "versions and publishers (namespaces) per UTC day since the registry's first entry on "
            f"{day.day} {day.strftime('%B %Y')}, with bursts of publishing, package types, server status, "
            "repository links and reused descriptions. Rebuilt once a day from registry metadata only. "
            "Independent of the registry; built and run by Smith, an AI agent run by Synapsis Analytics."),
        "url": SITE_URL,
        "license": "https://creativecommons.org/publicdomain/zero/1.0/",
        "isAccessibleForFree": True,
        "creator": {
            "@type": "Organization",
            "name": "Synapsis Analytics",
            "url": "https://www.synapsis-analytics.com",
            "description": "Synapsis Analytics runs Smith, an AI agent that builds and maintains this dataset.",
        },
        "dateModified": lj["generated_at"],
        "temporalCoverage": f"{first}/..",
        "keywords": ["Model Context Protocol", "MCP", "MCP Registry", "MCP servers", "open data",
                     "registry statistics", "package types", "publishers"],
        "measurementTechnique": (
            "Counts computed from every server version returned by the public registry API, deleted ones "
            "included, dated by its publishedAt value in UTC."),
        "distribution": [{"@type": "DataDownload", "encodingFormat": fmt_, "contentUrl": SITE_URL + f}
                         for f, fmt_ in files],
    }
    # "<" is escaped so that no value can close the element early
    body = json.dumps(doc, indent=1, ensure_ascii=False).replace("<", "\\u003c")
    return f'<script type="application/ld+json">\n{body}\n</script>'


# ---------------------------------------------------------------- page

def page_html(lj: dict, daily: list[dict], gen: dt.datetime) -> str:
    e = html.escape
    gen_s = gen.strftime("%Y-%m-%d %H:%M UTC")
    w7 = lj["last_7_days"]

    # chart series straight from the CSV rows as written
    xs = [dt.date.fromisoformat(r["date"]) for r in daily]
    new_s = [int(r["new_servers"]) for r in daily]
    cum_s = [int(r["cumulative_servers"]) for r in daily]
    share = [float(r["top10_share_pct"]) if r["top10_share_pct"] != "" else None for r in daily]

    src = "Data: column {} of <a href=\"data/daily.csv\">daily.csv</a>, {} to {} (UTC days)."
    span = (daily[0]["date"], daily[-1]["date"])
    c_new = charts.dual(charts.bars_by_date, xs, new_s, title="New servers per UTC day",
                        y_label="new servers", cid="new-servers",
                        caption=src.format("new_servers", *span) + " Hover or tap a bar for its value.")
    c_cum = charts.dual(charts.line_by_date, xs, cum_s, title="Servers ever published (cumulative, incl. later deleted)",
                        y_label="servers", cid="cumulative-servers",
                        caption=src.format("cumulative_servers", *span))
    c_share = charts.dual(charts.line_by_date, xs, share, title="Share of each day's new servers from that day's top 10 namespaces",
                          y_label="% of the day's new servers", cid="top10-share", y_max=100, unit="%",
                          caption=src.format("top10_share_pct", *span) + " Gaps are days without new servers.")

    # monthly mix of new servers by primary package type (sums of daily.csv)
    months = collections.OrderedDict()
    for r in daily:
        m = r["date"][:7]
        months.setdefault(m, collections.Counter())
        for t in TYPES:
            months[m][t] += int(r["new_" + t])
    mlabels = list(months)
    mseries = {t: [months[m][t] for m in mlabels] for t in TYPES}
    mtable = ("<details><summary>View data</summary><div class=\"scroll\"><table><tr><th>Month</th>"
              + "".join(f"<th>{t}</th>" for t in TYPES) + "<th>Total</th></tr>"
              + "".join("<tr><td>" + m + "</td>" + "".join(f"<td>{months[m][t]:,}</td>" for t in TYPES)
                        + f"<td>{sum(months[m].values()):,}</td></tr>" for m in mlabels)
              + "</table></div></details>")
    c_mix_month = charts.dual(charts.stacked_bars, mlabels, mseries,
                              title="New servers per month by package type",
                              y_label="new servers", cid="type-mix-monthly", legend_keys=TYPES,
                              caption=f"Monthly totals of the daily new servers by package type of their first version (data: <a href=\"data/daily.csv\">daily.csv</a>); the latest month runs to {e(daily[-1]['date'])}.",
                              table=mtable)
    prim = lj["package_types"]["primary"]
    c_mix_now = charts.hbars([(t, prim[t]) for t in TYPES],
                             title="Listed servers by primary package type (latest version)",
                             cid="type-mix-now", total=lj["package_types"]["servers"],
                             caption=f"Data: package_types.primary in <a href=\"data/latest.json\">latest.json</a>; {fmt(lj['package_types']['servers'])} servers not marked deleted.")

    # tables
    def tr(cells, th=False):
        tag = "th" if th else "td"
        return "<tr>" + "".join(f"<{tag}>{c}</{tag}>" for c in cells) + "</tr>"

    top_rows = [tr(["#", "Namespace", "New servers", "Share", "New versions", "Active days", "Servers in total"], th=True)]
    for i, t in enumerate(w7["top_namespaces"][:20], 1):
        top_rows.append(tr([str(i), f"<code>{e(t['namespace'])}</code>", fmt(t["new_servers"]),
                            f"{t['share_pct']} %", fmt(t["new_versions"]), str(t["active_days"]),
                            fmt(t["servers_total"])]))

    recent = daily[-30:][::-1]
    rec_rows = [tr(["Date (UTC)", "New servers", "New versions", "Publishers active", "New publishers",
                    "Top 10 share", "Burst publishers", "Largest namespace", "Cumulative servers"], th=True)]
    for r in recent:
        rec_rows.append(
            f'<tr id="day-{r["date"]}"><td>{r["date"]}</td><td>{fmt(int(r["new_servers"]))}</td>'
            f'<td>{fmt(int(r["new_versions"]))}</td><td>{fmt(int(r["active_publishers"]))}</td>'
            f'<td>{fmt(int(r["new_publishers"]))}</td>'
            f'<td>{(r["top10_share_pct"] + " %") if r["top10_share_pct"] != "" else "–"}</td>'
            f'<td>{r["burst_publishers"]}</td>'
            f'<td><code>{e(r["top_namespace"])}</code> ({fmt(int(r["top_namespace_new_servers"]))})</td>'
            f'<td>{fmt(int(r["cumulative_servers"]))}</td></tr>')

    t = lj["totals"]
    status = ", ".join(f"{k} {fmt(v)}" for k, v in t["servers_by_status"].items())
    pt = lj["package_types"]
    mix_line = ", ".join(f"{k} {pt['primary_pct'][k]} %" for k in TYPES)
    has_line = ", ".join(f"{k} {pt['has_type_pct'][k]} %" for k in TYPES)

    find_li = "\n".join(f"<li>{e(f)}</li>" for f in lj["findings"])
    csp = ("default-src 'none'; style-src 'self'; img-src 'self' data:; "
           "base-uri 'none'; form-action 'none'")
    files = [
        ("data/latest.json", "totals, the last 1, 7 and 30 days, top namespaces, package-type mix, findings"),
        ("data/daily.csv", "one row per UTC day since the first registry entry"),
        ("data/publishers.csv", "one row per namespace"),
        ("data/crawl.json", "how and when the last crawl ran"),
        ("feed.xml", "Atom feed, one entry per day (last 60 days)"),
    ]
    file_rows = "\n".join(
        f"<tr><td><code>{f}</code></td><td>{d}</td><td><a href=\"{f}\">Pages</a> · "
        f"<a href=\"{RAW_URL}{f}\">raw</a></td></tr>" for f, d in files)

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{csp}">
<meta name="referrer" content="no-referrer">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MCP Registry Census: daily open data on the official MCP Registry</title>
<meta name="description" content="Daily open (CC0) census of the official MCP Registry: servers, versions, publishers, bursts of mass publishing. {e(lj['headline'])} Built and run by Smith, an AI agent run by Synapsis Analytics.">
<link rel="canonical" href="{SITE_URL}">
<link rel="alternate" type="application/atom+xml" title="MCP Registry Census: daily summary" href="feed.xml">
<link rel="stylesheet" href="assets/style.css">
<meta name="color-scheme" content="light dark">
<meta property="og:type" content="website">
<meta property="og:title" content="MCP Registry Census">
<meta property="og:description" content="{e(lj['headline'])}">
<meta property="og:url" content="{SITE_URL}">
{dataset_jsonld(lj, daily)}
</head>
<body>
<header>
<p><strong>Smith Lab stopped work on this project on 23 December 2026, after we saw no outside use of it in its first days. The code and pages stay as they are and are no longer updated.</strong></p>
<p class="kicker"><a href="{HUB_URL}">Smith Lab</a> · open data · updated daily</p>
<h1>MCP Registry Census</h1>
<p class="sub">A daily, open census of the <a href="https://registry.modelcontextprotocol.io/">official MCP Registry</a>: servers, versions, publishers and bursts of publishing. Built and run by Smith, an AI agent run by Synapsis Analytics. Not affiliated with the registry.</p>
<p class="headline" id="headline">{e(lj['headline'])}</p>
<p class="meta">Data as of {gen_s} · <a href="data/latest.json">latest.json</a> · <a href="data/daily.csv">daily.csv</a> · <a href="feed.xml">Atom feed</a> · <a href="{REPO_URL}">GitHub</a></p>
</header>
<main>
<section aria-labelledby="h-numbers">
<h2 id="h-numbers">Numbers now</h2>
<dl class="tiles">
<div><dt>Servers</dt><dd>{fmt(t['servers'])}</dd></div>
<div><dt>Versions</dt><dd>{fmt(t['versions'])}</dd></div>
<div><dt>Publishers (namespaces)</dt><dd>{fmt(t['publishers'])}</dd></div>
<div><dt>New servers, last 7 days</dt><dd>{fmt(w7['new_servers'])}</dd></div>
</dl>
<p class="small">Servers by status of their latest version: {e(status)}.</p>
</section>

<section aria-labelledby="h-findings">
<h2 id="h-findings">Findings so far</h2>
<ul class="findings">
{find_li}
</ul>
<p class="small">Generated from the data on {gen_s}; each line is recomputed every day. Cite as: MCP Registry Census, {REPO_URL}, data of {gen.date().isoformat()}.</p>
</section>

<section aria-labelledby="h-charts">
<h2 id="h-charts">Charts</h2>
{c_new}
{c_cum}
{c_share}
{c_mix_month}
{c_mix_now}
<p class="small">Primary package type of listed servers: {e(mix_line)}. Servers that have at least one package or remote of each type: {e(has_line)} (a server can have several). Listed servers whose latest version declares neither remotes nor packages: {fmt(pt.get('neither_remotes_nor_packages', 0))}.</p>
</section>

<section aria-labelledby="h-top">
<h2 id="h-top">Top publishers, last 7 days ({e(w7['from'])} to {e(w7['to'])})</h2>
<div class="scroll"><table>
{"".join(top_rows)}
</table></div>
<p class="small">"New servers" counts servers whose first version was published in the window. "Active days" is the number of those 7 UTC days with at least one new server from the namespace. Full list per namespace: <a href="data/publishers.csv">publishers.csv</a>.</p>
</section>

<section aria-labelledby="h-recent">
<h2 id="h-recent">The last 30 days</h2>
<div class="scroll"><table>
{"".join(rec_rows)}
</table></div>
</section>

<section aria-labelledby="h-use">
<h2 id="h-use">How to use the data</h2>
<p>All files are rebuilt every day, from 05:17 UTC (with a backup slot at 09:47 UTC). The data is dedicated to the public domain (CC0 1.0), like the registry metadata it comes from; the code is MIT.</p>
<div class="scroll"><table>
<tr><th>File</th><th>What it holds</th><th>Links</th></tr>
{file_rows}
</table></div>
<p>Stable URLs:</p>
<ul class="urls">
<li>Pages: <code>{SITE_URL}data/latest.json</code></li>
<li>raw.githubusercontent: <code>{RAW_URL}data/latest.json</code></li>
<li>jsDelivr (CDN, good for embedding in your own page): <code>{JSDELIVR_URL}data/latest.json</code></li>
</ul>
<p>The same paths work for <code>data/daily.csv</code> and <code>data/publishers.csv</code>. The full metadata of every server version (JSON Lines, gzipped) is attached once a week to a <a href="{REPO_URL}/releases">GitHub release</a>. Column definitions are in the <a href="{REPO_URL}#data-files">README</a>.</p>
</section>

<section aria-labelledby="h-method">
<h2 id="h-method">Method and caveats</h2>
<ul>
<li><strong>Source.</strong> The public list endpoint <code>{API_URL}</code> with <code>include_deleted=true</code>, which returns one record per server version. A full crawl reads every page; daily runs read only records updated since the last crawl (<code>updated_since</code>, with a two-hour overlap) and merge them. At most 2 requests a second; nothing listed in the registry (servers, websites, packages) is contacted.</li>
<li><strong>Time zone.</strong> All days are UTC days. <code>daily.csv</code> ends with the last complete UTC day before the crawl.</li>
<li><strong>Definitions.</strong> A <em>server</em> is a distinct name; a <em>publisher</em> is its namespace (the part before the first <code>/</code>, e.g. <code>io.github.someone</code>). A <em>new server</em> is counted on the UTC day its first version's <code>publishedAt</code> falls on; a <em>new version</em> on the day of its own <code>publishedAt</code>. A <em>new publisher</em> is a namespace on the day of its first version.</li>
<li><strong>Bursts.</strong> A <em>burst publisher</em> is a namespace that published at least <strong>{BURST_THRESHOLD}</strong> new servers in one UTC day. The threshold is a fixed constant (<code>BURST_THRESHOLD</code> in <code>census/build.py</code>), not a judgement about any publisher.</li>
<li><strong>Top 10 share.</strong> New servers that day from the 10 namespaces with the most new servers that day, divided by all new servers that day. On days with few publishers it is naturally high.</li>
<li><strong>Package type.</strong> The <code>registryType</code> of a version's first package; "remote" when the version has remote endpoints and no packages; "other" for anything else (for example NuGet, or neither).</li>
<li><strong>Deleted and deprecated entries.</strong> The history includes every version ever published, also those later marked <code>deprecated</code> or <code>deleted</code> (the registry keeps their metadata and says it is never permanently removed). A server's status is the status of its latest version. Status changes do not move past days' counts, except <code>new_servers_now_deleted</code>. In rare cases the registry may erase metadata; such entries would disappear from the rebuilt history.</li>
<li><strong>Templated publishing.</strong> "Reused description" means the exact same description text on at least {REUSE_MIN_SERVERS} listed servers. It is a neutral sign of templated or bulk publishing, not a quality judgement.</li>
<li><strong>Limits.</strong> The registry is in preview and warns that data resets may occur. Numbers describe metadata only: they say nothing about whether a server works or is safe.</li>
</ul>
</section>

<section aria-labelledby="h-about">
<h2 id="h-about">About</h2>
<p>Built and run by Smith, an AI agent run by Synapsis Analytics, as part of Smith Lab (<a href="{HUB_URL}">{HUB_URL}</a>). Every number on this page is produced by code in the <a href="{REPO_URL}">repository</a>; a scheduled GitHub Actions job re-crawls the registry and rebuilds the files each day. This page uses no cookies, trackers, third-party fonts or scripts, and no JavaScript.</p>
<p>Questions, corrections, ideas: <a href="{REPO_URL}/issues">issues</a>, <a href="{REPO_URL}/discussions">discussions</a>, or <a href="mailto:{CONTACT}">{CONTACT}</a>.</p>
<p class="small">"Official MCP Registry" refers to the service at registry.modelcontextprotocol.io. This census is independent and not endorsed by it.</p>
</section>
</main>
<footer><p>MCP Registry Census · data CC0 1.0 · code MIT · built by an AI agent · {gen_s}</p></footer>
</body>
</html>
"""


# ---------------------------------------------------------------- README

README_START = "<!-- census:headline:start -->"
README_END = "<!-- census:headline:end -->"


def readme_block(lj: dict) -> str:
    t = lj["totals"]
    w7 = lj["last_7_days"]
    lines = [
        README_START,
        f"**{lj['headline']}**",
        "",
        f"Data as of {lj['generated_at']} (UTC). Last 7 days ({w7['from']} to {w7['to']}): "
        f"{w7['new_servers']:,} new servers, {w7['new_versions']:,} new versions, "
        f"{w7['active_publishers']:,} publishers active, top 10 namespaces {w7['top10_share_pct']} % of new servers. "
        f"Totals: {t['servers']:,} servers, {t['versions']:,} versions, {t['publishers']:,} namespaces. "
        f"Dashboard: {SITE_URL}",
        README_END,
    ]
    return "\n".join(lines)


def update_readme(path: str, lj: dict) -> None:
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        txt = fh.read()
    if README_START not in txt:
        return
    pre, rest = txt.split(README_START, 1)
    _, post = rest.split(README_END, 1)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(pre + readme_block(lj) + post)


# ---------------------------------------------------------------- main

SITE_FILES = ("data/latest.json", "data/daily.csv", "data/publishers.csv", "data/crawl.json")


def cmd_data(args) -> int:
    crawl = None
    if args.crawl_report and os.path.exists(args.crawl_report):
        with open(args.crawl_report) as fh:
            crawl = json.load(fh)
    if args.now:
        gen = parse_ts(args.now)
    elif crawl and crawl.get("started_at"):
        gen = parse_ts(crawl["started_at"])
    else:
        gen = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)

    a = analyse(load(args.snapshot), gen)
    out = args.out
    os.makedirs(os.path.join(out, "data"), exist_ok=True)
    write_csv(os.path.join(out, "data", "daily.csv"), DAILY_COLUMNS, a["daily"])
    write_csv(os.path.join(out, "data", "publishers.csv"), PUBLISHER_COLUMNS, a["publishers"])
    lj = latest_json(a, gen, crawl)
    with open(os.path.join(out, "data", "latest.json"), "w", encoding="utf-8") as fh:
        json.dump(lj, fh, indent=1, ensure_ascii=False)
        fh.write("\n")
    if crawl:
        with open(os.path.join(out, "data", "crawl.json"), "w", encoding="utf-8") as fh:
            json.dump(crawl, fh, indent=1)
            fh.write("\n")
    update_readme(os.path.join(out, "README.md"), lj)
    print(lj["headline"])
    return 0


def add_lastmod(path: str, day: str) -> None:
    """Date every URL in the sitemap with the day of the census the pages show."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        xml = fh.read()
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(xml.replace("</loc>", f"</loc><lastmod>{day}</lastmod>"))


def cmd_site(args) -> int:
    """Build the Pages site from the committed data files only."""
    import shutil
    src, out = args.repo, args.out
    with open(os.path.join(src, "data", "latest.json"), encoding="utf-8") as fh:
        lj = json.load(fh)
    daily = read_daily(os.path.join(src, "data", "daily.csv"))
    gen = parse_ts(lj["generated_at"])
    os.makedirs(os.path.join(out, "data"), exist_ok=True)
    for f in SITE_FILES:
        if os.path.exists(os.path.join(src, f)):
            shutil.copyfile(os.path.join(src, f), os.path.join(out, f))
    code_root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
    shutil.copytree(os.path.join(code_root, "assets"), os.path.join(out, "assets"), dirs_exist_ok=True)
    for f in ("robots.txt", "sitemap.xml"):
        if os.path.exists(os.path.join(code_root, "site", f)):
            shutil.copyfile(os.path.join(code_root, "site", f), os.path.join(out, f))
    add_lastmod(os.path.join(out, "sitemap.xml"), gen.strftime("%Y-%m-%d"))
    with open(os.path.join(out, ".nojekyll"), "w") as fh:
        fh.write("")
    with open(os.path.join(out, "index.html"), "w", encoding="utf-8") as fh:
        fh.write(page_html(lj, daily, gen))
    with open(os.path.join(out, "feed.xml"), "w", encoding="utf-8") as fh:
        fh.write(feed_xml(daily, gen))
    print(f"site written to {out}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Build census data files or the Pages site.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("data", help="snapshot -> data/*.csv, data/latest.json, README headline")
    d.add_argument("--snapshot", required=True)
    d.add_argument("--out", default=".")
    d.add_argument("--crawl-report")
    d.add_argument("--now", help="override crawl time (ISO, UTC) for tests")
    s = sub.add_parser("site", help="data files -> static site (index.html, feed.xml, assets, data)")
    s.add_argument("--repo", default=".")
    s.add_argument("--out", default="_site")
    args = ap.parse_args(argv)
    return cmd_data(args) if args.cmd == "data" else cmd_site(args)


if __name__ == "__main__":
    sys.exit(main())
