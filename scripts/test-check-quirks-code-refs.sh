#!/usr/bin/env bash
# Prove the quirks-guide code-reference checker behaves: names and paths that
# exist pass, missing ones fail, Code: none needs a reason, and a name that
# appears only in Markdown does not count. Each case is a throwaway git repo,
# so this never reads the real guide and cannot go red for an unrelated reason.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
cd "$ROOT"

PY=python3
if ! python3 -c '' >/dev/null 2>&1; then PY=python; fi

native() {
  if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1"; else printf '%s' "$1"; fi
}

failures=0
REPO=""

# new_repo NAME: a fixture repo with one source file that defines getUser.
new_repo() {
  REPO="$TMP/$1"
  mkdir -p "$REPO/src" "$REPO/docs/agents"
  printf 'export function getUser() {}\n' >"$REPO/src/app.ts"
  printf 'plain notes\n' >"$REPO/notes.md"
  git -C "$REPO" init -q
}

# guide: reads the guide body on stdin, writes it under the fixture, stages all.
guide() {
  {
    printf '# Intentional quirks\n\n## 11. Container\n\n'
    cat
  } >"$REPO/docs/agents/11-intentional-quirks.md"
  git -C "$REPO" add -A
}

# expect NAME WANT_EXIT WANT_TEXT: run the checker on $REPO and compare.
expect() {
  local name="$1" want_rc="$2" want_text="$3" out rc=0
  out="$("$PY" scripts/check-quirks-code-refs.py --repo "$(native "$REPO")" 2>&1)" || rc=$?
  if [ "$rc" -eq "$want_rc" ] && grep -qF -- "$want_text" <<<"$out"; then
    printf 'PASS: %s\n' "$name"
  else
    printf 'FAIL: %s (exit %s, wanted %s and text "%s")\n' "$name" "$rc" "$want_rc" "$want_text"
    sed 's/^/  /' <<<"$out"
    failures=$((failures + 1))
  fi
}

new_repo names_that_exist_pass
guide <<'EOF'
## Quirk A
Code: `getUser` in `src/app.ts`
EOF
expect names_that_exist_pass 0 "OK: 1 sections, 2 code references"

new_repo missing_name_fails
guide <<'EOF'
## Quirk A
Code: `noSuchThing`
EOF
expect missing_name_fails 1 "name \`noSuchThing\` is not in the repository"

new_repo missing_path_fails
guide <<'EOF'
## Quirk A
Code: `src/gone.ts`
EOF
expect missing_path_fails 1 "path \`src/gone.ts\` is not in the repository"

new_repo code_none_with_reason_passes
guide <<'EOF'
## Quirk B
Code: none (policy only, no code to point at)
EOF
expect code_none_with_reason_passes 0 "OK: 1 sections, 0 code references"

new_repo code_none_without_reason_fails
guide <<'EOF'
## Quirk B
Code: none
EOF
expect code_none_without_reason_fails 1 "Code: none needs a reason"

new_repo section_without_code_line_fails
guide <<'EOF'
## Quirk C
This section forgot its code line.
EOF
expect section_without_code_line_fails 1 "no Code: line"

new_repo name_only_in_markdown_fails
printf 'onlyInDocs\n' >"$REPO/notes.md"
guide <<'EOF'
## Quirk D
Code: `onlyInDocs`
EOF
expect name_only_in_markdown_fails 1 "name \`onlyInDocs\` is not in the repository"

new_repo name_only_in_tests_fails
mkdir -p "$REPO/tests"
printf 'onlyInTests()\n' >"$REPO/tests/app.ts"
guide <<'EOF'
## Quirk E
Code: `onlyInTests`
EOF
expect name_only_in_tests_fails 1 "name \`onlyInTests\` is not in the repository"

new_repo unquoted_reference_fails
guide <<'EOF'
## Quirk F
Code: `getUser` (goneThing)
EOF
expect unquoted_reference_fails 1 "text outside backticks: (goneThing)"

new_repo empty_guide_fails
guide </dev/null
expect empty_guide_fails 1 "the guide has no sections"

if [ "$failures" -gt 0 ]; then
  echo "FAILED: ${failures} quirks code-reference case(s) did not behave as required" >&2
  exit 1
fi
echo "All quirks code-reference checks behaved as required."
