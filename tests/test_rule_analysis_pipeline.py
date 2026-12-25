import asyncio
from unittest.mock import AsyncMock, Mock

from pathlib import Path

from app.rule_analysis import pipeline as p
from app.rule_analysis.schemas import CollectedVideoSample, RULE_SCORING_VERSION


def test_provider_and_partial_run(monkeypatch):
    provider = Mock()
    provider.collect_samples = AsyncMock(return_value=[
        CollectedVideoSample('test', 'generic', 'free', 'v', 'demo', 'sample')
    ])
    provider.resolve_media.return_value = Path(__file__)
    monkeypatch.setattr(p, 'get_collector_provider', lambda _: provider)
    monkeypatch.setattr(p, 'create_rule_analysis_run', Mock(return_value=({'run_id':'r'}, True)))
    monkeypatch.setattr(p, 'claim_pending_run', Mock(return_value=True))
    for name in ('save_collected_videos', 'update_run_progress', 'update_collected_video_result', 'finalize_run', 'touch_run_heartbeat'):
        monkeypatch.setattr(p, name, Mock(return_value=True))
    monkeypatch.setattr(p, 'analyze_single_video_async', AsyncMock(return_value={
        'profile_id': 'vp', 'profile_version': 'v', 'status': 'incomplete',
        'features': {'facts': {'incomplete_reasons': ['missing audio']}}, 'evidence_summary': {},
    }))
    questions = [{'text':'test','type':'generic','intent':'free'}]
    asyncio.run(p.submit_rule_analysis_run_async(user_id='u', task_id='t', body={'source_mode':'crawler','questions':questions}, launch_background=False))
    provider.ensure_configured.assert_called_once()
    provider.collect_samples.assert_not_awaited()
    result = asyncio.run(p.execute_rule_analysis_run_async(run_id='r',user_id='u',task_id='t',source_mode='crawler',questions=p.normalize_questions_input(questions)))
    provider.collect_samples.assert_awaited_once()
    assert result['status'] == 'partial'
    assert result['counts']['incomplete_videos'] == 1
    assert result['counts']['parsed_videos'] == 0
    assert p.finalize_run.call_args.kwargs['scoring_version'] == RULE_SCORING_VERSION
    p.update_run_progress.return_value = False
    p.analyze_single_video_async.reset_mock()
    assert asyncio.run(p.execute_rule_analysis_run_async(run_id='r',user_id='u',task_id='t',source_mode='crawler',questions=p.normalize_questions_input(questions))) is None
    p.analyze_single_video_async.assert_not_awaited()


def test_heartbeat_recovers(monkeypatch):
    monkeypatch.setattr(p, 'HEARTBEAT_INTERVAL_SEC', 0.001)
    touch = Mock(side_effect=[RuntimeError('temporary'), True, False])
    monkeypatch.setattr(p, 'touch_run_heartbeat', touch)
    async def run():
        stopped = asyncio.Event()
        await asyncio.wait_for(p._heartbeat_loop('run', stopped), 2)
        assert stopped.is_set() and touch.call_count == 3
    asyncio.run(run())
