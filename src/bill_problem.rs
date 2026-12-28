//! Stable, non-sensitive explanations shared by HTTP, the CLI and paper review.
//! Never interpolate account numbers, references, OCR, addresses or source paths.
use crate::imports::{BillInput, BillScope};
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};

#[derive(
    Clone, Copy, Debug, Deserialize, Serialize, JsonSchema, PartialEq, Eq, thiserror::Error,
)]
#[serde(rename_all = "snake_case")]
pub enum BillProblem {
    #[error(
        "This Mail revision already has a different PDF. Refresh the original scan and use its current revision. No bill changed."
    )]
    ScanPdfChanged,
    #[error(
        "The OCR differs from the text already saved for this PDF. Check the original review instead of submitting a second copy. No bill changed."
    )]
    ScanOcrChanged,
    #[error(
        "The scan has more than one possible value for a printed field. Compare the original PDF with the proposed details. No bill changed."
    )]
    ScanAmbiguous,
    #[error("Choose the provider printed on the statement. No bill changed.")]
    MissingIssuer,
    #[error(
        "The provider does not match the scan. Check the issuer on the original PDF. No bill changed."
    )]
    ScanIssuerConflict,
    #[error(
        "The printed account must have 5 to 30 digits. Only spaces and hyphens are allowed between digits. No bill changed."
    )]
    InvalidPrintedAccount,
    #[error(
        "The account number does not match the one read from the scan. Verify every digit, including leading zeros. No bill changed."
    )]
    ScanAccountConflict,
    #[error(
        "The printed account is already linked to a different origin. Use the linked account or check the original. No bill changed."
    )]
    LinkedAccountConflict,
    #[error(
        "The selected origin is not an active manual account for this provider in USD. Check the provider and origin. No bill changed."
    )]
    WrongBillAccount,
    #[error(
        "No verified account link exists for this scan. Check the printed number against the provider account. No bill changed."
    )]
    ConfirmBillAccount,
    #[error("Check the printed issue date. It is missing or unreadable. No bill changed.")]
    MissingIssueDate,
    #[error(
        "Enter a nonnegative amount due in cents, not the previous balance or payment amount. No bill changed."
    )]
    InvalidBillAmount,
    #[error(
        "Spectrum requires both billing period dates. Copy them from the statement. No bill changed."
    )]
    MissingBillPeriod,
    #[error(
        "A statement cycle must be the issue month in YYYY-MM format and is only valid for Spectrum. Check issued_on and reference. No bill changed."
    )]
    InvalidStatementCycle,
    #[error(
        "The invoice or statement number must contain 1 to 160 bytes without surrounding spaces or control characters. No bill changed."
    )]
    InvalidImportReference,
    #[error(
        "The bill has no total. Supply new_charges_minor or amount_due_minor in cents, including zero if printed. No bill changed."
    )]
    MissingBillTotal,
    #[error(
        "A selected-service bill needs itemized service charges that sum to new_charges_minor. Leave account-wide balances and payments out. No bill changed."
    )]
    InvalidServiceScope,
    #[error(
        "The billing period end_exclusive must be later than the start. Use the day after the last service day for end_exclusive. No bill changed."
    )]
    InvalidBillPeriod,
    #[error("The due date precedes the issue date. Check both printed dates. No bill changed.")]
    InvalidDueDate,
    #[error(
        "The invoice number is missing or invalid. Use 1 to 100 letters, digits or hyphens from the original. No bill changed."
    )]
    InvalidBillReference,
    #[error(
        "The issue date or billing period starts before this account's import window. Check which account was active then. No bill changed."
    )]
    OutsideBillWindow,
    #[error(
        "Edison charges come from Bayou. Keep the paper copy as evidence only. No bill changed."
    )]
    BayouOnly,
    #[error("Waste Management paper copies are for the archive, not the ledger. No bill changed.")]
    ArchiveOnly,
    #[error(
        "A Starlink statement can contain several services. Use the service-level import unless this matches a saved full-account bill. No bill changed."
    )]
    NeedsServiceBreakdown,
    #[error(
        "This import contains the same bill reference or statement cycle twice. Submit one bill with both sources. No bill changed."
    )]
    DuplicateBillInRequest,
    #[error(
        "More than one saved bill could match this reference or billing period. Review those bills before importing. No bill changed."
    )]
    AmbiguousBillMatch,
    #[error(
        "That reference or billing period belongs to another account origin. Check the original account before attaching evidence. No bill changed."
    )]
    BillOriginConflict,
    #[error(
        "A saved bill covers this billing period with a different invoice number. Verify both references. No bill changed."
    )]
    BillReferenceConflict,
    #[error(
        "The existing statement is scoped to selected services. A full-account bill cannot replace it. No bill changed."
    )]
    BillScopeConflict,
    #[error(
        "The issue date differs from the saved bill for this reference or billing period. Compare the two originals. No bill changed."
    )]
    BillIssueDateConflict,
    #[error(
        "The due date differs from the saved statement. Check whether this is a corrected bill. No bill changed."
    )]
    BillDueDateConflict,
    #[error(
        "The billing period differs from the saved statement or cannot be matched to its cycle. Check both service dates. No bill changed."
    )]
    BillPeriodConflict,
    #[error(
        "The amount due differs from the saved statement or cannot be verified. Compare the totals, not the new charges alone. No bill changed."
    )]
    BillAmountConflict,
    #[error(
        "The new charges differ from the saved statement. Check the current charges separately from the balance. No bill changed."
    )]
    BillChargesConflict,
    #[error(
        "The previous balance differs from the saved statement. Check the opening balance, not the current amount due. No bill changed."
    )]
    BillBalanceConflict,
    #[error(
        "Payments credited on this statement differ from the saved statement. Check the printed payment summary. No bill changed."
    )]
    BillPaymentConflict,
    #[error(
        "The adjustments total differs from the saved statement. Check discounts and credits against the original. No bill changed."
    )]
    BillAdjustmentConflict,
    #[error(
        "The service details differ from the saved statement. Compare service IDs, quantities and meter readings. No bill changed."
    )]
    BillServicesConflict,
    #[error(
        "The charge lines differ from the saved statement. Check service, rate, quantity and amount for each line. No bill changed."
    )]
    BillLinesConflict,
    #[error(
        "The saved bill changed after this correction was prepared. Read its current revision before correcting it. No bill changed."
    )]
    BillRevisionConflict,
    #[error(
        "This bill was explicitly removed. Renaming or resubmitting it cannot restore it. No bill changed."
    )]
    BillWasRemoved,
    #[error(
        "The saved statement contains different service, balance or line-item details. Check the current revision. No bill changed."
    )]
    BillDetailsConflict,
    #[error(
        "The proposed statement does not meet the account, date or source requirements. Check its printed details. No bill changed."
    )]
    InvalidBill,
}

