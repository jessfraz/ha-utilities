mod support;

use base64::{Engine, engine::general_purpose::STANDARD};
use chrono::NaiveDate;
use ha_mail_reference::ScanReference;
use ha_utilities::{
    imports::{
        BillInput, BillReference, BillScope, BillTotals, ImportAccount, ImportProvider,
        ImportRecord, ImportRequest, PaymentInput, PaymentStatus, Period, SourceRef, SourceRole,
        digest,
    },
    mail_review::{
        MailIntakeResult, MailReview, MailReviewDecision, MailReviewPage, MailSubmission,
        ReviewReason, ReviewStatus,
    },
    models::{Service, ServiceKind},
};
use reqwest::{Client, RequestBuilder, StatusCode};
use support::{App, TOKEN};
use uuid::Uuid;

const ORIGIN: &str = "fictional-cable";
const SCAN: &str = "%PDF-1.4 original fictional paper invoice";
const PRINTED_ACCOUNT: &str = "00098-1003";

fn date(input: &str) -> NaiveDate {
    NaiveDate::parse_from_str(input, "%Y-%m-%d").unwrap()
}

fn request(app: &App, path: &str) -> RequestBuilder {
    Client::new()
        .get(format!("{}/v1/{path}", app.url))
        .bearer_auth(TOKEN)
}

fn post(app: &App, path: &str) -> RequestBuilder {
    Client::new()
        .post(format!("{}/v1/{path}", app.url))
        .bearer_auth(TOKEN)
}

fn account() -> ImportAccount {
    ImportAccount {
        id: ORIGIN.to_owned(),
        provider: ImportProvider::Spectrum,
        start_on: date("2025-01-01"),
        provider_account_sha256: Some(digest(b"fictional opaque collector identity")),
        services: vec![Service {
            id: "fictional-internet".to_owned(),
            kind: ServiceKind::Internet,
        }],
    }
}

async fn digital(app: &App, mut bill: BillInput, document: &[u8]) -> reqwest::Response {
    let sha256 = digest(document);
    Client::new()
        .put(format!("{}/v1/documents/{sha256}", app.url))
        .bearer_auth(TOKEN)
        .header("content-type", "application/octet-stream")
        .body(document.to_vec())
        .send()
        .await
        .unwrap()
        .error_for_status()
        .unwrap();
    bill.sources = vec![SourceRef {
        sha256,
        role: SourceRole::Invoice,
        pages: vec![],
    }];
    let payload = ImportRequest {
        account: account(),
        currency: "USD".to_owned(),
        records: vec![ImportRecord::Bill(bill)],
    };
    post(app, "imports").json(&payload).send().await.unwrap()
}

fn bill(month: u32, amount: i64, reference: BillReference) -> BillInput {
    let day = |month| NaiveDate::from_ymd_opt(2026, month, 10).unwrap();
    BillInput {
        reference,
        scope: BillScope::Account,
        issued_on: day(month),
        due_on: Some(day(month + 1)),
        period: Some(Period {
            start: day(month),
            end_exclusive: day(month + 1),
        }),
        totals: BillTotals {
            amount_due_minor: Some(amount),
            ..BillTotals::default()
        },
        services: vec![],
        charges: vec![],
        sources: vec![],
        replaces_revision: None,
    }
}

fn paper(instance: Uuid, id: &str, month: u32, amount: &str) -> MailSubmission {
    let period_end = NaiveDate::from_ymd_opt(2026, month + 1, 9).unwrap();
    MailSubmission {
        source: ScanReference {
            instance_id: instance.try_into().unwrap(),
            item_id: id.to_owned().try_into().unwrap(),
            revision: 3.try_into().unwrap(),
        },
        pages: vec![format!(
            "Spectrum\nAccount Number: {PRINTED_ACCOUNT}\nStatement Date: 2026-{month:02}-10\nDue Date: 2026-{:02}-10\nBilling Period: 2026-{month:02}-10 to {period_end}\nTotal Amount Due: ${amount}",
            month + 1
        )],
        pdf: STANDARD.encode(format!("{SCAN} {id}")),
        manual: false,
    }
}

