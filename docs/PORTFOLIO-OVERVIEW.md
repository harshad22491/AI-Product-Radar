# Work the newsletters should support

Both AI Product Radar and AI Research Radar support the current owned GitHub
portfolio. On 2026-10-22, authenticated GitHub enumeration returned 17 repositories.
The owner explicitly excluded GHADC / ghadc-trade-licensing-portal, leaving the
16 eligible repositories below. config/repositories.json records this scope.
The generic label portfolio means shared work; it is not another repository.

## Coverage and evidence

Names and membership were verified on 2026-10-22. Existing profiles retain their
prior sanitized review findings. Newly added profiles use README documentation
read on that date, except where explicitly marked otherwise. Five profiles that
had no stated facts were filled in from their READMEs on 2026-12-09 and are
marked with that date. This is a coverage and documentation refresh, not a new
full source-code review or an implementation test. The Evidence/status column
is the only statement of what a repository does. Do not infer existing features
from research directions.

| Repository | Evidence/status | Useful research directions |
|---|---|---|
| AI-Product-Radar | Current README and hosted runner inspected | Source discovery, grounded summaries, deduplication, evidence verification, reader feedback |
| bank-statement-consolidation | Current README: local statement checking and workbook reports | Statement extraction, reconciliation, source-row traceability, exception review, reliable local Excel integration |
| bank-statement-agent-reports | GitHub metadata reports size zero; no implementation reviewed | Proposed report-quality checks and issue triage; verify purpose before specific integration claims |
| Branding-Report-Automation | README read 2026-12-09: turns a monthly sales-register export into a new block of a monthly report workbook, filling lookup-derived columns through a deterministic pipeline that either produces a reconciled file or refuses and says why | Table processing, explainable matching, monthly report quality |
| bulk-deals-mailer | Current README: scheduled exchange-data collection and spreadsheet mailer | Reliable data intake, schema drift, missing-data checks, spreadsheet output and scheduler observability |
| burgundy-tally-automation | Prior sanitized review; current membership verified; old digest label Burgundy-Tally-Automation; no README on 2026-12-09, so no implemented feature is stated here | Invoice extraction, draft vouchers, approval and duplicate detection |
| Daily-News-Brief | README read 2026-12-09: daily email newsletter generated from news headlines by a scheduled GitHub Actions job; stories are deduplicated across sources; in-email 1–5 ratings adjust keyword, source and topic weights; a weekly review proposes logged, reversible prompt changes | Source quality, deduplication, useful recommendations and feedback |
| Daily-Position-Automation | README read 2026-12-09: turns a broker contract-note PDF and a ledger export into a daily position sheet; it cross-checks three sources, reports where they disagree and reports a missing figure as absent, not as zero | Document extraction, reconciliation review, understandable exception reports |
| ERP-Agent-Factory | Current README explicitly says planning and feasibility only | Proposed ERP screen assistants, workflow capture, human approval, recovery, agent evaluation |
| forty-degrees | README read 2026-12-09: personal coffee recommender; a scheduled cloud task picks one coffee and two alternates from a catalog using a taste profile and rating history and emails it with one-tap rating links; a Streamlit app holds the taste quiz, current pick, ratings and history | Personalization, rating interactions, small Streamlit products |
| herdr-agentpanel | Current README: Windows workspace dashboard for coding agents | Agent status visibility, quota/cost monitoring, coordination and understandable operator controls |
| Investment-Dashboard | Current README: Streamlit dashboard with configurable rules and alerts | Data freshness, reproducible calculations, understandable dashboards and alert validation |
| skills-introduction-to-github | Current README: GitHub learning exercise | Relevant GitHub workflow and developer-learning tools; no assumed production application |
| Software_Factory | GitHub metadata reports size zero; no implementation reviewed | Proposed software workflow and evaluation approaches; verify purpose before specific integration claims |
| tally-voucher-agent | GLOSSARY.md describes a document-to-voucher design; implementation not verified | Proposed document classification, balanced voucher drafts, accountant approval, reusable reviewed decisions |
| TCPL-Data-Entry | README read 2026-12-09: desktop wizard that converts old-format costing workbooks into standardized upload files using data-driven label-matching rules, with a review step for the matches and tools that check rule coverage and accuracy | Spreadsheet schema detection, validation, faster operator forms |

## Recurring needs

- Turn messy documents and spreadsheets into structured outputs with arithmetic
  checks, traceable source rows and understandable exceptions.
- Keep operators in control of draft vouchers, workbook changes and ERP actions.
- Make scheduled collection, reporting and delivery observable and recoverable.
- Improve useful discovery, personalization and simple rating controls.
- Evaluate agent reliability, coordination, cost and local Windows workflows.

## Editorial rules

Exclude GHADC and its portal from recommendations in both newsletters, including
when historical editions mention it. Past editions are historical records.
Use all eligible repositories for relevance, without requiring an item for every
repository in each seven-item edition. The newest repositories deserve attention
when a source solves a documented need.

Use sanitized summaries only: no private code excerpts, client records, account
details, positions, invoices, workbooks or credentials in research queries.
Every suggested application remains a proposal to test with synthetic or approved
data. Clearly distinguish planning projects and unreviewed repositories from
implemented software. Prefer concrete user benefits, five adoption steps and
primary-source evidence; preserve original dates and publication requirements.
