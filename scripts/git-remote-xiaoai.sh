#!/bin/sh
# Git remote-helper protocol. Git uses one refspec for all push URLs, so
# advertise the actual target as v2, then push to its real branch by name.
set -eu
case "$1/$2" in
    dual/origin/v2|dual/github/v2|dual/origin/master|dual/gitee/master) ;;
    *) exit 1 ;;
esac
remote=${2%/*}
target=refs/heads/${2#*/}
ref=refs/heads/v2
dry_run=
quiet=
while IFS= read -r line; do
    case "$line" in
        capabilities) printf 'push\noption\n\n' ;;
        'option dry-run true') dry_run=--dry-run; echo ok ;;
        'option verbosity 0') quiet=--quiet; echo ok ;;
        'option '*) echo unsupported ;;
        'list for-push')
            if test -z "$quiet"; then printf '→ %s\n' "$2" >&2; fi
            tip=$(git ls-remote --refs "$remote" "$target" </dev/null)
            if test -n "$tip"; then
                printf '%s %s\n' "${tip%%[[:space:]]*}" "$ref"
            fi
            echo ;;
        "push $ref:$ref")
            # Only accept a single ordinary v2 update. Never forward a deletion
            # or force flag. Keep child Git I/O separate from the protocol.
            IFS= read -r end && test -z "$end" || exit 1
            if git push $quiet $dry_run "$remote" "$ref:$target" </dev/null >&2; then
                printf 'ok %s\n\n' "$ref"
            else
                printf 'error %s %s failed\n\n' "$ref" "$2"
            fi ;;
        '') exit 0 ;;
        *) echo "Unsupported dual push command: $line" >&2; exit 1 ;;
    esac
done
