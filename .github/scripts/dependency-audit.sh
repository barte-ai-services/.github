#!/usr/bin/env bash
# #67: audits a repository's lockfiles against OSV, in the reusable workflow and in `make check`; --help prints the usage
set -euo pipefail

usage() {
  cat <<'USAGE'
Usage: dependency-audit.sh [--root DIR] [--exceptions FILE] [--private NAMES] [--osv-scanner PATH] [--summary FILE]
                           [--keep-config FILE]
  --root DIR          the repository to audit (default .)
  --exceptions FILE   exceptions, one `ID | motivo | AAAA-MM-DD` per line; the date is at most 90 days from today (UTC),
                      later fails naming the ID and the maximum date (default DIR/.github/dependency-audit-exceptions.txt;
                      absent default = no exceptions; a file given here and missing is an error)
  --private NAMES     the internal packages, separated by space or comma: an exact name, or a prefix/scope ending in *
                      (`@barte/*`, `github.com/barte-ai-services/*`). They are dropped from the scan before the query to
                      api.osv.dev, so their names never leave the machine, and never fail it. A prefix is expanded to
                      the exact names in the lockfiles by an offline read (no request); if that read fails the audit
                      stops with exit 2 and queries nothing. Only A-Z a-z 0-9 @ _ . / + - and a final * are accepted.
  --osv-scanner PATH  a preinstalled osv-scanner, accepted only when it is the pinned version and has the pinned SHA256
                      of this platform (also OSV_SCANNER_BIN)
  --summary FILE      appends the result as markdown to FILE (the workflow gives $GITHUB_STEP_SUMMARY)
  --keep-config FILE  copies to FILE the osv-scanner.toml this run generated, to inspect what is handed to the scanner
                      (tests and diagnosis; it lists the private names, so do not publish it)
Exit: 0 pass, 1 a HIGH or CRITICAL vulnerability without a valid exception or an expired, too-distant or malformed exception,
2 usage or tool error (the audit fails closed: an osv-scanner that could not read a lockfile is not a pass).
Lockfiles: uv.lock, pnpm-lock.yaml, package-lock.json, Cargo.lock, and go.sum. osv-scanner has no go.sum reader, so
for a go.sum the go.mod beside it is scanned (the same module graph, with the versions). Excluded: node_modules, .venv,
.git, a vendor directory beside a go.mod, a target directory beside a Cargo.toml, and the workflow's own checkout at
DIR/.dependency-audit (only that one, at the root: a .dependency-audit aninhado, such as sub/.dependency-audit, is the
component's and is audited). Severity and exceptions: dependency_audit.py, which sits beside this script.
USAGE
}

# #67: osv-scanner, pinned by version and by the SHA256 of each platform's binary, from the release's osv-scanner_SHA256SUMS
OSV_SCANNER_VERSION="2.7.1"
osv_sha256() { # #67: the platform's checksum, empty when there is no binary for it
  case "$1" in
    linux_amd64)  OSV_SHA256="fb7dab19a8bd9bbe5c3189f09d4b7ee1820c9553a23bac202648a56efd2f6ee8" ;;
    linux_arm64)  OSV_SHA256="983d22fbad9724514e3fcc6acc83b5fa64c5ffa6b0d9f510028f22c1b223ff81" ;;
    darwin_amd64) OSV_SHA256="b8420d5485ba792626315f1bf9a5a2046e971d38eea75bf9090c38852dbc3b1b" ;;
    darwin_arm64) OSV_SHA256="b22c02877a811c8f78956e8643efa554932b7378f590d13f8e97d4e9448a29f3" ;;
    *) OSV_SHA256="" ;;
  esac
}

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
die() { echo "dependency-audit: erro: $*" >&2; exit 2; }

root="." exceptions="" private="" osv_bin="${OSV_SCANNER_BIN:-}" summary="" keep_config=""
while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --root|--exceptions|--private|--osv-scanner|--summary|--keep-config)
      [ $# -ge 2 ] || die "$1 pede um valor"
      case "$1" in
        --root) root="$2" ;; --exceptions) exceptions="$2" ;; --private) private="$2" ;;
        --osv-scanner) osv_bin="$2" ;; --summary) summary="$2" ;; --keep-config) keep_config="$2" ;;
      esac
      shift 2 ;;
    *) die "argumento desconhecido: $1 (veja $0 --help)" ;;
  esac
done
[ -d "$root" ] || die "--root nao e um diretorio: $root"
root="$(cd "$root" && pwd -P)"
command -v python3 >/dev/null || die "python3 nao encontrado"
[ -f "$here/dependency_audit.py" ] || die "dependency_audit.py nao esta ao lado de $0"

if [ -z "$exceptions" ]; then
  [ ! -f "$root/.github/dependency-audit-exceptions.txt" ] || exceptions="$root/.github/dependency-audit-exceptions.txt"
