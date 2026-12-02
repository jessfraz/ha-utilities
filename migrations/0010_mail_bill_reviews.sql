CREATE TABLE mail_bill_accounts (
    deployment TEXT NOT NULL,
    provider TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    origin_id TEXT NOT NULL REFERENCES import_origins(id) ON DELETE CASCADE,
    PRIMARY KEY(deployment,provider,fingerprint)
) WITHOUT ROWID;

CREATE TABLE mail_bill_reviews (
    deployment TEXT NOT NULL,
    id TEXT NOT NULL,
    document_digest TEXT NOT NULL,
    bill_id TEXT,
    status TEXT NOT NULL CHECK(status IN ('pending','imported','duplicate','archived')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    payload TEXT NOT NULL CHECK(json_valid(payload)),
    PRIMARY KEY(deployment,id),
    FOREIGN KEY(deployment,document_digest) REFERENCES import_documents(deployment,digest)
) WITHOUT ROWID;
CREATE INDEX mail_bill_review_queue ON mail_bill_reviews(deployment,status,created_at DESC,id DESC);
CREATE INDEX mail_bill_review_documents ON mail_bill_reviews(deployment,document_digest);
CREATE INDEX mail_bill_review_bill ON mail_bill_reviews(deployment,bill_id) WHERE bill_id IS NOT NULL;

CREATE TABLE mail_bill_aliases (
    origin_id TEXT NOT NULL REFERENCES import_origins(id) ON DELETE CASCADE,
    reference TEXT NOT NULL CHECK(json_valid(reference)),
    canonical TEXT NOT NULL CHECK(json_valid(canonical)),
    PRIMARY KEY(origin_id,reference)
) WITHOUT ROWID;