async fn intake(app: &App, source: &MailSubmission) -> MailIntakeResult {
    post(app, "mail-bills/intake")
        .json(source)
        .send()
        .await
        .unwrap()
        .error_for_status()
        .unwrap()
        .json()
        .await
        .unwrap()
}

async fn review(app: &App, id: &str) -> MailReview {
    request(app, &format!("mail-bills/reviews/{id}"))
        .send()
        .await
        .unwrap()
        .error_for_status()
        .unwrap()
        .json()
        .await
        .unwrap()
}

#[tokio::test]
async fn first_scan_waits_for_exact_match_then_deduplicates_in_either_arrival_order() {
    let app = App::start().await;
    let month_one = bill(
        5,
        5_000,
        BillReference::InvoiceNumber("123456789".to_owned()),
    );
    digital(&app, month_one, b"original electronic statement")
        .await
        .error_for_status()
        .unwrap();
    let first = paper(Uuid::now_v7(), "first", 5, "50.00");
    let result = intake(&app, &first).await;
    assert_eq!(result.status, ReviewStatus::Pending);
    let first_id = result.review_id.unwrap();
    let first_review = review(&app, &first_id).await;
    assert_eq!(first_review.reason, Some(ReviewReason::UnmatchedAccount));
    assert_eq!(
        request(&app, &format!("mail-bills/reviews/{first_id}/document"))
            .send()
            .await
            .unwrap()
            .error_for_status()
            .unwrap()
            .bytes()
            .await
            .unwrap()
            .as_ref(),
        format!("{SCAN} first").as_bytes()
    );
    let decision = MailReviewDecision::Import {
        origin_id: ORIGIN.to_owned(),
        printed_account: "000981003".to_owned(),
        draft: first_review.draft,
        remember_account: true,
    };
    let saved: MailReview = post(&app, &format!("mail-bills/reviews/{first_id}/review"))
        .json(&decision)
        .send()
        .await
        .unwrap()
        .error_for_status()
        .unwrap()
        .json()
        .await
        .unwrap();
    assert_eq!(saved.status, ReviewStatus::Duplicate);
    let bill_id = saved.bill_id.unwrap();
    assert_eq!(
        app.store
            .bill_details("demo", &bill_id)
            .await
            .unwrap()
            .bill
            .record
            .sources()
            .len(),
        2
    );
    assert_eq!(intake(&app, &first).await.status, ReviewStatus::Duplicate);

    let mut second = paper(first.source.instance_id.get(), "second", 6, "60.00");
    second.manual = true;
    assert_eq!(intake(&app, &second).await.status, ReviewStatus::Pending);
    let third = paper(first.source.instance_id.get(), "third", 7, "70.00");
    let (a, b) = tokio::join!(intake(&app, &third), intake(&app, &third));
    assert_eq!(a.review_id, b.review_id);
    assert_eq!(a.status, ReviewStatus::Imported);
    assert_eq!(b.status, ReviewStatus::Imported);
    let third_id = review(&app, a.review_id.as_deref().unwrap())
        .await
        .bill_id
        .unwrap();
    let digital_again = bill(
        7,
        7_000,
        BillReference::InvoiceNumber("987654321".to_owned()),
    );
    assert!(
        app.store
            .bill_details("demo", &third_id)
            .await
            .unwrap()
            .related
            .is_empty()
    );
    let electronic = b"independently formatted electronic statement and receipt";
    let payment = PaymentInput {
        reference: "fixture-card-receipt".to_owned(),
        bill: Some(digital_again.reference.clone()),
        paid_on: digital_again.issued_on,
        amount_minor: digital_again.totals.amount_due_minor.unwrap(),
        status: PaymentStatus::Confirmed,
        sources: vec![SourceRef {
            sha256: digest(electronic),
            role: SourceRole::PaymentConfirmation,
            pages: vec![],
        }],
        replaces_revision: None,
    };
    // The digital invoice and later payment normally arrive in separate imports.
    digital(&app, digital_again, electronic)
        .await
        .error_for_status()
        .unwrap();
    let payment_only = ImportRequest {
        account: account(),
        currency: "USD".to_owned(),
        records: vec![ImportRecord::Payment(payment)],
    };
    for _ in 0..2 {
        post(&app, "imports")
            .json(&payment_only)
            .send()
            .await
            .unwrap()
            .error_for_status()
            .unwrap();
    }
    let retained = app.store.bill_details("demo", &third_id).await.unwrap();
    assert_eq!(retained.bill.record.sources().len(), 2);
    assert_eq!(retained.related.len(), 1);
    assert!(matches!(
        &retained.related[0].record,
        ImportRecord::Payment(payment) if payment.bill == Some(BillReference::StatementCycle("2026-07".to_owned()))
    ));
    let changed = paper(first.source.instance_id.get(), "third", 7, "77.00");
    assert_eq!(
        post(&app, "mail-bills/intake")
            .json(&changed)
            .send()
            .await
            .unwrap()
            .status(),
        StatusCode::CONFLICT
    );
    let count: i64 = sqlx::query_scalar("SELECT count(*) FROM imported_records WHERE account_id=?")
        .bind(ORIGIN)
        .fetch_one(app.store.pool())
        .await
        .unwrap();
    assert_eq!(count, 3);
    let conflict = paper(
        first.source.instance_id.get(),
        "different-amount",
        7,
        "99.00",
    );
    let conflict = intake(&app, &conflict).await;
    assert_eq!(conflict.status, ReviewStatus::Pending);
    assert_eq!(
        review(&app, conflict.review_id.as_deref().unwrap())
            .await
            .reason,
        Some(ReviewReason::SourceConflict)
    );
    app.close().await;
}