elif [ ! -f "$exceptions" ]; then
  die "arquivo de excecoes nao encontrado: $exceptions"
fi

platform() {
  local os arch
  os="$(uname -s | tr '[:upper:]' '[:lower:]')"; arch="$(uname -m)"
  case "$arch" in x86_64|amd64) arch=amd64 ;; aarch64|arm64) arch=arm64 ;; esac
  echo "${os}_${arch}"
}

verify_binary() { # #67: the binary at $1 must have the pinned checksum, checked on every use
  local sum
  if command -v sha256sum >/dev/null; then sum="$(sha256sum "$1" | cut -d' ' -f1)"; else sum="$(shasum -a 256 "$1" | cut -d' ' -f1)"; fi
  [ "$sum" = "$OSV_SHA256" ]
}

ensure_osv_scanner() { # #67: prints the path of a verified osv-scanner
  local target cache bin tmp
  target="$(platform)"; osv_sha256 "$target"
  [ -n "$OSV_SHA256" ] || die "sem osv-scanner fixado para a plataforma $target"
  cache="${XDG_CACHE_HOME:-$HOME/.cache}/barte-dependency-audit/$OSV_SCANNER_VERSION"
  bin="$cache/osv-scanner"
  if [ -f "$bin" ] && verify_binary "$bin"; then echo "$bin"; return; fi
  mkdir -p "$cache"; tmp="$(mktemp "$cache/download.XXXXXX")"
  curl -fsSL --connect-timeout 10 --max-time 300 --retry 3 -o "$tmp" \
    "https://github.com/google/osv-scanner/releases/download/v${OSV_SCANNER_VERSION}/osv-scanner_${target}" \
    || { rm -f "$tmp"; die "nao consegui baixar o osv-scanner v$OSV_SCANNER_VERSION"; }
  verify_binary "$tmp" || { rm -f "$tmp"; die "o SHA256 do osv-scanner baixado nao e o fixado"; }
  chmod +x "$tmp"; mv -f "$tmp" "$bin"
  echo "$bin"
}

if [ -n "$osv_bin" ]; then
  [ -x "$osv_bin" ] || die "osv-scanner indicado nao e executavel: $osv_bin"
  osv_sha256 "$(platform)"
  [ -n "$OSV_SHA256" ] || die "sem osv-scanner fixado para a plataforma $(platform)"
  verify_binary "$osv_bin" || die "o SHA256 do osv-scanner indicado nao e o fixado: $osv_bin"
  "$osv_bin" --version 2>/dev/null | head -1 | grep -qF "osv-scanner version: $OSV_SCANNER_VERSION" \
    || die "o osv-scanner indicado nao e a versao fixada $OSV_SCANNER_VERSION"
else
  osv_bin="$(ensure_osv_scanner)"
fi

work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT

# #67: a vendor directory beside a go.mod, or a target directory beside a Cargo.toml, anywhere above the file, is not audited.
# #67: Done in bash, not with find -execdir: GNU find refuses -execdir when PATH has an empty entry, and the audit must not depend on it.
in_skipped_dir() { # #67: $1 is the directory of a lockfile
  local d="$1"
  while [ "$d" != "$root" ] && [ "$d" != "/" ] && [ -n "$d" ]; do
    case "${d##*/}" in
      vendor) [ ! -f "${d%/*}/go.mod" ] || return 0 ;;
      target) [ ! -f "${d%/*}/Cargo.toml" ] || return 0 ;;
    esac
    d="${d%/*}"
  done
  return 1
}

# #67: lockfiles, relative to the root. A go.sum stands for the go.mod beside it.
# #67: The listing goes to a file first, so a failing find or sort is an error (exit 2), never an empty list that passes.
# #67: .dependency-audit is skipped only at "$root/.dependency-audit", where the workflow checks out its own scripts; a nested one is audited
find "$root" \( -name node_modules -o -name .venv -o -name .git -o -path "$root/.dependency-audit" \) -prune \
  -o -type f \( -name uv.lock -o -name pnpm-lock.yaml -o -name package-lock.json -o -name Cargo.lock -o -name go.sum \) -print \
  | sort > "$work/lockfiles" || die "nao consegui listar os lockfiles em $root"
lockfiles=()
while IFS= read -r found; do
  ! in_skipped_dir "${found%/*}" || continue
  case "$found" in
    */go.sum)
      [ -f "${found%go.sum}go.mod" ] || die "go.sum sem go.mod ao lado: ${found#"$root"/} (o osv-scanner le o go.mod)"
      lockfiles+=("${found%go.sum}go.mod") ;;
    *) lockfiles+=("$found") ;;
  esac
done < "$work/lockfiles"

