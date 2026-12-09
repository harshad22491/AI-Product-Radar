import copy
import hashlib
import json
import subprocess
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import mock

from radar.cloud_runner import (ModelRouter, OutOfCredits, apply_review, call_model, history_for_prompt,
                                parse_model_json, run_all, run_channel)
from test_domain import make_bundle, make_item


class MemoryDrive:
    def __init__(self, snapshot=None):
        self.snapshot = snapshot or {'items': [], 'digests': []}
        self.files = []
        self.preferences = {}
        self.capabilities = frozenset()

    def state(self):
        return self.snapshot, self.preferences, list(self.files)

    def upload(self, name, raw):
        self.files.append((name, raw))
        return name


class CloudRunnerTests(unittest.TestCase):
    now = datetime(2026, 9, 1, 6, tzinfo=timezone.utc)

    def model(self, role, prompt):
        if role == 'research':
            return {'items': copy.deepcopy(make_bundle()['items'])}, 'claude-fable-5-1'
        return {'verdict': 'approved', 'reasons': []}, 'claude-opus-5'


    def test_both_channels_receive_sources_and_current_coverage(self):
        for channel in ('product', 'academic'):
            with self.subTest(channel=channel):
                def inspect(role, prompt):
                    for url in ('https://huggingface.co/papers', 'https://huggingface.co/',
                                'https://www.kdnuggets.com/', 'https://www.freecodecamp.org/news/'):
                        self.assertIn(url, prompt)
                    self.assertIn('bank-statement-consolidation', prompt)
                    self.assertIn('TCPL-Data-Entry', prompt)
                    self.assertIn('"removed_repositories"', prompt)
                    value, model = self.model(role, prompt)
                    if role == 'research' and channel == 'academic':
                        for item in value['items']:
                            item['source_type'] = 'academic'
                            item['publication'] = {'status': 'published', 'venue': 'Example conference',
                                                   'publication_url': item['source_url']}
                    return value, model
                self.assertEqual(run_channel(channel, MemoryDrive(), inspect, now=self.now)['status'], 'approved')

    def test_excluded_portal_cannot_reach_either_delivery_inbox(self):
        for channel in ('product', 'academic'):
            for repository in ('GHADC', 'ghadc-trade-licensing-portal',
                               'harshad22491/ghadc-trade-licensing-portal'):
                with self.subTest(channel=channel, repository=repository):
                    drive = MemoryDrive()
                    def excluded(role, prompt):
                        self.assertEqual(role, 'research', 'Excluded work must fail before review')
                        value, model = self.model(role, prompt)
                        value['items'][0]['repository'] = repository
                        return value, model
                    with self.assertRaisesRegex(ValueError, 'excluded repository'):
                        run_channel(channel, drive, excluded, now=self.now)
                    self.assertEqual(drive.files, [])

    def test_cached_excluded_candidate_is_not_reused(self):
        drive = MemoryDrive()
        run_channel('product', drive, self.model, now=self.now)
        candidate = json.loads(drive.files[0][1])
        candidate['items'][0]['repository'] = 'GHADC'
        raw = json.dumps(candidate).encode()
        approval = json.loads(drive.files[1][1])
        approval['candidate_sha256'] = hashlib.sha256(raw).hexdigest()
        drive.files = [(drive.files[0][0], raw), (drive.files[1][0], json.dumps(approval).encode())]
        self.assertEqual(run_channel('product', drive, self.model, now=self.now)['status'], 'approved')

    def test_model_json_tolerates_preamble_and_markdown_without_changing_payload(self):
        self.assertEqual(parse_model_json('Here is the verified result:\n```json\n{"items": []}\n```'), {'items': []})
        self.assertEqual(parse_model_json('{"verdict":"approved","reasons":[]}\nReview complete.'),
                         {'verdict': 'approved', 'reasons': []})

    def test_ambiguous_multiple_model_objects_are_rejected(self):
        with self.assertRaises(ValueError):
            parse_model_json('{"verdict":"rejected"}\n{"verdict":"approved"}')

    def test_research_receives_previous_review_failure_for_correction(self):
        def corrected(role, prompt):
            if role == 'research':
                self.assertIn('Unsupported cell-editing claim', prompt)
            return self.model(role, prompt)
        result = run_channel('product', MemoryDrive(), corrected, now=self.now,
                             correction='Unsupported cell-editing claim')
        self.assertEqual(result['status'], 'approved')

    def test_approved_bytes_are_uploaded_once_and_backup_skips_them(self):
        drive = MemoryDrive()
        result = run_channel('product', drive, self.model, now=self.now)
        self.assertEqual(result['status'], 'approved')
        candidate = drive.files[0][1]
        attestation = json.loads(drive.files[1][1])
        self.assertEqual(attestation['candidate_sha256'], hashlib.sha256(candidate).hexdigest())
        self.assertEqual(run_channel('product', drive, lambda *_: self.fail('duplicate research'), now=self.now)['status'], 'ready')
        self.assertEqual(len(drive.files), 2)

    def test_rejected_research_never_reaches_delivery_inbox(self):
        drive = MemoryDrive()
        def rejected(role, prompt):
            if role == 'review':
                return {'verdict': 'rejected', 'reasons': ['Unverified date']}, 'claude-opus-5'
            return self.model(role, prompt)
        with self.assertRaisesRegex(RuntimeError, 'Unverified date'):
            run_channel('product', drive, rejected, now=self.now)
        self.assertEqual(drive.files, [])

    def test_delivered_channel_does_not_spend_model_calls(self):
        bundle = make_bundle()
        drive = MemoryDrive({'items': [dict(i, first_delivered_edition_date='2026-09-01', run_id=bundle['run_id']) for i in bundle['items']], 'digests': [bundle]})
        self.assertEqual(run_channel('product', drive, lambda *_: self.fail('already sent'), now=self.now)['status'], 'sent')

    def test_changed_or_unapproved_candidate_does_not_skip_research(self):
        drive = MemoryDrive()
        run_channel('product', drive, self.model, now=self.now)
        drive.files[0] = (drive.files[0][0], drive.files[0][1] + b' ')
        result = run_channel('product', drive, self.model, now=self.now)
        self.assertEqual(result['status'], 'approved')

    def test_existing_delivered_item_is_rejected(self):
        item = make_bundle()['items'][0]
        drive = MemoryDrive({'items': [dict(item, first_delivered_edition_date='2026-08-31')], 'digests': []})
        with self.assertRaisesRegex(ValueError, 'already delivered'):
            run_channel('product', drive, self.model, now=self.now)
        self.assertEqual(drive.files, [])

    def test_accepted_repeat_from_prior_day_is_not_reported_as_sent_today(self):
        bundle = make_bundle()
        drive = MemoryDrive({'items': [dict(i, first_delivered_edition_date='2026-08-31') for i in bundle['items']],
                             'digests': [bundle]})
        with self.assertRaisesRegex(ValueError, 'already delivered'):
            run_channel('product', drive, self.model, now=self.now)

    def test_wrong_reviewer_model_cannot_create_approval(self):
        def wrong_model(role, prompt):
            value, model = self.model(role, prompt)
            return value, 'claude-fable-5-1'
        with self.assertRaisesRegex(ValueError, 'reviewer model'):
            run_channel('product', MemoryDrive(), wrong_model, now=self.now)

    def test_gateway_rejected_shape_is_caught_before_upload(self):
        drive = MemoryDrive()
        def too_long(role, prompt):
            value, model = self.model(role, prompt)
            if role == 'research':
                value['items'][0]['title'] = 'x' * 301
            return value, model
        with self.assertRaisesRegex(ValueError, 'gateway'):
            run_channel('product', drive, too_long, now=self.now)
        self.assertEqual(drive.files, [])

    def test_product_approval_does_not_skip_academic_research(self):
        drive = MemoryDrive()
        run_channel('product', drive, self.model, now=self.now)
        def academic(role, prompt):
            result, model = self.model(role, prompt)
            if role == 'research':
                for index, item in enumerate(result['items']):
                    item['source_url'] = f'https://proceedings.example/paper-{index}'
                    item['source_type'] = 'academic'
                    item['publication'] = {'status': 'published', 'venue': 'Example conference',
                                           'publication_url': item['source_url']}
            return result, model
        self.assertEqual(run_channel('academic', drive, academic, now=self.now)['status'], 'approved')
        self.assertEqual(json.loads(drive.files[2][1])['newsletter'], 'academic')
        self.assertEqual(len(drive.files), 4)

    def test_long_evidence_label_is_trimmed_instead_of_failing_the_attempt(self):
        drive = MemoryDrive()
        def verbose(role, prompt):
            value, model = self.model(role, prompt)
            if role == 'research':
                value['items'][3]['evidence_label'] = 'Release notes and changelog entry ' * 20
            return value, model
        self.assertEqual(run_channel('product', drive, verbose, now=self.now)['status'], 'approved')
        label = json.loads(drive.files[0][1])['items'][3]['evidence_label']
        self.assertLessEqual(len(label), 300)
        self.assertTrue(label.startswith('Release notes and changelog entry'))

    def test_failed_cli_reports_provider_message(self):
        envelope = json.dumps({'type': 'result', 'is_error': True, 'result': 'Usage limit reached'})
        failed = SimpleNamespace(returncode=1, stdout=envelope, stderr='')
        with mock.patch('radar.cloud_runner.subprocess.run', return_value=failed):
            with self.assertRaisesRegex(RuntimeError, r'research CLI failed \(exit 1\): Usage limit reached'):
                call_model('research', 'prompt')

    def test_research_falls_back_to_opus_when_fable_is_out_of_credits(self):
        out = SimpleNamespace(returncode=1, stderr='', stdout=json.dumps(
            {'is_error': True, 'result': "You're out of usage credits. Switch to another model to continue."}))
        ok = SimpleNamespace(returncode=0, stderr='', stdout=json.dumps(
            {'modelUsage': {'claude-opus-5-5': {}}, 'structured_output': {'items': []}}))
        with mock.patch('radar.cloud_runner.subprocess.run', side_effect=[out, ok]) as run:
            self.assertEqual(call_model('research', 'prompt'), ({'items': []}, 'claude-opus-5-5'))
        self.assertIn('claude-opus-5-5', run.call_args_list[1].args[0])
        drive = MemoryDrive()
        def fallback(role, prompt):
            value, model = self.model(role, prompt)
            return value, 'claude-opus-5-5' if role == 'research' else model
        self.assertEqual(run_channel('product', drive, fallback, now=self.now)['status'], 'approved')
        self.assertEqual(json.loads(drive.files[0][1])['model_id'], 'claude-opus-5-5')

    def test_history_for_research_is_compact_newest_first_and_bounded(self):
        items = [dict(make_item(n), first_delivered_edition_date=f'2026-08-{n % 28 + 1:02d}') for n in range(400)]
        history = history_for_prompt(items, budget=6_000)
        self.assertLess(len(json.dumps(history)), 8_000)
        self.assertNotIn(items[0]['summary'], json.dumps(history))
        self.assertEqual(history['recent'][0]['delivered'], '2026-08-28')
        self.assertGreater(len(history['older_titles']), 0)
        self.assertGreater(history['older_items_omitted'], 0)
        self.assertEqual(len(history['recent']) + len(history['older_titles']) + history['older_items_omitted'], 400)

    def test_research_prompt_names_past_items_without_their_full_text(self):
        past = [dict(make_item(n + 100), first_delivered_edition_date='2026-08-31',
                     summary=f'Distinct past summary {n}') for n in range(3)]
        drive = MemoryDrive({'items': past, 'digests': []})
        drive.preferences = {'delivered_item_ids': [item['item_id'] for item in past], 'ratings': {}}
        def inspect(role, prompt):
            if role == 'research':
                self.assertIn('Signal 101', prompt)
                self.assertIn(past[1]['source_url'], prompt)
                self.assertNotIn('Distinct past summary', prompt)
                self.assertNotIn('delivered_item_ids', prompt)
            return self.model(role, prompt)
        self.assertEqual(run_channel('product', drive, inspect, now=self.now)['status'], 'approved')

    def test_new_usage_limit_wording_still_falls_back_to_opus(self):
        out = SimpleNamespace(returncode=1, stderr='', stdout=json.dumps({'is_error': True, 'result':
            "You've hit your Fable limit · resets Nov 30, 10pm (UTC). Switch to another model to continue."}))
        ok = SimpleNamespace(returncode=0, stderr='', stdout=json.dumps(
            {'modelUsage': {'claude-opus-5-5': {}}, 'structured_output': {'items': []}}))
        with mock.patch('radar.cloud_runner.subprocess.run', side_effect=[out, ok]):
            self.assertEqual(call_model('research', 'prompt'), ({'items': []}, 'claude-opus-5-5'))

    def test_timed_out_research_model_is_skipped_for_the_rest_of_the_run(self):
        ok = SimpleNamespace(returncode=0, stderr='', stdout=json.dumps(
            {'modelUsage': {'claude-opus-5-5': {}}, 'structured_output': {'items': []}}))
        slow = subprocess.TimeoutExpired(cmd='claude', timeout=900)
        router = ModelRouter()
        with mock.patch('radar.cloud_runner.subprocess.run', side_effect=[slow, ok, ok]) as run:
            self.assertEqual(router('research', 'prompt')[1], 'claude-opus-5-5')
            self.assertEqual(router('research', 'prompt')[1], 'claude-opus-5-5')
        self.assertEqual(run.call_count, 3)
        self.assertIn('claude-opus-5-5', run.call_args_list[2].args[0])

    def nine_items(self, review):
        def model(role, prompt):
            if role == 'research':
                return {'items': [make_item(n) for n in range(9)]}, 'claude-fable-5-1'
            return review, 'claude-opus-5'
        return model

    def test_review_can_remove_a_spare_item_and_approve_the_rest(self):
        drive = MemoryDrive()
        flagged = make_item(8)['item_id']
        review = {'verdict': 'approved', 'reasons': [],
                  'rejected_items': [{'item_id': flagged, 'reason': 'Unsupported claim'}]}
        result = run_channel('product', drive, self.nine_items(review), now=self.now)
        self.assertEqual((result['status'], result['items'], result['items_removed_by_review']), ('approved', 8, 1))
        candidate = drive.files[0][1]
        self.assertNotIn(flagged, [item['item_id'] for item in json.loads(candidate)['items']])
        self.assertEqual(json.loads(drive.files[1][1])['candidate_sha256'], hashlib.sha256(candidate).hexdigest())

    def test_review_removing_too_many_items_fails_the_attempt_with_its_reasons(self):
        drive = MemoryDrive()
        review = {'verdict': 'approved', 'reasons': [], 'rejected_items': [
            {'item_id': make_item(n)['item_id'], 'reason': f'Invented feature {n}'} for n in (6, 7, 8)]}
        with self.assertRaisesRegex(RuntimeError, r'only 6 of 9 items passed review.*Invented feature 7'):
            run_channel('product', drive, self.nine_items(review), now=self.now)
        self.assertEqual(drive.files, [])

    def test_review_cannot_remove_the_only_user_facing_product(self):
        drive = MemoryDrive()
        review = {'verdict': 'approved', 'reasons': [],
                  'rejected_items': [{'item_id': make_item(0)['item_id'], 'reason': 'Not a shipped product'}]}
        with self.assertRaisesRegex(RuntimeError, 'user-facing AI product.*Not a shipped product'):
            run_channel('product', drive, self.nine_items(review), now=self.now)
        self.assertEqual(drive.files, [])

    def test_review_naming_an_unknown_item_is_a_rejection(self):
        review = {'verdict': 'approved', 'reasons': [], 'rejected_items': ['RAD-000000000000']}
        with self.assertRaisesRegex(RuntimeError, 'not in it'):
            apply_review(make_bundle(), review)

    def test_month_precision_waits_until_the_gateway_accepts_it(self):
        def monthly(role, prompt):
            value, model = self.model(role, prompt)
            if role == 'research':
                value['items'][2]['published_precision'] = 'month'
            return value, model
        drive = MemoryDrive()
        with self.assertRaisesRegex(ValueError, 'published_precision is not accepted'):
            run_channel('product', drive, monthly, now=self.now)
        self.assertEqual(drive.files, [])
        drive.capabilities = {'published_precision'}
        def enabled(role, prompt):
            self.assertIn('MONTH_PRECISION: enabled', prompt)
            return monthly(role, prompt)
        self.assertEqual(run_channel('product', drive, enabled, now=self.now)['status'], 'approved')
        self.assertEqual(json.loads(drive.files[0][1])['items'][2]['published_precision'], 'month')

    def test_run_does_not_repeat_attempts_that_cannot_recover(self):
        calls = []
        def exhausted(role, prompt):
            calls.append(role)
            raise OutOfCredits('no usage left on any research model')
        outcomes = run_all(MemoryDrive(), exhausted)
        self.assertEqual([(o['newsletter'], o['status']) for o in outcomes],
                         [('product', 'failed'), ('academic', 'failed')])
        self.assertEqual(calls, ['research', 'research'])
        self.assertIn('no usage left', outcomes[0]['reason'])

    def test_run_stops_starting_attempts_when_its_time_is_nearly_gone(self):
        calls = []
        def failing(role, prompt):
            calls.append(role)
            raise RuntimeError('Independent review rejected candidate')
        ticks = iter([0, 0, 10 ** 6])
        outcomes = run_all(MemoryDrive(), failing, clock=lambda: next(ticks, 10 ** 6))
        self.assertEqual(len(calls), 1)
        self.assertEqual([o['status'] for o in outcomes], ['failed', 'failed'])

    def test_reviewer_out_of_credits_does_not_fall_back(self):
        out = SimpleNamespace(returncode=1, stderr='', stdout=json.dumps(
            {'is_error': True, 'result': "You're out of usage credits."}))
        with mock.patch('radar.cloud_runner.subprocess.run', return_value=out) as run:
            with self.assertRaisesRegex(RuntimeError, 'out of usage credits'):
                call_model('review', 'prompt')
        self.assertEqual(run.call_count, 1)
