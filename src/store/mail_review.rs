//! Durable, deployment-scoped Mail intake and explicit account confirmation.
use crate::{
    bill_problem::{BillProblem, disagreement},
    config::AccountBinding,
    imports::{
        BillInput, BillReference, ImportAccount, ImportError, ImportProvider, ImportRecord,
        ImportRequest, digest, valid_digest,
    },
    mail_review::{
        MAX_MAIL_DOCUMENT_BYTES, MailIntakeResult, MailReview, MailReviewDecision,
        MailReviewOrigin, MailReviewPage, MailSubmission, PaperIssuer, ReviewReason, ReviewStatus,
        extract, fingerprint,
    },
    models::Service,
    store::{Store, StoreError, enum_key, queries},
};
use base64::{Engine, engine::general_purpose::STANDARD};
use chrono::{DateTime, NaiveDate};
use serde::{Deserialize, Serialize};
use sqlx::{Acquire, Row, Sqlite, SqliteConnection, Transaction};
use std::collections::BTreeMap;

pub(crate) const INSERT_DOCUMENT: &str =
    "INSERT INTO import_documents(deployment,digest,bytes) VALUES(?,?,?) ON CONFLICT DO NOTHING";
const REVIEW: &str = "SELECT payload FROM mail_bill_reviews WHERE deployment=? AND id=?";
const SOURCE_REPLAY: &str = "SELECT r.payload FROM mail_bill_replays s
    JOIN mail_bill_reviews r ON r.deployment=s.deployment AND r.id=s.review_id
    WHERE s.deployment=? AND s.source_id=?";
const DOCUMENT_REVIEW: &str = "SELECT payload FROM mail_bill_reviews
    WHERE deployment=? AND document_digest=?
    AND json_extract(payload,'$.view.source.instance_id')=?
    ORDER BY created_at,id LIMIT 1";
const SAVE_REPLAY: &str =
    "INSERT INTO mail_bill_replays(deployment,source_id,review_id) VALUES(?,?,?)";
const SAVE_REVIEW: &str =
    "INSERT INTO mail_bill_reviews(deployment,id,document_digest,bill_id,status,payload)
    VALUES(?,?,?,?,?,?) ON CONFLICT(deployment,id) DO UPDATE
    SET bill_id=excluded.bill_id,status=excluded.status,payload=excluded.payload";
const NEXT_REVIEWS: &str = "SELECT created_at,id,payload FROM mail_bill_reviews
    WHERE deployment=? AND status=? AND (created_at,id)<(?,?)
    ORDER BY created_at DESC,id DESC LIMIT 51";
const ORIGIN: &str = "SELECT o.binding,o.start_on,a.id AS account_id
    FROM import_origins o JOIN accounts a ON a.id=o.account_id
    WHERE o.id=? AND a.deployment=? AND a.import_only=1 AND a.binding IS NOT NULL AND o.binding IS NOT NULL";
const ORIGINS: &str = "SELECT o.id,a.id AS account_id,json_extract(o.binding,'$.provider') AS provider
    FROM accounts a JOIN import_origins o ON o.account_id=a.id
    WHERE a.deployment=? AND a.import_only=1 AND a.binding IS NOT NULL AND o.binding IS NOT NULL AND o.start_on IS NOT NULL
    ORDER BY a.id,o.id LIMIT 200";
const ACCOUNT_LINK: &str =
    "SELECT origin_id FROM mail_bill_accounts WHERE deployment=? AND provider=? AND fingerprint=?";
// Each branch searches a partial index. A reference, an exact service
// period, and (for Spectrum) an issue month can all identify the same row.
const BILL_CANDIDATES: &str =
    "SELECT raw.id,raw.payload,EXISTS(SELECT 1 FROM mail_bill_reviews paper
        WHERE paper.deployment=?1 AND paper.bill_id=raw.id AND paper.status='imported')
    FROM imported_records raw WHERE raw.account_id=?2 AND raw.kind='bill' AND raw.id IN (
        SELECT id FROM imported_records WHERE account_id=?2 AND kind='bill'
            AND lower(json_extract(payload,'$.reference.value')) IN (lower(?3),lower(?4))
        UNION ALL
        SELECT id FROM imported_records WHERE account_id=?2 AND kind='bill'
            AND json_extract(payload,'$.period.start')=?5
            AND json_extract(payload,'$.period.end_exclusive')=?6
        UNION ALL
        SELECT id FROM imported_records WHERE account_id=?2 AND kind='bill'
            AND substr(json_extract(payload,'$.issued_on'),1,7)=?7
            AND (?8 OR json_extract(payload,'$.reference.kind')='statement_cycle')
    ) LIMIT 201";
