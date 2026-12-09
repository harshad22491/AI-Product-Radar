# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A private pipeline that researches, reviews and emails two daily newsletters to one owner: **AI Product Radar** (`product` channel) and **AI Research Radar** (`academic` channel, peer-reviewed papers only). The owner rates items by email reply or in an Obsidian vault, and the ratings feed later research. `CONTEXT.md` is the domain glossary (Finding, Item, Digest, Run bundle, Rating event); use its terms.

## Commands

Python 3.11+ standard library only: no `pip install`, no build step, no linter. Node is needed for the Apps Script tests (CI uses Node 22). Run everything from the repository root: the Node suites read `google/Code.js` by relative path, and `test_parity.cjs` shells out to `python` (not `python3`).

```text
python -m unittest discover -s tests -q
node google/test_gateway.cjs
node google/test_gmail_transport.cjs
node google/test_activation.cjs
node google/test_parity.cjs
```

Run one test module or test by name:

```text
python -m unittest discover -s tests -p test_cloud_runner.py -k test_model_json
```

Use the `discover -s tests` form. `python -m unittest tests.test_cloud_runner` fails, because that module imports `test_domain` as a top-level name.

Local entry points:

- `python -m radar validate|render|init-vault|review-plan|apply-review|rating` — offline bundle and review tooling (`radar/__main__.py`). `examples/*.json` are valid bundles to try it on.
- `python -m radar.sync --exchange <dir> --vault <dir>` — Obsidian sync; `scripts/*.ps1` wrap it for the owner's Windows PC.
- `python -m radar.cloud_runner [--check]` — the hosted daily job. It needs `GOOGLE_DRIVE_OAUTH`, `RADAR_FOLDERS` and the `claude` CLI. Without `--check` it runs real research and uploads to the live Drive inbox, so run it locally only when asked.
- `gh workflow run daily.yml --repo harshad22491/AI-Product-Radar -f check=true` — read-only hosted check of credentials and state.

## Architecture

One edition passes through four stages, each in a different runtime:

1. **Trigger.** `.github/workflows/daily.yml` runs `radar.cloud_runner`. The primary trigger is a dispatch from the separate Daily-News-Brief repository's externally scheduled workflow; the cron entries here are backups. Workflow concurrency serializes runs.
2. **Research and review** (`radar/cloud_runner.py`, on the Actions host). For each channel, up to three attempts:
   - Read Google's state mirror through `radar/drive_exchange.py`. The mirror must be under 20 minutes old; a stale one is waited for (up to 15 minutes) before the channel fails. Skip the channel if today's edition is already sent or an approved candidate is waiting.
   - Run `claude -p` for research with only WebSearch and WebFetch, in a temp directory, with every `GOOGLE_`, `RADAR_`, `GH_`, `GITHUB_` and `ANTHROPIC_` variable stripped from its environment. The prompt is `prompts/actions-research.md` + `docs/PORTFOLIO-OVERVIEW.md` + `config/sources.json`, `config/repositories.json` (and `config/academic.json` for that channel) + preferences + a compact, size-capped history of past items (`history_for_prompt`). Never put full past Items in the prompt: that is what once pushed it past the model's input limit.
   - Research returns seven to nine items (two are spares). Assign item IDs, validate the bundle in Python (`radar/domain.py`) and again with the real gateway validator (`scripts/validate-cloud-bundle.cjs` loads `google/Code.js` in a Node `vm`).
   - Run a second `claude -p` as independent reviewer (`prompts/actions-review.md`). The reviewer may list `rejected_items`; `apply_review` removes them and needs seven left. Then write an attestation holding the SHA-256 of the exact remaining bundle bytes, and upload both files to the Drive inbox with byte-for-byte readback.
   - A failed attempt's error text is passed to the next attempt as `previous_attempt_failure`. One channel failing does not stop the other. Out-of-usage and stale-mirror failures are not retried, and no attempt starts after the run's time budget.
3. **Delivery and ratings** (`google/Code.js`, Google Apps Script). This code does not run from Git; it is deployed separately. `dispatchRadar` runs every five minutes: it ingests the inbox, re-validates, picks one approved candidate, sends at or after 17:00 Asia/Kolkata, and exports `snapshot.json`, `preferences.json` and the `actions-state.json` mirror that stage 2 reads. `processGmailReplies` runs every fifteen minutes and parses `RATE RAD-<id> <1-5> REV=<n> <reason>` replies. The Google Sheet is the canonical index and Apps Script is its only writer.
   - A tick must finish well inside five minutes, or the next one fails to get the script lock and the mirror goes stale. So a tick opens only accepted files changed in the last three days, and rewrites `snapshot.json` and `preferences.json` only when `exportFingerprint` changes; otherwise it only refreshes the mirror's `checked_at`. Anything new that the export depends on must be added to that fingerprint.
