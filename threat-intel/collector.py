#!/usr/bin/env python3
"""Threat intel collector: pulls fresh vulnerability signals into one data.json.

Sources (each one is optional, a failed source is recorded and skipped):
  - CISA KEV catalog (exploited in the wild)          cisa.gov, GitHub mirror as fallback
  - CVE List V5 delta log (every new CVE, ~hourly)     github.com/CVEProject/cvelistV5
  - CISA ADP "vulnrichment" SSVC exploitation flags    inside the CVE records
  - New GitHub PoC repos per CVE                       github.com/nomi-sec/PoC-in-GitHub
  - EPSS exploit probability                           api.first.org
  - Security news and researcher RSS feeds             see FEEDS below

Standard library only. Usage:
  python3 collector.py --out data.json [--days 3] [--poc-dir ./PoC-in-GitHub]
"""
import argparse, concurrent.futures as cf, datetime as dt, json, math, os, re
import subprocess, sys, tempfile, urllib.request, xml.etree.ElementTree as ET

UA = {"User-Agent": "threat-intel-portal-collector/1.0"}
KEV_URLS = [
    "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json",
    "https://raw.githubusercontent.com/cisagov/kev-data/main/known_exploited_vulnerabilities.json",
]
DELTA_URL = "https://raw.githubusercontent.com/CVEProject/cvelistV5/main/cves/deltaLog.json"
RAW_CVE = "https://raw.githubusercontent.com/CVEProject/cvelistV5/main/cves/{y}/{b}xxx/{id}.json"
POC_REPO = "https://github.com/nomi-sec/PoC-in-GitHub.git"
EPSS_URL = "https://api.first.org/data/v1/epss?cve={ids}"
FEEDS = [
    ("BleepingComputer", "https://www.bleepingcomputer.com/feed/"),
    ("The Hacker News", "https://feeds.feedburner.com/TheHackersNews"),
    ("SecurityWeek", "https://www.securityweek.com/feed/"),
    ("CISA advisories", "https://www.cisa.gov/cybersecurity-advisories/all.xml"),
    ("watchTowr Labs", "https://labs.watchtowr.com/rss/"),
    ("Rapid7", "https://www.rapid7.com/blog/rss/"),
    ("ProjectDiscovery", "https://blog.projectdiscovery.io/rss/"),
    ("GreyNoise", "https://www.greynoise.io/blog/rss.xml"),
    ("Hacker News (security)", "https://hnrss.org/newest?q=CVE+OR+exploit+OR+vulnerability&points=20"),
]
CVE_RE = re.compile(r"CVE-\d{4}-\d{4,7}", re.I)
NOW = dt.datetime.now(dt.timezone.utc)
errors = {}


def get(url, timeout=30):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def get_json(url, timeout=30):
    return json.loads(get(url, timeout))


def parse_time(s):
    if not s:
        return None
    s = s.strip().replace("Z", "+00:00")
    try:
        t = dt.datetime.fromisoformat(s)
    except ValueError:
        try:
            from email.utils import parsedate_to_datetime
            t = parsedate_to_datetime(s)
        except Exception:
            return None
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


# ---------- KEV ----------
def load_kev():
    errs = []
    for url in KEV_URLS:
        try:
            return get_json(url, 60)
        except Exception as e:
            errs.append(f"{url}: {e}")
    errors["kev"] = errs
    return None


