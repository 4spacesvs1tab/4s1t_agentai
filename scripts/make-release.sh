#!/usr/bin/env bash
# make-release.sh — create a clean orphan release branch with no git history
#
# Usage:
#   ./scripts/make-release.sh [version]
#
# If version is omitted, it is read from the VERSION file.
#
# What this does:
#   1. Creates an orphan branch (zero history) from the current working tree
#   2. Removes local-only paths from the index (files stay on disk)
#   3. Makes a single clean commit
#   4. Prints the push command — you must run it manually
#   5. Leaves you on the release branch; prints the cleanup command
#
# Pre-flight checklist:
#   - All changes you want in the release are committed on main
#   - config/nostr_nip17.yaml is automatically stripped from the release index
#   - src/.env is NOT committed (it is in .gitignore)
#   - GitHub remote is named 'github' (or change REMOTE below)

set -euo pipefail

REMOTE="${GITHUB_REMOTE:-github}"
VERSION="${1:-$(cat "$(git rev-parse --show-toplevel)/VERSION" 2>/dev/null || echo "unknown")}"
BRANCH="release/${VERSION}"
ROOT="$(git rev-parse --show-toplevel)"

# ── Paths to strip from the release index ──────────────────────────────────
STRIP=(
  # Local-only secrets and AI memory
  ".secrets"
  ".goose"
  ".claude"
  # Claude Code project instructions — contain deployment details, server names, local paths
  "CLAUDE.md"
  # Development archive (deployment history, internal docs)
  "01_archive"
  "00_archive"
  # Operator-private tooling and docs (gitignored; listed here as a second guard)
  "scripts/backup"
  "scripts/sanitize-for-public.py"
  "docs/design"
  ".release-denylist"
  ".env"
  "src/.env"
  "src/config/kb_domains.yaml"
  # Cryptographic material — users generate their own
  "certs/approval-private.pem"
  "certs/approval-public.pem"
  # Local relay config — contains personal npub and local IP
  "config/nostr_nip17.yaml"
  # SDD design layer — internal development artefacts, not for end users
  "sdd"
  # Internal project management docs
  "DIRECTORY_ORGANIZATION_RULES.md"
  # Database files that may contain test/dev data
  "src/test.db"
  "src/test.db-shm"
  "src/test.db-wal"
  "src/chroma/chroma.sqlite3"
  # Backup/scratch files left over from development
  "src/api/auth_routes.py.backup"
  "src/api/auth_routes.py.backup2"
  "src/api/web_routes.py.backup"
  "src/api/web_routes.py.backup.1770834974"
  "src/web/templates/chat.html.bak"
  "src/communication/nostr_nip17/__init__.py.bak"
  # Diagnostic script containing personal domain interests
  "scripts/kb_podcast_probe.py"
  # Project gitignore — comments reveal internal config structure and domain interests
  ".gitignore"
  # Test suites — internal dev artefacts, not needed by deployers
  "src/tests"
  "tests"
)
# ───────────────────────────────────────────────────────────────────────────

cd "$ROOT"

echo "==> Release: ${VERSION}"
echo "==> Branch:  ${BRANCH}"
echo ""

# Refuse to run with uncommitted changes to avoid confusion
if ! git diff --quiet || ! git diff --cached --quiet; then
  echo "ERROR: You have uncommitted changes. Commit or stash them first." >&2
  exit 1
fi

# Return to the source branch WITHOUT touching the working tree.
# (A plain `git checkout main` fails here: the stripped paths are still on
# disk as untracked files and git refuses to overwrite them.)
SRC_BRANCH="$(git branch --show-current)"
return_to_source() {
  git symbolic-ref HEAD "refs/heads/${SRC_BRANCH}"
  git reset -q
}
abort_release() {
  echo "ERROR: $*" >&2
  return_to_source
  git branch -D "${BRANCH}" >/dev/null 2>&1 || true   # orphan has no commit yet
  echo "Aborted; back on ${SRC_BRANCH}, files on disk untouched." >&2
  exit 1
}

