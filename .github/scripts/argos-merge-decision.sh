#!/usr/bin/env bash
# The answer of argos_merge_gate.py for a pull request, with what was said about the commits its head carries over.
# The merge job of argos.yml and argos-auto-merge.yml both ask through this script, and not the gate directly.
#
# When the head is a clean merge of the default branch ("Update branch"), it says nothing new about the pull request:
# what a review said about the commit before it still holds, also when the CI Argos has already approved the new head.
# So the gate is asked again with that chain of commits in BASE_MERGE_OF, and with those whose diff against the base is
# the head's in SAME_DIFF_AS: an approve is carried over only from them. (#173)
#
# Environment: what the gate reads (GH_TOKEN, REPO, PR, HEAD, REQUIRE_RUN), RUNNER_TEMP, and the git credentials for
# github.com, which the caller exports as GIT_CONFIG_*. It prints one line, an answer of the gate, and never `stale`:
# an approve that does not reach the head, and a head whose history cannot be read, answer `wait`. Needs git 2.38+.
set -uo pipefail

here="$(dirname "${BASH_SOURCE[0]}")"
base=refs/argos/base

ask() { python3 -I "$here/argos_merge_gate.py" </dev/null; }
finish() { echo "$1"; exit 0; }

answer="$(ask)" || true
answer="${answer:-wait the gate did not run}"
word="${answer%% *}"
[ "$word" != wait ] || finish "$answer"

count="$(gh api "repos/$REPO/commits/$HEAD" --jq '.parents | length' 2>/dev/null)" \
  || finish "wait could not read the head commit"
# Only a merge can carry earlier commits over, so only a merge costs a fetch.
if [ "$count" != 2 ]; then
  [ "$word" != stale ] || finish "wait ${answer#stale * }"
  finish "$answer"
fi

export GIT_DIR="$RUNNER_TEMP/${REPO##*/}.git"
[ -d "$GIT_DIR" ] || git init -q --bare "$GIT_DIR" >&2 || finish "wait could not prepare the history of the head"
# The remote's HEAD is the default branch, and the gate refuses any other base.
timeout 120 git fetch -q --no-tags "https://github.com/$REPO" "$HEAD" "+HEAD:$base" 2>/dev/null \
  || finish "wait could not fetch the history of the head"

if [ "$word" = stale ]; then
  read -r _ approved why <<<"$answer"
  bash "$here/only-base-merges.sh" "$GIT_DIR" "$approved" "$HEAD" "$base" 2>/dev/null || finish "wait $why"
fi

in_base() { git merge-base --is-ancestor "$1" "$base" 2>/dev/null; }

# Down the branch's side of each merge, for as long as the commit is exactly what git makes of merging the base into it.
# The base is the second parent, or the first when the branch was merged into the base's commit.
unreadable="wait could not read the history of the head"
carried=() commit="$HEAD"
while :; do
  line="$(git rev-list --parents -n1 "$commit" 2>/dev/null)" || finish "$unreadable"
  read -r -a parents <<<"$line"
  [ "${#parents[@]}" -eq 3 ] || break
  side="${parents[1]}"
  in_base "${parents[2]}"
  case $? in
    0) ;;
    1)
      side="${parents[2]}"
      in_base "${parents[1]}"
      case $? in 0) ;; 1) break ;; *) finish "$unreadable" ;; esac
      ;;
    *) finish "$unreadable" ;;
  esac
  # 1 is a conflict, which someone resolved by hand.
  merged="$(git merge-tree --write-tree "${parents[1]}" "${parents[2]}" 2>/dev/null)"
  case $? in 0) ;; 1) break ;; *) finish "$unreadable" ;; esac
  tree="$(git rev-parse "$commit^{tree}" 2>/dev/null)" || finish "$unreadable"
  [ "$merged" = "$tree" ] || break
  [ "${#carried[@]}" -lt 100 ] || finish "wait the head carries over more than 100 commits"
  commit="$side"
  carried+=("$commit")
done

if [ "${#carried[@]}" -gt 0 ]; then
  patch() { git diff --binary --no-color --no-ext-diff "$base...$1" 2>/dev/null | git patch-id --verbatim | cut -d' ' -f1; }
  diff="$(patch "$HEAD")" || finish "$unreadable"
  same=()
  for commit in "${carried[@]}"; do
    if [ -n "$diff" ] && [ "$(patch "$commit")" = "$diff" ]; then same+=("$commit"); fi
  done
  answer="$(BASE_MERGE_OF="${carried[*]}" SAME_DIFF_AS="${same[*]}" ask)" || true
  answer="${answer:-wait the gate did not run}"
fi
[ "${answer%% *}" != stale ] || finish "wait ${answer#stale * }"
finish "$answer"
