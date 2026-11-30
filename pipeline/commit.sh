#!/usr/bin/env bash
# Commit whatever changed under data/ and push it. Used by both workflows.
#   bash pipeline/commit.sh "data: scan"
set -euo pipefail
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git add data/
if git diff --cached --quiet; then
  echo "nothing changed"
  exit 0
fi
git commit -m "$1 $(date -u +%Y-%m-%dT%H:%MZ)"
for attempt in 1 2 3; do
  git pull --rebase && git push && exit 0
  echo "push attempt $attempt failed; retrying"
  sleep $((attempt * 5))
done
exit 1