# Create orphan branch — no parent commits, working tree unchanged
git checkout --orphan "${BRANCH}"

# Remove local-only paths from the index ONLY (files stay on disk)
for path in "${STRIP[@]}"; do
  git rm --cached -r --ignore-unmatch "${path}" > /dev/null
done

# Verify none of the stripped paths are still staged
echo "==> Verifying no local-only paths remain in the release index..."
for path in "${STRIP[@]}"; do
  # exact path, or anything under it as a directory (no regex/prefix matching)
  count=$(git ls-files | awk -v p="${path}" '$0 == p || index($0, p "/") == 1' | wc -l | tr -d ' ')
  if [[ "$count" -gt 0 ]]; then
    abort_release "'${path}' is still in the index."
  fi
done

# ── Content gate (fail closed) ─────────────────────────────────────────────
# 1. No key / database / env files may be staged, wherever they live.
bad_files=$(git ls-files | grep -E '\.(pem|key|db|db-shm|db-wal|sqlite3?)$|(^|/)\.env$|(^|/)\.secrets/' || true)
if [[ -n "$bad_files" ]]; then
  echo "ERROR: key/database/env files are staged for release:" >&2
  echo "$bad_files" >&2
  abort_release "see messages above."
fi
# 2. Operator denylist: a private, gitignored file with one fixed string per line
#    (real hostnames, IPs, local paths, personal accounts/sources). Matched
#    case-insensitively against every staged file, binaries included.
DENYLIST="${RELEASE_DENYLIST:-${ROOT}/.release-denylist}"
if [[ ! -s "$DENYLIST" ]]; then
  if [[ "${ALLOW_NO_DENYLIST:-0}" != "1" ]]; then
    echo "ERROR: denylist '${DENYLIST}' missing or empty. Create it, or set ALLOW_NO_DENYLIST=1." >&2
    abort_release "see messages above."
  fi
  echo "WARNING: no denylist — personal-data content gate skipped." >&2
else
  echo "==> Scanning release index against denylist ($(grep -c . "$DENYLIST") entries)..."
  hits=$(git grep --cached -l -i -F -f "$DENYLIST" || true)
  if [[ -n "$hits" ]]; then
    echo "ERROR: denylisted strings found in release files (entries not shown):" >&2
    echo "$hits" >&2
    abort_release "see messages above."
  fi
  echo "    clean."
fi
# 3. Images may carry personal data in pixels or metadata — list them for review.
imgs=$(git ls-files | grep -i -E '\.(png|jpe?g|gif|webp)$' || true)
if [[ -n "$imgs" ]]; then
  echo "==> Images in release (check content; metadata must be stripped):"
  echo "$imgs" | sed 's/^/    /'
fi

# Single clean commit.
# --no-verify: the pre-commit hook flags documented false positives in release files
# (placeholder credentials in .env.example, CI test key in security.yml, Docker
# container paths in Dockerfile, PESEL example in privacy_layer.md docs, PEM regex
# pattern in dlp_scanner.py). All genuine issues were fixed on main before release.
git commit --no-verify -m "release: ${VERSION}"

echo ""
echo "==> Release branch '${BRANCH}' created with a single commit."
echo ""
echo "    To push to GitHub (overwrites main — no history):"
echo "      git push ${REMOTE} ${BRANCH}:main --force"
echo ""
echo "    To push as a versioned tag instead:"
echo "      git push ${REMOTE} ${BRANCH}"
echo "      git tag v${VERSION} ${BRANCH}"
echo "      git push ${REMOTE} v${VERSION}"
echo ""
echo "==> Push when ready, then run:"
echo "      git symbolic-ref HEAD refs/heads/${SRC_BRANCH} && git reset -q && git branch -D ${BRANCH}"
echo "    (do NOT use 'git checkout ${SRC_BRANCH}': stripped files on disk block it)"
echo ""
