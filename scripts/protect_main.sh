#!/usr/bin/env bash
# Apply branch protection to main via the GitHub API (classic branch protection).
#
# Usage:   scripts/protect_main.sh [owner/repo]
# Needs:   gh CLI, authenticated, with admin rights on the repo.
# Note:    do not combine with a UI ruleset on the same branch; use one or the other.
#
# Required checks are the CI matrix jobs in .github/workflows/ci.yml. If you change
# the Python matrix there, update CHECKS below. Checks must have run at least once.
set -euo pipefail

REPO="${1:-$(gh repo view --json nameWithOwner -q .nameWithOwner)}"
BRANCH="main"
# One required check per Python version in the ci.yml matrix. Why all three: the project
# promises requires-python >=3.11, and the matrix is what verifies it (oldest + two newest).
# They run in parallel, so this costs little time. See the comment in ci.yml.
CHECKS='["test (3.11)", "test (3.12)", "test (3.13)"]'

echo "Applying protection to ${REPO}@${BRANCH}"

gh api --method PUT "repos/${REPO}/branches/${BRANCH}/protection" --input - <<JSON
{
  "required_status_checks": {
    "strict": true,
    "contexts": ${CHECKS}
  },
  "enforce_admins": false,
  "required_pull_request_reviews": {
    "required_approving_review_count": 0,
    "require_code_owner_reviews": false,
    "dismiss_stale_reviews": true
  },
  "restrictions": null,
  "allow_force_pushes": false,
  "allow_deletions": false,
  "required_linear_history": false,
  "required_conversation_resolution": true
}
JSON

echo "Done. Current protection:"
gh api "repos/${REPO}/branches/${BRANCH}/protection" \
  -q '{checks: .required_status_checks.contexts, strict: .required_status_checks.strict, approvals: .required_pull_request_reviews.required_approving_review_count, force_push: .allow_force_pushes.enabled, deletions: .allow_deletions.enabled}'