const READ_DOCUMENT: &str = "SELECT d.bytes FROM mail_bill_reviews r JOIN import_documents d
    ON d.deployment=r.deployment AND d.digest=r.document_digest WHERE r.deployment=? AND r.id=?";
const SAVE_ACCOUNT_LINK: &str =
    "INSERT INTO mail_bill_accounts(deployment,provider,fingerprint,origin_id)
    VALUES(?,?,?,?) ON CONFLICT DO NOTHING";

const ALIASES: &str = "SELECT reference,canonical FROM mail_bill_aliases
    WHERE origin_id=? AND reference IN (SELECT value FROM json_each(?))";
const SAVE_ALIAS: &str =
    "INSERT INTO mail_bill_aliases(origin_id,reference,canonical) VALUES(?,?,?)";

#[derive(Serialize, Deserialize)]
struct SavedReview {
    view: MailReview,
    account_fingerprint: Option<String>,
    ocr_sha256: String,
}

struct Origin {
    binding: AccountBinding,
    start_on: NaiveDate,
    account_id: String,
}

impl Store {
    pub async fn submit_mail_bill(
        &self,
        deployment: &str,
        input: MailSubmission,
    ) -> Result<MailIntakeResult, ImportError> {
        let source = crate::mail_review::MailSource::from(input.source);
        let id = source.id()?;
        let extraction = extract(&input.pages)?;
        // A new unrelated scan never needs its PDF decoded or a write lock.
        // A previous manual review still owns this revision, even when the
        // automatic classifier would skip its OCR.
        let existing_unclassified = if !input.manual && !extraction.bill_like {
            let mut connection = self.pool.acquire().await?;
            let Some(saved) = read_review(&mut connection, deployment, &id).await? else {
                return Ok(MailIntakeResult {
                    status: ReviewStatus::NotBill,
                    review_id: None,
                    problem: None,
                });
            };
            Some(saved)
        } else {
            None
        };
        let pdf = STANDARD
            .decode(input.pdf)
            .map_err(|_| ImportError::Invalid)?;
        if pdf.len() > MAX_MAIL_DOCUMENT_BYTES || !pdf.starts_with(b"%PDF-") {
            return Err(ImportError::Invalid);
        }
        let document = digest(&pdf);
        let ocr_sha256 = digest(&serde_json::to_vec(&input.pages)?);
        let replay = |row: SavedReview| {
            if row.view.document_sha256 != document {
                return Err(BillProblem::ScanPdfChanged.into());
            }
            if row.ocr_sha256 != ocr_sha256 {
                return Err(BillProblem::ScanOcrChanged.into());
            }
            Ok(outcome(row.view))
        };
        if let Some(row) = existing_unclassified {
            return replay(row);
        }
        let mut tx = self.pool.begin_with(queries::BEGIN_INGEST).await?;
        if let Some(row) = read_review(&mut tx, deployment, &id).await? {
            let result = replay(row)?;
            tx.commit().await?;
            return Ok(result);
        }
        if let Some(saved) = sqlx::query_scalar::<_, String>(DOCUMENT_REVIEW)
            .bind(deployment)
            .bind(&document)
            .bind(source.instance_id.to_string())
            .fetch_optional(&mut *tx)
            .await?
        {
            let result = replay(serde_json::from_str(&saved)?)?;
            sqlx::query(SAVE_REPLAY)
                .bind(deployment)
                .bind(&id)
                .bind(&result.review_id)
                .execute(&mut *tx)
                .await?;
            tx.commit().await?;
            return Ok(result);
        }
        sqlx::query(INSERT_DOCUMENT)
            .bind(deployment)
            .bind(&document)
            .bind(pdf)
            .execute(&mut *tx)
            .await?;
        let mut row = SavedReview {
            view: MailReview {
                problem: None,
                id,
                source,
                document_sha256: document,
                status: ReviewStatus::Pending,
                reason: Some(ReviewReason::UnreadableOrAmbiguous),
                draft: extraction.draft,
                bill_id: None,
            },
            account_fingerprint: extraction.account_fingerprint,
            ocr_sha256,
        };
        if let (false, Some(issuer)) = (
            input.manual || extraction.conflicting,
            row.view.draft.issuer,
        ) {
            match issuer {
                PaperIssuer::WasteManagement => {
                    if !input.manual {
                        row.view.status = ReviewStatus::Archived;
                    }
                    row.view.reason = Some(ReviewReason::ArchiveOnly);
                }
                PaperIssuer::SouthernCaliforniaEdison => {
                    row.view.reason = Some(ReviewReason::BayouAuthoritative);
                }
                issuer if !issuer.unattended() => {
                    row.view.reason = Some(ReviewReason::ProviderScope);
                }
                issuer if !input.manual => {
                    if let Some(known) = row.account_fingerprint.as_deref() {
                        if let Some(origin_id) =
                            linked_account(&mut tx, deployment, issuer, known).await?
                        {
                            process_bill(&mut tx, deployment, &mut row.view, &origin_id).await?;
                        } else if row.view.draft.bill(&row.view.document_sha256).is_ok() {
                            row.view.reason = Some(ReviewReason::UnmatchedAccount);
                        }
                    }
                }
                _ => {}
            }
        }
        if row.view.status == ReviewStatus::Pending && row.view.problem.is_none() {
            let problem = match row.view.reason {
                Some(ReviewReason::BayouAuthoritative) => BillProblem::BayouOnly,
                Some(ReviewReason::ProviderScope) => BillProblem::NeedsServiceBreakdown,
                _ if extraction.conflicting => BillProblem::ScanAmbiguous,
                _ => row
                    .view
                    .draft
                    .bill(&row.view.document_sha256)
                    .err()
                    .unwrap_or(BillProblem::ConfirmBillAccount),
            };
            row.view.problem = Some(problem.into());
        }
        save_review(&mut tx, deployment, &row).await?;
        tx.commit().await?;
        Ok(outcome(row.view))
    }

