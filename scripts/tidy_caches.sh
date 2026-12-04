#!/usr/bin/env bash
# v3.7 (4 Dec 2026): keep only the newest N engine-state caches (default 2) right after each save. The repository's
# Actions cache is limited to 10 GB; with several multi-GB copies GitHub evicted the NEWEST saves (least recently
# used) and a restart restored a 4-hour-old state, losing record rows. Usage: tidy_caches.sh <owner/repo> [keep]
set -u
repo="$1"; keep="${2:-2}"
gh api "repos/$repo/actions/caches?key=engine-state-&sort=created_at&direction=desc&per_page=100" \
  -q ".actions_caches[$keep:][] | .id" 2>/dev/null | while read -r id; do
    gh api -X DELETE "repos/$repo/actions/caches/$id" >/dev/null 2>&1 || true
done
gh api "repos/$repo/actions/cache/usage" -q '"cache usage after tidy: \(.active_caches_size_in_bytes/1e9) GB in \(.active_caches_count) caches"' 2>/dev/null || true
exit 0
