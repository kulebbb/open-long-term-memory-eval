#!/bin/sh
# Download the pinned LongMemEval-S cleaned file and verify its SHA-256.
set -eu
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
mkdir -p "$ROOT/data"
FILE="$ROOT/data/longmemeval_s_cleaned.json"
URL="https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/resolve/main/longmemeval_s_cleaned.json"
EXPECTED="d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442"
if [ ! -s "$FILE" ]; then
  echo "Downloading LongMemEval-S cleaned (~265 MB) ..." >&2
  curl -fL --retry 3 --retry-delay 2 -o "$FILE" "$URL"
fi
ACTUAL="$(shasum -a 256 "$FILE" | awk '{print $1}')"
if [ "$ACTUAL" != "$EXPECTED" ]; then
  echo "SHA-256 mismatch: got $ACTUAL, expected $EXPECTED" >&2
  exit 1
fi
echo "OK $FILE $ACTUAL"
