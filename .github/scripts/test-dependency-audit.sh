#!/usr/bin/env bash
# #67: runs dependency-audit.sh against throwaway caller repositories; fixtures only, never a real lock
# #67: needs the network, to download the pinned osv-scanner from its release and to query api.osv.dev
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
audit="$here/dependency-audit.sh"
fail=0

lodash_npm() { # #67: dir: a package-lock.json with lodash 4.17.15 (GHSA-p6mc-m468-83gw, CVE-2020-8203) and an internal package
  mkdir -p "$1"; cat > "$1/package-lock.json" <<'JSON'
{"name":"x","version":"1.0.0","lockfileVersion":3,"requires":true,"packages":{"":{"name":"x","version":"1.0.0","dependencies":{"lodash":"4.17.15","@barte/internal-lib":"1.0.0"}},"node_modules/lodash":{"version":"4.17.15","resolved":"https://registry.npmjs.org/lodash/-/lodash-4.17.15.tgz","integrity":"sha512-8xOcRHvCjnocdS5cpwXQXVzmmh5e5+saE2QGoeQmbKmRS6J3VQppPOIt0MnmE+4xlZoumy0GPG0D0MVIQbNA1A=="},"node_modules/@barte/internal-lib":{"version":"1.0.0","resolved":"https://registry.example.invalid/internal-lib-1.0.0.tgz"}}}
JSON
}
lodash_pnpm() {
  mkdir -p "$1"; cat > "$1/pnpm-lock.yaml" <<'YAML'
lockfileVersion: '9.0'

importers:
  .:
    dependencies:
      lodash:
        specifier: 4.17.15
        version: 4.17.15

packages:

  lodash@4.17.15:
    resolution: {integrity: sha512-8xOcRHvCjnocdS5cpwXQXVzmmh5e5+saE2QGoeQmbKmRS6J3VQppPOIt0MnmE+4xlZoumy0GPG0D0MVIQbNA1A==}

snapshots:

  lodash@4.17.15: {}
YAML
}
idna_uv() { # #67: dir: a uv.lock with idna 3.6 (PYSEC-2024-60, CVE-2024-3651)
  mkdir -p "$1"; cat > "$1/uv.lock" <<'TOML'
version = 1
requires-python = ">=3.10"

[[package]]
name = "idna"
version = "3.6"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "demo"
version = "0.1.0"
source = { virtual = "." }
dependencies = [{ name = "idna" }]
TOML
}
net_go() { # #67: dir: go.mod + go.sum with golang.org/x/net 0.7.0 (GHSA-4374-p667-p6c8)
  mkdir -p "$1"
  printf 'module example.com/x\n\ngo 1.21\n\nrequire golang.org/x/net v0.7.0\n' > "$1/go.mod"
  printf 'golang.org/x/net v0.7.0 h1:x\ngolang.org/x/net v0.7.0/go.mod h1:y\n' > "$1/go.sum"
}

scoped_npm() { # #67: dir: lodash 4.17.15, two packages of the private scope @barte/, and @barteish/sibling, which is not under it
  mkdir -p "$1"; cat > "$1/package-lock.json" <<'JSON'
{"name":"x","version":"1.0.0","lockfileVersion":3,"requires":true,"packages":{"":{"name":"x","version":"1.0.0"},"node_modules/lodash":{"version":"4.17.15","resolved":"https://registry.npmjs.org/lodash/-/lodash-4.17.15.tgz","integrity":"sha512-8xOcRHvCjnocdS5cpwXQXVzmmh5e5+saE2QGoeQmbKmRS6J3VQppPOIt0MnmE+4xlZoumy0GPG0D0MVIQbNA1A=="},"node_modules/@barte/internal-lib":{"version":"1.0.0","resolved":"https://registry.example.invalid/internal-lib-1.0.0.tgz"},"node_modules/@barte/other-lib":{"version":"2.0.0","resolved":"https://registry.example.invalid/other-lib-2.0.0.tgz"},"node_modules/@barteish/sibling":{"version":"3.0.0","resolved":"https://registry.example.invalid/sibling-3.0.0.tgz"}}}
JSON
}
scoped_go() { # #67: dir: golang.org/x/net 0.7.0 and two modules under github.com/barte-ai-services/
  mkdir -p "$1"
  printf 'module example.com/x\n\ngo 1.21\n\nrequire (\n\tgolang.org/x/net v0.7.0\n\tgithub.com/barte-ai-services/core v1.0.0\n\tgithub.com/barte-ai-services/kit v1.2.0\n)\n' > "$1/go.mod"
  printf 'golang.org/x/net v0.7.0 h1:x\ngolang.org/x/net v0.7.0/go.mod h1:y\ngithub.com/barte-ai-services/core v1.0.0 h1:x\ngithub.com/barte-ai-services/core v1.0.0/go.mod h1:y\ngithub.com/barte-ai-services/kit v1.2.0 h1:x\ngithub.com/barte-ai-services/kit v1.2.0/go.mod h1:y\n' > "$1/go.sum"
}