#[tokio::test]
async fn automatic_replay_uses_the_saved_review_before_classifying_the_scan() {
    let app = App::start().await;
    let mailbox = Uuid::parse_str("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa").unwrap();
    let mut submission = paper(mailbox, "manual", 5, "20.00");
    submission.manual = true;
    submission.pages = vec!["Unclassified document".to_owned()];
    let saved = intake(&app, &submission).await;
    assert_eq!(saved.status, ReviewStatus::Pending);
    assert_eq!(
        saved.review_id.as_deref(),
        Some("681f0dd4e7b4c35764010a6182dca1294c0392a1dcdbb54c6cd77fa59bb6275a")
    );

    submission.manual = false;
    let replay = intake(&app, &submission).await;
    assert_eq!(replay.status, saved.status);
    assert_eq!(replay.review_id, saved.review_id);

    submission.pages = vec!["Different unclassified document".to_owned()];
    assert_eq!(
        post(&app, "mail-bills/intake")
            .json(&submission)
            .send()
            .await
            .unwrap()
            .status(),
        StatusCode::CONFLICT
    );
}

#[tokio::test]
async fn signed_mail_revision_limit_preserves_existing_unsigned_reviews() {
    use ha_utilities::mail_review::MailSource;
    #[derive(serde::Serialize)]
    struct LegacyIntake<'a> {
        source: &'a MailSource,
        pages: &'a [String],
        pdf: &'a str,
        manual: bool,
    }
    let app = App::start().await;
    let mut submission = paper(Uuid::now_v7(), "old-wire", 5, "20.00");
    submission.source.revision = i64::MAX.try_into().unwrap();
    let saved = intake(&app, &submission).await.review_id.unwrap();
    let mut prior = review(&app, &saved).await.source;
    assert_eq!(prior.revision, i64::MAX.cast_unsigned());
    let nil = MailSource {
        instance_id: Uuid::nil(),
        ..prior.clone()
    };
    prior.revision = u64::MAX;
    for source in [&nil, &prior] {
        let legacy = LegacyIntake {
            source,
            pages: &submission.pages,
            pdf: &submission.pdf,
            manual: true,
        };
        assert_eq!(
            post(&app, "mail-bills/intake")
                .json(&legacy)
                .send()
                .await
                .unwrap()
                .status(),
            StatusCode::BAD_REQUEST
        );
    }
    // Recreate the JSON persisted by the former u64 intake. SQLite stores
    // this value inside the review payload, not in an INTEGER column.
    let legacy_id = prior.id().unwrap();
    sqlx::query("UPDATE mail_bill_reviews SET id=?1,payload=json_set(payload,'$.view.id',?1,'$.view.source.revision',json(?2)) WHERE deployment=?3 AND id=?4")
        .bind(&legacy_id).bind(u64::MAX.to_string()).bind("demo").bind(&saved)
        .execute(app.store.pool()).await.unwrap();
    assert_eq!(review(&app, &legacy_id).await.source, prior);
}