    pub async fn review_mail_bill(
        &self,
        deployment: &str,
        id: &str,
        decision: MailReviewDecision,
    ) -> Result<MailReview, ImportError> {
        if !valid_digest(id) {
            return Err(ImportError::Invalid);
        }
        let mut tx = self.pool.begin_with(queries::BEGIN_INGEST).await?;
        let mut row = read_review(&mut tx, deployment, id)
            .await?
            .ok_or(StoreError::NotFound)?;
        if row.view.status != ReviewStatus::Pending {
            return Ok(row.view);
        }
        row.view.problem = None;
        match decision {
            MailReviewDecision::Archive => {
                row.view.status = ReviewStatus::Archived;
                row.view.reason = None;
            }
            MailReviewDecision::Import {
                origin_id,
                printed_account,
                draft,
                remember_account,
            } => {
                let issuer = draft.issuer.ok_or(BillProblem::MissingIssuer)?;
                let account = fingerprint(issuer, &printed_account)
                    .ok_or(BillProblem::InvalidPrintedAccount)?;
                if row
                    .view
                    .draft
                    .issuer
                    .is_some_and(|original| original != issuer)
                {
                    return Err(BillProblem::ScanIssuerConflict.into());
                }
                if row
                    .account_fingerprint
                    .as_ref()
                    .is_some_and(|original| original != &account)
                {
                    return Err(BillProblem::ScanAccountConflict.into());
                }
                if linked_account(&mut tx, deployment, issuer, &account)
                    .await?
                    .is_some_and(|saved| saved != origin_id)
                {
                    return Err(BillProblem::LinkedAccountConflict.into());
                }
                row.view.draft = draft;
                row.account_fingerprint = Some(account.clone());
                process_bill(&mut tx, deployment, &mut row.view, &origin_id).await?;
                if remember_account
                    && matches!(
                        row.view.status,
                        ReviewStatus::Imported | ReviewStatus::Duplicate
                    )
                {
                    sqlx::query(SAVE_ACCOUNT_LINK)
                        .bind(deployment)
                        .bind(enum_key(&issuer)?)
                        .bind(account)
                        .bind(origin_id)
                        .execute(&mut *tx)
                        .await?;
                }
            }
        }
        save_review(&mut tx, deployment, &row).await?;
        tx.commit().await?;
        Ok(row.view)
    }

