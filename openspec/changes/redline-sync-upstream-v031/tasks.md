## 1. Isolated reconciliation
- [ ] 1.1 Resolve content conflicts and verify access and storage. Proof: `python -B -m pytest -q -p no:cacheprovider tests` on Windows and WSL.
- [ ] 1.2 Verify the assembled candidate. Proof: run `daily-sync-watchdog.ps1 -GateOnly -TargetRoot .` from the candidate root, test HTTP over isolated loopback, and run `python -B -m pytest -q -p no:cacheprovider tests/test_redline_cutover.py` from the host services directory.
- [ ] 1.3 Obtain independent Antigravity approval. Proof: formal reply matching candidate digest. Stop before publication and cutover.
