PRAGMA user_version = 4;
BEGIN TRANSACTION;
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
CREATE TABLE checkpoints (
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    seq INTEGER NOT NULL,
    state_digest TEXT NOT NULL,
    state_payload_digest TEXT NOT NULL,
    blob_digest TEXT,
    workspace_digest TEXT,
    pins_digest TEXT NOT NULL,
    segment_root TEXT NOT NULL,
    checkpoint_digest TEXT NOT NULL,
    PRIMARY KEY (run_id, seq)
);
INSERT INTO "checkpoints" VALUES('R-baf4558c436b67b0',6,'e758745982d2ac122a6d5dcc1d9dc51ea7167cff8f40b516b93ee942ae0d7334','e758745982d2ac122a6d5dcc1d9dc51ea7167cff8f40b516b93ee942ae0d7334',NULL,NULL,'019068c95b70aeea86552d13e15ab2a0697e9578151406577aeaf3e7ce1f7616','ed0a5d7eff49a4c7a1351e794a46b5500e85f20b1fa9b31892aed9f79450dd19','08240045b24d73f8599010b513f6ff2536a734c74d9039538cfb9610e8e5fbfd');
CREATE TABLE effects (
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    effect_key TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    safety_class TEXT NOT NULL,
    request_digest TEXT NOT NULL,
    state TEXT NOT NULL,
    reserved_micro_usd INTEGER NOT NULL,
    charged_micro_usd INTEGER NOT NULL,
    reservation TEXT NOT NULL,
    outcome TEXT,
    result_digest TEXT,
    superseded INTEGER NOT NULL,
    decision TEXT,
    PRIMARY KEY (run_id, effect_key, attempt)
);
INSERT INTO "effects" VALUES('R-baf4558c436b67b0','f5e2574f3413546cbed1530e827ef01b989ce3dc544bf704dd5998dfce01facc',1,'EXTERNAL_UNSAFE','b9945a515054d30a15c344cce09dbc7a1f1b8b1e532351d139ad824e81c7149d','RECEIPTED',0,0,'COMMITTED','OK','5335d323af268dc176618f164799e13ba6845aab28633c36b36934a26a9cdf75',0,NULL);
INSERT INTO "effects" VALUES('R-baf4558c436b67b0','b1e6a97a2023c38a2bcaa01eb7dca9119a0dd3888c00264994c936f0d3031f65',1,'EXTERNAL_UNSAFE','97cfc6bc5b74e09884f24b84e6b3ae2cae9bdb9c45d63405b2a243d5ed0fd2c9','RECEIPTED',0,0,'COMMITTED','OK','d66f61df8ce04f29d903c7ddfc1dc755285992e516bc860ff921d1ca8d5f08e1',0,NULL);
CREATE TABLE events (
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    seq INTEGER NOT NULL,
    v INTEGER NOT NULL,
    generation INTEGER NOT NULL,
    kind TEXT NOT NULL,
    at TEXT NOT NULL,
    effect_key TEXT,
    attempt INTEGER,
    body TEXT NOT NULL,
    payload_digest TEXT,
    prev_digest TEXT NOT NULL,
    digest TEXT NOT NULL,
    PRIMARY KEY (run_id, seq)
);
INSERT INTO "events" VALUES('R-baf4558c436b67b0',1,1,0,'RUN_CREATED','2026-12-27T06:24:52.459675Z',NULL,NULL,'{"code_revision":"rev-a1","max_micro_usd":100000,"max_resumes":3,"pins":{"model":"m-1"},"principal":"agent-trade","recovery_policy":"ON","request_key":"trade-0042","requester":"U-ANA","spec_digest":"f08681958c61122bb0562e1f5c4f6dad89f917dd054b9088c1751200e714e6af","tenant":"T-ACME"}',NULL,'8d844b573d7ddc618570aebb86f765a2a6db8f51dfa95993beb219042d6b2e2a','044582893bd1412347520fd0d1e9c9849c2c79b0d657f54a873472b3db4b7745');
INSERT INTO "events" VALUES('R-baf4558c436b67b0',2,1,1,'CLAIMED','2026-12-27T06:24:52.460843Z',NULL,NULL,'{"generation":1,"previous":"PENDING","worker":"W1"}',NULL,'044582893bd1412347520fd0d1e9c9849c2c79b0d657f54a873472b3db4b7745','ef65c2e91a73537c83e5683eac7fcee8907dfb126db2faaf8a946bcea0bc5b50');
INSERT INTO "events" VALUES('R-baf4558c436b67b0',3,1,1,'NOTE','2026-12-27T06:24:52.469346Z',NULL,NULL,'{"app_kind":"adapter.redactor","body":{"fingerprint":"d83c8933bb8ef330e544c6c2b17c2b03d46bf955ccf0704cca75ea2560beb47a"}}',NULL,'ef65c2e91a73537c83e5683eac7fcee8907dfb126db2faaf8a946bcea0bc5b50','adfb8fa8c5a3887ce1a4c2cfc55b60bdf68f777bbf446760b10e1551a96dc96d');
INSERT INTO "events" VALUES('R-baf4558c436b67b0',4,1,1,'EFFECT_INTENT','2026-12-27T06:24:52.472153Z','f5e2574f3413546cbed1530e827ef01b989ce3dc544bf704dd5998dfce01facc',1,'{"request_digest":"b9945a515054d30a15c344cce09dbc7a1f1b8b1e532351d139ad824e81c7149d","request_payload_digest":"b9945a515054d30a15c344cce09dbc7a1f1b8b1e532351d139ad824e81c7149d","reserve_micro_usd":0,"safety_class":"EXTERNAL_UNSAFE"}','b9945a515054d30a15c344cce09dbc7a1f1b8b1e532351d139ad824e81c7149d','adfb8fa8c5a3887ce1a4c2cfc55b60bdf68f777bbf446760b10e1551a96dc96d','032857b294212286851a91fd22a1a332f218c2d37510254fb9144495d0cf2531');
INSERT INTO "events" VALUES('R-baf4558c436b67b0',5,1,1,'EFFECT_RECEIPT','2026-12-27T06:24:52.474233Z','f5e2574f3413546cbed1530e827ef01b989ce3dc544bf704dd5998dfce01facc',1,'{"charge_micro_usd":0,"error_class":null,"outcome":"OK","over_reserve":false,"result_digest":"5335d323af268dc176618f164799e13ba6845aab28633c36b36934a26a9cdf75","result_payload_digest":"5335d323af268dc176618f164799e13ba6845aab28633c36b36934a26a9cdf75","usage":null}','5335d323af268dc176618f164799e13ba6845aab28633c36b36934a26a9cdf75','032857b294212286851a91fd22a1a332f218c2d37510254fb9144495d0cf2531','da4f7632a0da31a281f63f0e47ef88ec843f07ca7d427f142fb59cdf4853fcc4');
INSERT INTO "events" VALUES('R-baf4558c436b67b0',6,1,1,'CHECKPOINT','2026-12-27T06:24:52.477361Z',NULL,NULL,'{"blob_digest":null,"checkpoint_digest":"08240045b24d73f8599010b513f6ff2536a734c74d9039538cfb9610e8e5fbfd","pins_digest":"019068c95b70aeea86552d13e15ab2a0697e9578151406577aeaf3e7ce1f7616","run_id":"R-baf4558c436b67b0","segment_root":"ed0a5d7eff49a4c7a1351e794a46b5500e85f20b1fa9b31892aed9f79450dd19","seq":6,"state_digest":"e758745982d2ac122a6d5dcc1d9dc51ea7167cff8f40b516b93ee942ae0d7334","state_payload_digest":"e758745982d2ac122a6d5dcc1d9dc51ea7167cff8f40b516b93ee942ae0d7334","workspace_digest":null}','e758745982d2ac122a6d5dcc1d9dc51ea7167cff8f40b516b93ee942ae0d7334','da4f7632a0da31a281f63f0e47ef88ec843f07ca7d427f142fb59cdf4853fcc4','64e23a0ff6504eb11fa7bc3707dd3aa173992ccf48f6ce4038ba283229f00a1c');
INSERT INTO "events" VALUES('R-baf4558c436b67b0',7,1,1,'EFFECT_INTENT','2026-12-27T06:24:52.480089Z','b1e6a97a2023c38a2bcaa01eb7dca9119a0dd3888c00264994c936f0d3031f65',1,'{"request_digest":"97cfc6bc5b74e09884f24b84e6b3ae2cae9bdb9c45d63405b2a243d5ed0fd2c9","request_payload_digest":"97cfc6bc5b74e09884f24b84e6b3ae2cae9bdb9c45d63405b2a243d5ed0fd2c9","reserve_micro_usd":0,"safety_class":"EXTERNAL_UNSAFE"}','97cfc6bc5b74e09884f24b84e6b3ae2cae9bdb9c45d63405b2a243d5ed0fd2c9','64e23a0ff6504eb11fa7bc3707dd3aa173992ccf48f6ce4038ba283229f00a1c','607bc0afe9f08490f9df1a5917170a12bf085468f97db6a1e8e67df2b430e0c6');
INSERT INTO "events" VALUES('R-baf4558c436b67b0',8,1,1,'EFFECT_RECEIPT','2026-12-27T06:24:52.482472Z','b1e6a97a2023c38a2bcaa01eb7dca9119a0dd3888c00264994c936f0d3031f65',1,'{"charge_micro_usd":0,"error_class":null,"outcome":"OK","over_reserve":false,"result_digest":"d66f61df8ce04f29d903c7ddfc1dc755285992e516bc860ff921d1ca8d5f08e1","result_payload_digest":"d66f61df8ce04f29d903c7ddfc1dc755285992e516bc860ff921d1ca8d5f08e1","usage":null}','d66f61df8ce04f29d903c7ddfc1dc755285992e516bc860ff921d1ca8d5f08e1','607bc0afe9f08490f9df1a5917170a12bf085468f97db6a1e8e67df2b430e0c6','8ae8d26cb63ad1d305bb086cdd74816eb1273a425cca54d18e5ed0383ac047e0');
CREATE TABLE payloads (
    tenant TEXT NOT NULL,
    digest TEXT NOT NULL,
    data BLOB, expires_at TEXT,
    PRIMARY KEY (tenant, digest)
);
INSERT INTO "payloads" VALUES('T-ACME','b9945a515054d30a15c344cce09dbc7a1f1b8b1e532351d139ad824e81c7149d',X'7B2261726773223A5B226C6F742D31225D2C226B7761726773223A7B7D7D',NULL);
INSERT INTO "payloads" VALUES('T-ACME','5335d323af268dc176618f164799e13ba6845aab28633c36b36934a26a9cdf75',X'7B22626F6F6B696E67223A22424B2D6C6F742D31227D',NULL);
INSERT INTO "payloads" VALUES('T-ACME','e758745982d2ac122a6d5dcc1d9dc51ea7167cff8f40b516b93ee942ae0d7334',X'7B226E657874223A317D',NULL);
INSERT INTO "payloads" VALUES('T-ACME','97cfc6bc5b74e09884f24b84e6b3ae2cae9bdb9c45d63405b2a243d5ed0fd2c9',X'7B2261726773223A5B226C6F742D32225D2C226B7761726773223A7B7D7D',NULL);
INSERT INTO "payloads" VALUES('T-ACME','d66f61df8ce04f29d903c7ddfc1dc755285992e516bc860ff921d1ca8d5f08e1',X'7B22626F6F6B696E67223A22424B2D6C6F742D32227D',NULL);
CREATE TABLE purge_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant TEXT NOT NULL,
    digest TEXT NOT NULL,
    actor TEXT NOT NULL,
    reason TEXT NOT NULL
);
CREATE TABLE runs (
    run_id TEXT PRIMARY KEY,
    tenant TEXT NOT NULL,
    request_key TEXT NOT NULL,
    spec_digest TEXT NOT NULL,
    state TEXT NOT NULL,
    code_revision TEXT NOT NULL,
    pins TEXT NOT NULL,
    recovery_policy TEXT NOT NULL,
    max_resumes INTEGER NOT NULL,
    max_micro_usd INTEGER NOT NULL,
    requester TEXT NOT NULL,
    principal TEXT NOT NULL,
    created_at TEXT NOT NULL,
    generation INTEGER NOT NULL,
    owner TEXT,
    lease_until TEXT,
    resume_count INTEGER NOT NULL,
    cancel_requested INTEGER NOT NULL,
    last_checkpoint_seq INTEGER NOT NULL,
    last_seq INTEGER NOT NULL,
    end_code TEXT,
    wait_code TEXT,
    totals_dirty INTEGER NOT NULL,
    reserved_micro_usd INTEGER NOT NULL,
    charged_micro_usd INTEGER NOT NULL,
    row_version INTEGER NOT NULL,
    UNIQUE (tenant, request_key)
);
INSERT INTO "runs" VALUES('R-baf4558c436b67b0','T-ACME','trade-0042','f08681958c61122bb0562e1f5c4f6dad89f917dd054b9088c1751200e714e6af','RUNNING','rev-a1','{"model": "m-1"}','ON',3,100000,'U-ANA','agent-trade','2026-12-27T06:24:52.459583Z',1,'W1','2026-12-27T06:24:57.460999Z',0,0,6,8,NULL,NULL,1,0,0,8);
CREATE INDEX runs_open ON runs (state, code_revision, created_at, run_id);
CREATE TRIGGER events_no_update BEFORE UPDATE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are immutable');
END;
CREATE TRIGGER events_no_delete BEFORE DELETE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are immutable');
END;
CREATE TRIGGER checkpoints_no_update BEFORE UPDATE ON checkpoints
BEGIN
    SELECT RAISE(ABORT, 'checkpoints are immutable');
END;
CREATE TRIGGER checkpoints_no_delete BEFORE DELETE ON checkpoints
BEGIN
    SELECT RAISE(ABORT, 'checkpoints are immutable');
END;
DELETE FROM "sqlite_sequence";
COMMIT;