    pub async fn mail_bill(&self, deployment: &str, id: &str) -> Result<MailReview, StoreError> {
        if !valid_digest(id) {
            return Err(StoreError::InvalidQuery);
        }
        let json: String = sqlx::query_scalar(REVIEW)
            .bind(deployment)
            .bind(id)
            .fetch_optional(&self.pool)
            .await?
            .ok_or(StoreError::NotFound)?;
        Ok(serde_json::from_str::<SavedReview>(&json)?.view)
    }

    pub async fn mail_bill_document(
        &self,
        deployment: &str,
        id: &str,
    ) -> Result<Vec<u8>, StoreError> {
        if !valid_digest(id) {
            return Err(StoreError::InvalidQuery);
        }
        sqlx::query_scalar(READ_DOCUMENT)
            .bind(deployment)
            .bind(id)
            .fetch_optional(&self.pool)
            .await?
            .ok_or(StoreError::NotFound)
    }

    pub async fn mail_bill_queue(
        &self,
        deployment: &str,
        page: Option<&str>,
        status: ReviewStatus,
    ) -> Result<MailReviewPage, StoreError> {
        let (timestamp, id) = match page {
            Some(page) => {
                let (timestamp, id) = page.split_once(',').ok_or(StoreError::InvalidQuery)?;
                if timestamp.len() > 30
                    || DateTime::parse_from_rfc3339(timestamp).is_err()
                    || !valid_digest(id)
                {
                    return Err(StoreError::InvalidQuery);
                }
                (timestamp, id)
            }
            None => ("~", "~"),
        };
        let mut rows = sqlx::query_as::<_, (String, String, String)>(NEXT_REVIEWS)
            .bind(deployment)
            .bind(enum_key(&status)?)
            .bind(timestamp)
            .bind(id)
            .fetch_all(&self.pool)
            .await?;
        let next_page = if rows.len() > 50 {
            rows.pop();
            rows.last()
                .map(|(timestamp, id, _)| format!("{timestamp},{id}"))
        } else {
            None
        };
        let items = rows
            .into_iter()
            .map(|(_, _, json)| serde_json::from_str::<SavedReview>(&json).map(|row| row.view))
            .collect::<Result<_, _>>()?;
        Ok(MailReviewPage { items, next_page })
    }

    pub async fn mail_bill_origins(
        &self,
        deployment: &str,
    ) -> Result<Vec<MailReviewOrigin>, StoreError> {
        sqlx::query_as::<_, (String, String, String)>(ORIGINS)
            .bind(deployment)
            .fetch_all(&self.pool)
            .await?
            .into_iter()
            .map(|(id, account_id, provider)| {
                Ok(MailReviewOrigin {
                    id,
                    account_id,
                    provider: serde_json::from_str(&serde_json::to_string(&provider)?)?,
                })
            })
            .collect()
    }
}

fn outcome(row: MailReview) -> MailIntakeResult {
    MailIntakeResult {
        status: row.status,
        review_id: Some(row.id),
        problem: row.problem,
    }
}

async fn read_review(
    connection: &mut SqliteConnection,
    deployment: &str,
    id: &str,
) -> Result<Option<SavedReview>, ImportError> {
    let payload: Option<String> = sqlx::query_scalar(REVIEW)
        .bind(deployment)
        .bind(id)
        .fetch_optional(&mut *connection)
        .await?;
    let payload = match payload {
        Some(row) => Some(row),
        None => {
            sqlx::query_scalar(SOURCE_REPLAY)
                .bind(deployment)
                .bind(id)
                .fetch_optional(connection)
                .await?
        }
    };
    Ok(payload
        .map(|json| serde_json::from_str(&json))
        .transpose()?)
}

