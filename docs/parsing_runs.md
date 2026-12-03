# Parsing runs (Nov 14 - Nov 30, 2026)

Record of the Spark runs that turned the raw tiles into `parsed/` (Parquet, one row per certificate).
Source log: Let's Encrypt Sycamore 2027h1. Job: `processing/spark_parse.py` on Dataproc image 2.2 (Spark 3.5.3).

## Runs

| Run | Window (UTC) | Tiles | Log entries | Unique certificates | Duplicates | Time | Cluster |
|---|---|---|---|---|---|---|---|
| 1 | Nov 14 | 79,595 | 20,376,320 | 17,346,535 | 14.9% | 32.7 min | master + 2 -> 4 workers, pd-standard 100 GB |
| 2 | Nov 15-18 | 349,107 | 89,371,392 | 75,324,920 | 15.7% | 75.7 min | master + 6 workers, pd-balanced 45 GB |
| 3 | Nov 19-22 | 353,668 | 90,539,008 | 75,369,014 | 16.8% | 76.6 min | same |
| 4 | Nov 23-26 | 341,593 | 87,447,808 | 71,233,210 | 18.5% | 73.6 min | same |
| 5 | Nov 27-30 | 330,448 | 84,594,688 | 69,866,506 | 17.4% | 71.2 min | same |
| **Total** | **17 days** | **1,454,411** | **372,329,216** | **309,140,185** | **17.0%** | **5.5 h** | |

- Every run: 0 broken tiles, 0 unreadable certificates.
- Log entries = tiles x 256 in every run (each tile holds 256 entries).
- "Duplicates" = the same certificate logged twice (precertificate and final certificate, same serial + issuer); only the earliest sighting is kept.
- All nodes e2-standard-2 (2 vCPUs). Throughput: about 2,400 tiles/min with 2-4 workers, about 4,600 tiles/min with 6 workers (about 19,700 log entries per second).
- Tile ranges per run (UTC midnight boundaries): Nov 14 = 4665606, Nov 15 = 4745200, Nov 19 = 5094306, Nov 23 = 5447973, Nov 27 = 5789565, Dec 1 = 6120012.
- Known limitation: each run removes duplicates only within its own window. A certificate logged a few minutes before and after midnight UTC on Nov 15, 19, 23 or 27 can appear in two runs (well under 0.1% of rows). Deduplicate on (serial, issuer), keeping the earliest `log_time`, if exact counts matter.

## Unique certificates per day

| Day (UTC) | Certificates |
|---|---|
| Sat Nov 14 | 17,346,535 |
| Sun Nov 15 | 17,489,454 |
| Mon Nov 16 | 18,980,686 |
| Tue Nov 17 | 19,600,697 |
| Wed Nov 18 | 19,254,083 |
| Thu Nov 19 | 20,393,561 |
| Fri Nov 20 | 19,043,447 |
| Sat Nov 21 | 18,498,478 |
| Sun Nov 22 | 17,433,528 |
| Mon Nov 23 | 17,592,155 |
| Tue Nov 24 | 17,748,440 |
| Wed Nov 25 | 18,102,238 |
| Thu Nov 26 | 17,790,377 |
| Fri Nov 27 | 17,641,696 |
| Sat Nov 28 | 16,818,064 |
| Sun Nov 29 | 16,987,786 |
| Mon Nov 30 | 18,418,960 |

- Average: 18.2 million per day (lowest 16.8M on Sat Nov 28, highest 20.4M on Thu Nov 19).
- Weekdays average 18.6M, weekends 17.4M (about 6% lower).
- The Thanksgiving week (Nov 23-27) is lower than the week before (17.6-18.1M vs 19.0-20.4M).