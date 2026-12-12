# CertiSniff

Early warning for phishing domains, using Certificate Transparency logs.

Every public TLS certificate is published in a Certificate Transparency (CT) log. CertiSniff downloads those logs at scale, extracts the domain names, and flags new domains that imitate real brands (for example `paypa1-login.com`) as soon as they get a certificate.

Final project for NYU CS6513 Big Data, Fall 2026.

## Open the analyst dashboard

Build the React workspace from the repository root, then start the Python API with the
private CertiSniff Cloud Storage feeds. The server uses the active `gcloud` account to read
both snapshots.

```bash
npm --prefix dashboard/frontend ci
npm --prefix dashboard/frontend run build
python3 dashboard/server.py --cloud
```

The API serves the compiled React app from `dashboard/frontend/dist`. With the API running,
`npm --prefix dashboard/frontend run dev` starts the Vite development server and proxies
`/api` to localhost port 8765. Set `CERTISNIFF_API` to use a different development API address.

Open [the analyst dashboard](http://127.0.0.1:8765/). The **Alert inbox** starts on new
live alerts. Open a campaign or individual domain to see why it was flagged, what evidence
is available, and where related alerts fit.

### Deploy the React dashboard on Vercel

Import this repository into Vercel and select `dashboard/frontend` as the project root.
The checked-in `vercel.json` selects Vite, builds to `dist`, and forwards same-origin
`/api/*` requests to the CertiSniff HTTPS gateway on Cloud Run. The frontend requires
no GCP credentials or Vercel environment variables.

Open the resulting Vercel URL and enter the workspace password. Project members who
already have access to the GCP secret can retrieve only the password with:

```bash
gcloud secrets versions access 1 --secret=certisniff-dashboard-access \
  --project=project-ecdcf0e3-ff3d-4596-862 |
  python3 -c 'import json, sys; print(json.load(sys.stdin)["password"])'
```

The HTTPS gateway issues an eight-hour session cookie and forwards authenticated requests
to the private Python API. That API reads the campaign and investigation snapshots and
intake metrics using its read-only GCP identity. The Spark batch search index and hosted
analyst database live on the API VM's persistent disk. The workers publish independently
of the dashboard, including while the frontend has no visitors.

### Analyst workflow

- **Investigate.** Start an investigation to move the alert to **Investigating**.
  Open a campaign's matched hostname to inspect it individually, or follow a domain's
  campaign links to see the cluster. Expand **Automated assessment and supporting queries**
  for the model verdict and Spark results.
- **Resolve.** Record suspicious activity, legitimate activity, or insufficient evidence
  with a reason. **Resolved** retains the decision history and a saved copy of the alert
  after the live feed moves on. Reopen an alert to return it to **Investigating**.
- **Search and allowlist.** Search for an official domain, suspicious hostname, or brand
  in **Domain search**. From domain evidence, allowlist an exact hostname for the selected
  brand. The rule hides that match across the inbox and search, and removing it restores
  visibility. Saved decisions and the detector's original campaign totals remain available.

Allowlist rules, investigations, and decision history are stored in
`data/dashboard/analyst.db` on the dashboard server. Use `--analyst-state` to select another file.

The live worker publishes up to 500 recent stand-alone brand matches from the retained
checkpoint alongside the campaign feed. It excludes a brand–hostname pair when it appears
in a published campaign. An older feed can still supply campaigns, and the dashboard shows
when stand-alone coverage is missing. The live stream uses the campaign detector's alias and
character-substitution matching. Imported batch results also include the batch matcher's
edit-distance findings.

[The offline dashboard](dashboard/index.html) supports batch and example lookup, the
November parsing report, and watchlist export. Regenerate it from
`docs/parsing_runs.md` and `reference/brand_watchlist.csv` with `python3 dashboard/build.py`.
To use local live snapshots in Triage, omit `--cloud` or set `--live-feed` and
`--investigation-feed` to the files or Cloud Storage objects for your deployment.

### Live pipeline

**Live pipeline** reads recent Cloud Storage tile creation times and displays CT entries and
compressed bytes uploaded in the last 15 minutes, with a rolling 30-minute chart. Each
completed tile contains 256 entries. The dashboard probes the tile folders around the live
detector checkpoint once per minute. With a different cloud deployment, set
`--raw-tiles gs://YOUR_BUCKET/raw` and point `--live-feed` at its detector snapshot.

The live detector stores per-batch certificate rows parsed, eligible deduplicated site rows,
new matched observation rows, and existing observations updated. The rows are committed with
the tile cursor and published after each completed batch. The dashboard checks for new
telemetry every 15 seconds and shows the worker's completion time in UTC. The live cleaner processes intermediate
site rows in Spark and writes matched observations to its checkpoint. Historical Parquet runs
remain visible under **Data coverage**. Tile counts and batch timing remain available when a
worker publishes the older snapshot format.

### Add a brand

On **Watchlist**, select **+ Add brand**, enter its official domains and matching aliases, and
choose an industry or **Create a new bucket…**. Additions are saved in this browser for this
dashboard. After saving, **Download full watchlist** exports the entire list, including the new
entry. To use that CSV in the pipeline, pass the same file as `--watchlist` to both
`processing/spark_detect.py` and `dashboard/build.py` when generating the next run.

### Show all three components in the demo

- **Live pipeline** shows the certificate stream and the cleaning worker’s published metrics.
- **Alert inbox** shows the live campaign detector’s results and investigations.
- **Domain search** shows Akarsh’s domain matches alongside the campaign and observation results. Search by monitored brand, official hostname, or suspected hostname. The batch panel identifies the run, and opening a match shows the original alias, token, and rule. The allowlist applies to both panels.

Use the original Spark result in Cloud Storage to build the demo’s local search index. PyArrow from `requirements-dev.txt` is needed only for building the index. The dashboard serves it with Python’s built-in SQLite support.

```bash
gcloud storage cp --recursive \
    gs://certisniff-7f3c9a2e8b614d05/results/lookalikes/certisniff-20261210-235718 data/results/
python3 dashboard/domain_findings.py --input data/results/certisniff-20261210-235718
python3 dashboard/server.py --cloud
```

The index contains the full batch run and supports paginated search. Use `--domain-findings` to serve an alternate index. Live campaigns refresh independently of the batch results.

### Generate a new domain detection run

After the domain job has written its Parquet table, run the supplied detector with the repository
watchlist. Use a fresh output directory for each window. For local Spark setup see the Java and
Python requirements below.

```bash
spark-submit --py-files processing/spark_common.py,processing/domain_detection.py processing/spark_detect.py \
    --input data/domains --output data/results/lookalikes \
    --watchlist reference/brand_watchlist.csv --start-date 2026-11-14 --end-date 2026-12-01
python3 dashboard/domain_findings.py --input data/results/lookalikes
```

For the separate offline dashboard, run `python3 dashboard/build.py --findings data/results/lookalikes`.
That export includes up to 5,000 match rows and reports the full counts by brand. The detector
uses certificate names and spelling similarity to produce candidates for review.

## Pipeline

```
CT log (Let's Encrypt Sycamore 2027h1)
   -> ingest/backfill.py + ingest/stream.py   download tiles            [done]
   -> GCS bucket raw/                          gzip-compressed tiles     [done]
   -> processing/spark_parse.py (Dataproc)     tiles -> certificates     [done: Nov 14-30 parsed]
   -> GCS bucket parsed/                       Parquet, one row per certificate, one folder per day
   -> processing/spark_domains.py              certificates -> one row per domain name, split into parts
   -> GCS bucket domains/                      Parquet, input for detection
   -> processing/spark_profile.py              summary statistics (CSV) for the report and slides
   -> processing/spark_detect.py               shortlist suspected brand lookalikes
   -> processing/spark_campaigns.py            group lookalike sites into candidate campaigns
   -> GCS bucket results/                      findings, campaign shortlists, and run metrics
   -> dashboards and live Gemini investigations
```

The download scripts save to a local folder for testing, or straight to a Google Cloud Storage bucket with `--output gs://<bucket>/raw`.

## Repository layout

```
ingest/
  ct_log.py        shared helpers: tile paths, downloads with retries, binary search, saving
  backfill.py      download the past N days of the log (resumable)
  stream.py        follow the log live, downloading new tiles every few minutes
  find_tile.py     print the tile number logged at a given time (for choosing Spark input)
processing/
  parser.py        turns tiles into certificate rows (parse_tile() is reused by Spark)
  spark_common.py  shared Spark settings (UTC time zone, output file size, overwrite mode)
  spark_parse.py   Spark job: tiles -> Parquet, one row per certificate, split by day
  spark_domains.py Spark job: certificates -> one row per domain name, split into suffix/site/...
  spark_profile.py Spark job: summary statistics as small CSV files (for the report and slides)
  spark_campaigns.py Spark job: match lookalike sites and shortlist hourly bursts
  review_campaigns.py review the shortlist with a Groq-hosted model
  live_investigations.py review live campaigns with Gemini and publish investigation status
  live_evidence.py exchange evidence requests with the live Spark driver
reference/
  brand_watchlist.csv  373 brands to detect: aliases, official domains, context flag
  README.md        the CSV's columns, how detection should use it, changes made
deploy/
  install.sh       installs backfill and stream as systemd services on the VM
  *.service        systemd definitions for ingestion and live investigations
tests/
  fake_ct_log.py   local fake CT log, for testing without the internet
  test_parser.py   unit tests for the parser
  test_spark_parse.py  Spark job tests with known answers (needs pyspark + Java)
  test_spark_domains_profile.py  tests for spark_domains.py and spark_profile.py
docs/
  parsing_runs.md  results of the Spark runs for Nov 14-30 (counts, times, per-day totals)
requirements.txt
requirements-dev.txt   adds pyspark, pandas, pyarrow, tldextract, for running Spark locally
```

## Setup

Requires Python 3.10 or newer (tested with 3.13).

```bash
git clone <repo-url>
cd certisniff
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Run every command from the repo root (the `certisniff/` folder).

## Downloading CT data

### Quick test (about 15 minutes of the log)

```bash
python ingest/backfill.py --days 0.01 --max-tiles 5   # find the range, download 5 tiles
python ingest/backfill.py --days 0.01 --max-tiles 5   # resumes: downloads the next 5
rm -rf data                                           # clean up before a real run
```

### Backfill

```bash
python ingest/backfill.py              # past 5 days (default)
python ingest/backfill.py --days 20    # past 20 days
```

- On the first run it picks the range and saves it in `data/backfill_progress.json`. It records progress after every tile.
- If it crashes or you press Ctrl+C, run the same command again and it continues where it stopped.
- To start over with a different range, delete `data/backfill_progress.json`.
- Run multi-day backfills on the GCP VM, not a laptop. 5 days is about 80 GB.

### Streaming

```bash
python ingest/stream.py                # check for new tiles every 5 minutes, forever
python ingest/stream.py --once         # one round, then exit
```

- On its first run it starts at the tile right after backfill's last tile, so there is no gap. Without a backfill, it starts at the log's newest tile.
- It saves progress in `data/stream_progress.json` and resumes after a crash or restart.
- If the network fails, it logs the error and tries again next round.

Run any script with `--help` to see all options.

### Where files go

```
data/raw/x005/x024/550.bin.gz      one tile (256 log entries), gzip-compressed
  or gs://<bucket>/raw/x005/x024/550.bin.gz with --output gs://<bucket>/raw
data/backfill_progress.json        backfill's range and next tile (always local)
data/stream_progress.json          stream's next tile (always local)
```

Tiles are stored under the same path they have on the log server, so each folder holds at most 1,000 files.

### How backfill finds the tile from N days ago

Tile names don't contain dates, but every entry starts with an 8-byte timestamp, and timestamps increase with the tile number. So the tiles are sorted by time, and `backfill.py` binary-searches them: look at the middle tile's first timestamp, keep the half that contains the target time, and repeat. It takes about 20 tile downloads to find the exact tile among millions. On the real log, the tile it found starts 1 second before the target time.

## Parsing tiles

`processing/parser.py` turns tiles into one row per log entry:

| Column | Example | Notes |
|---|---|---|
| `log_time` | `2026-11-18 08:02:30` | when the log added the entry (UTC) |
| `entry_type` | `precert` | `cert` (final certificate) or `precert` (precertificate) |
| `serial` | `4a3f...` | serial number, hex |
| `issuer` | `CN=R11,O=Let's Encrypt,C=US` | the CA that issued it |
| `not_before`, `not_after` | `2026-11-18 07:02:30` | validity period (UTC) |
| `domains` | `example.com www.example.com` | from the SAN extension (or the Common Name), lowercased |

Most certificates appear twice, as a precertificate and as the final certificate, with the same `serial` + `issuer`. The parser keeps both; the Spark job removes duplicates. Entries whose certificate can't be read are skipped and counted.

```bash
python processing/parser.py --input data/raw --output data/parsed.csv                 # local tiles
python processing/parser.py --input gs://<bucket>/raw/ --limit 50 --output sample.csv  # first 50 tiles in the bucket
```

It prints a summary: rows, unreadable entries, unique certificates, domains per row, and **parsing speed** (entries per second on one CPU core), which is used to size the Spark cluster.

Tests:

```bash
python -m unittest tests/test_parser.py -v
```

## Spark job: tiles to Parquet

`processing/spark_parse.py` runs the parser on many tiles in parallel and writes one row per certificate:

1. Reads the gzipped tiles for a tile range from `raw/`.
2. Parses each tile with `parse_tile()` (a Python UDF) and turns each tile's 256 entries into rows.
3. Keeps only rows logged in the date window `[start-date, end-date)`, UTC.
4. Removes duplicates: a certificate usually appears twice (precertificate and final certificate, same `serial` + `issuer`). It keeps the **earliest** row, the first time the certificate was seen.
5. Writes Parquet to `parsed/date=YYYY-MM-DD/`. Re-running a window replaces only those days.

Tile names have no dates, so first find the tiles at the start and end of the window (run on the VM or anywhere with internet):

```bash
python ingest/find_tile.py 2026-11-14T00:00:00    # start tile
python ingest/find_tile.py 2026-12-01T00:00:00    # end tile (start of the day after the window)
```

### Running locally

Spark 3.5 needs **Java 17** (Java 21 breaks the pandas/Arrow step used by `spark_domains.py`). If you have several Java versions, set `JAVA_HOME` to Java 17 first.

```bash
pip install -r requirements-dev.txt
python -m unittest discover -s tests -v       # all tests
spark-submit --py-files processing/parser.py,processing/spark_common.py processing/spark_parse.py \
    --input data/raw --output data/parsed \
    --start-date <day> --end-date <day after> --start-tile <tile> --end-tile <tile>
```

### Running on Dataproc

**This costs money while the cluster exists** (about $0.65 per hour for the cluster below). Run these in Cloud Shell from a clone of the repo.

```bash
gcloud services enable dataproc.googleapis.com

# Cluster: 1 master + 6 workers, 2 vCPUs each (14 vCPUs; the free trial allows 16 in total,
# and the download VM uses 1).
# - Worker disks are pd-balanced: Spark writes temporary shuffle data to them, and a small
#   pd-standard disk is very slow (about 12 MiB/s for 100 GB). pd-balanced counts against
#   the "Persistent Disk SSD (GB)" quota (300 GB on our free trial): 6 x 45 GB = 270 GB.
#   The master's pd-standard disk does not count against that quota.
# - --public-ip-address lets the nodes download cryptography and tldextract from PyPI.
# - '^#^' at the start of --properties changes the separator between properties to '#',
#   so the comma between the two packages is kept as part of the package list.
# - --enable-component-gateway gives access to the Spark UI from the console.
# - --delete-max-idle deletes the cluster after 30 idle minutes, in case you forget.
gcloud dataproc clusters create certisniff-spark --region=us-east1 \
    --image-version=2.2-debian12 --public-ip-address --enable-component-gateway \
    --master-machine-type=e2-standard-2 --master-boot-disk-type=pd-standard --master-boot-disk-size=100GB \
    --num-workers=6 --worker-machine-type=e2-standard-2 \
    --worker-boot-disk-type=pd-balanced --worker-boot-disk-size=45GB \
    --properties='^#^dataproc:pip.packages=cryptography==50.0.2,tldextract==5.4.0' \
    --delete-max-idle=30m

gcloud dataproc jobs submit pyspark processing/spark_parse.py \
    --cluster=certisniff-spark --region=us-east1 \
    --py-files=processing/parser.py,processing/spark_common.py --async -- \
    --input gs://<bucket>/raw --output gs://<bucket>/parsed \
    --start-date 2026-11-14 --end-date 2026-11-15 --start-tile <tile> --end-tile <tile>

gcloud dataproc clusters delete certisniff-spark --region=us-east1   # when done
```

The job prints a summary: tiles read, broken tiles, log entries, unreadable entries, and unique certificates per day.

## Spark job: domain table

`processing/spark_domains.py` turns `parsed/` (one row per certificate, domains as a list) into `domains/` (one row per domain name). Detection works on single names, so this is its input. Each name is split with the Public Suffix List (the `tldextract` package, using its built-in copy of the list, so it needs no internet):

| name | suffix | registered_domain | site | platform |
|---|---|---|---|---|
| `secure.paypa1-login.com` | `com` | `paypa1-login.com` | `paypa1-login.com` | |
| `shop.example.co.uk` | `co.uk` | `example.co.uk` | `example.co.uk` | |
| `paypal-login.pages.dev` | `dev` | `pages.dev` | `paypal-login.pages.dev` | `pages.dev` |

- `registered_domain`: what someone bought from a registrar.
- `site`: what a visitor sees as "the website". On free hosting platforms (`pages.dev`, `github.io`, ...) anyone can get a subdomain, so phishing pages often live there; `site` is usually the column to check.
- Other columns: `log_time`, `serial`, `issuer` (link back to the certificate), `is_wildcard` (name was `*.x`; the `*.` is removed), `site_label` (`site` without the suffix, e.g. `paypa1-login`), `subdomain`, `is_punycode` and `unicode_name` (`xn--pypal-4ve.com` decodes to `pаypal.com` with a Cyrillic `а`), `date`.
- IP addresses, `localhost` and unknown endings get nulls in `suffix`, `registered_domain` and `site`.

```bash
gcloud dataproc jobs submit pyspark processing/spark_domains.py \
    --cluster=certisniff-spark --region=us-east1 --py-files=processing/spark_common.py --async -- \
    --input gs://<bucket>/parsed --output gs://<bucket>/domains \
    --start-date 2026-11-14 --end-date 2026-12-01
```

Reading it from another Spark job:

```python
domains = spark.read.parquet("gs://<bucket>/domains").where("date = '2026-11-20'")
```

## Spark job: data profile

`processing/spark_profile.py` reads `parsed/` and `domains/` and writes one small CSV per statistic (certificates per day and hour, CA share, names per certificate, validity, top suffixes, platforms, top registered domains, new sites per day, totals). Run it after the domain table.

```bash
gcloud dataproc jobs submit pyspark processing/spark_profile.py \
    --cluster=certisniff-spark --region=us-east1 --py-files=processing/spark_common.py --async -- \
    --parsed gs://<bucket>/parsed --domains gs://<bucket>/domains \
    --output gs://<bucket>/results/profile --start-date 2026-11-14 --end-date 2026-12-01

gcloud storage cp -r gs://<bucket>/results/profile .    # download the CSVs
```

`new_sites_per_day` counts sites not seen earlier **in the window**, so the first days are inflated (every site is "new" on day 1). Use the later days.

## Campaign detection and AI review

Spark prunes the date partitions and columns it reads, groups repeated observations by site
and day, and broadcast-joins site-label tokens with the watchlist aliases. The first version
looks for exact and common letter-for-digit substitutions in hyphen-delimited tokens and
excludes official domains for the matched brand. It shortlists fixed UTC-hour bursts of at
least five distinct matching sites by default. The evidence includes up to five example
sites and historical daily and peak hourly counts. Fixed hour boundaries can split a burst,
and certificate data alone cannot confirm coordination or phishing.

Start with November 22, 2026 and seven prior days. From the repo root, with a running Dataproc
cluster, use a fresh output prefix for each run:

```bash
PROJECT=project-ecdcf0e3-ff3d-4596-862
BUCKET=certisniff-7f3c9a2e8b614d05
OUT="gs://$BUCKET/results/campaigns/2026-11-22-$(date -u +%Y%m%dT%H%M%SZ)"
gcloud storage cp reference/brand_watchlist.csv "$OUT/brand_watchlist.csv"

gcloud dataproc jobs submit pyspark processing/spark_campaigns.py \
    --project="$PROJECT" --cluster=certisniff-spark --region=us-east1 \
    --py-files=processing/spark_common.py -- \
    --input "gs://$BUCKET/domains" --watchlist "$OUT/brand_watchlist.csv" \
    --output "$OUT" --date 2026-11-22 --history-days 7 --min-sites 5 --review-limit 20

gcloud storage cat "$OUT/metrics/part-*.json"
```

The job writes `shortlist/` and `pattern_history/` as Parquet, plus `metrics/` and a
bounded `review_queue/` as JSON Lines. For a smoke test, pass `--history-days 1
--files-per-day 1 --review-limit 1` to read one Parquet file from each day. The
counts and campaign history then apply only to the selected files. Omit
`--files-per-day` for the full benchmark.

When submitting directly to YARN, set the executor count and cores before the
Python filename. For example, `--conf spark.dynamicAllocation.enabled=false
--num-executors 4 --executor-cores 2 --executor-memory 3g` requests up to eight
concurrent task slots if the queue can allocate the resources.

On macOS or Linux, export `GROQ_API_KEY` in the
shell where you run the reviewer. The following commands retrieve the compact queue
and make live Groq calls:

```bash
gcloud storage cat "$OUT/review_queue/_SUCCESS" && \
    gcloud storage cat "$OUT/review_queue/part-*.json" > campaign-queue.jsonl
python processing/review_campaigns.py --queue campaign-queue.jsonl \
    --output campaign-verdicts --max-calls 10
```

The reviewer sends aggregate campaign evidence. It exposes one read-only
`get_pattern_history` lookup for the current campaign, uses at most two calls per
campaign, and requires a call budget for each invocation. It saves one JSON verdict
per campaign and reuses it when the evidence and model are unchanged. The default
model is `openai/gpt-oss-20b` on Groq. To use another Groq model, set `--model` or
`GROQ_MODEL` to a model that supports local tool calls and strict structured outputs.

For the scaling experiment, run the same input window at two worker counts and
record job wall time, input rows per second, and shuffle bytes from the Spark UI.
Report the input rows, unique sites, suspicious sites, and campaign counts from
`metrics/`. The per-row AI baseline is arithmetic only. For example, 546,094,921 rows
at 500 input and 100 output tokens per row would cost about $491,485 at illustrative
rates of $1 per million input tokens and $4 per million output tokens. Use the actual
input count for the benchmark window when comparing against its campaign review budget.

## Campaign dashboard

The browser dashboard reads one small JSON response and refreshes every five
seconds. It shows the historical run, incoming campaigns, and saved verdicts
without sending browser requests to Groq or reading Parquet from the browser.
The Python server binds to the local loopback address by default.

To add historical campaign context, import a downloaded Dataproc results ZIP using the
local Spark setup, then start the dashboard:

```bash
python dashboard/import_results.py ~/Downloads/campaigns-20261210T033518Z.zip
python3 dashboard/server.py --cloud
```

Open [the local dashboard](http://127.0.0.1:8765/). The importer saves the
historical snapshot under `data/dashboard/`. The server also reads the existing
Groq verdicts and any later verdicts written to `data/dashboard/verdicts/`.
Use `--historical` or `--verdicts` for other paths.

### Agent-led Spark investigations

The investigation worker uses the same campaign queue as the existing reviewer. It
can request pattern history, compare the same naming pattern across brands, or
backtest a proposed cross-brand alert over prior days.

```mermaid
flowchart LR
    D["Spark campaign detector"] --> Q["Campaign queue"]
    D --> P["Hourly Parquet and coverage"]
    Q --> C["Persistent case"]
    C --> A["Investigation model"]
    A -->|"Typed job request"| W["Investigation worker"]
    W -->|"Submit with saved request ID"| S["Dataproc Spark job"]
    P --> S
    S -->|"Result and coverage"| W
    W -->|"Save job ID or result"| C
    C --> UI["Campaign dashboard"]
```

The case moves through `ready → submitting → waiting_for_spark → ready` until
it reaches a verdict. The worker writes each request to disk before submitting it
and reuses that request ID after a lost response. While Spark runs, the model is
idle and the worker can make progress on other cases. After a restart, use the
same case directory and backend settings to resume. The case retains the
model's reason for each job and its result or failure.

For an existing Dataproc environment:

1. Add `--export-investigation-data` to the campaign Spark job with the target
   date and history window you want to investigate. Use its output
   `investigation/` subdirectory as the aggregate root. The job exports all
   hourly matches and records the input dates. A date missing from that coverage,
   including a date read with `--files-per-day`, is reported as missing evidence.
2. Stage `processing/spark_investigation.py` in GCS where the cluster can read it.
   The worker uses your active gcloud credentials to submit to the configured
   cluster and read result objects, and it uses `GROQ_API_KEY` for model turns.
3. From the repository root, run the worker with the queue you want to investigate.
   The default job cap is eight per case and can be set with `--max-jobs`.

```bash
python -m processing.investigate_campaigns \
  --queue data/campaign-review/2026-11-22/queue.jsonl \
  --state data/investigations \
  --project YOUR_PROJECT --region YOUR_REGION --cluster YOUR_CLUSTER \
  --spark-script gs://YOUR_BUCKET/code/spark_investigation.py \
  --aggregate-root gs://YOUR_BUCKET/results/YOUR_RUN/investigation \
  --output-root gs://YOUR_BUCKET/results/investigation-jobs
```

The dashboard reads `data/investigations` by default. Use the server's
`--investigations` option if you chose another path. For the Trezor replay,
the historical queue begins with the 39-site burst and the Nov 21 result.
The seven-day follow-up needs the hourly export covering Nov 15–21. Detector
backtests are evidence for review and do not deploy a rule.

#### Connect investigations to the live feed

On the live Dataproc driver node, install the investigator service under
`/opt/certisniff-agent`. Configure `CERTISNIFF_INVESTIGATION_FEED` in
`/etc/certisniff-investigator.conf` with the private GCS snapshot location.
The service reads Gemini's key from the root-only credential referenced by
`deploy/certisniff-investigator.service`. The live model defaults to
`gemini-3.5-flash-lite`; use `CERTISNIFF_GEMINI_MODEL` to configure it.

Enable the evidence queue in the running detector with
`--investigation-requests /var/lib/certisniff-investigator/requests`. Add
`processing/live_evidence.py` and `processing/spark_investigation.py`
to its `--py-files`. Retain the detector checkpoint when replacing the
Spark job. The existing driver executes the requested evidence queries from
its retained hourly observations. Partial days and same-hour match counts
are reported explicitly.

Point the dashboard at the result with `--investigation-feed gs://…/investigations.json`.
The service retains pending cases and automatically retries when Gemini
is temporarily unavailable.

For the supervised one-node deployment, install both
`deploy/certisniff-detector.service` and `deploy/certisniff-investigator.service`.
Restore the SQLite checkpoint to `/var/lib/certisniff-detector/progress.db`
before starting the units. Set `CERTISNIFF_TILE_INPUT`, `CERTISNIFF_WATCHLIST`,
and `CERTISNIFF_DETECTOR_FEED` in `/etc/certisniff-live.conf`. The two services
share the request queue under `/var/lib/certisniff-investigator`.

The detector service waits 45 seconds after an exit and resumes from the
last committed tile. Before relaunching Spark, it releases any abandoned
YARN application tagged for this detector. Its normal cap is 128 tiles. It reduces that cap to 64
below 4 GiB of available memory and 32 below 2 GiB. The snapshot reports the
actual batch size, its cap, and memory available at the start of the batch.

### Evaluate coordination on a labeled simulation

From the repository root, use the development environment with PySpark and Java.
Set `GROQ_API_KEY` and either `GOOGLE_API_KEY` or `GEMINI_API_KEY` in `.env`.

```bash
python benchmarks/coordination_simulation.py --output data/benchmarks/labeled-coordination-v1
```

The fixed fixture has ten synthetic cases, five coordinated and five benign. It
includes planted bursts, recurring activity from independent actors, legitimate
brand domains, and a planted burst below the five-site shortlist threshold. The
runner uses the existing Spark detector and investigation worker and publishes
only synthetic aggregates to the model APIs. Spark runs locally.

`report.json` records the confusion counts, accuracy, precision, recall, F1, and
job choices for GPT-OSS 20B, GPT-OSS 120B, and Gemini 3.8 Flash. The end-to-end
scores include the cases filtered out by Spark. Reviewer-only scores use only
shortlisted cases. `needs_review` counts as unflagged in the automatic-escalation
scores and is also reported separately. The case traces preserve each Spark result
and verdict. Rerunning with the same output directory reuses completed cases.
Use a fresh output directory for an independent repeat.
If a model hits its API quota, unfinished cases stay pending. The matched scores
include only the same cases completed by every model.

### Publish live campaigns from NYU Dataproc

The live worker polls for new consecutive CT tiles, parses and matches them in
Spark, and commits the cursor and matched sites together in a SQLite checkpoint
on the Spark driver. It updates an hourly campaign as additional sites arrive.
Only matched sites reach the driver. The compact feed contains the latest 100
qualifying campaigns within the retained window, which is 48 hours by default.

On the NYU VM, use the same project files and HDFS watchlist as the historical
job. Ensure Python can import `cryptography`, `pandas`, `pyarrow`, and
`tldextract` on the driver and executors. If these are absent on the workers,
ship a Linux Python environment with Spark's `--archives` option. The first launch
needs a recent CT tile number. The worker resumes from its saved checkpoint
on subsequent launches.

To publish to the CertiSniff bucket, the NYU runtime account needs read access
to `raw/` and object write access scoped to `results/dashboard/`. The
previous `domains/` grant is for the historical job.

```bash
BUCKET=certisniff-7f3c9a2e8b614d05
WATCHLIST="hdfs:///user/$(id -un)/certisniff/input/brand_watchlist.csv"
mkdir -p "$HOME/certisniff-live-state"

spark-submit --master yarn --deploy-mode client \
  --conf spark.yarn.maxAppAttempts=1 --conf spark.sql.shuffle.partitions=24 \
  --py-files dashboard/feed.py,processing/spark_common.py,processing/spark_parse.py,processing/parser.py,processing/spark_domains.py,processing/spark_campaigns.py \
  dashboard/live_campaigns.py \
  --input "gs://$BUCKET/raw/" --watchlist "$WATCHLIST" \
  --checkpoint "$HOME/certisniff-live-state/progress.db" --start-tile "$START_TILE" \
  --output "$HOME/certisniff-live-state/live.json" \
  --publish-gcs "gs://$BUCKET/results/dashboard/live.json"
```

Set `START_TILE` before the first run. To verify access with a small batch,
append `--once --max-tiles 5`. Remove those flags for a continuous run.
On the Mac, point the dashboard at the published snapshot:

```bash
python3 dashboard/server.py --cloud
```

New campaigns enter the dashboard as pending review. To review one, make a
JSON Lines queue containing that campaign and run `processing/review_campaigns.py`
with `--output data/dashboard/verdicts` and an explicit call budget. The dashboard
will attach its verdict on refresh. Live snapshots contain recent observations
and do not imply that a full lookback was collected.

## Running on GCP

The download scripts run on a small VM and write to a GCS bucket in the same region (us-east1). Run steps 1–4 in [Cloud Shell](https://shell.cloud.google.com) (a free browser terminal with `gcloud` installed), or anywhere with the gcloud CLI.

**Costs:** the bucket is about $0.02 per GB per month plus $0.005 per 1,000 files written. One e2-micro VM in us-east1 with up to 30 GB of standard disk is covered by the Compute Engine free tier, which doesn't use the free-trial credits. An e2-small is not free (roughly $12–15 per month).

### 1. Project and APIs

```bash
gcloud config set project <PROJECT_ID>
gcloud services enable compute.googleapis.com storage.googleapis.com
```

### 2. Bucket

Bucket names are global, so pick a unique one.

```bash
BUCKET=certisniff-<unique-suffix>
gcloud storage buckets create gs://$BUCKET --location=us-east1 \
    --uniform-bucket-level-access --soft-delete-duration=0
```

`--soft-delete-duration=0` turns off the default 7-day soft delete, so deleted test files stop costing money right away.

### 3. Service account for the VM

The VM gets its own identity that can read and write files in this bucket and nothing else.

```bash
gcloud iam service-accounts create certisniff-vm --display-name="CertiSniff download VM"
SA=certisniff-vm@$(gcloud config get-value project).iam.gserviceaccount.com
gcloud storage buckets add-iam-policy-binding gs://$BUCKET \
    --member="serviceAccount:$SA" --role="roles/storage.objectAdmin"
```

### 4. VM

```bash
gcloud compute instances create certisniff-ingest \
    --zone=us-east1-b --machine-type=e2-micro \
    --image-family=debian-12 --image-project=debian-cloud \
    --boot-disk-size=20GB --boot-disk-type=pd-standard \
    --service-account=$SA --scopes=cloud-platform
gcloud compute ssh certisniff-ingest --zone=us-east1-b
```

### 5. Install on the VM

```bash
sudo apt update && sudo apt install -y git python3-venv
git clone <repo-url> certisniff && cd certisniff
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

### 6. Test with a small range before the real run

```bash
.venv/bin/python ingest/backfill.py --days 0.003 \
    --output gs://<bucket>/test-raw --progress data/test_progress.json
gcloud storage ls "gs://<bucket>/test-raw/**" | wc -l      # should match the tile count
gcloud storage rm -r gs://<bucket>/test-raw && rm data/test_progress.json
```

Check the `tiles/s` figure in the output. If an e2-micro is much slower than about 3 tiles/s, switch to e2-small: stop the VM, run `gcloud compute instances set-machine-type certisniff-ingest --zone=us-east1-b --machine-type=e2-small`, then start it again.

### 7. Start the services

```bash
sudo bash deploy/install.sh <bucket> 5            # bucket name, backfill days
sudo systemctl enable --now certisniff-backfill
journalctl -u certisniff-backfill -f         # wait for the "Plan: tiles ..." line, then Ctrl+C
sudo systemctl enable --now certisniff-stream
```

Start backfill first. Stream reads backfill's progress file to start right after its last tile, so starting stream too early leaves a small gap.

### Checking on it

```bash
systemctl status certisniff-backfill certisniff-stream
journalctl -u certisniff-stream -n 50           # last 50 log lines
gcloud storage du -s -h gs://<bucket>/raw       # total size in the bucket
```

To stop: `sudo systemctl stop certisniff-stream` (progress is saved). Stopping the VM (`gcloud compute instances stop certisniff-ingest --zone=us-east1-b`) stops the VM and IP charges; the disk is still billed.

## Testing without the internet

`tests/fake_ct_log.py` runs a local web server that imitates a CT log: the same file layout, real-format certificates, and S3-style 403 errors for missing files. It can also grow over time, fail some requests on purpose, and gzip its tiles.

```bash
# Terminal 1: a fake log that grows ~1 tile/s and fails 5% of requests
python tests/fake_ct_log.py --growth 300 --fail-rate 0.05 --gzip

# Terminal 2
python ingest/backfill.py --log-url http://localhost:8000/ --days 1
python ingest/stream.py --log-url http://localhost:8000/ --interval 10
```

## Data volume (Sycamore 2027h1, measured November 2026)

| | Per day | 5 days | 20 days |
|---|---|---|---|
| Tiles (256 entries each) | ~100,000 | ~510,000 | ~2,000,000 |
| Log entries | ~25 million | ~130 million | ~520 million |
| Storage (gzipped, 2.4x) | ~16 GB | ~80 GB | ~325 GB |

These numbers come from 15-minute samples, and traffic changes during the day.

## Data source

- Log: Let's Encrypt Sycamore 2027h1, `https://mon.sycamore.ct.letsencrypt.org/2027h1/`, which follows the [Static CT API](https://c2sp.org/static-ct-api).
- The scripts send a User-Agent that identifies the project and pause between requests (`--sleep`, default 0.2 s).
- Known gap: Let's Encrypt's 6-day certificates expire in 2026, so they go to the 2026h2 shard, which we don't read.