async fn save_review(
    tx: &mut Transaction<'_, Sqlite>,
    deployment: &str,
    row: &SavedReview,
) -> Result<(), ImportError> {
    sqlx::query(SAVE_REVIEW)
        .bind(deployment)
        .bind(&row.view.id)
        .bind(&row.view.document_sha256)
        .bind(&row.view.bill_id)
        .bind(enum_key(&row.view.status)?)
        .bind(serde_json::to_string(row)?)
        .execute(&mut **tx)
        .await?;
    Ok(())
}

async fn linked_account(
    tx: &mut Transaction<'_, Sqlite>,
    deployment: &str,
    issuer: PaperIssuer,
    fingerprint: &str,
) -> Result<Option<String>, ImportError> {
    Ok(sqlx::query_scalar(ACCOUNT_LINK)
        .bind(deployment)
        .bind(enum_key(&issuer)?)
        .bind(fingerprint)
        .fetch_optional(&mut **tx)
        .await?)
}

async fn origin(
    tx: &mut Transaction<'_, Sqlite>,
    deployment: &str,
    id: &str,
) -> Result<Option<Origin>, ImportError> {
    let row = sqlx::query(ORIGIN)
        .bind(id)
        .bind(deployment)
        .fetch_optional(&mut **tx)
        .await?;
    let Some(row) = row else {
        return Ok(None);
    };
    let Some(start): Option<String> = row.try_get("start_on")? else {
        return Ok(None);
    };
    Ok(Some(Origin {
        binding: serde_json::from_str(row.try_get("binding")?)?,
        start_on: NaiveDate::parse_from_str(&start, "%Y-%m-%d")
            .map_err(|_| StoreError::InvalidObservation)?,
        account_id: row.try_get("account_id")?,
    }))
}

impl MailReview {
    fn pending(&mut self, reason: ReviewReason, problem: BillProblem) -> Result<(), ImportError> {
        self.reason = Some(reason);
        self.problem = Some(problem.into());
        Ok(())
    }
}

fn same_reference(existing: &BillReference, paper: &BillReference) -> bool {
    existing.value().eq_ignore_ascii_case(paper.value())
}

struct Candidate {
    id: String,
    bill: BillInput,
    paper: bool,
}

async fn candidates(
    connection: &mut SqliteConnection,
    deployment: &str,
    account_id: &str,
    provider: ImportProvider,
    bill: &BillInput,
    printed: Option<&str>,
) -> Result<Vec<Candidate>, ImportError> {
    let cycle =
        (provider == ImportProvider::Spectrum).then(|| bill.issued_on.format("%Y-%m").to_string());
    let rows = sqlx::query_as::<_, (String, String, bool)>(BILL_CANDIDATES)
        .bind(deployment)
        .bind(account_id)
        .bind(bill.reference.value())
        .bind(printed)
        .bind(bill.period.map(|period| period.start.to_string()))
        .bind(bill.period.map(|period| period.end_exclusive.to_string()))
        .bind(cycle)
        .bind(matches!(bill.reference, BillReference::StatementCycle(_)))
        .fetch_all(connection)
        .await?;
    if rows.len() > 200 {
        return Err(BillProblem::AmbiguousBillMatch.into());
    }
    rows.into_iter()
        .map(|(id, payload, paper)| {
            let ImportRecord::Bill(bill) = serde_json::from_str(&payload)? else {
                return Err(StoreError::InvalidObservation.into());
            };
            Ok(Candidate { id, bill, paper })
        })
        .collect()
}

fn same_cycle(provider: ImportProvider, first: &BillInput, second: &BillInput) -> bool {
    provider == ImportProvider::Spectrum
        && (first.period.is_some() && first.period == second.period
            || (matches!(first.reference, BillReference::StatementCycle(_))
                || matches!(second.reference, BillReference::StatementCycle(_)))
                && first.issued_on.format("%Y-%m").to_string()
                    == second.issued_on.format("%Y-%m").to_string())
}

