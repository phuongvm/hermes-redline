## Why
Five conflicts remain in the December 13 watchdog. Upstream returns HTTP 501 on Windows; reverting to the path-only writer would lose protection.

## What Changes
- Track B (hermes-swarm-fast): restore existing annotation saves, keeping REDLINE-INV-1..4 and upstream policy, minimum version and missing-document state.

## Capabilities
### New Capabilities
- `redline-secure-storage`: workspace-authorized persistence on Windows and POSIX.

## Impact
Redline worktree only. No publication, profile changes or service restarts.
