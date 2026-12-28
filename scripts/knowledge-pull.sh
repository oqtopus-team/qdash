#!/bin/sh
# Clone or update config/task-knowledge from KNOWLEDGE_REPO_URL. GITHUB_USER and GITHUB_TOKEN, when
# both are set, authenticate it. deploy.sh runs it; to run it alone with the settings of .env:
#   python3 scripts/run_with_compose_env.py KNOWLEDGE_REPO_URL GITHUB_USER GITHUB_TOKEN -- \
#     sh scripts/knowledge-pull.sh
set -e

KNOWLEDGE_DIR="config/task-knowledge"
if [ -z "$KNOWLEDGE_REPO_URL" ]; then
  echo "KNOWLEDGE_REPO_URL not set, skipping pull"
  exit 0
fi
# Credentials go through a one-shot credential helper, never into the
# remote URL: a URL with a token embedded is written to .git/config and
# stays there in plain text.
git_auth() {
  if [ -n "$GITHUB_USER" ] && [ -n "$GITHUB_TOKEN" ]; then
    git -c credential.helper= \
      -c "credential.helper=!f() { echo username=$GITHUB_USER; echo password=$GITHUB_TOKEN; }; f" "$@"
  else
    git "$@"
  fi
}
# Clone or pull
if [ -d "$KNOWLEDGE_DIR/.git" ]; then
  echo "Pulling latest from $KNOWLEDGE_REPO_URL..."
  # Also scrubs a token that an earlier version of this task embedded.
  git -C "$KNOWLEDGE_DIR" remote set-url origin "$KNOWLEDGE_REPO_URL"
  git_auth -C "$KNOWLEDGE_DIR" fetch origin && git -C "$KNOWLEDGE_DIR" reset --hard origin/main || {
    echo "Pull failed, re-cloning..."
    rm -rf "$KNOWLEDGE_DIR"
    git_auth clone --depth 1 "$KNOWLEDGE_REPO_URL" "$KNOWLEDGE_DIR"
  }
else
  echo "Cloning $KNOWLEDGE_REPO_URL..."
  rm -rf "$KNOWLEDGE_DIR"
  mkdir -p config
  git_auth clone --depth 1 "$KNOWLEDGE_REPO_URL" "$KNOWLEDGE_DIR"
fi
# Verify JSON exists in the cloned repo
if [ -f "$KNOWLEDGE_DIR/task-knowledge.json" ]; then
  echo "task-knowledge.json ready ($(du -h "$KNOWLEDGE_DIR/task-knowledge.json" | cut -f1))"
else
  echo "WARNING: task-knowledge.json not found in repo; it will be generated on next PR merge" >&2
fi
