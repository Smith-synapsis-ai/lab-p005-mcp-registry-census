"""Tests on a small synthetic snapshot. Run: python3 -m unittest discover -s tests"""
import csv
import datetime as dt
import gzip
import json
import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "census"))

import build  # noqa: E402
import check  # noqa: E402
import crawl  # noqa: E402

OFF = crawl.OFFICIAL


def rec(name, version, published, status="active", latest=True, packages=None, remotes=None,
        desc="d", repo=None):
    s = {"name": name, "version": version, "description": desc}
    if packages:
        s["packages"] = [{"registryType": p, "identifier": "x", "version": version} for p in packages]
    if remotes:
        s["remotes"] = [{"type": "streamable-http", "url": "https://example.invalid/mcp"}]
    if repo:
        s["repository"] = {"url": repo, "source": "github"}
    return {"server": s, "_meta": {OFF: {"status": status, "publishedAt": published,
                                         "updatedAt": published, "statusChangedAt": published,
                                         "isLatest": latest}}}


def sample():
    r = [
        rec("io.github.alice/one", "1.0.0", "2026-01-01T10:00:00Z", latest=False, packages=["npm"]),
        rec("io.github.alice/one", "1.1.0", "2026-01-03T10:00:00.123456789Z", packages=["npm"], repo="https://github.com/alice/one"),
        rec("com.example/remote", "0.1.0", "2026-01-03T23:59:59Z", remotes=True),
        rec("com.example/gone", "1.0.0", "2026-01-03T01:00:00Z", status="deleted", packages=["pypi"]),
        # today (partial day, 2026-01-05)
        rec("org.late/x", "1.0.0", "2026-01-05T01:00:00Z", packages=["oci"]),
    ]
    # a burst: 25 servers from one namespace on 2026-01-04, same description
    for i in range(25):
        r.append(rec(f"io.github.bulk/s{i:02d}", "1.0.0", f"2026-01-04T0{i % 10}:00:00Z",
                     packages=["mcpb"] if i % 2 else ["nuget"], desc="Same text"))
    return r


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.snap = os.path.join(self.tmp, "snap.jsonl.gz")
        crawl.save_snapshot(self.snap, {crawl.key(x): x for x in sample()})
        with open(os.path.join(self.tmp, "README.md"), "w") as fh:
            fh.write(f"x\n{build.README_START}\nold\n{build.README_END}\ny\n")
        self.assertEqual(build.main(["data", "--snapshot", self.snap, "--out", self.tmp,
                                     "--now", "2026-01-05T05:17:00Z"]), 0)
        self.site = os.path.join(self.tmp, "_site")
        self.assertEqual(build.main(["site", "--repo", self.tmp, "--out", self.site]), 0)
        with open(os.path.join(self.tmp, "data", "daily.csv")) as fh:
            self.daily = {r["date"]: r for r in csv.DictReader(fh)}
        with open(os.path.join(self.tmp, "data", "latest.json")) as fh:
            self.lj = json.load(fh)

    def test_daily_series(self):
        self.assertEqual(list(self.daily), ["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04"])
        d3 = self.daily["2026-01-03"]
        self.assertEqual(d3["new_servers"], "2")         # remote + gone (alice/one is from 1 Jan)
        self.assertEqual(d3["new_versions"], "3")
        self.assertEqual(d3["active_publishers"], "2")   # io.github.alice, com.example
        self.assertEqual(d3["new_publishers"], "1")
        self.assertEqual(d3["new_servers_now_deleted"], "1")
        self.assertEqual(self.daily["2026-01-02"]["top10_share_pct"], "")
        d4 = self.daily["2026-01-04"]
        self.assertEqual(d4["burst_publishers"], "1")
        self.assertEqual(d4["burst_new_servers"], "25")
        self.assertEqual(d4["top_namespace"], "io.github.bulk")
        self.assertEqual(d4["new_mcpb"], "12")
        self.assertEqual(d4["new_other"], "13")
        self.assertEqual(d4["cumulative_servers"], "28")

    def test_totals_and_mix(self):
        t = self.lj["totals"]
        self.assertEqual(t["servers"], 29)
        self.assertEqual(t["versions"], 30)
        self.assertEqual(t["publishers"], 4)
        self.assertEqual(t["servers_by_status"], {"active": 28, "deleted": 1})
        self.assertEqual(self.lj["today_partial"]["new_servers_so_far"], 1)
        pt = self.lj["package_types"]
        self.assertEqual(pt["servers"], 28)
        self.assertEqual(pt["primary"]["remote"], 1)
        self.assertEqual(pt["primary"]["npm"], 1)
        self.assertEqual(pt["primary"]["pypi"], 0)       # the pypi server is deleted
        self.assertEqual(self.lj["repository_url"]["servers"], 1)
        self.assertEqual(pt["neither_remotes_nor_packages"], 0)
        self.assertEqual(self.lj["description_reuse"]["servers_with_reused_description"], 25)
        self.assertEqual(self.lj["last_1_day"]["top_namespaces"][0]["namespace"], "io.github.bulk")
        self.assertIn("29 servers, 4 publishers; 25 new servers yesterday", self.lj["headline"])
        self.assertGreaterEqual(len(self.lj["findings"]), 3)

    def test_checks_pass(self):
        self.assertEqual(check.run(self.tmp), [])

    def test_publishers(self):
        with open(os.path.join(self.tmp, "data", "publishers.csv")) as fh:
            p = {r["namespace"]: r for r in csv.DictReader(fh)}
        self.assertEqual(p["io.github.bulk"]["max_new_servers_one_day"], "25")
        self.assertEqual(p["io.github.bulk"]["max_day"], "2026-01-04")
        self.assertEqual(p["io.github.alice"]["versions"], "2")
        self.assertEqual(p["io.github.alice"]["first_seen"], "2026-01-01")
        self.assertEqual(p["com.example"]["servers_now_deleted"], "1")

    def test_feed_and_page(self):
        root = ET.parse(os.path.join(self.site, "feed.xml")).getroot()
        ns = "{http://www.w3.org/2005/Atom}"
        entries = root.findall(ns + "entry")
        self.assertEqual(len(entries), 4)
        self.assertTrue(entries[0].find(ns + "title").text.startswith("2026-01-04: 25 new servers"))
        with open(os.path.join(self.site, "index.html")) as fh:
            page = fh.read()
        self.assertIn('rel="alternate" type="application/atom+xml"', page)
        self.assertIn("Content-Security-Policy", page)
        # no JavaScript: the only script element is the JSON-LD data block
        self.assertEqual(page.count("<script"), 1)
        self.assertEqual(page.count('<script type="application/ld+json">'), 1)
        ld = json.loads(page.split('<script type="application/ld+json">')[1].split("</script>")[0])
        self.assertEqual(ld["@type"], "Dataset")
        self.assertTrue(50 <= len(ld["description"]) <= 5000)
        self.assertEqual(ld["dateModified"], "2026-01-05T05:17:00Z")
        self.assertEqual(ld["temporalCoverage"], "2026-01-01/..")
        for d in ld["distribution"]:
            self.assertTrue(os.path.exists(os.path.join(self.site, d["contentUrl"].split(build.SITE_URL)[1])))
        self.assertNotIn("jsdelivr.net/gh/Smith-synapsis-ai/lab-p005-mcp-registry-census@main/data/latest.json\"", page)
        self.assertIn("AI agent run by Synapsis Analytics", page)
        self.assertTrue(os.path.exists(os.path.join(self.site, "data", "latest.json")))
        with open(os.path.join(self.tmp, "README.md")) as fh:
            self.assertIn("29 servers, 4 publishers", fh.read())

    def test_sitemap_has_the_census_day(self):
        ns = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
        urls = ET.parse(os.path.join(self.site, "sitemap.xml")).getroot().findall(ns + "url")
        self.assertTrue(urls)
        for u in urls:
            self.assertEqual(u.find(ns + "lastmod").text, "2026-01-05")

    def test_check_detects_gap(self):
        path = os.path.join(self.tmp, "data", "daily.csv")
        with open(path) as fh:
            lines = fh.readlines()
        with open(path, "w") as fh:
            fh.writelines(lines[:2] + lines[3:])
        self.assertTrue(any("gap" in e for e in check.run(self.tmp)))