# ---------- CVE records ----------
def cve_url(cid):
    _, y, n = cid.split("-")
    return RAW_CVE.format(y=y, b=str(int(n) // 1000), id=cid)


def parse_cve(rec):
    meta = rec.get("cveMetadata", {})
    cna = rec.get("containers", {}).get("cna", {})
    out = {
        "id": meta.get("cveId"),
        "state": meta.get("state"),
        "published": meta.get("datePublished"),
        "assigner": meta.get("assignerShortName"),
        "title": cna.get("title"),
    }
    desc = [d.get("value", "") for d in cna.get("descriptions", []) if d.get("lang", "").startswith("en")]
    out["desc"] = (desc[0] if desc else "")[:420]
    aff = cna.get("affected", [])
    if aff:
        out["vendor"] = aff[0].get("vendor")
        out["product"] = aff[0].get("product")
    cwes = []
    for pt in cna.get("problemTypes", []):
        for d in pt.get("descriptions", []):
            if d.get("cweId"):
                cwes.append(d["cweId"])
    out["cwe"] = cwes[:3]

    def best_cvss(metrics):
        for key in ("cvssV4_0", "cvssV3_1", "cvssV3_0", "cvssV2_0"):
            for m in metrics:
                if key in m and m[key].get("baseScore") is not None:
                    return m[key]["baseScore"], m[key].get("baseSeverity"), key
        return None

    c = best_cvss(cna.get("metrics", []))
    for adp in rec.get("containers", {}).get("adp", []):
        if adp.get("providerMetadata", {}).get("shortName") != "CISA-ADP":
            continue
        if not c:
            c = best_cvss(adp.get("metrics", []))
        for m in adp.get("metrics", []):
            o = m.get("other", {})
            if o.get("type") == "ssvc":
                for opt in o.get("content", {}).get("options", []):
                    for k, v in opt.items():
                        out["ssvc_" + k.lower().replace(" ", "_")] = v
    if c:
        out["cvss"], out["severity"], out["cvss_ver"] = c
    out["refs"] = [r.get("url") for r in cna.get("references", [])[:3] if r.get("url")]
    return out


def fetch_cves(ids):
    res = {}

    def one(cid):
        try:
            return cid, parse_cve(get_json(cve_url(cid), 30))
        except Exception as e:
            return cid, None

    with cf.ThreadPoolExecutor(48) as ex:
        for cid, rec in ex.map(one, sorted(ids)):
            if rec and rec.get("state") == "PUBLISHED":
                res[cid] = rec
    return res


# ---------- PoC-in-GitHub ----------
def load_pocs(poc_dir, since):
    years = [str(NOW.year), str(NOW.year - 1)]
    if not poc_dir:
        poc_dir = os.path.join(tempfile.gettempdir(), "PoC-in-GitHub")
        if not os.path.isdir(poc_dir):
            subprocess.run(["git", "clone", "-q", "--depth", "1", "--filter=blob:none", "--sparse", POC_REPO, poc_dir], check=True)
            subprocess.run(["git", "-C", poc_dir, "sparse-checkout", "set", *years], check=True)
        else:
            subprocess.run(["git", "-C", poc_dir, "pull", "-q"], check=False)
    repos = []
    for y in years:
        d = os.path.join(poc_dir, y)
        if not os.path.isdir(d):
            continue
        for fn in os.listdir(d):
            if not fn.endswith(".json"):
                continue
            try:
                items = json.load(open(os.path.join(d, fn)))
            except Exception:
                continue
            cid = fn[:-5].upper()
            for it in items:
                t = parse_time(it.get("created_at"))
                if t and t >= since and not it.get("fork"):
                    repos.append({
                        "cve": cid, "repo": it.get("full_name"), "url": it.get("html_url"),
                        "desc": (it.get("description") or "")[:240], "created": it.get("created_at"),
                        "stars": it.get("stargazers_count", 0), "forks": it.get("forks_count", 0),
                    })
    repos.sort(key=lambda r: r["created"], reverse=True)
    return repos


# ---------- EPSS ----------
def load_epss(ids):
    out = {}
    ids = sorted(ids)
    for i in range(0, len(ids), 100):
        try:
            d = get_json(EPSS_URL.format(ids=",".join(ids[i:i + 100])), 30)
            for row in d.get("data", []):
                out[row["cve"]] = [float(row["epss"]), float(row["percentile"])]
        except Exception as e:
            errors.setdefault("epss", []).append(str(e))
            break
    return out


# ---------- News ----------
def load_news(since):
    items = []

    def one(src):
        name, url = src
        try:
            root = ET.fromstring(get(url, 20))
        except Exception as e:
            return name, None, str(e)
        got = []
        for el in root.iter():
            tag = el.tag.split("}")[-1]
            if tag not in ("item", "entry"):
                continue
            f = {c.tag.split("}")[-1]: c for c in el}
            title = (f.get("title").text or "").strip() if f.get("title") is not None else ""
            link = ""
            if f.get("link") is not None:
                link = f["link"].text or f["link"].get("href") or ""
            when = None
            for k in ("pubDate", "published", "updated", "date"):
                if f.get(k) is not None and f[k].text:
                    when = parse_time(f[k].text)
                    if when:
                        break
            summ = ""
            for k in ("description", "summary", "content"):
                if f.get(k) is not None and f[k].text:
                    summ = re.sub(r"<[^>]+>", " ", f[k].text)
                    break
            if when and when < since:
                continue
            got.append({
                "source": name, "title": title[:220], "url": link.strip(),
                "time": when.isoformat() if when else None,
                "cves": sorted({c.upper() for c in CVE_RE.findall(title + " " + summ)}),
            })
        return name, got[:25], None

    with cf.ThreadPoolExecutor(10) as ex:
        for name, got, err in ex.map(one, FEEDS):
            if err:
                errors.setdefault("news_feeds", []).append(f"{name}: {err}")
            else:
                items.extend(got)
    if not items and errors.get("news_feeds"):
        errors["news"] = errors["news_feeds"]
    items.sort(key=lambda x: x["time"] or "", reverse=True)
    return items


# ---------- Scoring ----------
def score(c, kev_recent, poc_by, news_by, epss):
    s, why = 0.0, []
    cid = c["id"]
    if cid in kev_recent:
        s += 50; why.append("added to CISA KEV")
    ex = (c.get("ssvc_exploitation") or "").lower()
    if ex == "active":
        s += 35; why.append("CISA: exploited")
    elif ex == "poc":
        s += 15; why.append("CISA: public PoC")
    pocs = poc_by.get(cid, [])
    if pocs:
        stars = sum(p["stars"] for p in pocs)
        s += 10 + 5 * min(len(pocs), 6) + 4 * math.log1p(stars)
        why.append(f"{len(pocs)} new GitHub PoC repo" + ("s" if len(pocs) > 1 else ""))
    n = len(news_by.get(cid, []))
    if n:
        s += 8 * min(n, 4); why.append(f"in {n} news item" + ("s" if n > 1 else ""))
    if c.get("cvss"):
        s += 3 * float(c["cvss"])
    if (c.get("ssvc_automatable") or "").lower() == "yes":
        s += 5; why.append("automatable")
    if cid in epss:
        s += 40 * epss[cid][0]
        if epss[cid][0] >= 0.1:
            why.append(f"EPSS {epss[cid][0]:.0%}")
    t = parse_time(c.get("published"))
    if t and (NOW - t).days <= 3:
        s += 8
    return round(s, 1), why


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data.json")
    ap.add_argument("--days", type=int, default=3, help="days of new CVEs to pull")
    ap.add_argument("--poc-days", type=int, default=14)
    ap.add_argument("--kev-days", type=int, default=60)
    ap.add_argument("--poc-dir")
    a = ap.parse_args()

    kev = load_kev() or {"vulnerabilities": []}
    kev_since = (NOW - dt.timedelta(days=a.kev_days)).date().isoformat()
    kev_list = sorted([v for v in kev["vulnerabilities"] if v["dateAdded"] >= kev_since],
                      key=lambda v: v["dateAdded"], reverse=True)
    kev_recent = {v["cveID"] for v in kev_list if v["dateAdded"] >= (NOW - dt.timedelta(days=14)).date().isoformat()}
    print(f"KEV: {len(kev_list)} added in {a.kev_days} days", file=sys.stderr)

    new_ids, daily = set(), {}
    try:
        delta = get_json(DELTA_URL, 120)
        cut = NOW - dt.timedelta(days=a.days)
        for d in delta:
            t = parse_time(d["fetchTime"])
            day = t.date().isoformat()
            daily[day] = daily.get(day, 0) + len(d.get("new", []))
            if t >= cut:
                new_ids.update(x["cveId"] for x in d.get("new", []))
    except Exception as e:
        errors["cvelist"] = [str(e)]
    print(f"CVE list: {len(new_ids)} new in {a.days} days", file=sys.stderr)

    try:
        pocs = load_pocs(a.poc_dir, NOW - dt.timedelta(days=a.poc_days))
    except Exception as e:
        pocs, errors["poc"] = [], [str(e)]
    poc_by = {}
    for p in pocs:
        poc_by.setdefault(p["cve"], []).append(p)
    print(f"PoC repos: {len(pocs)} for {len(poc_by)} CVEs", file=sys.stderr)

    news = load_news(NOW - dt.timedelta(days=7))
    news_by = {}
    for n in news:
        for c in n["cves"]:
            news_by.setdefault(c, []).append(n)
    print(f"News: {len(news)} items", file=sys.stderr)

    want = new_ids | {v["cveID"] for v in kev_list} | set(poc_by) | set(news_by)
    cves = fetch_cves(want)
    print(f"Fetched {len(cves)} CVE records", file=sys.stderr)

    epss = load_epss(list(cves))
    for cid, c in cves.items():
        if cid in epss:
            c["epss"], c["epss_pct"] = epss[cid]
        c["score"], c["why"] = score(c, kev_recent, poc_by, news_by, epss)
        c["kev"] = cid in {v["cveID"] for v in kev_list}
        c["pocs"] = len(poc_by.get(cid, []))
        c["news"] = len(news_by.get(cid, []))

    signal = [c for c in cves.values() if c["why"] or (c.get("cvss") or 0) >= 9]
    trending = [c["id"] for c in sorted(signal, key=lambda c: c["score"], reverse=True)[:50]]
    latest = sorted([c for c in cves.values() if c["id"] in new_ids],
                    key=lambda c: c.get("published") or "", reverse=True)
    latest = [c for c in latest if (c.get("cvss") or 0) >= 7 or c["why"]][:400]
    keep = set(trending) | {v["cveID"] for v in kev_list} | set(poc_by) | set(news_by) | {c["id"] for c in latest}

    data = {
        "generated": NOW.isoformat(timespec="seconds"),
        "window": {"new_cve_days": a.days, "poc_days": a.poc_days, "kev_days": a.kev_days},
        "stats": {
            "new_cves": len(new_ids),
            "new_high": sum(1 for c in cves.values() if c["id"] in new_ids and (c.get("cvss") or 0) >= 7),
            "new_critical": sum(1 for c in cves.values() if c["id"] in new_ids and (c.get("cvss") or 0) >= 9),
            "kev_14d": len(kev_recent), "kev_total": kev.get("count"),
            "poc_repos": len(pocs), "poc_cves": len(poc_by), "news": len(news),
            "daily_new": sorted(daily.items())[-30:],
        },
        "trending": trending,
        "latest": [c["id"] for c in latest],
        "kev": [{k: v.get(k) for k in ("cveID", "vendorProject", "product", "vulnerabilityName", "dateAdded",
                                         "dueDate", "knownRansomwareCampaignUse", "shortDescription")} for v in kev_list],
        "pocs": pocs[:400],
        "news": news[:150],
        "cves": {k: v for k, v in cves.items() if k in keep},
        "errors": errors,
    }
    with open(a.out, "w") as f:
        json.dump(data, f, separators=(",", ":"))
    print(f"Wrote {a.out}: {os.path.getsize(a.out)//1024} KB, errors: {list(errors)}", file=sys.stderr)


if __name__ == "__main__":
    main()
