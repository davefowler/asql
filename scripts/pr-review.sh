#!/usr/bin/env bash
# Independent review of a pull request by a fresh Claude Code process.
#
#   just pr-review 40            review PR 40, write .tmp/review/pr-40-<sha8>.md
#   just pr-review 40 --post     also post the review as a comment on the PR
#   just pr-review 40 --model opus
#
# "Independent" means the reviewer shares nothing with whoever wrote the
# change: it is a new `claude -p` process, started in a clean checkout of the
# PR's head, given only the rubric in .claude/agents/reviewer.md and the PR's
# own description. It has no edit tools and is told not to change anything,
# but it can run Python and the PR's tests, so treat a PR from someone you do
# not trust as you would its code: this is not a sandbox.
set -euo pipefail

usage() {
    sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'
    exit "${1:-0}"
}

pr=""
post=false
model=""
while [ $# -gt 0 ]; do
    case "$1" in
        --post) post=true ;;
        --model)
            [ $# -ge 2 ] || usage 2
            model="$2"
            shift
            ;;
        -h | --help) usage ;;
        *[!0-9]*) echo "unknown argument: $1" >&2; usage 2 ;;
        *) pr="$1" ;;
    esac
    shift
done
[ -n "$pr" ] || usage 2

for tool in gh claude git; do
    command -v "$tool" >/dev/null || { echo "$tool is required" >&2; exit 1; }
done

root=$(git rev-parse --show-toplevel)
cd "$root"

title=$(gh pr view "$pr" --json title -q .title)
base_ref=$(gh pr view "$pr" --json baseRefName -q .baseRefName)
head_ref=$(gh pr view "$pr" --json headRefName -q .headRefName)
head_sha=$(gh pr view "$pr" --json headRefOid -q .headRefOid)
body=$(gh pr view "$pr" --json body -q .body)
# Earlier review rounds and the author's answers, so a re-review checks the
# blocking findings were dealt with and does not raise a settled point again.
earlier=$(gh pr view "$pr" --json comments \
    -q '.comments[] | "---- comment by \(.author.login), \(.createdAt)\n\(.body)\n"')

# pull/N/head also exists for a PR from a fork, whose branch is not on origin.
git fetch --quiet origin "$base_ref" "pull/$pr/head"
base_sha=$(git merge-base "origin/$base_ref" "$head_sha")
sha8=${head_sha:0:8}

# A clean checkout of the head, so the reviewer reads the PR and not whatever
# is in the working tree, and cannot see the author's uncommitted work.
tree="$root/.tmp/review/pr-$pr"
out="$root/.tmp/review/pr-$pr-$sha8.md"
mkdir -p "$root/.tmp/review"
git worktree remove --force "$tree" 2>/dev/null || true
git worktree add --quiet --detach "$tree" "$head_sha"
trap 'git -C "$root" worktree remove --force "$tree" 2>/dev/null || true' EXIT

# The rubric is the agent file without its frontmatter.
rubric=$(awk 'f>=2 {print} /^---$/ {f++}' "$root/.claude/agents/reviewer.md")

prompt="$rubric

## The change

Pull request #$pr: $title
Base: $base_ref at ${base_sha:0:8}. Head: $head_ref at $sha8.
You are in a clean checkout of the head.

The diff:   git diff $base_sha..HEAD
Its files:  git diff --stat $base_sha..HEAD
Its commits: git log --oneline $base_sha..HEAD

### Description, as its author wrote it

$body

### Earlier comments on this pull request (reviews and replies), oldest first

${earlier:-None.}"

args=(-p "$prompt"
    --allowedTools Read Grep Glob Agent Task
    "Bash(git diff:*)" "Bash(git log:*)" "Bash(git show:*)" "Bash(git blame:*)"
    "Bash(git grep:*)" "Bash(git ls-files:*)" "Bash(git status:*)"
    "Bash(just test:*)" "Bash(uv run --all-extras --locked python -c:*)"
    "Bash(ls:*)" "Bash(wc:*)"
    --disallowedTools Edit Write NotebookEdit)
[ -n "$model" ] && args+=(--model "$model")

echo "Reviewing PR #$pr ($sha8 against $base_ref) with a fresh agent..." >&2
(cd "$tree" && claude "${args[@]}") >"$out.raw"
# Keep the report alone: from its title to the verdict. The reviewer often
# wraps it in the code fence the format is shown in, and sometimes adds a
# remark after it; neither belongs in a PR comment.
awk '/^# Independent review/ {on=1}
     !on && /^```/ {next}
     !on && !/^[[:space:]]*$/ {on=1}
     on && done && /^(```)?[[:space:]]*$/ {exit}
     on {print}
     on && verdict && /APPROVED|REQUEST CHANGES/ {done=1}
     /^## Verdict/ {verdict=1}' "$out.raw" >"$out"
rm -f "$out.raw"

verdict=$(grep -A2 '^## Verdict' "$out" | grep -Eo 'APPROVED|REQUEST CHANGES' | head -1 || true)
echo "Review written to ${out#"$root"/}" >&2
echo "Verdict: ${verdict:-none found; read the review}" >&2

if $post; then
    {
        echo "_Independent review by a fresh agent (\`just pr-review $pr\`), head \`$sha8\`._"
        echo
        cat "$out"
    } | gh pr comment "$pr" --body-file - >/dev/null
    echo "Posted to PR #$pr" >&2
fi

[ "$verdict" = "APPROVED" ]
