-- Sample: Apply 0004 to a file at version 3. One cache table exists. Old rows stay as they are.
CREATE TABLE cache_entries (
    tenant TEXT NOT NULL CHECK (tenant <> ''),
    namespace TEXT NOT NULL CHECK (namespace <> ''),
    key_digest TEXT NOT NULL CHECK (length(key_digest) = 64),
    request BLOB NOT NULL,
    response BLOB NOT NULL,
    source_run_id TEXT NOT NULL,
    source_seq INTEGER NOT NULL CHECK (source_seq >= 0),
    entry_digest TEXT NOT NULL CHECK (length(entry_digest) = 64),
    revoked_by TEXT,
    revoked_reason TEXT,
    PRIMARY KEY (tenant, namespace, key_digest)
);
