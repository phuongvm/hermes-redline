## ADDED Requirements

### Requirement: Safe annotation writes
The backend SHALL authorize the workspace and validate the source through a pinned parent. It MUST replace only the intended sidecar through a directory handle and fail closed if primitives are missing.

#### Scenario: Central and adjacent saves
- **WHEN** authorized clients save twice in either mode
- **THEN** POST and GET succeed, central session owners survive and adjacent lists remain compatible

#### Scenario: Unsafe destination or failed replacement
- **WHEN** a storage directory redirects or replacement fails
- **THEN** the old data remains intact and no temporary file remains

### Requirement: Hook and Desktop compatibility
The plugin SHALL retain multi-file bundles, session manifests, archive fallback, mtime polling, thread controls and folder navigation, and grant access only for verified operations.

#### Scenario: Revocation
- **WHEN** a successful eligible write outside configured roots is followed by session end
- **THEN** access to that file expires without granting access to siblings

#### Scenario: Missing file
- **WHEN** the backend reports a missing document
- **THEN** Desktop distinguishes it from a backend failure