4. **Obsidian** (`radar/sync.py`, owner's PC). Exports ratings edited in the vault first, then imports snapshots, preserving each note's user-notes section.

### Rules that span files

- **Validation exists twice.** `radar/domain.py` (`validate_bundle`, `canonical_url`, `stable_item_id`) and `google/Code.js` (`validateBundle`, `canonicalUrl`, `stableItemId`) must agree; `google/test_parity.cjs` checks them against each other. Change both together. The excluded-repository list is also duplicated: `config/repositories.json` and `RADAR_EXCLUDED_REPOSITORIES` in `Code.js`.
- **Item identity.** `item_id` is `RAD-` plus the first 12 hex digits of the SHA-256 of the canonical source URL. Deduplication across editions and channels depends on it.
- **Approval binds to bytes.** An attestation approves one exact serialization. Re-encoding or editing a bundle after the attestation is written invalidates the approval. Items the reviewer rejected are removed before the hash is taken, never after. A producer can never approve its own bundle.
- **Model IDs are enforced in code.** `RESEARCH_MODELS` and `REVIEW_MODEL` in `cloud_runner.py`, the literal check in `approved()`, and `VALIDATOR_MODELS` in `Code.js` all name specific models. Research falls back to the second model when the first reports a usage limit or times out, and skips that model for the rest of the run. The usage-limit message is recognised by its wording (`USAGE_LIMIT`), which is why `daily.yml` pins the CLI version; re-check the pattern when bumping it. The reviewer has no fallback. Changing a model means changing all of these and their tests.
- **The gateway says what it accepts.** The mirror lists `capabilities` (`GATEWAY_CAPABILITIES` in `Code.js`). The runner uses a bundle feature only if the deployed gateway advertises it, so pushing to `main` before deploying `Code.js` is safe. A new bundle field needs: both validators, a capability name, and a runner check like the one for `published_precision`.
- **Edition rules.** At least seven items; at least one `user_facing_ai: true` item with an `application_example`; exactly five `guidance` strings (Where, Try, Benefit, Effort, Check); sources at most six calendar months old, academic at most two calendar years; the academic channel also requires a `publication` object on a non-preprint host. A source that shows only a month and year carries `published_precision: "month"` with `published_at` on the first of that month, and readers see no day. A short day is not delivered; nothing is padded.
- **Ratings are append-only events** carrying a `base_revision`. A stale revision is a conflict, never an overwrite. The reducer exists in both `radar/learning.py` and `Code.js`.
- **Delivery claims come before sending.** A claim row is flushed to the Sheet first; an unknown send outcome stays blocked for manual reconciliation. Do not delete a claim to force a resend.
- **Authentication is subscription-only** (`CLAUDE_CODE_OAUTH_TOKEN`). Do not add an Anthropic API key path or third-party Python dependencies.

### Deploying gateway changes

Editing `google/Code.js` changes nothing live. Deploy with `clasp` (see `google/README.md`) or the manual `publish-gateway.yml` workflow, which replaces only `Code.js`, requires the SHA-256 of the current live source, and runs only on `main`. Both touch a live service that emails the owner, so do them only when asked.

## Reading the docs

The docs are layered history, and older layers contradict the current design:

- `docs/ACTIONS-MIGRATION.md` (19 September 2026) describes the live system and supersedes the "no GitHub Actions" rule in `docs/BUILD-CONTRACT.md` and `docs/wayfinder/map.md`. `BUILD-CONTRACT.md` is still the reference for the bundle, rating and snapshot schemas.
- `config/models.json`, `config/topics.json` and `prompts/{fable,opus,sol,astra,validator,opus-validator,academic,github-review}.md` belong to the earlier scheduled-routine design, which is paused. No code reads them. The live path uses only `prompts/actions-research.md` and `prompts/actions-review.md`.
- `radar/selection.py` and `radar/learning.py` are tested pure functions that the hosted runner does not call. The ten-day GitHub review (`radar/github_review.py`, `review-plan` / `apply-review`) works locally but has no active schedule.
- `docs/VERIFICATION.md` and `docs/CLOUD-SETUP.md` record the superseded Drive-connector attempt.

## Privacy boundary

`docs/PORTFOLIO-OVERVIEW.md` is sent to the research and review models verbatim, so keep it sanitized: no client records, credentials or private source. Deployment identifiers live in git-ignored files (`deployment.local.json`, `.clasp.json`, `credentials*.json`, `state/`, `exchange/`, `vault/`, `out/`) and in GitHub secrets; keep them out of source, prompts, logs and artifacts.
