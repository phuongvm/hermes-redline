## Decisions
Fork 1ea7a7da3c0ea00ac8e7387544d9de6886d3adf0; upstream 46a9d89dc0720909de64bbf329b02b0a29a29d74. Keep REDLINE-INV-1..4.
- __init__.py: combine verified results, exact grants and revocation with ordered bundles.
- dashboard/plugin_api.py: bind adjacent writes to the source directory; pin central storage independently using relative NT handles or POSIX dir_fd with no-follow. Retain common envelopes.
- desktop/plugin.js: preserve fork renderer and add missing-file feedback. plugin.yaml: keep 0.4.0 and require Hermes >=0.22.6. scripts/selfcheck.py: exercise policy plus extension parity.

## Risks and rollback
Reject redirects and unavailable primitives. Preserve HEAD, MERGE_HEAD and AUTO_MERGE; leave live unchanged on failure. Marker alignment belongs to operator cutover. No concurrent merge of annotation edits.