impl BillProblem {
    pub fn code(self) -> String {
        match serde_json::to_value(self) {
            Ok(serde_json::Value::String(code)) => code,
            _ => "invalid_bill".to_owned(),
        }
    }

    pub fn invalid_input(self) -> bool {
        matches!(
            self,
            Self::InvalidStatementCycle
                | Self::OutsideBillWindow
                | Self::InvalidImportReference
                | Self::MissingBillTotal
                | Self::InvalidServiceScope
                | Self::InvalidPrintedAccount
                | Self::MissingIssuer
                | Self::MissingIssueDate
                | Self::InvalidBillAmount
                | Self::MissingBillPeriod
                | Self::InvalidBillPeriod
                | Self::InvalidDueDate
                | Self::InvalidBillReference
                | Self::InvalidBill
        )
    }
}

/// Aliases need positive evidence. An exact reference can also be enriched with
/// newly available details, but never silently corrected.
pub(crate) fn disagreement(
    existing: &BillInput,
    incoming: &BillInput,
    alias: bool,
) -> Option<BillProblem> {
    let a = &existing.totals;
    let b = &incoming.totals;
    if existing.scope != incoming.scope || alias && existing.scope != BillScope::Account {
        Some(BillProblem::BillScopeConflict)
    } else if existing.issued_on != incoming.issued_on {
        Some(BillProblem::BillIssueDateConflict)
    } else if existing
        .period
        .zip(incoming.period)
        .is_some_and(|(a, b)| a != b)
    {
        Some(BillProblem::BillPeriodConflict)
    } else if existing
        .due_on
        .zip(incoming.due_on)
        .is_some_and(|(a, b)| a != b)
    {
        Some(BillProblem::BillDueDateConflict)
    } else if a
        .amount_due_minor
        .zip(b.amount_due_minor)
        .is_some_and(|(a, b)| a != b)
        || alias && a.amount_due_minor != b.amount_due_minor
    {
        Some(BillProblem::BillAmountConflict)
    } else if a
        .new_charges_minor
        .zip(b.new_charges_minor)
        .is_some_and(|(a, b)| a != b)
    {
        Some(BillProblem::BillChargesConflict)
    } else if a
        .previous_balance_minor
        .zip(b.previous_balance_minor)
        .is_some_and(|(a, b)| a != b)
    {
        Some(BillProblem::BillBalanceConflict)
    } else if a
        .payments_received_minor
        .zip(b.payments_received_minor)
        .is_some_and(|(a, b)| a != b)
    {
        Some(BillProblem::BillPaymentConflict)
    } else if a
        .adjustments_minor
        .zip(b.adjustments_minor)
        .is_some_and(|(a, b)| a != b)
    {
        Some(BillProblem::BillAdjustmentConflict)
    } else if !existing.services.is_empty()
        && !incoming.services.is_empty()
        && existing.services != incoming.services
    {
        Some(BillProblem::BillServicesConflict)
    } else if !existing.charges.is_empty()
        && !incoming.charges.is_empty()
        && existing.charges != incoming.charges
    {
        Some(BillProblem::BillLinesConflict)
    } else {
        None
    }
}
