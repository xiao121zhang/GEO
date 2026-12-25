import asyncio
import unittest
from pathlib import Path
from unittest.mock import patch

from app.rule_analysis import video_analyzer as va


class EvidenceTests(unittest.TestCase):
    def test_raw_timeline_and_prompt_are_separate(self):
        row = dict(channel='description', source='vlm', start=0.123, end=1.987,
                   text='场景' * 400, timePrecision='window', boundaryConfidence='low')
        index = va._build_evidence_index([row, dict(row, start=2, end=3), {'text': '  '}])
        self.assertEqual([e['evidence_id'] for e in index], ['E001', 'E002'])
        first = index[0]
        self.assertEqual((first['start_sec'], first['end_sec']), (0.123, 1.987))
        self.assertEqual((first['raw_source'], first['source']), ('vlm', 'visual:description'))
        self.assertEqual(first['boundaryConfidence'], 'low')
        self.assertEqual(first['time_precision'], 'window')
        selected, _ = va.select_evidence_for_prompt(index, duration_sec=3)
        self.assertLessEqual(len(selected[0]['text']), 300)
        self.assertEqual(first['text'], row['text'])
        self.assertIn('precision=window', va._format_indexed_evidence(selected))

    def test_audio_metadata(self):
        from app.diagnosis.video.timeline import build_evidence_timeline
        audio = {'segments': [dict(text='测试', start=0.1, end=2.345, source='local', time_precision='word')]}
        timeline = build_evidence_timeline([], audio, 3, 5, 1)
        ev, = va._build_evidence_index(timeline['timeline'])
        self.assertEqual((ev['source'], ev['raw_source'], ev['time_precision']), ('asr', 'local', 'word'))

    def test_budget_and_pins(self):
        index = va._build_evidence_index([dict(channel='asr', start=i, end=i+1, text=str(i)) for i in range(100)])
        selected, meta = va.select_evidence_for_prompt(index, duration_sec=100, max_items=3, pinned_ids={'E050'})
        self.assertEqual([e['evidence_id'] for e in selected], ['E001', 'E050', 'E100'])
        self.assertEqual(sum(r['omitted_count'] for r in meta['omitted_intervals']), 97)
        with self.assertRaises(va.RuleAnalysisError) as error:
            va.select_evidence_for_prompt(index, duration_sec=100, max_items=1, pinned_ids={'E002', 'E003'})
        self.assertEqual(error.exception.code, 'evidence_budget_exceeded')

    def test_body_summary_needs_support(self):
        data = dict.fromkeys(va.REQUIRED_FEATURE_KEYS)
        data.update(core_claims=[], proof_and_credibility={}, dynamic_features=[], content_type='科普')
        def issues():
            return va._validate_single_video_features(data, {'E001'})
        self.assertTrue(issues())
        body = data['body_structure'] = {'summary': '演示', 'segments': []}
        self.assertTrue(issues())
        body['segments'].append({'stage': '实测', 'summary': '演示', 'evidence_ids': ['E001']})
        self.assertEqual(issues(), [])
        self.assertEqual(va.collect_referenced_evidence_ids(data), {'E001'})
        body['evidence_ids'] = ['E999']
        self.assertTrue(issues())
        body.update(segments=[], evidence_ids=['E001'])
        self.assertEqual(issues(), [])


class SingleflightTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_task_can_retry(self):
        kwargs = dict(video_path=Path(__file__), user_id='u', task_id='t', video_sha256='sha')
        with patch.object(va, '_PROFILE_INFLIGHT', {}), patch.object(
            va, 'compute_profile_version', return_value={'profile_version': 'test'}
        ), patch.object(va, '_analyze_single_video_core', side_effect=[RuntimeError('failed'), {'ok': True}]):
            with self.assertRaises(RuntimeError):
                await va.analyze_single_video_async(**kwargs)
            self.assertFalse(va._PROFILE_INFLIGHT)
            self.assertTrue((await va.analyze_single_video_async(**kwargs))['ok'])

    async def test_cancel_creator_does_not_cancel_waiters(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def core(**kwargs):
            entered.set()
            await release.wait()
            return {'features': {}, 'cache_hit': False}

        def start():
            return asyncio.create_task(va.analyze_single_video_async(
                video_path=Path(__file__), user_id='u', task_id='t', video_sha256='sha'))

        with patch.object(va, '_PROFILE_INFLIGHT', {}), patch.object(
            va, 'compute_profile_version', return_value={'profile_version': 'test'}
        ), patch.object(va, '_analyze_single_video_core', side_effect=core) as run:
            creator = start()
            await asyncio.wait_for(entered.wait(), 2)
            a, b = start(), start()
            creator.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await creator
            release.set()
            one, two = await asyncio.gather(a, b)
            run.assert_awaited_once()
            self.assertTrue(one['cache_hit'])
            self.assertIsNot(one['features'], two['features'])
            self.assertFalse(va._PROFILE_INFLIGHT)