case_n=0
path_suffix="" # #67: appended to PATH for the audit run; ":" makes an empty PATH entry
utc_date() { # #67: UTC date N days from today, portable (no GNU date): the evaluator works in UTC
  python3 -c 'import sys; from datetime import datetime, timezone, timedelta; print((datetime.now(timezone.utc) + timedelta(days=int(sys.argv[1]))).date())' "$1"
}
check() { # #67: name expected-exit expected-text repo [audit args...]
  local name="$1" want="$2" text="$3" repo="$4"; shift 4
  case_n=$((case_n + 1))
  local out="$work/out.$case_n" got
  if PATH="$PATH$path_suffix" bash "$audit" --root "$repo" "$@" > "$out" 2>&1; then got=0; else got=$?; fi
  if [ "$got" != "$want" ]; then echo "FAIL $name: esperava saida $want, veio $got"; sed 's/^/     | /' "$out" | tail -15; fail=1; return; fi
  if [ -n "$text" ] && ! grep -qE -- "$text" "$out"; then
    echo "FAIL $name: a saida nao tem /$text/"; sed 's/^/     | /' "$out" | tail -15; fail=1; return
  fi
  echo "ok   $name"
}

fake="$work/osv-scanner-fake"
printf '#!/bin/sh\necho "osv-scanner version: 2.7.1"\n' > "$fake"; chmod +x "$fake"
r="$work/fake"; lodash_npm "$r"
check provided-binary-with-the-right-version-but-another-checksum-is-rejected 2 'SHA256' "$r" --osv-scanner "$fake"

today="$(utc_date 0)"; future="$(utc_date 30)"

r="$work/npm"; lodash_npm "$r"
check npm-high-fails 1 'GHSA-p6mc-m468-83gw.*lodash 4\.17\.15' "$r"
# #67: the IDs come from the run itself, so a new advisory against the fixture does not turn the test red
bash "$audit" --root "$r" > "$work/blocking.out" 2>&1 || true
grep '^BLOQUEIA: .* lodash 4\.17\.15 ' "$work/blocking.out" | awk -F': ' '{print $3}' > "$work/blocking.ids"
[ "$(wc -l < "$work/blocking.ids")" -ge 2 ] || { echo "FAIL: o fixture lodash devia ter 2 achados bloqueantes ou mais"; sed 's/^/     | /' "$work/blocking.out" | tail -15; exit 1; }
first_id="$(head -1 "$work/blocking.ids" | cut -d' ' -f1)"
printf '# a comment\n%s | nao ha caminho de exploracao | %s\n' "$first_id" "$future" > "$work/by-id.txt"
check exception-by-id-leaves-the-others 1 'BLOQUEIA: ' "$r" --exceptions "$work/by-id.txt"
: > "$work/all.txt"; : > "$work/alias.txt"
while read -r -a ids; do
  for id in "${ids[@]}"; do printf '%s | motivo | %s\n' "$id" "$future" >> "$work/all.txt"; done
  alias="${ids[0]}"; for id in "${ids[@]}"; do case "$id" in CVE-*) alias="$id"; break ;; esac; done
  printf '%s | motivo | %s\n' "$alias" "$today" >> "$work/alias.txt"