#[tokio::test]
async fn provider_policies_and_unrelated_mail_preserve_ledger_and_source_scope() {
    let app = App::start().await;
    let instance = Uuid::now_v7();
    let mut other = paper(instance, "news", 5, "20.00");
    other.pages = vec!["Neighborhood news and announcements".to_owned()];
    let result = intake(&app, &other).await;
    assert_eq!(result.status, ReviewStatus::NotBill);
    assert!(result.review_id.is_none());
    let doc_count: i64 = sqlx::query_scalar("SELECT count(*) FROM import_documents")
        .fetch_one(app.store.pool())
        .await
        .unwrap();
    assert_eq!(doc_count, 0);

    let mut no_ocr = paper(instance, "pdf-only", 5, "20.00");
    no_ocr.manual = true;
    no_ocr.pages.clear();
    let pending = intake(&app, &no_ocr).await;
    assert_eq!(pending.status, ReviewStatus::Pending);
    let pending_id = pending.review_id.unwrap();
    let draft = review(&app, &pending_id).await;
    assert_eq!(draft.reason, Some(ReviewReason::UnreadableOrAmbiguous));
    assert!(draft.draft.issuer.is_none());
    assert_eq!(
        app.store
            .mail_bill_document("demo", &pending_id)
            .await
            .unwrap(),
        format!("{SCAN} pdf-only").as_bytes()
    );
    post(&app, &format!("mail-bills/reviews/{pending_id}/review"))
        .json(&MailReviewDecision::Archive)
        .send()
        .await
        .unwrap()
        .error_for_status()
        .unwrap();

    let mut sce = paper(instance, "sce", 5, "20.00");
    sce.pages[0] = sce.pages[0].replace("Spectrum", "Southern California Edison");
    let result = intake(&app, &sce).await;
    let sce_id = result.review_id.unwrap();
    assert_eq!(result.status, ReviewStatus::Pending);
    assert_eq!(
        review(&app, &sce_id).await.reason,
        Some(ReviewReason::BayouAuthoritative)
    );
    assert!(
        app.store
            .mail_bill_document("different-deployment", &sce_id)
            .await
            .is_err()
    );
    let mut wm = paper(instance, "waste", 5, "20.00");
    wm.pages[0] = wm.pages[0].replace("Spectrum", "Waste Management");
    assert_eq!(intake(&app, &wm).await.status, ReviewStatus::Archived);
    let queue: MailReviewPage = request(&app, "mail-bills")
        .send()
        .await
        .unwrap()
        .error_for_status()
        .unwrap()
        .json()
        .await
        .unwrap();
    assert_eq!(queue.items.len(), 1);
    assert_eq!(queue.items[0].id, sce_id);
    let archives: MailReviewPage = request(&app, "mail-bills?status=archived")
        .send()
        .await
        .unwrap()
        .error_for_status()
        .unwrap()
        .json()
        .await
        .unwrap();
    assert_eq!(archives.items.len(), 2);
    assert!(
        archives
            .items
            .iter()
            .any(|entry| entry.source.item_id.as_str() == "waste")
    );
    let response = Client::new()
        .get(format!(
            "{}/v1/mail-bills/reviews/{sce_id}/document",
            app.url
        ))
        .send()
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::UNAUTHORIZED);
    let records: i64 = sqlx::query_scalar("SELECT count(*) FROM imported_records")
        .fetch_one(app.store.pool())
        .await
        .unwrap();
    assert_eq!(records, 0);
    app.close().await;
}

#[tokio::test]
async fn one_document_has_one_review_even_with_concurrent_mail_ids() {
    let app = App::start().await;
    let mailbox = Uuid::now_v7();
    let first = paper(mailbox, "a", 6, "20.00");
    let mut copy = paper(mailbox, "b", 6, "20.00");
    copy.pdf.clone_from(&first.pdf);
    let (one, two) = tokio::join!(intake(&app, &first), intake(&app, &copy));
    assert_eq!(one.review_id, two.review_id);
    let id = one.review_id.unwrap();
    let queue: MailReviewPage = request(&app, "mail-bills")
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    assert_eq!(queue.items.len(), 1);
    post(&app, &format!("mail-bills/reviews/{id}/review"))
        .json(&MailReviewDecision::Archive)
        .send()
        .await
        .unwrap()
        .error_for_status()
        .unwrap();
    for source in [&first, &copy] {
        assert_eq!(intake(&app, source).await.status, ReviewStatus::Archived);
    }
    copy.pdf = STANDARD.encode("%PDF-1.4 replacement");
    assert_eq!(
        post(&app, "mail-bills/intake")
            .json(&copy)
            .send()
            .await
            .unwrap()
            .status(),
        StatusCode::CONFLICT
    );
    app.close().await;
}