class FakeFetcher:
    def __init__(self, pages):
        self.pages = pages
        self.urls = []
        self.requests = self.retries = 0

    def get_json(self, url):
        self.urls.append(url)
        self.requests += 1
        return self.pages[len(self.urls) - 1]


class CrawlTests(unittest.TestCase):
    def test_cursor_paging_and_same_filters(self):
        a, b = rec("a/x", "1", "2026-01-01T00:00:00Z"), rec("b/y", "1", "2026-01-01T00:00:00Z")
        f = FakeFetcher([{"servers": [a], "metadata": {"nextCursor": "a/x:1", "count": 1}},
                         {"servers": [b], "metadata": {"count": 1}}])
        out = list(crawl.crawl(f, {"include_deleted": "true"}, 10, log=lambda m: None))
        self.assertEqual([crawl.key(r) for r in out], [("a/x", "1"), ("b/y", "1")])
        self.assertIn("include_deleted=true", f.urls[1])
        self.assertIn("cursor=a%2Fx%3A1", f.urls[1])

    def test_page_cap(self):
        page = {"servers": [], "metadata": {"nextCursor": "c"}}
        f = FakeFetcher([page, {"servers": [], "metadata": {"nextCursor": "d"}}])
        with self.assertRaises(RuntimeError):
            list(crawl.crawl(f, {}, 1, log=lambda m: None))

    def test_repeated_cursor_stops(self):
        page = {"servers": [], "metadata": {"nextCursor": "c"}}
        f = FakeFetcher([page, page, page])
        with self.assertRaises(RuntimeError):
            list(crawl.crawl(f, {}, 10, log=lambda m: None))

    def test_snapshot_roundtrip_is_deterministic(self):
        tmp = tempfile.mkdtemp()
        recs = {crawl.key(x): x for x in sample()}
        p1, p2 = os.path.join(tmp, "a.gz"), os.path.join(tmp, "b.gz")
        crawl.save_snapshot(p1, recs)
        crawl.save_snapshot(p2, dict(reversed(list(recs.items()))))
        with open(p1, "rb") as f1, open(p2, "rb") as f2:
            self.assertEqual(f1.read(), f2.read())
        self.assertEqual(crawl.load_snapshot(p1), recs)
        self.assertEqual(crawl.newest_timestamp(p1), "2026-01-05T01:00:00Z")

    def test_parse_nanoseconds(self):
        t = crawl.parse("2026-12-19T09:34:45.961138123Z")
        self.assertEqual(t.tzinfo, dt.timezone.utc)
        self.assertEqual(build.parse_ts("2026-12-19T09:34:45.961138123Z").microsecond, 961138)


if __name__ == "__main__":
    unittest.main()
