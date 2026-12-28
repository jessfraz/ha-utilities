//! Paper bill intake owns source identity and conservative extraction.
use crate::bill_problem::BillProblem;
use crate::imports::{
    BillInput, BillReference, BillScope, BillTotals, ImportError, ImportProvider, Period,
    SourceRef, SourceRole, digest,
};
use chrono::NaiveDate;
use ha_mail_reference::{MailItemId, ScanReference};
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use std::collections::BTreeSet;
use uuid::Uuid;

pub const MAX_MAIL_DOCUMENT_BYTES: usize = 32 * 1024 * 1024;
pub const MAX_MAIL_REQUEST_BYTES: usize = 44 * 1024 * 1024;
pub const MAX_OCR_BYTES: usize = 128 * 1024;

/// Stored reviews predate Mail's signed revision contract. Keep all previously
/// accepted revisions readable at their original review IDs.
#[derive(Clone, Debug, Deserialize, Serialize, JsonSchema, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct MailSource {
    pub instance_id: Uuid,
    pub item_id: String,
    pub revision: u64,
}

impl From<ScanReference> for MailSource {
    fn from(source: ScanReference) -> Self {
        Self {
            instance_id: source.instance_id.get(),
            item_id: source.item_id.to_string(),
            revision: source.revision.get().cast_unsigned(),
        }
    }
}

impl MailSource {
    pub fn id(&self) -> Result<String, ImportError> {
        if self.instance_id.is_nil() || !MailItemId::is_valid(&self.item_id) || self.revision == 0 {
            return Err(ImportError::Invalid);
        }
        Ok(digest(&serde_json::to_vec(self)?))
    }
}

#[derive(Debug, Deserialize, Serialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct MailSubmission {
    pub source: ScanReference,
    pub pages: Vec<String>,
    pub pdf: String,
    pub manual: bool,
}

#[derive(
    Clone, Copy, Debug, Deserialize, Serialize, JsonSchema, PartialEq, Eq, PartialOrd, Ord,
)]
#[serde(rename_all = "snake_case")]
pub enum PaperIssuer {
    Lvmwd,
    SuperiorPropane,
    Starlink,
    Spectrum,
    SouthernCaliforniaEdison,
    WasteManagement,
}

impl PaperIssuer {
    pub(crate) const fn import_provider(self) -> Option<ImportProvider> {
        match self {
            Self::Lvmwd => Some(ImportProvider::Lvmwd),
            Self::SuperiorPropane => Some(ImportProvider::SuperiorPropane),
            Self::Starlink => Some(ImportProvider::Starlink),
            Self::Spectrum => Some(ImportProvider::Spectrum),
            Self::SouthernCaliforniaEdison | Self::WasteManagement => None,
        }
    }

    pub(crate) const fn unattended(self) -> bool {
        // Starlink statements can span multiple addresses. An account-wide
        // total from one scan does not establish the saved service scope.
        matches!(self, Self::Lvmwd | Self::SuperiorPropane | Self::Spectrum)
    }
}

#[derive(
    Clone, Copy, Debug, Deserialize, Serialize, JsonSchema, PartialEq, Eq, clap::ValueEnum,
)]
#[serde(rename_all = "snake_case")]
pub enum ReviewStatus {
    #[value(skip)]
    NotBill,
    Pending,
    Imported,
    Duplicate,
    Archived,
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize, JsonSchema, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum ReviewReason {
    UnreadableOrAmbiguous,
    UnmatchedAccount,
    SourceConflict,
    ProviderScope,
    BayouAuthoritative,
    ArchiveOnly,
}

#[derive(Clone, Debug, Default, Deserialize, Serialize, JsonSchema, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct BillDraft {
    pub issuer: Option<PaperIssuer>,
    pub reference: Option<String>,
    pub issued_on: Option<NaiveDate>,
    pub due_on: Option<NaiveDate>,
    pub period: Option<Period>,
    pub amount_due_minor: Option<i64>,
}

#[derive(Clone, Debug, Deserialize, Serialize, JsonSchema)]
pub struct ReviewProblem {
    pub code: BillProblem,
    pub message: String,
}

impl From<BillProblem> for ReviewProblem {
    fn from(code: BillProblem) -> Self {
        Self {
            code,
            message: code.to_string(),
        }
    }
}

#[derive(Clone, Debug, Deserialize, Serialize, JsonSchema)]
pub struct MailReview {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub problem: Option<ReviewProblem>,
    pub id: String,
    pub source: MailSource,
    pub document_sha256: String,
    pub status: ReviewStatus,
    pub reason: Option<ReviewReason>,
    pub draft: BillDraft,
    pub bill_id: Option<String>,
}

#[derive(Debug, Deserialize, Serialize, JsonSchema)]
pub struct MailIntakeResult {
    pub status: ReviewStatus,
    pub review_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub problem: Option<ReviewProblem>,
}