done < "$work/blocking.ids"
check valid-exceptions-pass 0 'excecao ate' "$r" --exceptions "$work/all.txt"
# #67: one alias per blocking finding, dated today, which is still valid
check exception-dated-today-passes 0 'passou' "$r" --exceptions "$work/alias.txt"
sed "s/| $today\$/| 2020-01-01/" "$work/alias.txt" > "$work/expired.txt"
check expired-exception-fails 1 'excecao vencida: ' "$r" --exceptions "$work/expired.txt"
printf 'isto nao e uma excecao\n' > "$work/bad.txt"
# #67: a review date has a ceiling of 90 days from today (UTC); the message names the ID and the maximum date
printf 'CVE-2020-8203 | motivo | %s\n' "$(utc_date 91)" > "$work/too-far.txt"
check exception-beyond-the-90-day-ceiling-fails-naming-id-and-maximum 1 "CVE-2020-8203.*$(utc_date 90)" "$r" --exceptions "$work/too-far.txt"
printf '%s | motivo | %s\n' "$first_id" "$(utc_date 90)" > "$work/at-ceiling.txt"
check exception-exactly-at-the-90-day-ceiling-is-valid 1 'excecao ate' "$r" --exceptions "$work/at-ceiling.txt"
check malformed-exception-fails 1 'linha 1' "$r" --exceptions "$work/bad.txt"
check explicit-missing-exceptions-file-is-an-error 2 '' "$r" --exceptions "$work/nao-existe.txt"
mkdir -p "$r/.github"; cp "$work/alias.txt" "$r/.github/dependency-audit-exceptions.txt"
check default-exceptions-path-is-read 0 'passou' "$r"
printf '[[IgnoredVulns]]\nid = "%s"\n' "$first_id" > "$r/osv-scanner.toml"
rm "$r/.github/dependency-audit-exceptions.txt"
check callers-own-osv-config-cannot-bypass 1 "$first_id" "$r"

check private-package-is-not-sent-nor-blocking 0 'passou' "$r" --private 'lodash'
check private-package-leaves-the-other-findings 1 'GHSA-p6mc-m468-83gw' "$r" --private '@barte/internal-lib'
check private-list-accepts-commas-and-spaces 0 'passou' "$r" --private '@barte/internal-lib, lodash'

# #67: the scanner's own line proves the package was dropped before the query; the exact names and the prefix both go through it
has() { grep -qF -- "$1" "$work/out.$case_n" || { echo "FAIL $2: a saida nao tem '$1'"; fail=1; }; }
hasnt() { ! grep -qF -- "$1" "$work/out.$case_n" || { echo "FAIL $2: a saida tem '$1'"; fail=1; }; }
check private-exact-name-is-filtered-out-before-the-query 1 'has been filtered out' "$r" --private '@barte/internal-lib'
has '@barte/internal-lib' private-exact-name-is-filtered-out-before-the-query
hasnt 'lodash/4.17.15 has been filtered' private-exact-name-is-filtered-out-before-the-query

r="$work/scoped"; scoped_npm "$r"
check private-scope-filters-every-package-under-it 1 'has been filtered out' "$r" --private '@barte/*'
has '@barte/internal-lib' private-scope-filters-every-package-under-it
has '@barte/other-lib' private-scope-filters-every-package-under-it
hasnt '@barteish/sibling/3.0.0 has been filtered' private-scope-filters-every-package-under-it
hasnt 'lodash/4.17.15 has been filtered' private-scope-filters-every-package-under-it
check private-scope-leaves-the-public-findings 1 'GHSA-p6mc-m468-83gw.*lodash 4\.17\.15' "$r" --private '@barte/*'
check private-scope-and-exact-name-and-comma-list-together 1 'has been filtered out' "$r" --private '@barteish/sibling, @barte/*'
has '@barteish/sibling' private-scope-and-exact-name-and-comma-list-together
check private-scope-that-matches-nothing-filters-nothing 1 'GHSA-p6mc-m468-83gw' "$r" --private '@nada/*'
hasnt 'has been filtered out' private-scope-that-matches-nothing-filters-nothing
r="$work/scoped-go"; scoped_go "$r"
check private-go-module-prefix-filters-the-modules-under-it 1 'golang\.org/x/net 0\.7\.0' "$r" --private 'github.com/barte-ai-services/*'
has 'github.com/barte-ai-services/core' private-go-module-prefix-filters-the-modules-under-it
has 'github.com/barte-ai-services/kit' private-go-module-prefix-filters-the-modules-under-it
r="$work/scoped-mono"; scoped_npm "$r/web"; scoped_npm "$r/sub/api"
check private-scope-is-expanded-across-every-lockfile 1 'has been filtered out' "$r" --private '@barte/*'
[ "$(grep -c '@barte/internal-lib' "$work/out.$case_n")" -ge 2 ] || { echo "FAIL private-scope-is-expanded-across-every-lockfile: um lockfile ficou sem o filtro"; fail=1; }

