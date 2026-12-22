#!/usr/bin/env python3
"""Polite crawler for the official MCP Registry list endpoint.

Reads https://registry.modelcontextprotocol.io/v0.1/servers (every version,
deleted ones included) and keeps a local snapshot: one JSON object per
server version, JSON Lines, gzipped.

  full crawl:   python3 census/crawl.py --snapshot snap.jsonl.gz --full
  incremental:  python3 census/crawl.py --snapshot snap.jsonl.gz

An incremental run uses `updated_since` with the checkpoint stored next to
the snapshot (minus an overlap), follows every cursor with the same filters,
merges by (name, version) and saves the new checkpoint only after all pages
were applied, as the registry's aggregator guide recommends.

Only registry metadata is read. Nothing listed in it (remote MCP URLs,
websites, package registries) is ever contacted.

Standard library only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
import io
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE_URL = "https://registry.modelcontextprotocol.io/v0.1/servers"
USER_AGENT = ("smith-lab-mcp-registry-census/1.0 "
              "(+https://github.com/Smith-synapsis-ai/lab-p005-mcp-registry-census)")
PAGE_LIMIT = 100            # the API maximum
MIN_INTERVAL_S = 0.5        # at most 2 requests a second
MAX_PAGES = 12000           # hard cap per run (1.2 million records; about 3x the registry in Dec 2026)
MAX_TRIES = 7
OVERLAP = dt.timedelta(hours=3)
FULL_EVERY_DAYS = 28        # re-read everything now and then (catches erased entries)
TIMEOUT_S = 90
OFFICIAL = "io.modelcontextprotocol.registry/official"


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Fetcher:
    def __init__(self, min_interval: float = MIN_INTERVAL_S, log=print):
        self.min_interval = min_interval
        self.last = 0.0
        self.requests = 0
        self.retries = 0
        self.log = log

    def get_json(self, url: str) -> dict:
        delay = 2.0
        for attempt in range(1, MAX_TRIES + 1):
            wait = self.min_interval - (time.monotonic() - self.last)
            if wait > 0:
                time.sleep(wait)
            self.last = time.monotonic()
            self.requests += 1
            req = urllib.request.Request(url, headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json",
                "Accept-Encoding": "gzip",
            })
            retry_after = None
            try:
                with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
                    raw = resp.read()
                    if resp.headers.get("Content-Encoding", "").lower() == "gzip":
                        raw = gzip.decompress(raw)
                    return json.loads(raw)
            except urllib.error.HTTPError as e:
                if e.code != 429 and e.code < 500:
                    body = e.read()[:300]
                    raise RuntimeError(f"HTTP {e.code} for {url}: {body!r}") from e
                retry_after = e.headers.get("Retry-After")
                why = f"HTTP {e.code}"
            except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError) as e:
                why = f"{type(e).__name__}: {e}"
            if attempt == MAX_TRIES:
                raise RuntimeError(f"giving up after {attempt} tries: {why} for {url}")
            sleep_s = delay
            if retry_after:
                try:
                    sleep_s = max(sleep_s, float(retry_after))
                except ValueError:
                    pass
            sleep_s = min(sleep_s, 300.0)
            self.retries += 1
            self.log(f"  retry {attempt}/{MAX_TRIES - 1} in {sleep_s:.0f}s ({why})")
            time.sleep(sleep_s)
            delay *= 2
        raise AssertionError("unreachable")


def crawl(fetcher: Fetcher, params: dict, max_pages: int = MAX_PAGES, log=print):
    """Yield every record of the list endpoint for fixed filters."""
    cursor = None
    seen_cursors = set()
    pages = 0
    while True:
        if pages >= max_pages:
            raise RuntimeError(f"page cap {max_pages} reached; refusing to continue")
        q = dict(params, limit=str(PAGE_LIMIT))
        if cursor:
            q["cursor"] = cursor
        data = fetcher.get_json(BASE_URL + "?" + urllib.parse.urlencode(q))
        pages += 1
        for rec in data.get("servers") or []:
            yield rec
        cursor = (data.get("metadata") or {}).get("nextCursor")
        if pages % 100 == 0:
            log(f"  {pages} pages, cursor {cursor}")
        if not cursor:
            break
        if cursor in seen_cursors:
            raise RuntimeError(f"cursor repeated: {cursor}")
        seen_cursors.add(cursor)


def key(rec: dict) -> tuple[str, str]:
    s = rec.get("server") or {}
    return (s.get("name") or "", s.get("version") or "")


def load_snapshot(path: str) -> dict:
    out = {}
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rec = json.loads(line)
                out[key(rec)] = rec
    return out


def save_snapshot(path: str, records: dict) -> None:
    tmp = path + ".tmp"
    buf = io.BytesIO()
    # mtime=0 and sorted keys make the file byte-identical for identical data
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0, compresslevel=9) as gz:
        for k in sorted(records):
            gz.write(json.dumps(records[k], ensure_ascii=False, sort_keys=True,
                                separators=(",", ":")).encode("utf-8"))
            gz.write(b"\n")
    with open(tmp, "wb") as fh:
        fh.write(buf.getvalue())
    os.replace(tmp, path)


def parse(ts: str) -> dt.datetime:
    ts = ts.strip().replace("Z", "+00:00")
    if "." in ts:  # trim to microseconds for older Pythons
        head, frac = ts.split(".", 1)
        digits = "".join(ch for ch in frac if ch.isdigit())
        tz = frac[len(digits):]
        ts = f"{head}.{digits[:6]}{tz}"
    t = dt.datetime.fromisoformat(ts)
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def newest_timestamp(snapshot: str) -> str:
    best = None
    for rec in load_snapshot(snapshot).values():
        m = (rec.get("_meta") or {}).get(OFFICIAL) or {}
        for k in ("updatedAt", "statusChangedAt", "publishedAt"):
            if m.get(k):
                t = parse(m[k])
                if best is None or t > best:
                    best = t
    if best is None:
        raise SystemExit("snapshot has no timestamps")
    return iso(best)


def state_path(snapshot: str) -> str:
    return snapshot + ".state.json"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--snapshot", required=True, help="path of the .jsonl.gz snapshot")
    ap.add_argument("--full", action="store_true", help="ignore the checkpoint and crawl everything")
    ap.add_argument("--max-pages", type=int, default=MAX_PAGES)
    ap.add_argument("--report", help="write a small JSON report of this crawl here")
    ap.add_argument("--full-every-days", type=int, default=FULL_EVERY_DAYS,
                    help="do a full crawl when the last one is older than this (0 = never)")
    args = ap.parse_args(argv)

    started = utcnow()
    log = lambda m: print(m, flush=True)
    state = {}
    if os.path.exists(state_path(args.snapshot)):
        with open(state_path(args.snapshot)) as fh:
            state = json.load(fh)
    have = os.path.exists(args.snapshot)
    if have and not state.get("checkpoint"):
        # snapshot without state (e.g. restored from a release asset): start
        # from the newest timestamp it contains; OVERLAP covers the crawl time
        state = {"checkpoint": newest_timestamp(args.snapshot), "last_full": None}
        log(f"no state file; checkpoint derived from snapshot: {state['checkpoint']}")
    mode = "full" if (args.full or not have or not state.get("checkpoint")) else "incremental"
    if mode == "incremental" and args.full_every_days:
        lf = state.get("last_full")
        if not lf or started - parse(lf) > dt.timedelta(days=args.full_every_days):
            mode = "full"
            log(f"last full crawl {lf or 'unknown'}: doing a full crawl")

    fetcher = Fetcher(log=log)
    if mode == "full":
        log(f"full crawl of {BASE_URL} (include_deleted=true)")
        records = {}
        for rec in crawl(fetcher, {"include_deleted": "true"}, args.max_pages, log):
            records[key(rec)] = rec
        changed = len(records)
    else:
        records = load_snapshot(args.snapshot)
        since = parse(state["checkpoint"]) - OVERLAP
        log(f"incremental crawl since {iso(since)} ({len(records)} records on file)")
        changed = 0
        # updated_since always includes deleted entries (OpenAPI spec)
        for rec in crawl(fetcher, {"updated_since": iso(since)}, args.max_pages, log):
            k = key(rec)
            if records.get(k) != rec:
                changed += 1
            records[k] = rec

    if not records:
        raise SystemExit("no records fetched; refusing to write an empty snapshot")
    save_snapshot(args.snapshot, records)
    finished = utcnow()
    new_state = {
        # the checkpoint is the start of this crawl: anything updated while we
        # paged is picked up next time thanks to the overlap
        "checkpoint": iso(started),
        "last_full": iso(started) if mode == "full" else state.get("last_full"),
        "records": len(records),
    }
    with open(state_path(args.snapshot), "w") as fh:
        json.dump(new_state, fh, indent=1)
    report = {
        "mode": mode,
        "started_at": iso(started),
        "finished_at": iso(finished),
        "requests": fetcher.requests,
        "retries": fetcher.retries,
        "records_changed": changed,
        "records_total": len(records),
        "last_full_crawl": new_state["last_full"],
        "user_agent": USER_AGENT,
    }
    if args.report:
        with open(args.report, "w") as fh:
            json.dump(report, fh, indent=1)
            fh.write("\n")
    log(json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