async fn process_bill(
    tx: &mut Transaction<'_, Sqlite>,
    deployment: &str,
    row: &mut MailReview,
    origin_id: &str,
) -> Result<(), ImportError> {
    let mut bill = match row.draft.bill(&row.document_sha256) {
        Ok(bill) => bill,
        Err(BillProblem::BayouOnly) => {
            return row.pending(ReviewReason::BayouAuthoritative, BillProblem::BayouOnly);
        }
        Err(BillProblem::ArchiveOnly) => {
            return row.pending(ReviewReason::ArchiveOnly, BillProblem::ArchiveOnly);
        }
        Err(problem) => return row.pending(ReviewReason::UnreadableOrAmbiguous, problem),
    };
    let provider = row
        .draft
        .issuer
        .and_then(PaperIssuer::import_provider)
        .ok_or(BillProblem::MissingIssuer)?;
    let Some(origin) = origin(tx, deployment, origin_id).await? else {
        return row.pending(
            ReviewReason::UnmatchedAccount,
            BillProblem::WrongBillAccount,
        );
    };
    if origin.binding.provider != provider.issuer() || origin.binding.currency != "USD" {
        return row.pending(
            ReviewReason::UnmatchedAccount,
            BillProblem::WrongBillAccount,
        );
    }
    if bill.issued_on < origin.start_on || bill.period.is_some_and(|p| p.start < origin.start_on) {
        return row.pending(ReviewReason::ProviderScope, BillProblem::OutsideBillWindow);
    }
    let candidates = match candidates(
        tx,
        deployment,
        &origin.account_id,
        provider,
        &bill,
        row.draft.reference.as_deref(),
    )
    .await
    {
        Ok(rows) => rows,
        Err(ImportError::Bill(problem)) => {
            return row.pending(ReviewReason::SourceConflict, problem);
        }
        Err(error) => return Err(error),
    };
    let prefix = format!("{origin_id}:import:bill:");
    let mut matched = None;
    for Candidate {
        id, bill: existing, ..
    } in candidates
    {
        let same_period = existing.period.is_some() && existing.period == bill.period;
        let same_number = same_reference(&existing.reference, &bill.reference)
            || row.draft.reference.as_ref().is_some_and(|reference| {
                reference.eq_ignore_ascii_case(existing.reference.value())
            });
        let conflict = if !id.starts_with(&prefix) {
            Some(BillProblem::BillOriginConflict)
        } else if matched.is_some() {
            Some(BillProblem::AmbiguousBillMatch)
        } else if !same_number && !matches!(bill.reference, BillReference::StatementCycle(_)) {
            Some(BillProblem::BillReferenceConflict)
        } else if !same_number && !same_period {
            Some(BillProblem::BillPeriodConflict)
        } else {
            disagreement(&existing, &bill, true)
        };
        if let Some(problem) = conflict {
            return row.pending(ReviewReason::SourceConflict, problem);
        }
        matched = Some(existing);
    }
    let duplicate = matched.is_some();
    if let Some(mut existing) = matched {
        existing.sources.append(&mut bill.sources);
        bill = existing;
    } else if row.draft.issuer == Some(PaperIssuer::Starlink) {
        // An existing, identical full-account statement may gain evidence. A
        // new mixed-service invoice needs the collector's service-level import.
        return row.pending(
            ReviewReason::ProviderScope,
            BillProblem::NeedsServiceBreakdown,
        );
    }
    let record = ImportRecord::Bill(bill);
    let bill_id = record.id(origin_id)?;
    let request = ImportRequest {
        account: ImportAccount {
            id: origin_id.to_owned(),
            provider,
            start_on: origin.start_on,
            provider_account_sha256: valid_digest(&origin.binding.provider_account)
                .then_some(origin.binding.provider_account),
            services: origin
                .binding
                .services
                .into_iter()
                .map(|service| Service {
                    id: service.id,
                    kind: service.kind,
                })
                .collect(),
        },
        currency: origin.binding.currency,
        records: vec![record],
    };
    let mut savepoint = tx.begin().await?;
    match Store::import_in_transaction(&mut savepoint, deployment, request).await {
        Ok(receipt) => {
            savepoint.commit().await?;
            row.status = if duplicate || receipt.inserted == 0 {
                ReviewStatus::Duplicate
            } else {
                ReviewStatus::Imported
            };
            row.reason = None;
            row.problem = None;
            row.bill_id = Some(bill_id);
        }
        Err(error) => {
            savepoint.rollback().await?;
            let problem = match error {
                ImportError::Bill(problem) => problem,
                ImportError::Binding => BillProblem::WrongBillAccount,
                ImportError::Conflict => BillProblem::BillDetailsConflict,
                ImportError::PurgedBill => BillProblem::BillWasRemoved,
                ImportError::Invalid => BillProblem::InvalidBill,
                other => return Err(other),
            };
            return row.pending(ReviewReason::SourceConflict, problem);
        }
    }
    Ok(())
}

