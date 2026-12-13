# Redline watchdog: Windows write failure

`git rev-list --left-right --count HEAD...MERGE_HEAD` returned `9 9`; `git merge-tree --write-tree --name-only HEAD MERGE_HEAD` reproduced conflicts in the hooks, API, desktop, manifest and selfcheck. No existing edits relative to AUTO_MERGE.

`python -B -c "import os; print(os.name, os.supports_dir_fd)"` on this Windows runtime reports nt and an empty set. Loading `git show MERGE_HEAD:dashboard/plugin_api.py` with the merged workspace policy and POSTing a temporary workspace document via FastAPI TestClient reproduced `AssertionError: [501, 501]` (central and adjacent). The upstream guard rejects missing descriptor-relative operations before resolving storage. The fork writer alone does not preserve directory identity. Retain the guard for unsupported platforms and add a Windows handle-relative equivalent. Test both formats, redirects, rejection and failure cleanup.

The read-only preflight found matching plugin files but a stale desktop installation marker. `git diff --name-only b07aad6..HEAD` lists SKILL.md only. Leave installation metadata unchanged during preflight.