# #67: the proof that no private name reaches the query: run the pinned scanner with the config the script generated and
# #67: --all-packages, which lists every package it matched (and so sent); the private names are not among them
osv_cached="${XDG_CACHE_HOME:-$HOME/.cache}/barte-dependency-audit/$(sed -n 's/^OSV_SCANNER_VERSION="\(.*\)"$/\1/p' "$audit")/osv-scanner"
r="$work/scoped"
check private-scope-config-is-kept-for-inspection 1 'has been filtered out' "$r" --private '@barte/*' --keep-config "$work/kept.toml"
for n in '@barte/internal-lib' '@barte/other-lib'; do
  grep -qxF "name = \"$n\"" "$work/kept.toml" || { echo "FAIL kept-config: sem o override de $n"; fail=1; }
done
! grep -qE 'barteish|lodash|\*' "$work/kept.toml" || { echo "FAIL kept-config: ha um nome publico ou um curinga no config"; fail=1; }
"$osv_cached" scan source --format json --all-packages --all-vulns --no-resolve --config "$work/kept.toml" \
  -L "$r/package-lock.json" > "$work/queried.json" 2> /dev/null || true
grep -q '"name": "lodash"' "$work/queried.json" || { echo "FAIL queried: lodash devia estar na consulta"; fail=1; }
grep -q '"name": "@barteish/sibling"' "$work/queried.json" || { echo "FAIL queried: o irmao fora do escopo devia estar na consulta"; fail=1; }
! grep -q '@barte/' "$work/queried.json" || { echo "FAIL queried: um nome privado esta na consulta ao api.osv.dev"; fail=1; }

# #67: a component's own osv-scanner.toml that ignores a private package must not hide it from the offline inventory
# #67: (else the prefix does not expand to it and it reaches the query unfiltered)
r="$work/scoped-ignored"; scoped_npm "$r"
printf '[[PackageOverrides]]\nname = "@barte/internal-lib"\nignore = true\nreason = "x"\n' > "$r/osv-scanner.toml"
check components-config-ignoring-a-private-package-does-not-hide-it-from-the-expansion 1 'GHSA-p6mc-m468-83gw' "$r" --private '@barte/*' --keep-config "$work/kept-ignored.toml"
grep -qxF 'name = "@barte/internal-lib"' "$work/kept-ignored.toml" || { echo "FAIL kept-config-ignored: sem o override de @barte/internal-lib"; fail=1; }
grep -qxF 'name = "@barte/other-lib"' "$work/kept-ignored.toml" || { echo "FAIL kept-config-ignored: sem o override de @barte/other-lib"; fail=1; }
"$osv_cached" scan source --format json --all-packages --all-vulns --no-resolve --config "$work/kept-ignored.toml" \
  -L "$r/package-lock.json" > "$work/queried-ignored.json" 2> /dev/null || true
grep -q '"name": "lodash"' "$work/queried-ignored.json" || { echo "FAIL queried-ignored: lodash devia estar na consulta"; fail=1; }
! grep -q '@barte/' "$work/queried-ignored.json" || { echo "FAIL queried-ignored: um nome privado esta na consulta ao api.osv.dev"; fail=1; }

# #67: when the expansion fails, the reason (named fields) reaches stderr, and no package name does
r="$work/expand-fails"; mkdir -p "$r"; printf '{"lockfileVersion"' > "$r/package-lock.json"
check a-failed-expansion-says-why-on-stderr 2 'prefixos privados' "$r" --private '@barte/*'
has 'entrada=inventory' a-failed-expansion-says-why-on-stderr
hasnt 'internal-lib' a-failed-expansion-says-why-on-stderr
hasnt 'could not extract' a-failed-expansion-says-why-on-stderr

# #67: only a trailing * and the safe characters are accepted: nothing that could break out of the generated TOML
r="$work/scoped"
for bad in 'a"b' 'a"b*' '@barte/*"' 'a\b' 'a*b' '*' '**' '@barte/**' 'a]b' "a'b"; do
  check "private-rejects-$(printf '%s' "$bad" | tr -c 'A-Za-z0-9' _)" 2 'nome de pacote privado invalido' "$r" --private "$bad"