# #67: --private is an exact name, or a prefix/scope ending in * that is expanded to the exact names in the lockfiles.
# #67: Only the safe characters and a final * pass, so a name can never break out of the TOML written below.
private_re='^[A-Za-z0-9@_./+-]+\*?$'
private_names=() private_prefixes=()
set -f # #67: a * here is a prefix, never a shell glob
for name in ${private//,/ }; do
  [[ "$name" =~ $private_re ]] || die "nome de pacote privado invalido: $name"
  case "$name" in *\*) private_prefixes+=("$name") ;; *) private_names+=("$name") ;; esac
done
set +f
if [ ${#private_prefixes[@]} -gt 0 ] && [ ${#lockfiles[@]} -gt 0 ]; then
  # #67: an offline read of the same lockfiles lists their packages; it makes no request. The scanner's exit is ignored
  # #67: (offline it cannot match the database), the inventory is what counts: without a valid one nothing is queried.
  # #67: the read gets an empty config the script owns: the component's own osv-scanner.toml, beside its lockfile, could ignore
  # #67: a private package, which would then vanish from the inventory and reach the query unfiltered
  : > "$work/inventory.toml"
  inventory_args=(scan source --offline --format json --all-packages --no-resolve --no-call-analysis go --no-call-analysis rust
    --config "$work/inventory.toml")
  for lock in "${lockfiles[@]}"; do inventory_args+=(-L "$lock"); done
  "$osv_bin" "${inventory_args[@]}" > "$work/inventory.json" 2> /dev/null || true
  expand_args=(--results "$work/inventory.json")
  for prefix in "${private_prefixes[@]}"; do expand_args+=(--expand-private "$prefix"); done
  # #67: its stderr is kept: its messages are named fields, never a package name (the scanner's, above, is discarded)
  python3 -I "$here/dependency_audit.py" "${expand_args[@]}" > "$work/expanded-names" \
    || die "nao consegui expandir os prefixos privados; nada foi consultado"
  while IFS= read -r name; do
    [[ "$name" =~ $private_re ]] && [[ "$name" != *\* ]] || die "um pacote privado tem caracteres que nao posso gravar no config; nada foi consultado"
    private_names+=("$name")
  done < "$work/expanded-names"
fi

# #67: an explicit config replaces the caller's osv-scanner.toml, so its IgnoredVulns cannot skip the dated exceptions
# #67: each private package is an ignored override: osv-scanner filters it out before it queries OSV
config="$work/osv-scanner.toml"; : > "$config"
for name in ${private_names[@]+"${private_names[@]}"}; do
  printf '[[PackageOverrides]]\nname = "%s"\nignore = true\nreason = "pacote privado"\n\n' "$name" >> "$config"
done
[ -z "$keep_config" ] || cp "$config" "$keep_config"

results="$work/osv.json"
code=0 # #67: the osv-scanner's exit code, handed to the evaluator below
if [ ${#lockfiles[@]} -eq 0 ]; then
  echo "aviso: nenhum lockfile encontrado em $root (uv.lock, pnpm-lock.yaml, package-lock.json, go.sum, Cargo.lock); nada a auditar"
  echo '{"results": []}' > "$results"
else
  args=(scan source --format json --all-vulns --no-resolve --no-call-analysis go --no-call-analysis rust --config "$config")
  for lock in "${lockfiles[@]}"; do args+=(-L "$lock"); done
  echo "auditando ${#lockfiles[@]} lockfile(s) com osv-scanner v$OSV_SCANNER_VERSION:"
  printf '  %s\n' "${lockfiles[@]#"$root"/}"
  code=0; "$osv_bin" "${args[@]}" > "$results" 2> "$work/osv.err" || code=$?
  if [ "$code" -eq 128 ]; then
    # #67: exit 128 is "no packages found": lockfiles with no third-party package are a pass, through the evaluator
    echo "aviso: o osv-scanner nao achou pacotes nos lockfiles; nada a auditar"
    echo '{"results": []}' > "$results"
  elif [ "$code" -gt 1 ] || [ ! -s "$results" ]; then
    # #67: named fields only: the lockfiles the scanner could not read, never its error text or the runner's paths
    for lock in "${lockfiles[@]}"; do
      ! grep -qF "${lock#/}: could not extract" "$work/osv.err" || echo "lockfile ilegivel: ${lock#"$root"/}" >&2
    done
    die "osv-scanner falhou (saida $code); a auditoria falha fechada"
  fi
  grep -E 'has been filtered out|Filtered [0-9]+ ignored' "$work/osv.err" || true
fi

eval_args=(--results "$results" --root "$root")
[ -z "$exceptions" ] || eval_args+=(--exceptions "$exceptions")
eval_args+=(--scanner-exit "$code")
code=0; python3 -I "$here/dependency_audit.py" "${eval_args[@]}" > "$work/report.txt" || code=$?
cat "$work/report.txt"
if [ -n "$summary" ]; then
  { echo "### dependency-audit"; echo; echo '```text'; cat "$work/report.txt"; echo '```'; } >> "$summary"
fi
exit "$code"