// Reconcile every import, regardless of which channel reached the ledger
// first. Called inside the same BEGIN IMMEDIATE as the receipt and evidence.
pub(crate) async fn reconcile_bill_aliases(
    tx: &mut Transaction<'_, Sqlite>,
    deployment: &str,
    binding: &AccountBinding,
    input: &mut ImportRequest,
) -> Result<bool, ImportError> {
    let requested = input
        .records
        .iter()
        .filter_map(|record| match record {
            ImportRecord::Bill(bill) => Some(&bill.reference),
            ImportRecord::Payment(payment) => payment.bill.as_ref(),
            ImportRecord::PropaneDelivery(delivery) => delivery.bill.as_ref(),
            _ => None,
        })
        .map(serde_json::to_string)
        .collect::<Result<Vec<_>, _>>()?;
    if requested.is_empty() {
        return Ok(false);
    }
    let mut aliases = BTreeMap::<String, BillReference>::new();
    for (reference, canonical) in sqlx::query_as::<_, (String, String)>(ALIASES)
        .bind(&input.account.id)
        .bind(serde_json::to_string(&requested)?)
        .fetch_all(&mut **tx)
        .await?
    {
        aliases.insert(reference, serde_json::from_str(&canonical)?);
    }
    let provider = input.account.provider;
    let prefix = format!("{}:import:bill:", input.account.id);
    let mut seen: Vec<&BillInput> = Vec::new();
    for record in &input.records {
        let ImportRecord::Bill(bill) = record else {
            continue;
        };
        // A second spelling in the same batch cannot yet be seen in SQL.
        if seen.iter().any(|other| {
            same_reference(&other.reference, &bill.reference) || same_cycle(provider, other, bill)
        }) {
            return Err(BillProblem::DuplicateBillInRequest.into());
        }
        seen.push(bill);
        let reference = serde_json::to_string(&bill.reference)?;
        let known = aliases.get(&reference).unwrap_or(&bill.reference);
        let mut alias = None;
        for row in candidates(tx, deployment, &binding.id, provider, bill, None).await? {
            if !row.id.starts_with(&prefix) || &row.bill.reference == known {
                continue;
            }
            let existing = &row.bill;
            let number_matches = same_reference(&existing.reference, &bill.reference);
            let period_matches = existing.period.is_some() && existing.period == bill.period;
            let cycle = same_cycle(provider, existing, bill);
            if !number_matches && !cycle && !row.paper {
                // Other providers can issue multiple numbered invoices in one period.
                continue;
            }
            if alias.is_some() || aliases.contains_key(&reference) {
                return Err(BillProblem::AmbiguousBillMatch.into());
            }
            if !number_matches && !cycle {
                return Err(BillProblem::BillReferenceConflict.into());
            }
            if !number_matches && !period_matches {
                return Err(BillProblem::BillPeriodConflict.into());
            }
            if let Some(problem) = disagreement(existing, bill, true) {
                return Err(problem.into());
            }
            alias = Some(existing.reference.clone());
        }
        if let Some(alias) = alias {
            // Persist with the reconciled invoice. A receipt in a later
            // payment-only request can then attach to the same bill.
            sqlx::query(SAVE_ALIAS)
                .bind(&input.account.id)
                .bind(&reference)
                .bind(serde_json::to_string(&alias)?)
                .execute(&mut **tx)
                .await?;
            aliases.insert(reference, alias);
        }
    }
    for record in &mut input.records {
        let reference = match record {
            ImportRecord::Bill(bill) => Some(&mut bill.reference),
            ImportRecord::Payment(payment) => payment.bill.as_mut(),
            ImportRecord::PropaneDelivery(delivery) => delivery.bill.as_mut(),
            _ => None,
        };
        if let Some(reference) = reference
            && let Some(canonical) = aliases.get(&serde_json::to_string(reference)?)
        {
            *reference = canonical.clone();
        }
    }
    Ok(!aliases.is_empty())
}
