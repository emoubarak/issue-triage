#!/usr/bin/env bash
# One pass: incremental triage of open issues of the configured owners, review queue, effort estimate.
# Pass --full to re-triage and re-estimate every open issue even when unchanged. Read-only on GitHub.
set -u
cd "$(dirname "$0")" || exit 1
# The body is a function so that bash reads all of it first: editing this file during a long run has no effect on it.
main() {
  local day list failed=() entry repo dir inc_args=(--incremental)
  if [[ ${1:-} == --full ]]; then
    inc_args=()
    shift
  fi
  day=$(date +%F)
  list=$(python3 repos.py) || exit 1
  # a repository whose issues could not be listed is tried again at the end
  while read -r repo dir; do
    [[ -z $repo || $repo == \#* ]] && continue
    python3 triage.py "${inc_args[@]}" --repo "$repo" --dir "$dir" --day "$day" </dev/null || failed+=("$repo $dir")
  done <<<"$list"
  for entry in ${failed[@]+"${failed[@]}"}; do
    read -r repo dir <<<"$entry"
    echo "retrying $repo"
    python3 triage.py "${inc_args[@]}" --repo "$repo" --dir "$dir" --day "$day" </dev/null || echo "ERROR $repo: not triaged"
  done
  python3 report.py "$day"
  python3 estimate.py "${inc_args[@]}" "$day"
}
main "$@"
exit $?
