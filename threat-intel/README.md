# Threat intel portal

One page that answers "which vulnerabilities matter right now?" by combining the signals defenders watch:

| Signal | Source | Why it matters |
|---|---|---|
| Exploited in the wild | CISA KEV catalog | Confirmed attacks, with federal patch deadlines |
| New CVEs | CVE List V5 delta log | Every CVE within minutes of publication |
| Exploitation / automatable flags | CISA ADP (vulnrichment) inside CVE records | CISA's own triage of each new CVE |
| Public exploits | nomi-sec/PoC-in-GitHub | New PoC repos usually come before mass exploitation |
| Exploit probability | FIRST EPSS | Likelihood of exploitation in the next 30 days |
| Chatter | Security news and researcher RSS | Where Log4Shell-style bugs break first |

`collector.py` (Python standard library only) pulls everything into `data.json`; `index.html` renders it with
a trending ranking, KEV table, new PoC feed and latest high/critical CVEs. Each source is optional: if one is
unreachable the collector records it and the page marks it.

## Run it
```bash
python3 collector.py --out data.json      # ~15 s
python3 -m http.server 8000               # open http://localhost:8000
```

## Host it free with live data
Push this folder to a GitHub repo, enable GitHub Pages, and the workflow in `.github/workflows/refresh.yml`
re-runs the collector every hour and commits the new `data.json`.

## Trend score
KEV addition in 14 days +50, CISA "exploitation: active" +35 (or "poc" +15), new GitHub PoCs +10, +5 per repo (max 6)
plus star weight, news mentions +8 each (max 4), CVSS x3, EPSS x40, automatable +5, published in 3 days +8.
It is a ranking aid, not a risk rating.

## Safety
PoC repos are listed, never downloaded or run. Fake PoCs that drop malware are common: read the code and test only in an isolated lab.
