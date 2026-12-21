#!/usr/bin/env bash
# Test commands for repositories in the legacy workspace. Source this from
# config.local.sh after any local test_cmds_for definition. The case names must
# match REPOS names. Commands run in a detached PR worktree.
# Repositories without a verified local test command are intentionally omitted.
test_cmds_for() {
  case "$1" in
    01-ghost-front)
      echo "yarn --cwd apps/host typecheck"
      echo "cd apps/host && ./node_modules/.bin/vitest related {HOST_FILES} --run --maxWorkers=2"
      ;;
    07-ghost-content) echo "cd adapters/storage/s3 && node --test test/*.js" ;;
    11-business) echo "yarn --cwd estate test:estate-contracts" ;;
    12-family-history-chart) echo "yarn test" ;;
    11-agent-workflow|13-agent-workflow) echo "make check" ;;
  esac
}