#[derive(Debug, Deserialize, Serialize, JsonSchema)]
pub struct MailReviewPage {
    pub items: Vec<MailReview>,
    pub next_page: Option<String>,
}

#[derive(Debug, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct MailReviewQuery {
    pub page: Option<String>,
    pub status: Option<ReviewStatus>,
}

#[derive(Debug, Deserialize, Serialize, JsonSchema)]
#[serde(tag = "action", rename_all = "snake_case", deny_unknown_fields)]
pub enum MailReviewDecision {
    Archive,
    Import {
        origin_id: String,
        printed_account: String,
        draft: BillDraft,
        remember_account: bool,
    },
}

#[derive(Debug, Deserialize, Serialize, JsonSchema)]
pub struct MailReviewOrigin {
    pub id: String,
    pub account_id: String,
    pub provider: ImportProvider,
}

pub(crate) struct Extraction {
    pub draft: BillDraft,
    pub account_fingerprint: Option<String>,
    pub bill_like: bool,
    pub conflicting: bool,
}

pub(crate) fn fingerprint(issuer: PaperIssuer, printed_account: &str) -> Option<String> {
    let value = printed_account.trim();
    if value.is_empty()
        || value.len() > 64
        || !value
            .bytes()
            .all(|byte| byte.is_ascii_digit() || b" -".contains(&byte))
    {
        return None;
    }
    let digits: String = value.chars().filter(char::is_ascii_digit).collect();
    if !(5..=30).contains(&digits.len()) {
        return None;
    }
    serde_json::to_vec(&(issuer, digits))
        .ok()
        .map(|value| digest(&value))
}

impl BillDraft {
    pub(crate) fn bill(&self, document: &str) -> Result<BillInput, BillProblem> {
        let issuer = self.issuer.ok_or(BillProblem::MissingIssuer)?;
        let issued_on = self.issued_on.ok_or(BillProblem::MissingIssueDate)?;
        let amount = self
            .amount_due_minor
            .filter(|amount| *amount >= 0)
            .ok_or(BillProblem::InvalidBillAmount)?;
        let reference = match issuer {
            PaperIssuer::Spectrum => {
                self.period.ok_or(BillProblem::MissingBillPeriod)?;
                BillReference::StatementCycle(issued_on.format("%Y-%m").to_string())
            }
            PaperIssuer::Lvmwd | PaperIssuer::SuperiorPropane | PaperIssuer::Starlink => {
                let reference = self
                    .reference
                    .as_ref()
                    .ok_or(BillProblem::InvalidBillReference)?;
                if reference.is_empty()
                    || reference.len() > 100
                    || !reference
                        .bytes()
                        .all(|byte| byte.is_ascii_alphanumeric() || byte == b'-')
                {
                    return Err(BillProblem::InvalidBillReference);
                }
                BillReference::InvoiceNumber(reference.clone())
            }
            PaperIssuer::SouthernCaliforniaEdison => return Err(BillProblem::BayouOnly),
            PaperIssuer::WasteManagement => return Err(BillProblem::ArchiveOnly),
        };
        if self.due_on.is_some_and(|date| date < issued_on) {
            return Err(BillProblem::InvalidDueDate);
        }
        if self
            .period
            .is_some_and(|period| period.start >= period.end_exclusive)
        {
            return Err(BillProblem::InvalidBillPeriod);
        }
        Ok(BillInput {
            reference,
            scope: BillScope::Account,
            issued_on,
            due_on: self.due_on,
            period: self.period,
            totals: BillTotals {
                amount_due_minor: Some(amount),
                ..BillTotals::default()
            },
            services: Vec::new(),
            charges: Vec::new(),
            sources: vec![SourceRef {
                sha256: document.to_owned(),
                role: SourceRole::Invoice,
                pages: Vec::new(),
            }],
            replaces_revision: None,
        })
    }
}

fn one<T: Ord>(values: impl Iterator<Item = T>, conflicting: &mut bool) -> Option<T> {
    let set: BTreeSet<_> = values.collect();
    if set.len() > 1 {
        *conflicting = true;
        return None;
    }
    set.into_iter().next()
}

fn value<'a>(line: &'a str, labels: &[&str]) -> Option<&'a str> {
    let lower = line.to_ascii_lowercase();
    labels.iter().find_map(|label| {
        let remainder = lower.strip_prefix(label)?;
        if !remainder.starts_with([':', '#', ' ']) {
            return None;
        }
        Some(
            line[label.len()..]
                .trim_start_matches([':', '#', ' '])
                .trim(),
        )
    })
}

fn field<T: Ord>(
    lines: &[&str],
    labels: &[&str],
    parse: impl Fn(&str) -> Option<T>,
    conflicting: &mut bool,
) -> Option<T> {
    let mut failed = false;
    let found = one(
        lines
            .iter()
            .filter_map(|line| value(line, labels))
            .filter_map(|value| {
                let parsed = parse(value);
                failed |= parsed.is_none();
                parsed
            }),
        conflicting,
    );
    *conflicting |= failed;
    found
}

