#!/usr/bin/env bash
# One full pass: triage every open issue of the configured owners, build the review queue, estimate the rest.
# Read-only on GitHub.
set -u
cd "$(dirname "$0")" || exit 1
# The body is a function so that bash reads all of it first: editing this file during a long run has no effect on it.
main() {
  local day list failed=() entry repo dir
  day=$(date +%F)
  list=$(python3 repos.py) || exit 1
  # a repository whose issues could not be listed is tried again at the end
  while read -r repo dir; do
    [[ -z $repo || $repo == \#* ]] && continue
    python3 triage.py --repo "$repo" --dir "$dir" --day "$day" </dev/null || failed+=("$repo $dir")
  done <<<"$list"
  for entry in ${failed[@]+"${failed[@]}"}; do
    read -r repo dir <<<"$entry"
    echo "retrying $repo"
    python3 triage.py --repo "$repo" --dir "$dir" --day "$day" </dev/null || echo "ERROR $repo: not triaged"
  done
  python3 report.py "$day"
  python3 estimate.py "$day"
}
main "$@"
exit $?
