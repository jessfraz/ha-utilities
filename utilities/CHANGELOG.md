# 0.1.44

- Give the selected meter and day more room on wide screens. Keep incomplete
  readings explicit even when the chart is collapsed.

# 0.1.43

- Show the collection calendar and count only for live waste or recycling
  services. A failed electricity sync no longer hides current pickups.
- Include sign-in repairs and delayed readings in Home Assistant diagnostics.
  Avoid a second coverage warning for blocked reads and imported bills.

# 0.1.42

- Start the hourly map at the highlighted reading and keep it visible when the
  screen turns. Move across the day with arrows or a swipe, with a full tap
  target for each hour.

# 0.1.41

- Keep the view menu off the review queue when opening a paper bill. Fit date
  fields to the form and give the status and account pickers a full tap target
  on iPhone.

# 0.1.40

- Make the overview, usage charts and bill history easy to switch between.
  Keep gaps in readings, review actions and connection problems visible where
  they matter.

# 0.1.39

- Put Sync settings beside the warning on short landscape screens. Keep the
  warning readable and leave room for the first billing heading.

# 0.1.38

- Wrap utility views rather than hiding tabs offscreen. Keep sync information
  and the first billing panel together on small screens.

# 0.1.37

- Compare Edison bills with meter readings, see which hours cost more and
  estimate the next bill in Insights. Run a full sync once after updating
  to include earlier statements. Review water and propane trends by bill.
- Review Mail scans from the CLI. Repeated scans reuse the same review,
  and matching digital and paper statements share one bill. Conflicts name
  the field to check and explain whether the ledger changed.
- Update the Home Assistant integration alongside the app for the new routes.

# 0.1.36

- Join an explicitly selected pair of successive electricity meters into one
  service history. A full sync fills missing intervals without duplicating
  previously imported readings or account bills.
- Close verified sign-in repairs after one backfill. Report missing readings
  separately instead of repeatedly asking for another sign-in.

# 0.1.35

- Put reported balances and upcoming collections before historical trends, keep
  unknown balances explicit, and give the bill and usage totals less visual
  weight.

# 0.1.34

- Show why utility connection actions are unavailable and what to enter or
  select to enable them.

# 0.1.33

- Use the shared tab resize handling so the selected utility stays visible after
  rotating the screen.

# 0.1.32

- Show connection warnings beside the affected account and keep pickup
  exceptions on their rows. On phones, summarize the filters until they are
  needed.

# 0.1.31

- Use shared status colors for bills and connections, with provider metadata in
  a neutral badge.

# 0.1.18

Reconnect utility accounts from native Home Assistant Repairs when MFA expires.
Open the existing sign-in, verify recovery, and backfill its account history.
Report expired authentication correctly and keep empty meter windows as gaps.
Use the patched URL parser for RUSTSEC-2026-0592.

# 0.1.15

Finish initialization after a successful manual full-history sync, including
partial coverage. Refresh saved connection status when opening Settings, keep
Check status available, and keep the dialog header and actions visible.

# 0.1.14

Keep the collection calendar available when a provider explicitly reports no
collection support. Preserve errors for missing, stale or incomplete coverage.

# 0.1.13

Keep sync controls and progress in each live connection's Settings dialog.
Remove individual imported bills with origin and revision checks, durable
replay exclusions, and optional retirement of unused services. Preserve
surviving records and shared source documents.
Keep version Repairs actionable when the first data refresh fails, using the
shared HA App Kit 0.1.6 startup check.

# 0.1.12

Use canonical utility companies and typed service categories throughout the app.
Remove custom connection, account, and service names and the rename endpoint.
Keep account IDs, invoices, original documents, amounts, and import history intact.

# 0.1.11

Keep active sync progress visible on every page, including after closing setup
or reloading. Keep other accounts’ warnings and leave completed job details in
Settings.

# 0.1.10

Read Bayou interval windows in the UTC format its API accepts. Keep manual
imports separate from API accounts, group manual vendors, and show source and
service tags. Put coverage in collapsed Diagnostics, name stale accounts,
and keep bill totals, due dates, and quantities visible on mobile. Update the
shared Home Assistant repair flow and its retry messages.
Project reported water intervals and recover eligible legacy rows on replay.
Keep estimates and overlapping windows out of usage.

# 0.1.9

Show billed water use and propane deliveries in Usage, with billing periods
and original source documents. Show the import state for saved documents.

# 0.1.8

Allow the owner to remove an import-only account and its exclusive source
documents without changing provider-linked accounts.
Group imported billing accounts by utility provider in the dashboard.
Allow the owner to rename a linked utility's display label.

# 0.1.7

Read available history when an account connects, then recheck seven days once
a day. Show a Repair after 40 days without new provider data. Match Settings
and Marketplace icons to the sidebar, and read SCE intervals with Bayou's
meter ID format.

# 0.1.6

Import typed billing records with their source documents. View itemized
charges, rates, and linked payments on each bill, plus monthly costs,
billed water, and propane deliveries in the overview.

# 0.1.5

Open Bayou sign-in in one click and explain why Bayou saves the utility login.
Keep manual sync progress visible after reload. The editable dates default
to the last three calendar months.

# 0.1.4

Repair app and integration version mismatches from Home Assistant Repairs.
Open Bayou's hosted sign-in links and distinguish link problems from a rejected
key or an outage.

# 0.1.3

Connect utility accounts through Bayou's hosted login and retain connections
across restarts. Scope usage to the selected meters and keep account-wide bills
clearly labeled. Show Trash collections only for providers that support it.

Use the shared App Kit select styling and track its releases with Dependabot.

# 0.1.0

Native WM and Bayou reporting adapters, shared local read model, dashboard,
CLI, collection calendar, Energy statistics, and guarded read-only Assist tools.
