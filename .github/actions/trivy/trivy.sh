#!/usr/bin/env bash
# The Trivy scan of the org (barte-ai-services/backstage#2353, #2354). Inputs by environment: SCAN, TARGETS,
# SEVERITY, EXIT_CODE, IGNOREFILE, SKIP_DIRS (backstage#2534). TRIVY_IMAGE and DOCKER can be overridden by the tests.
set -euo pipefail

TRIVY_IMAGE="${TRIVY_IMAGE:-aquasec/trivy:0.67.2@sha256:e2b22eac59c02003d8749f5b8d9bd073b62e30fefaef5b7c8371204e0a4b0c08}"
DOCKER="${DOCKER:-docker}"
WORKSPACE="${GITHUB_WORKSPACE:-$PWD}"
SUMMARY="${GITHUB_STEP_SUMMARY:-/dev/null}"
SEVERITY="${SEVERITY:-CRITICAL,HIGH}"
EXIT_CODE="${EXIT_CODE:-0}"
IGNOREFILE="${IGNOREFILE:-.trivyignore}"

case "$SCAN" in image|config) ;; *) echo "::error::scan must be image or config, not '$SCAN'"; exit 2;; esac
case "$EXIT_CODE" in 0|1) ;; *) echo "::error::exit-code must be 0 or 1, not '$EXIT_CODE'"; exit 2;; esac
[[ "$SEVERITY" =~ ^[A-Z,]+$ ]] || { echo "::error::severity must be like CRITICAL,HIGH, not '$SEVERITY'"; exit 2; }
read -r -a targets <<< "${TARGETS:-}"
[ "${#targets[@]}" -gt 0 ] || { echo "::error::targets is empty"; exit 2; }
read -r -a skip_dirs <<< "${SKIP_DIRS:-}"
for dir in ${skip_dirs[@]+"${skip_dirs[@]}"}; do
  [[ "$dir" =~ ^[A-Za-z0-9_./*-]+$ && "$dir" != *..* ]] || { echo "::error::skip-dirs must be globs inside the workspace, not '$dir'"; exit 2; }
done

run=("$DOCKER" run --rm -v "$WORKSPACE:/work:ro" -w /work)
args=(--severity "$SEVERITY" --exit-code 10 --format table)
[ -f "$WORKSPACE/$IGNOREFILE" ] && args+=(--ignorefile "/work/$IGNOREFILE")
for dir in ${skip_dirs[@]+"${skip_dirs[@]}"}; do args+=(--skip-dirs "$dir"); done
if [ "$SCAN" = image ]; then
  run+=(-v /var/run/docker.sock:/var/run/docker.sock)
  args=(image --scanners vuln --ignore-unfixed --no-progress "${args[@]}")
else
  args=(config "${args[@]}")
fi

found=0
for target in "${targets[@]}"; do
  if [ "$SCAN" = config ] && [[ "$target" == /* || "$target" == *..* ]]; then
    echo "::error::config target must be a folder inside the workspace: $target"; exit 2
  fi
  echo "::group::trivy $SCAN $target"
  out="$(mktemp)"
  set +e
  t="$target"; [ "$SCAN" = config ] && t="/work/$target"
  "${run[@]}" "$TRIVY_IMAGE" "${args[@]}" "$t" >"$out" 2>&1
  rc=$?
  set -e
  cat "$out"
  echo "::endgroup::"
  # rc 10 = findings (--exit-code 10, apart from the 1 of a Trivy error); any other non-zero fails in both modes
  if [ "$rc" -eq 10 ]; then
    found=1
    echo "::warning::trivy $SCAN: $target has $SEVERITY findings"
    { echo "### trivy $SCAN: \`$target\`"; echo '```'; cat "$out"; echo '```'; } >>"$SUMMARY"
  elif [ "$rc" -ne 0 ]; then
    # report mode: a Trivy error (disk, DB download) is a warning, so it never blocks a merge; block mode fails
    if [ "$EXIT_CODE" = 0 ]; then
      echo "::warning::trivy $SCAN failed on $target (exit $rc); report mode, not blocking"
      echo "### trivy $SCAN: \`$target\` não rodou (exit $rc)" >>"$SUMMARY"
    else
      echo "::error::trivy $SCAN failed on $target (exit $rc)"; exit "$rc"
    fi
  else
    echo "### trivy $SCAN: \`$target\` sem achados $SEVERITY" >>"$SUMMARY"
  fi
  rm -f "$out"
done

if [ "$found" -eq 1 ] && [ "$EXIT_CODE" = 1 ]; then exit 1; fi
exit 0
