-- If Mail scans the same PDF again, pin the new revision to the first
-- review. Its status follows that review (including an eventual archive).
CREATE TABLE mail_bill_replays (
    deployment TEXT NOT NULL,
    source_id TEXT NOT NULL,
    review_id TEXT NOT NULL,
    PRIMARY KEY(deployment,source_id),
    FOREIGN KEY(deployment,review_id) REFERENCES mail_bill_reviews(deployment,id)
        ON DELETE CASCADE
) WITHOUT ROWID;
CREATE INDEX mail_bill_replay_review ON mail_bill_replays(deployment,review_id);

-- Match across issue-day/OCR errors without scanning an account's entire
-- billing history per incoming record. Intervals need none of these indexes.
CREATE INDEX imported_bill_number ON imported_records(
    account_id, lower(json_extract(payload,'$.reference.value'))
) WHERE kind='bill';
CREATE INDEX imported_bill_dates ON imported_records(
    account_id, json_extract(payload,'$.period.start'),
    json_extract(payload,'$.period.end_exclusive')
) WHERE kind='bill';
CREATE INDEX imported_bill_month ON imported_records(
    account_id, substr(json_extract(payload,'$.issued_on'),1,7)
) WHERE kind='bill';