done
printf -v nl 'lodash\n@barte/*'; check private-newline-is-a-separator-never-part-of-a-name 0 'has been filtered out' "$r" --private "$nl"
grep -q 'lodash/4.17.15 has been filtered' "$work/out.$case_n" || { echo "FAIL private-newline: lodash devia ser um nome a parte"; fail=1; }

# #67: an empty PATH entry must not turn the audit into a pass: it fails on the findings (1) or on the tool (2), never 0
path_suffix=":"
check empty-path-entry-does-not-hide-the-findings 1 'GHSA-p6mc-m468-83gw.*lodash 4\.17\.15' "$r"
path_suffix=""

r="$work/pnpm"; lodash_pnpm "$r"
check pnpm-high-fails 1 'GHSA-p6mc-m468-83gw.*pnpm-lock.yaml' "$r"
r="$work/uv"; idna_uv "$r"
check uv-high-fails 1 'idna 3\.6.*uv\.lock' "$r"
printf 'CVE-2024-3651 | motivo | %s\n' "$future" > "$work/uv-exc.txt"
check uv-exception-by-alias-passes 0 'excecao ate' "$r" --exceptions "$work/uv-exc.txt"
r="$work/go"; net_go "$r"
check go-high-fails-through-go-mod 1 'golang\.org/x/net 0\.7\.0.*go\.mod' "$r"
r="$work/gosum-only"; mkdir -p "$r"; printf 'golang.org/x/net v0.7.0 h1:x\n' > "$r/go.sum"
check go-sum-without-go-mod-is-an-error 2 'go\.mod' "$r"

r="$work/empty"; mkdir -p "$r"
check no-lockfile-passes-with-a-notice 0 'nenhum lockfile' "$r"
r="$work/vendored"; lodash_npm "$r/node_modules/dep"; lodash_npm "$r/vendor/x"; lodash_npm "$r/target/x"
printf 'module x\n' > "$r/go.mod"; printf '[package]\nname = "x"\n' > "$r/Cargo.toml"
check lockfiles-in-node_modules-and-vendor-beside-go-mod-are-skipped 0 'nenhum lockfile' "$r"
# #67: only the workflow's own checkout, at the root, is skipped; a .dependency-audit anywhere else is the component's and is audited
r="$work/own-checkout"; lodash_npm "$r/.dependency-audit"
check the-workflows-own-checkout-at-the-root-is-skipped 0 'nenhum lockfile' "$r"
r="$work/nested-checkout"; lodash_npm "$r/sub/.dependency-audit"
check a-nested-dependency-audit-dir-is-audited 1 'sub/\.dependency-audit/package-lock\.json' "$r"
r="$work/not-vendor"; lodash_npm "$r/services/vendor"
check a-vendor-dir-without-go-mod-beside-is-audited 1 'services/vendor/package-lock\.json' "$r"
r="$work/not-target"; lodash_npm "$r/services/target"
check a-target-dir-without-cargo-toml-beside-is-audited 1 'services/target/package-lock\.json' "$r"
r="$work/no-packages"; mkdir -p "$r"
printf '{"name":"x","version":"1.0.0","lockfileVersion":3,"requires":true,"packages":{"":{"name":"x","version":"1.0.0"}}}\n' > "$r/package-lock.json"
check lockfile-without-packages-passes 0 'passou' "$r"
r="$work/mono"; lodash_npm "$r/web"; idna_uv "$r/api"
check monorepo-audits-every-lockfile 1 'package-lock\.json.*|uv\.lock' "$r"
r="$work/corrupt"; mkdir -p "$r"; printf '{"lockfileVersion"' > "$r/package-lock.json"
check corrupt-lockfile-is-a-tool-error-naming-the-lockfile 2 'lockfile ilegivel: package-lock\.json' "$r"
if grep -qE 'could not extract|unexpected end' "$work/out.$case_n"; then echo "FAIL corrupt-lockfile-log: a saida traz o texto do erro do osv-scanner"; fail=1; fi
check unknown-flag-is-a-usage-error 2 '' "$r" --nope
exit "$fail"