async fn bills(app: &App) -> i64 {
    sqlx::query_scalar("SELECT count(*) FROM imported_records WHERE account_id=? AND kind='bill'")
        .bind(ORIGIN)
        .fetch_one(app.store.pool())
        .await
        .unwrap()
}

#[tokio::test]
async fn one_statement_survives_different_references_retries_and_conflicts() {
    let app = App::start().await;
    let numbered = bill(5, 5_000, BillReference::InvoiceNumber("Ref123".to_owned()));
    let cycle = bill(
        5,
        5_000,
        BillReference::StatementCycle("2026-05".to_owned()),
    );
    let (a, b) = tokio::join!(
        digital(&app, numbered.clone(), b"download"),
        digital(&app, cycle.clone(), b"statement")
    );
    a.error_for_status().unwrap();
    b.error_for_status().unwrap();
    assert_eq!(bills(&app).await, 1);
    let mut changed = numbered.clone();
    changed.reference = BillReference::StatementNumber("ref123".to_owned());
    digital(&app, changed.clone(), b"another copy")
        .await
        .error_for_status()
        .unwrap();
    assert_eq!(bills(&app).await, 1);
    changed.issued_on = date("2026-05-11");
    changed.reference = BillReference::InvoiceNumber("unexpected".to_owned());
    assert_eq!(
        digital(&app, changed, b"changed date").await.status(),
        StatusCode::CONFLICT
    );
    let mut changed = numbered;
    changed.totals.amount_due_minor = Some(5_001);
    changed.reference = BillReference::InvoiceNumber("changed".to_owned());
    assert_eq!(
        digital(&app, changed, b"changed amount").await.status(),
        StatusCode::CONFLICT
    );
    // Equal dollars are not identity across billing periods.
    digital(
        &app,
        bill(6, 5_000, BillReference::InvoiceNumber("Ref456".to_owned())),
        b"next cycle",
    )
    .await
    .error_for_status()
    .unwrap();
    assert_eq!(bills(&app).await, 2);
    app.close().await;
}

#[tokio::test]
async fn one_batch_cannot_insert_a_cycle_twice() {
    let app = App::start().await;
    let mut first = bill(5, 5_000, BillReference::InvoiceNumber("Ref123".to_owned()));
    let document = b"first statement";
    app.store
        .put_document("demo", &digest(document), document)
        .await
        .unwrap();
    first.sources = vec![SourceRef {
        sha256: digest(document),
        role: SourceRole::Invoice,
        pages: vec![],
    }];
    let mut second = first.clone();
    second.reference = BillReference::StatementCycle("2026-05".to_owned());
    let request = ImportRequest {
        account: account(),
        currency: "USD".to_owned(),
        records: vec![ImportRecord::Bill(first), ImportRecord::Bill(second)],
    };
    assert_eq!(
        post(&app, "imports")
            .json(&request)
            .send()
            .await
            .unwrap()
            .status(),
        StatusCode::CONFLICT
    );
    assert_eq!(bills(&app).await, 0);
    app.close().await;
}