fn date(value: &str) -> Option<NaiveDate> {
    ["%Y-%m-%d", "%m/%d/%Y", "%b %d, %Y", "%B %d, %Y"]
        .iter()
        .find_map(|format| NaiveDate::parse_from_str(value, format).ok())
}

fn period(value: &str) -> Option<Period> {
    let (start, end) = value
        .split_once(" to ")
        .or_else(|| value.split_once(" - "))?;
    Some(Period {
        start: date(start)?,
        end_exclusive: date(end)?.succ_opt()?,
    })
}

fn amount(value: &str) -> Option<i64> {
    let value = value.strip_prefix('$')?;
    let (whole, cents) = value.split_once('.')?;
    if cents.len() != 2 || !cents.bytes().all(|byte| byte.is_ascii_digit()) {
        return None;
    }
    let mut groups = whole.split(',');
    let first = groups.next()?;
    if first.is_empty()
        || !first.bytes().all(|byte| byte.is_ascii_digit())
        || whole.contains(',') && first.len() > 3
        || groups.any(|group| group.len() != 3 || !group.bytes().all(|byte| byte.is_ascii_digit()))
    {
        return None;
    }
    whole
        .replace(',', "")
        .parse::<i64>()
        .ok()?
        .checked_mul(100)?
        .checked_add(cents.parse().ok()?)
}

pub(crate) fn extract(pages: &[String]) -> Result<Extraction, ImportError> {
    if pages.len() > 100 || pages.iter().map(String::len).sum::<usize>() > MAX_OCR_BYTES {
        return Err(ImportError::Invalid);
    }
    let lines: Vec<_> = pages
        .iter()
        .flat_map(|page| page.lines().map(str::trim))
        .collect();
    let words = pages.join("\n").to_ascii_lowercase();
    let issuers = [
        (
            PaperIssuer::Lvmwd,
            &["las virgenes municipal water district", "lvmwd"][..],
        ),
        (
            PaperIssuer::SuperiorPropane,
            &["superior propane", "superior plus propane"],
        ),
        (PaperIssuer::Starlink, &["starlink"]),
        (
            PaperIssuer::Spectrum,
            &["spectrum", "charter communications"],
        ),
        (
            PaperIssuer::SouthernCaliforniaEdison,
            &["southern california edison"],
        ),
        (PaperIssuer::WasteManagement, &["waste management"]),
    ];
    let mut conflicting = false;
    let issuer = one(
        issuers.iter().filter_map(|(issuer, names)| {
            // Treat the masthead as issuer evidence. Mentions in charge or
            // comparison text elsewhere on the scan do not select a provider.
            lines
                .iter()
                .take(12)
                .any(|line| {
                    let header = line.to_ascii_lowercase();
                    names
                        .iter()
                        .any(|name| header == *name || header.starts_with(&format!("{name} ")))
                })
                .then_some(*issuer)
        }),
        &mut conflicting,
    );
    let recognized_header = issuer.is_some() || conflicting;
    let invoice_cue = [
        "amount due",
        "total due",
        "invoice date",
        "statement date",
        "bill date",
    ]
    .iter()
    .any(|label| words.contains(label));
    let account_fingerprint = issuer.and_then(|issuer| {
        field(
            &lines,
            &["account number", "account no.", "account #"],
            |number| fingerprint(issuer, number),
            &mut conflicting,
        )
    });
    let draft = BillDraft {
        issuer,
        reference: field(
            &lines,
            &[
                "invoice number",
                "invoice no.",
                "invoice #",
                "statement number",
                "bill number",
            ],
            |value| (!value.is_empty() && value.len() <= 100).then(|| value.to_owned()),
            &mut conflicting,
        ),
        issued_on: field(
            &lines,
            &["invoice date", "statement date", "bill date"],
            date,
            &mut conflicting,
        ),
        due_on: field(
            &lines,
            &["payment due date", "due date", "due by"],
            date,
            &mut conflicting,
        ),
        period: field(
            &lines,
            &["billing period", "service period"],
            |value| period(value).map(|period| (period.start, period.end_exclusive)),
            &mut conflicting,
        )
        .map(|(start, end_exclusive)| Period {
            start,
            end_exclusive,
        }),
        amount_due_minor: field(
            &lines,
            &["total amount due", "amount due", "total due"],
            amount,
            &mut conflicting,
        ),
    };
    Ok(Extraction {
        draft,
        account_fingerprint,
        bill_like: invoice_cue
            && (recognized_header
                || [
                    "utility bill",
                    "water and sewer",
                    "electric service",
                    "propane delivery",
                    "water service bill",
                    "internet service bill",
                    "waste collection bill",
                ]
                .iter()
                .any(|phrase| words.contains(phrase))),
        conflicting,
    })
}
