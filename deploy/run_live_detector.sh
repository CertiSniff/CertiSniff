#!/bin/bash
set -euo pipefail

state=/var/lib/certisniff-detector
test -s "$state/progress.db"

tag=certisniff-live-detector
active_apps() {
    local listing
    listing=$(timeout 30 /usr/bin/yarn application -list \
        -appStates SUBMITTED,ACCEPTED,RUNNING -appTags "$tag") || return
    awk '$1 ~ /^application_[0-9]+_[0-9]+$/ && $2 == "certisniff-live-campaigns" &&
        $3 == "SPARK" && $4 == "root" {print $1}' <<< "$listing"
}

# A killed client-mode driver can leave its executor allocated in YARN.
abandoned=$(active_apps)
for app in $abandoned; do
    timeout 45 /usr/bin/yarn application -kill "$app"
done
if [[ -n "$abandoned" ]]; then
    for attempt in {1..10}; do
        pending=$(active_apps)
        [[ -z "$pending" ]] && break
        sleep 3
    done
    if [[ -n "$pending" ]]; then
        printf 'Prior CertiSniff YARN application is still stopping.\n' >&2
        exit 1
    fi
fi

for candidate in /opt/conda/default/bin/python /opt/conda/miniconda3/bin/python /usr/bin/python3; do
    if [[ -x "$candidate" ]] && "$candidate" -c 'import cryptography, pandas, pyarrow, tldextract'; then
        export PYSPARK_PYTHON="$candidate" PYSPARK_DRIVER_PYTHON="$candidate"
        break
    fi
done
: "${PYSPARK_PYTHON:?Spark Python dependencies are missing}"

exec /usr/bin/spark-submit --master yarn --deploy-mode client \
  --driver-memory 2g --executor-memory 2g --executor-cores 2 --num-executors 1 \
  --conf spark.dynamicAllocation.enabled=false \
  --conf spark.executor.memoryOverhead=768m \
  --conf spark.sql.shuffle.partitions=16 \
  --conf spark.sql.execution.arrow.maxRecordsPerBatch=2048 \
  --conf spark.yarn.tags="$tag" \
  --conf spark.yarn.am.clientModeTreatDisconnectAsFailed=true \
  --conf spark.yarn.maxAppAttempts=1 \
  --py-files dashboard/feed.py,processing/spark_common.py,processing/spark_parse.py,processing/parser.py,processing/spark_domains.py,processing/spark_campaigns.py,processing/spark_investigation.py,processing/live_evidence.py \
  dashboard/live_campaigns.py \
  --input "$CERTISNIFF_TILE_INPUT" --watchlist "$CERTISNIFF_WATCHLIST" \
  --checkpoint "$state/progress.db" --output "$state/live.json" \
  --publish-gcs "$CERTISNIFF_DETECTOR_FEED" \
  --investigation-requests /var/lib/certisniff-investigator/requests \
  --min-tiles 32 --max-tiles 128 --poll-seconds 30
