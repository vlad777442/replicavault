#!/bin/bash
# Run ibmstat on every IBM COS trace in /data/traces/ibm-cos (parts concatenated in part order),
# 16 traces at a time, then tabulate into sim/data/ibm-cos/census.tsv.
set -e
SRC=${SRC:-/data/traces/ibm-cos}; OUT=${OUT:-/data/fast/ibm-census}; BIN=${BIN:-/data/fast/bin/ibmstat}
REPO=$(cd "$(dirname "$0")/../.." && pwd)
mkdir -p "$OUT" "$REPO/sim/data/ibm-cos"
ls "$SRC"/IBMObjectStoreTrace*Part*.tgz | sed -E 's#.*Trace([0-9]+)Part.*#\1#' | sort -u |
  xargs -P 16 -I{} bash -c '
    parts=$(ls '"$SRC"'/IBMObjectStoreTrace{}Part*.tgz | sort -V)
    for p in $parts; do tar -xzOf "$p"; done | '"$BIN"' > '"$OUT"'/{}.txt 2> '"$OUT"'/{}.err'
python3 "$REPO/sim/scripts/ibm-census-table.py" "$OUT" > "$REPO/sim/data/ibm-cos/census.tsv"
echo "wrote $REPO/sim/data/ibm-cos/census.tsv"
