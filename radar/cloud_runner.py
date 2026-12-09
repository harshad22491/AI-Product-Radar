"""Subscription research/review on Actions; existing Google gateway owns sending."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from radar.domain import stable_item_id, validate_bundle

ROOT = Path(__file__).resolve().parents[1]
IST = timezone(timedelta(hours=5, minutes=30))
# Opus 5.5 researches only when Fable is out of usage or too slow.
RESEARCH_MODELS = ('claude-fable-5-1', 'claude-opus-5-5')
REVIEW_MODEL = 'claude-opus-5'
MODEL_TIMEOUT = {'research': 900, 'review': 900}
# Stop starting attempts in time to write the status file before the job limit.
RUN_BUDGET_SECONDS = 200 * 60
MIN_ITEMS = 7
# Research may add spares so review can remove a weak item without losing the edition.
MAX_ITEMS = 9
# About 75,000 tokens of history however long the newsletter has run.
HISTORY_BUDGET_CHARS = 300_000
MAX_PROMPT_CHARS = 1_200_000
# The provider's wording has changed before; match the idea, not one sentence.
USAGE_LIMIT = re.compile(
    r"out of usage credits|usage limit|hit your [\w .'-]{0,40}limit|switch to another model",
    re.IGNORECASE)


class OutOfCredits(RuntimeError):
    pass


class ModelTimeout(RuntimeError):
    pass


def encode(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8')


def validate_gateway(value):
    result = subprocess.run(['node', str(ROOT / 'scripts/validate-cloud-bundle.cjs')],
                            input=encode(value), capture_output=True, timeout=30, check=False)
    if result.returncode:
        raise ValueError('Google gateway validation: ' + result.stdout.decode('utf-8')[:2000])


def approved(bundle, raw, records):
    digest = hashlib.sha256(raw).hexdigest()
    return any(
        value.get('kind') == 'validation'
        and value.get('candidate_run_id') == bundle['run_id']
        and value.get('candidate_sha256') == digest
        and value.get('verdict') == 'approved'
        and value.get('validator') == 'opus'
        and value.get('model_id') == 'claude-opus-5'
        and bundle.get('producer') != 'opus'
        for value in records
    )


def fit_evidence_label(item, limit=300):
    # A long evidence note is cosmetic; trim it instead of discarding a whole research attempt.
    label = item.get('evidence_label')
    if isinstance(label, str) and len(label.strip()) > limit:
        item['evidence_label'] = label.strip()[:limit - 1].rsplit(' ', 1)[0].rstrip(' ,;:') + '…'


def validate_repository_scope(items, excluded):
    for item in items:
        repository = item.get('repository', '').strip().rstrip('/').split('/')[-1].casefold()
        if repository in excluded:
            raise ValueError('Candidate contains an excluded repository: ' + item['repository'])


def history_for_prompt(items, budget=HISTORY_BUDGET_CHARS):
    """Past work the researcher must not repeat, newest first, within a fixed size.

    The full Item records once went into every prompt and outgrew the model's
    input limit. Repeats are still refused by item ID after research, so the
    prompt only needs enough to steer the model away from them.
    """
    ordered = sorted(items, key=lambda item: str(item.get('first_delivered_edition_date') or ''), reverse=True)
    recent, older_titles, omitted, used = [], [], 0, 0
    for item in ordered:
        entry = {'item_id': item.get('item_id'), 'title': item.get('title'),
                 'source_url': item.get('source_url'), 'repository': item.get('repository'),
                 'delivered': item.get('first_delivered_edition_date') or None}
        size = len(json.dumps(entry, ensure_ascii=False))
        title_size = len(json.dumps(entry['title'], ensure_ascii=False)) + 2
        if not older_titles and used + size <= budget * 2 // 3:
            recent.append(entry)
            used += size
        elif used + title_size <= budget:
            older_titles.append(entry['title'])
            used += title_size
        else:
            omitted += 1
    return {'recent': recent, 'older_titles': older_titles, 'older_items_omitted': omitted}


def apply_review(bundle, review):
    """Return the bundle the reviewer approved, without the items it removed."""
    reasons = [str(reason) for reason in review.get('reasons') or []]
    rejected = {}
    for entry in review.get('rejected_items') or []:
        if isinstance(entry, dict):
            rejected[str(entry.get('item_id'))] = str(entry.get('reason') or 'rejected by review')
        else:
            rejected[str(entry)] = 'rejected by review'
    item_reasons = [f'{item_id}: {reason}' for item_id, reason in rejected.items()]
    if review.get('verdict') != 'approved':
        raise RuntimeError('Independent review rejected candidate: ' + str(reasons + item_reasons))
    if not rejected:
        return bundle, 0
    known = {item['item_id'] for item in bundle['items']}
    if not set(rejected) <= known:
        raise RuntimeError('Independent review rejected candidate: review named items that are not in it: '
                           + str(sorted(set(rejected) - known)))
    kept = [item for item in bundle['items'] if item['item_id'] not in rejected]
    try:
        if len(kept) < MIN_ITEMS:
            raise ValueError(f'only {len(kept)} of {len(bundle["items"])} items passed review')
        trimmed = validate_bundle(dict(bundle, items=kept))
        validate_gateway(trimmed)
    except ValueError as error:
        raise RuntimeError(f'Independent review rejected candidate: {error}: ' + str(item_reasons)) from None
    return trimmed, len(rejected)


def run_channel(channel, drive, model, *, now=None, correction=''):
    now = now or datetime.now(timezone.utc)
    day = now.astimezone(IST).date().isoformat()
    snapshot, preferences, files = drive.state()
    # An undeployed gateway rejects fields it does not know; it says what it accepts.
    month_precision = 'published_precision' in getattr(drive, 'capabilities', ())
    repository_policy = json.loads((ROOT / 'config/repositories.json').read_text(encoding='utf-8'))
    excluded_repositories = {
        name.strip().rstrip('/').split('/')[-1].casefold()
        for name in repository_policy['excluded_repositories'] + preferences.get('suppressed_repositories', [])
    }
    delivered = {i['item_id'] for i in snapshot['items'] if i.get('first_delivered_edition_date')}
    sent_today = {i['item_id']: i.get('run_id') for i in snapshot['items']
                  if i.get('first_delivered_edition_date') == day}
    records = []
    candidates = []
    for _, raw in files:
        try:
            value = json.loads(raw)
        except (ValueError, UnicodeError):
            continue
        if not isinstance(value, dict):
            continue
        records.append(value)
        if value.get('kind') == 'digest':
            candidates.append((value, raw))
    for bundle in snapshot.get('digests', []):
        if (bundle.get('newsletter', 'product') == channel and bundle.get('edition_date') == day
                and bundle.get('items')
                and all(sent_today.get(i['item_id']) == bundle['run_id'] for i in bundle['items'])):
            return {'newsletter': channel, 'status': 'sent'}
    for bundle, raw in candidates:
        if bundle.get('newsletter', 'product') != channel or bundle.get('edition_date') != day:
            continue
        try:
            validate_repository_scope(bundle.get('items', []), excluded_repositories)
            validate_bundle(bundle)
            validate_gateway(bundle)
        except ValueError:
            continue
        if not any(i['item_id'] in delivered for i in bundle['items']) and approved(bundle, raw, records):
            return {'newsletter': channel, 'status': 'ready', 'run_id': bundle['run_id']}

    brief = (ROOT / 'docs/PORTFOLIO-OVERVIEW.md').read_text(encoding='utf-8')
    contract = (ROOT / 'prompts/actions-research.md').read_text(encoding='utf-8')
    sources = json.loads((ROOT / 'config/sources.json').read_text(encoding='utf-8'))
    editorial = {'repository_policy': repository_policy, 'source_catalog': sources,
                 'suppressed_repositories': sorted(excluded_repositories)}
    if channel == 'academic':
        editorial['academic_policy'] = json.loads((ROOT / 'config/academic.json').read_text(encoding='utf-8'))
    contract += '\nMONTH_PRECISION: ' + ('enabled' if month_precision else 'disabled')
    contract += '\nEDITORIAL CONFIGURATION:\n' + json.dumps(editorial)
    # delivered_item_ids repeats the history below, one entry per past item.
    context = {'edition_date': day, 'newsletter': channel,
               'preferences': {key: value for key, value in preferences.items() if key != 'delivered_item_ids'},
               'previous_items': history_for_prompt(snapshot['items'])}
    if correction:
        context['previous_attempt_failure'] = correction
    # Also avoid papers queued by the other channel in this same run.
    queued = [i for b, raw in candidates if b.get('edition_date') == day
              and b.get('newsletter', 'product') != channel and approved(b, raw, records)
              for i in b.get('items', [])]
    context['queued_items'] = [{'item_id': i.get('item_id'), 'title': i.get('title'),
                                'source_url': i.get('source_url')} for i in queued]
    prompt = contract + '\n' + brief + '\nINPUT:\n' + json.dumps(context)
    if len(prompt) > MAX_PROMPT_CHARS:
        raise ValueError(f'Research prompt is {len(prompt)} characters; the limit is {MAX_PROMPT_CHARS}')
    research, actual_model = model('research', prompt)
    if actual_model not in RESEARCH_MODELS:
        raise ValueError('Unexpected research model: ' + actual_model)
    items = research.get('items')
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise ValueError(f'Research must return a list of at most {MAX_ITEMS} items')
    bundle = {'schema_version': 1, 'kind': 'digest', 'newsletter': channel,
              'run_id': f'{channel}-fable-{day}-{uuid4().hex[:12]}', 'edition_date': day,
              'generated_at': now.isoformat(), 'producer': 'fable', 'model_id': actual_model,
              'items': items}
    validate_repository_scope(bundle['items'], excluded_repositories)
    for item in bundle['items']:
        item['item_id'] = stable_item_id(item['source_url'])
        fit_evidence_label(item)
        if 'published_precision' in item and not month_precision:
            raise ValueError('published_precision is not accepted by the deployed gateway yet; '
                             'use only sources whose primary page shows a full date')
    bundle = validate_bundle(bundle)
    validate_gateway(bundle)
    excluded = delivered | {i['item_id'] for i in queued}
    if any(i['item_id'] in excluded for i in bundle['items']):
        raise ValueError('Candidate contains an already delivered or queued item')
    review_prompt = (ROOT / 'prompts/actions-review.md').read_text(encoding='utf-8')
    review, reviewer_model = model('review', review_prompt + '\n' + contract + '\n' + brief
                                   + '\nCANDIDATE:\n' + encode(bundle).decode('utf-8'))
    if reviewer_model != REVIEW_MODEL:
        raise ValueError('Unexpected reviewer model: ' + reviewer_model)
    # The attestation below covers the exact bytes that remain after review.
    bundle, dropped = apply_review(bundle, review)
    raw = encode(bundle)
    attestation = {'schema_version': 1, 'kind': 'validation',
                   'run_id': 'validation-opus-' + bundle['run_id'],
                   'candidate_run_id': bundle['run_id'],
                   'candidate_sha256': hashlib.sha256(raw).hexdigest(),
                   'validator': 'opus', 'model_id': reviewer_model, 'verdict': 'approved',
                   'checked_at': datetime.now(timezone.utc).isoformat()}
    validate_gateway(attestation)
    candidate_id = drive.upload(bundle['run_id'] + '.json', raw)
    approval_id = drive.upload(attestation['run_id'] + '.json', encode(attestation))
    return {'newsletter': channel, 'status': 'approved', 'run_id': bundle['run_id'],
            'items': len(bundle['items']), 'items_removed_by_review': dropped,
            'candidate_file_id': candidate_id, 'approval_file_id': approval_id}


def parse_model_json(text):
    """Accept prose/code fences around one object; reject ambiguous answers."""
    decoder = json.JSONDecoder()
    objects = []
    cursor = 0
    while cursor < len(text):
        start = text.find('{', cursor)
        if start < 0:
            break
        try:
            value, end = decoder.raw_decode(text[start:])
        except ValueError:
            cursor = start + 1
            continue
        if isinstance(value, dict):
            objects.append(value)
        cursor = start + end
    if len(objects) != 1:
        raise ValueError('Model response must contain exactly one JSON object')
    return objects[0]


def cli_detail(result):
    """Short failure reason; the JSON envelope on stdout carries the provider message."""
    try:
        envelope = json.loads(result.stdout)
        detail = envelope.get('result') or envelope.get('subtype') or ''
    except (ValueError, TypeError, AttributeError):
        detail = ''
    return ' '.join(str(detail or result.stderr or result.stdout or 'no output').split())[:1000]


class ModelRouter:
    """Chooses the model for each call and remembers, for one run, which research
    models ran out of usage or timed out, so later attempts do not repeat the wait."""

    def __init__(self):
        self.skipped = {}

    def __call__(self, role, prompt):
        models = RESEARCH_MODELS if role == 'research' else (REVIEW_MODEL,)
        usable = [model for model in models if model not in self.skipped] or [models[-1]]
        for model in usable:
            try:
                return run_cli(role, model, prompt)
            except (OutOfCredits, ModelTimeout) as error:
                if len(models) > 1:
                    self.skipped[model] = type(error).__name__
                if model == usable[-1]:
                    raise
                why = 'is out of usage credits' if isinstance(error, OutOfCredits) else 'timed out'
                print(f'{model} {why}; falling back', flush=True)


def call_model(role, prompt):
    return ModelRouter()(role, prompt)


def run_cli(role, model, prompt):
    print(f'Starting {role} with {model}', flush=True)
    env = dict(os.environ)
    # The research process gets subscription auth, never Drive or GitHub credentials.
    for key in list(env):
        if key.startswith(('GOOGLE_', 'RADAR_', 'GH_', 'GITHUB_', 'ANTHROPIC_')):
            env.pop(key)
    limit = MODEL_TIMEOUT[role]
    with tempfile.TemporaryDirectory(prefix='radar-model-') as temp:
        Path(temp, 'mcp.json').write_text('{"mcpServers":{}}', encoding='utf-8')
        try:
            result = subprocess.run(
                ['claude', '-p', '--model', model, '--output-format', 'json', '--max-turns', '45',
                 '--tools', 'WebSearch,WebFetch', '--allowedTools', 'WebSearch,WebFetch',
                 '--strict-mcp-config', '--mcp-config', str(Path(temp, 'mcp.json')),
                 '--setting-sources', '', '--no-session-persistence'],
                input=prompt, capture_output=True, text=True, encoding='utf-8',
                timeout=limit, cwd=temp, env=env, check=False)
        except subprocess.TimeoutExpired:
            raise ModelTimeout(f'{role} with {model} did not finish within {limit} seconds') from None
    detail = cli_detail(result) if result.returncode else ''
    if USAGE_LIMIT.search(detail):
        raise OutOfCredits(f'{role} CLI failed (exit {result.returncode}): {detail}')
    if result.returncode:
        raise RuntimeError(f'{role} CLI failed (exit {result.returncode}): {detail}')
    envelope = json.loads(result.stdout)
    if envelope.get('is_error'):
        detail = cli_detail(result)
        if USAGE_LIMIT.search(detail):
            raise OutOfCredits(f'{role} returned a provider error: {detail}')
        raise RuntimeError(f'{role} returned a provider error: {detail}')
    if envelope.get('permission_denials'):
        raise RuntimeError(f'{role} could not access required research tools')
    usage = envelope.get('modelUsage', {})
    if model not in usage:
        raise ValueError(f'{role} did not report expected model {model}')
    value = envelope.get('structured_output')
    if not isinstance(value, dict):
        value = parse_model_json(envelope.get('result', ''))
    print(f'Completed {role} with {model}', flush=True)
    return value, model


def run_all(drive, model, *, clock=time.monotonic):
    """Up to three attempts per channel; one channel failing does not stop the other."""
    from radar.drive_exchange import StaleState
    started = clock()
    outcomes = []
    for channel in ('product', 'academic'):
        correction = ''
        for attempt in range(3):
            if clock() - started > RUN_BUDGET_SECONDS - sum(MODEL_TIMEOUT.values()):
                correction = correction or 'run time budget exhausted before an attempt could start'
                outcomes.append({'newsletter': channel, 'status': 'failed', 'reason': correction[:500]})
                break
            try:
                print(f'{channel} attempt {attempt + 1}: starting', flush=True)
                result = run_channel(channel, drive, model, correction=correction)
                outcomes.append(result)
                print(json.dumps(result), flush=True)
                break
            except Exception as error:
                correction = str(error)[:12000]
                print(f'{channel} attempt {attempt + 1}: {type(error).__name__}: {error}', flush=True)
                # Neither clears within seconds, so a repeat only burns the run's time.
                final = attempt == 2 or isinstance(error, (OutOfCredits, StaleState))
                if final:
                    outcomes.append({'newsletter': channel, 'status': 'failed', 'reason': correction[:500]})
                    break
    return outcomes


def main():
    from radar.drive_exchange import DriveExchange
    parser = argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true', help='Read state and validate credentials only')
    args = parser.parse_args()
    drive = DriveExchange.from_env()
    if args.check:
        snapshot, _, files = drive.state()
        print(json.dumps({'status': 'connected', 'items': len(snapshot['items']), 'files': len(files),
                          'gateway_capabilities': sorted(drive.capabilities)}))
        return 0
    outcomes = run_all(drive, ModelRouter())
    target = ROOT / 'out/cloud-run-status.json'
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(encode({'checked_at': datetime.now(timezone.utc).isoformat(), 'newsletters': outcomes}))
    return int(any(r['status'] == 'failed' for r in outcomes))


if __name__ == '__main__':
    raise SystemExit(main())
