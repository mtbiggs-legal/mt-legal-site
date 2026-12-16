#!/usr/bin/env bash
# Sync the deploy copy (mt-legal-site) with a committed branch of this repo.
# The macOS / Linux twin of sync_site.ps1: same rules, same output.
#
# Copies only files committed on --ref (default: master), so .env, credentials,
# client data and anything untracked can never reach the deploy repo.
# .claude/, CLAUDE.md and .gitignore are skipped; the deploy repo keeps its own
# .gitignore. Files the deploy repo tracks that no longer exist on --ref are
# deleted. Symbolic links and submodules are never copied.
#
# Without --apply it only prints what would change. Nothing is committed or
# pushed: review with git status in mt-legal-site, then commit and push there.
#
# Usage:
#   scripts/sync_site.sh                  preview
#   scripts/sync_site.sh --apply          make the changes
#   scripts/sync_site.sh --ref <branch> --site <path to deploy repo>
#
# Written for the bash 3.2 that ships with macOS (no associative arrays).

set -euo pipefail

ref="master"
site=""
apply=0
while [ $# -gt 0 ]; do
    case "$1" in
        --apply) apply=1 ;;
        --ref)   ref="${2:?--ref needs a value}"; shift ;;
        --site)  site="${2:?--site needs a value}"; shift ;;
        -h|--help) sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "Unknown option: $1 (try --help)" >&2; exit 2 ;;
    esac
    shift
done

root="$(cd "$(dirname "$0")/.." && pwd)"
[ -n "$site" ] || site="$root/mt-legal-site"

if [ ! -d "$site/.git" ]; then
    echo "No git repo at $site" >&2; exit 1
fi
if ! git -C "$root" rev-parse --verify --quiet "$ref^{commit}" >/dev/null; then
    echo "Unknown ref: $ref" >&2; exit 1
fi
site_real="$(cd "$site" && pwd -P)"

# Paths never copied to, or deleted from, the deploy repo.
skipped() {
    case "$1" in
        CLAUDE.md|.gitignore|.claude/*) return 0 ;;
    esac
    return 1
}

# Refuse to write or delete through a link that leads out of the deploy repo.
inside_site() {
    local real
    real="$(cd "$(dirname "$site/$1")" && pwd -P)"
    case "$real" in
        "$site_real"|"$site_real"/*) return 0 ;;
    esac
    echo "Refusing $1: its folder resolves outside the deploy repo ($real)" >&2
    return 1
}

if [ -t 1 ]; then
    green=$'\033[32m'; yellow=$'\033[33m'; red=$'\033[31m'; plain=$'\033[0m'
else
    green=""; yellow=""; red=""; plain=""
fi

tmp="$(mktemp -d "${TMPDIR:-/tmp}/mt-legal-sync.XXXXXX")"
trap 'rm -rf "$tmp"' EXIT
export LC_ALL=C   # one sort order for sort and comm

# Source files on the ref: "<path><TAB><blob hash><TAB><mode>", sorted by path.
# Only regular files (100644/100755); links (120000) and submodules are skipped.
git -C "$root" -c core.quotePath=false ls-tree -r "$ref" |
    while IFS=$'\t' read -r meta path; do
        if skipped "$path"; then continue; fi
        mode="${meta%% *}"
        case "$mode" in
            100644|100755) ;;
            *) echo "Skipping $path (mode $mode: not a regular file)" >&2; continue ;;
        esac
        printf '%s\t%s\t%s\n' "$path" "${meta##* }" "$mode"
    done | sort > "$tmp/source"
cut -f1 "$tmp/source" > "$tmp/source_paths"

# Files the deploy repo tracks.
git -C "$site" -c core.quotePath=false ls-files |
    while IFS= read -r path; do
        if skipped "$path"; then continue; fi
        printf '%s\n' "$path"
    done | sort > "$tmp/tracked"

# Split source files into new ones and ones already in the deploy repo.
: > "$tmp/added"; : > "$tmp/existing"
while IFS=$'\t' read -r path hash mode; do
    if [ -e "$site/$path" ] || [ -L "$site/$path" ]; then
        printf '%s\t%s\t%s\n' "$path" "$hash" "$mode" >> "$tmp/existing"
    else
        printf '%s\t%s\t%s\n' "$path" "$hash" "$mode" >> "$tmp/added"
    fi
done < "$tmp/source"

# Changed: the deploy copy's content hash differs from the ref's.
: > "$tmp/changed"
if [ -s "$tmp/existing" ]; then
    cut -f1 "$tmp/existing" | (cd "$site" && git hash-object --stdin-paths) > "$tmp/have"
    paste "$tmp/existing" "$tmp/have" |
        awk -F'\t' '$2 != $4 { print $1 "\t" $2 "\t" $3 }' > "$tmp/changed"
fi

# Removed: tracked in the deploy repo, gone from the ref, still on disk.
: > "$tmp/removed"
comm -23 "$tmp/tracked" "$tmp/source_paths" |
    while IFS= read -r path; do
        if [ -e "$site/$path" ] || [ -L "$site/$path" ]; then printf '%s\n' "$path"; fi
    done > "$tmp/removed"

count() { wc -l < "$1" | tr -d ' '; }
n_add=$(count "$tmp/added"); n_upd=$(count "$tmp/changed"); n_del=$(count "$tmp/removed")

echo "Source: $ref ($(git -C "$root" log -1 --format='%h %s' "$ref"))"
echo "Target: $site"
echo
cut -f1 "$tmp/added"   | while IFS= read -r f; do printf '%s  add     %s%s\n' "$green" "$f" "$plain"; done
cut -f1 "$tmp/changed" | while IFS= read -r f; do printf '%s  update  %s%s\n' "$yellow" "$f" "$plain"; done
while IFS= read -r f; do printf '%s  delete  %s%s\n' "$red" "$f" "$plain"; done < "$tmp/removed"
echo
echo "$n_add to add, $n_upd to update, $n_del to delete"

if [ "$apply" -ne 1 ]; then
    echo "Preview only. Run again with --apply to make these changes."
    exit 0
fi
if [ $((n_add + n_upd + n_del)) -eq 0 ]; then exit 0; fi

# Write each file straight from its committed blob, so only committed bytes
# land in the deploy repo and nothing on disk is ever followed or read.
cat "$tmp/added" "$tmp/changed" | while IFS=$'\t' read -r f hash mode; do
    mkdir -p "$(dirname "$site/$f")"
    inside_site "$f"
    rm -f "$site/$f"   # replaces a link instead of writing through it
    git -C "$root" cat-file blob "$hash" > "$site/$f"
    if [ "$mode" = "100755" ]; then chmod +x "$site/$f"; fi
done
while IFS= read -r f; do
    inside_site "$f"
    rm -f "$site/$f"
done < "$tmp/removed"

echo
echo "Done. Review, then commit and push in the deploy repo:"
git -C "$site" status --short
