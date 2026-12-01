#!/bin/bash
# web-app-migrations-pending.sh — how many migration files the web app's checkout would gain by a move.
#
#   web-app-migrations-pending.sh <checkout> <version>
#
# <version> is what the roles ask for: a branch of origin, a tag or a commit. Prints the number of
# migration files that <version> has and the checkout's HEAD does not. It fetches origin and changes
# nothing else: no checkout, no merge. Run it as the owner of the checkout.
# Exit 0 with the count; 2 when origin cannot be fetched or the version is unknown.
set -euo pipefail

[ $# -eq 2 ] || { sed -n '2,9p' "$0" >&2; exit 2; }
dir=$1 version=$2

git -C "$dir" fetch -q --tags origin 2>/dev/null || { echo "cannot fetch origin in $dir" >&2; exit 2; }
target=$(git -C "$dir" rev-parse -q --verify "origin/$version^{commit}" 2>/dev/null \
      || git -C "$dir" rev-parse -q --verify "$version^{commit}" 2>/dev/null) \
      || { echo "unknown version: $version" >&2; exit 2; }
git -C "$dir" diff --name-only --diff-filter=A HEAD "$target" -- '*/migrations/[0-9]*.py' | wc -l