#[tokio::test]
async fn disagreement_on_issue_day_does_not_create_another_paper_bill() {
    let app = App::start().await;
    let mut original = bill(5, 5_000, BillReference::InvoiceNumber("Ref123".to_owned()));
    original.issued_on = date("2026-05-11");
    digital(&app, original, b"electronic statement")
        .await
        .error_for_status()
        .unwrap();
    let outcome = intake(&app, &paper(Uuid::now_v7(), "statement", 5, "50.00")).await;
    let id = outcome.review_id.unwrap();
    let saved: MailReview = post(&app, &format!("mail-bills/reviews/{id}/review"))
        .json(&MailReviewDecision::Import {
            origin_id: ORIGIN.to_owned(),
            printed_account: PRINTED_ACCOUNT.to_owned(),
            draft: review(&app, &id).await.draft,
            remember_account: false,
        })
        .send()
        .await
        .unwrap()
        .error_for_status()
        .unwrap()
        .json()
        .await
        .unwrap();
    assert_eq!(saved.reason, Some(ReviewReason::SourceConflict));
    assert_eq!(saved.status, ReviewStatus::Pending);
    let reason = saved.problem.unwrap();
    assert_eq!(reason.code.code(), "bill_issue_date_conflict");
    assert!(reason.message.contains("No bill changed."));
    assert_eq!(reason.message, reason.code.to_string());
    assert_eq!(bills(&app).await, 1);
    app.close().await;
}

#[tokio::test]
async fn rejected_statement_explains_the_field_and_leaks_no_source_values() {
    let app = App::start().await;
    let current = bill(
        5,
        5_000,
        BillReference::InvoiceNumber("private-ref".to_owned()),
    );
    digital(&app, current.clone(), b"original")
        .await
        .error_for_status()
        .unwrap();
    for (field, code) in [
        ("amount due", "bill_amount_conflict"),
        ("due date", "bill_due_date_conflict"),
        ("issue date", "bill_issue_date_conflict"),
        ("billing period", "bill_period_conflict"),
    ] {
        let mut changed = current.clone();
        match field {
            "amount due" => changed.totals.amount_due_minor = Some(7_123),
            "due date" => changed.due_on = Some(date("2026-06-14")),
            "issue date" => changed.issued_on = date("2026-05-14"),
            _ => changed.period.as_mut().unwrap().start = date("2026-05-09"),
        }
        let response = digital(&app, changed, b"private second copy").await;
        assert_eq!(response.status(), StatusCode::CONFLICT);
        let body: serde_json::Value = response.json().await.unwrap();
        assert_eq!(body["error_code"], code);
        let message = body["message"].as_str().unwrap().to_lowercase();
        assert!(
            message.contains(field) && message.contains("no bill"),
            "{message}"
        );
        assert!(!body.to_string().contains("private"));
        assert!(!body.to_string().contains("7123"));
    }
    assert_eq!(bills(&app).await, 1);
    app.close().await;
}

#[tokio::test]
async fn batch_rejections_name_the_duplicate_or_invalid_field_before_saving() {
    let app = App::start().await;
    let mut original = bill(5, 100, BillReference::StatementCycle("2026-05".to_owned()));
    original.sources.push(SourceRef {
        sha256: digest(b"fixture"),
        pages: vec![],
        role: SourceRole::Invoice,
    });
    for (issue, code) in [
        ("duplicate", "duplicate_bill_in_request"),
        ("missing period", "missing_bill_period"),
        ("invalid period", "invalid_bill_period"),
        ("cycle", "invalid_statement_cycle"),
        ("empty total", "missing_bill_total"),
        ("account window", "outside_bill_window"),
    ] {
        let mut value = original.clone();
        let mut records = vec![];
        match issue {
            "duplicate" => records.push(ImportRecord::Bill(value.clone())),
            "missing period" => value.period = None,
            "invalid period" => value.period.as_mut().unwrap().end_exclusive = value.issued_on,
            "cycle" => value.reference = BillReference::StatementCycle("2026-06".to_owned()),
            "empty total" => value.totals = BillTotals::default(),
            _ => value.period.as_mut().unwrap().start = date("2020-01-01"),
        }
        records.push(ImportRecord::Bill(value));
        let response = post(&app, "imports")
            .json(&ImportRequest {
                account: account(),
                currency: "USD".to_owned(),
                records,
            })
            .send()
            .await
            .unwrap();
        assert_eq!(
            response.status(),
            if issue == "duplicate" {
                StatusCode::CONFLICT
            } else {
                StatusCode::BAD_REQUEST
            }
        );
        let body: serde_json::Value = response.json().await.unwrap();
        assert_eq!(body["error_code"], code, "{issue}");
        assert!(
            body["message"]
                .as_str()
                .unwrap()
                .contains("No bill changed.")
        );
    }
    assert_eq!(bills(&app).await, 0);
    app.close().await;
}
