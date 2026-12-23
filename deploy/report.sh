#!/usr/bin/env bash
# Called at the end of the site workflow. Keeps one open issue about failed runs:
# opens it, adds to it, and closes it after an update without any problem.
# Needs: gh, GH_TOKEN, GH_REPO, RESULT, UPDATE, PROBLEMS, RUN_URL
set -euo pipefail
LABEL=update-failure

# "cancelled" is also what GitHub calls a run that took longer than allowed.
[ "$RESULT" = success ] || PROBLEMS="The run ended with: $RESULT
$PROBLEMS"
open=$(gh issue list --label "$LABEL" --state open --limit 1 --json number --jq '.[0].number // empty')

if [ -n "${PROBLEMS//[[:space:]]/}" ]; then
  body="$PROBLEMS

Run: $RUN_URL"
  if [ -n "$open" ]; then
    gh issue comment "$open" --body "$body"
  else
    gh label create "$LABEL" --color B60205 --description "The automatic update had a problem" --force
    gh issue create --title "The automatic update had a problem" --label "$LABEL" --body "$body

Later problems are added below. The issue closes itself after an update without problems."
  fi
elif [ -n "$open" ] && [ "$UPDATE" = true ]; then
  gh issue close "$open" --comment "The latest update had no problems. Run: $RUN_URL"
else
  echo "no problems"
fi
