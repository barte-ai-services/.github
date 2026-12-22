#!/usr/bin/env bash
# barte-ai-services/backstage#2353, #2354: the contract of .github/actions/trivy, offline, with a fake docker.
# The fake answers FAKE_RC; 10 is what Trivy returns on a finding (--exit-code 10), 1 a Trivy error.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
script="$here/../actions/trivy/trivy.sh"
action="$here/../actions/trivy/action.yml"
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
cat >"$work/docker" <<'FAKE'
#!/usr/bin/env bash
echo "$*" >>"$FAKE_LOG"; echo "fake trivy output"; exit "${FAKE_RC:-0}"
FAKE
chmod +x "$work/docker"
fail=0
check() { # name expected_rc env...
  local name="$1" want="$2"; shift 2
  : >"$work/log"; : >"$work/summary"
  set +e
  env DOCKER="$work/docker" FAKE_LOG="$work/log" GITHUB_WORKSPACE="$work" GITHUB_STEP_SUMMARY="$work/summary" \
    "$@" bash "$script" >"$work/out" 2>&1
  local got=$?
  set -e
  if [ "$got" -eq "$want" ]; then echo "ok   $name"; else echo "FAIL $name: exit $got, want $want"; cat "$work/out"; fail=1; fi
}
expect() { grep -q -- "$2" "$1" || { echo "FAIL missing '$2' in $(basename "$1")"; fail=1; }; }

# #2353/AC-2: report mode passes with findings, warns and writes the summary
check "image report with findings passes" 0 SCAN=image TARGETS="app:ci" FAKE_RC=10
expect "$work/out" "::warning::trivy image: app:ci"
expect "$work/summary" "fake trivy output"
expect "$work/log" "image --scanners vuln --ignore-unfixed --no-progress --severity CRITICAL,HIGH --exit-code 10"
expect "$work/log" "/var/run/docker.sock"
# Fase B: block mode fails on a finding
check "image block with findings fails" 1 SCAN=image TARGETS="app:ci" FAKE_RC=10 EXIT_CODE=1
check "image block without findings passes" 0 SCAN=image TARGETS="app:ci" FAKE_RC=0 EXIT_CODE=1
# a Trivy error warns in report mode (never blocks) and fails in block mode
check "trivy error warns in report mode" 0 SCAN=image TARGETS="app:ci" FAKE_RC=1
expect "$work/out" "::warning::trivy image failed on app:ci"
expect "$work/summary" "não rodou"
check "trivy error fails in block mode" 1 SCAN=image TARGETS="app:ci" FAKE_RC=1 EXIT_CODE=1
check "an error on the first target still reads the second" 0 SCAN=image TARGETS="a:ci b:ci" FAKE_RC=1
[ "$(wc -l <"$work/log")" -eq 2 ] || { echo "FAIL error then next: $(wc -l <"$work/log") runs"; fail=1; }
# every target is read
check "two images, both read" 0 SCAN=image TARGETS="a:ci b:ci" FAKE_RC=10
[ "$(wc -l <"$work/log")" -eq 2 ] || { echo "FAIL two images: $(wc -l <"$work/log") runs"; fail=1; }
# #2354/AC-1: config reads the folder, read-only, without the docker socket
check "config report" 0 SCAN=config TARGETS="terraform" FAKE_RC=10
expect "$work/log" "config --severity CRITICAL,HIGH"
expect "$work/log" ":/work:ro"
grep -q docker.sock "$work/log" && { echo "FAIL config mounts the docker socket"; fail=1; }
check "config outside the workspace is refused" 2 SCAN=config TARGETS="../x"
# exceptions file only when it exists
touch "$work/.trivyignore"
check "ignorefile passed when present" 0 SCAN=image TARGETS="app:ci"
expect "$work/log" "--ignorefile /work/.trivyignore"
rm "$work/.trivyignore"
# backstage#2534: skip-dirs, one flag per glob, and nothing outside the workspace
check "skip-dirs passed one by one" 0 SCAN=config TARGETS="terraform" SKIP_DIRS="**/tests/testdata **/environments/local"
expect "$work/log" "--skip-dirs \*\*/tests/testdata --skip-dirs \*\*/environments/local"
check "no skip-dirs, no flag" 0 SCAN=config TARGETS="terraform"
grep -q -- --skip-dirs "$work/log" && { echo "FAIL skip-dirs flag without the input"; fail=1; }
check "skip-dirs with .. is refused" 2 SCAN=config TARGETS="terraform" SKIP_DIRS="../x"
check "skip-dirs with a shell char is refused" 2 SCAN=config TARGETS="terraform" SKIP_DIRS='a;rm'
# inputs validated
check "unknown scan" 2 SCAN=fs TARGETS="."
check "bad exit-code" 2 SCAN=image TARGETS="a" EXIT_CODE=2
check "bad severity" 2 SCAN=image TARGETS="a" SEVERITY='HIGH;rm'
check "empty targets" 2 SCAN=image TARGETS=""
# the action: report by default, the Trivy image pinned by digest, inputs only through env
grep -q 'default: "0"' "$action" || { echo "FAIL action: exit-code default is not 0"; fail=1; }
grep -q 'aquasec/trivy:[0-9.]*@sha256:[0-9a-f]\{64\}' "$script" || { echo "FAIL script: trivy image not pinned by digest"; fail=1; }
grep -n 'run:' "$action" | grep -q '\${{' && { echo "FAIL action: an input interpolated in run"; fail=1; }
exit "$fail"
