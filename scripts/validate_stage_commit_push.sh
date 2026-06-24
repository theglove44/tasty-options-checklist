#!/usr/bin/env bash

set -euo pipefail

usage() {
    cat <<'EOF'
Usage:
  scripts/validate_stage_commit_push.sh -m "Commit message"
  scripts/validate_stage_commit_push.sh --check-only

Options:
  -m, --message MESSAGE  Commit message used when staged changes exist.
  --remote REMOTE        Git remote to push to. Defaults to origin.
  --check-only           Run status, diff, and pytest without staging or pushing.
  --no-push              Validate, stage, inspect, and commit without pushing.
  -h, --help             Show this help.

The workflow runs:
  git status --short
  git diff --stat
  pytest
  git add -A
  git diff --cached --name-only
  git diff --cached --stat
  git commit -m MESSAGE  # only when staged changes exist
  git push -u REMOTE BRANCH
EOF
}

commit_message=""
remote="origin"
check_only=false
no_push=false

while (($#)); do
    case "$1" in
        -m|--message)
            if (($# < 2)); then
                echo "Missing value for $1." >&2
                usage >&2
                exit 2
            fi
            commit_message="$2"
            shift 2
            ;;
        --remote)
            if (($# < 2)); then
                echo "Missing value for --remote." >&2
                usage >&2
                exit 2
            fi
            remote="$2"
            shift 2
            ;;
        --check-only)
            check_only=true
            shift
            ;;
        --no-push)
            no_push=true
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "Unknown argument: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

repo_root="$(git rev-parse --show-toplevel 2>/dev/null || true)"
if [[ -z "$repo_root" ]]; then
    echo "Not inside a Git repository." >&2
    exit 1
fi
cd "$repo_root"

branch="$(git branch --show-current)"
if [[ -z "$branch" ]]; then
    echo "Detached HEAD is not supported by this workflow." >&2
    exit 1
fi

if ! git remote get-url "$remote" >/dev/null 2>&1; then
    echo "Git remote '$remote' does not exist." >&2
    exit 1
fi

if [[ "$check_only" == false && -z "$commit_message" && -n "$(git status --porcelain=v1)" ]]; then
    echo "A commit message is required when the working tree has changes." >&2
    exit 2
fi

echo '$ git status --short'
git status --short

echo '$ git diff --stat'
git diff --stat

if [[ -x ".venv/bin/python" ]]; then
    echo '$ .venv/bin/python -m pytest'
    .venv/bin/python -m pytest
elif command -v pytest >/dev/null 2>&1; then
    echo '$ pytest'
    pytest
else
    echo "pytest is unavailable; create .venv or install the development dependencies." >&2
    exit 1
fi

if [[ "$check_only" == true ]]; then
    echo "Check-only workflow complete. No files were staged, committed, or pushed."
    exit 0
fi

echo '$ git add -A'
git add -A

echo '$ git diff --cached --name-only'
git diff --cached --name-only

echo '$ git diff --cached --stat'
git diff --cached --stat

if git diff --cached --quiet; then
    echo "No staged changes; no commit was created."
else
    echo '$ git commit -m <message>'
    git commit -m "$commit_message"
fi

if [[ "$no_push" == true ]]; then
    echo "Push skipped by --no-push."
else
    echo "\$ git push -u $remote $branch"
    git push -u "$remote" "$branch"
fi

echo '$ git status --short --branch'
git status --short --branch
