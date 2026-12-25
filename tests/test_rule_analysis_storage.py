from contextlib import nullcontext
import json
import sqlite3
from unittest.mock import Mock

import pytest

import config
from app.core import storage
from app.core.storage import connection as db, rule_analysis as ra
from app.rule_analysis.schemas import RULE_SCORING_VERSION as VERSION

SCOPE = dict(user_id='u', task_id='t')
SOURCE = dict(**SCOPE, source_mode='mock')


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    monkeypatch.setattr(config, 'LINGHU_STORE', 'sqlite')
    monkeypatch.setattr(storage, '_connect', lambda: nullcontext(conn))
    monkeypatch.setattr(storage, '_INITIALIZED_TARGETS', set())
    monkeypatch.setattr(db, '_ensure_default_admin_sqlite', lambda conn: None)
    yield
    conn.close()


def create():
    row, _ = ra.create_rule_analysis_run(**SOURCE, request_key=None, request_hash='h', input_snapshot={})
    return row['run_id']


def finish(run_id, **kwargs):
    return ra.finalize_run(run_id, status='completed', result={'groups': []}, total_associations=1,
                           total_videos=1, parsed_videos=1, failed_videos=0, missing_media_count=0, **kwargs)


def test_legacy_init_twice():
    run = create()
    snapshot = json.dumps({'groups': [{'common_rules': [{}], 'dynamic_rules': [{}]}],
                           'videos': [{'status': 'incomplete'}]})
    with db._open_conn() as conn:
        conn.execute("UPDATE geo_rule_analysis_runs SET status='completed', updated_at='2020-01-01 01:02:03', result_json=?", (snapshot,))
        for index in conn.execute('PRAGMA index_list(geo_rule_analysis_runs)').fetchall():
            if index['name'].startswith('idx_geo_ra_latest'):
                conn.execute('DROP INDEX ' + index['name'])
        for col in conn.execute('PRAGMA table_info(geo_rule_analysis_runs)').fetchall():
            if col['name'] in ('incomplete_videos', 'usable_rule_count', 'scoring_version'):
                conn.execute('ALTER TABLE geo_rule_analysis_runs DROP COLUMN ' + col['name'])
    for _ in range(2):
        db.init_db(force=True)
        row = ra.get_rule_analysis_run(run, **SCOPE)
        assert row['updated_at'] == '2020-01-01 01:02:03'
        assert row['result_json'] == snapshot
        assert (row['usable_rule_count'], row['incomplete_videos']) == (2, 1)
        assert row['scoring_version'] != VERSION
        assert ra.get_latest_rule_analysis_run(**SOURCE) is None


def test_latest_and_history():
    run = create()
    assert finish(run, usable_rule_count=2)
    db._execute("UPDATE geo_rule_analysis_runs SET created_at='2000-01-01', updated_at='2021-01-01'")
    earlier = create()
    assert finish(earlier, usable_rule_count=1)
    db._execute("UPDATE geo_rule_analysis_runs SET updated_at='2020-01-01' WHERE run_id=?", (earlier,))
    for version in [VERSION - 1] * 21 + [VERSION + 1]:
        assert finish(create(), scoring_version=version, usable_rule_count=1)
    assert finish(create(), usable_rule_count=1, incomplete_videos=1)
    assert finish(create())
    latest = ra.get_latest_rule_analysis_run(**SOURCE)
    assert latest['run_id'] == run and latest['result'] == {'groups': []}
    assert ra.get_latest_rule_analysis_run(**SCOPE, source_mode='other') is None
    rows, _ = ra.list_rule_analysis_runs(**SOURCE, limit=100)
    assert rows[-1]['scoring_version'] == VERSION
    assert rows[-1]['usable_rule_count'] == 2 and rows[-1]['incomplete_videos'] == 0


def test_progress_and_recovery():
    stale = create()
    db._execute("UPDATE geo_rule_analysis_runs SET heartbeat_at='2000-01-01'")
    run = create()
    assert ra.reconcile_stale_runs() == 1
    assert not ra.claim_pending_run(stale) and not finish(stale)
    assert ra.claim_pending_run(run) and ra.touch_run_heartbeat(run)
    assert ra.update_run_progress(run, status='summarizing', incomplete_videos=2)
    ra.update_run_progress(run, status='analyzing', incomplete_videos=1)
    assert ra.get_rule_analysis_run(run, **SCOPE)['status'] == 'summarizing'
    assert finish(run)
    assert not ra.touch_run_heartbeat(run) and not ra.update_run_progress(run) and not finish(run)
    assert ra.get_rule_analysis_run(run, **SCOPE)['incomplete_videos'] == 2


def test_mysql_migration_sql():
    cur = Mock()
    cur.fetchone.return_value = None
    cur.fetchall.return_value = [{'run_id': 'old', 'result_json': json.dumps({
        'groups': [{'dynamic_rules': [{}]}], 'counts': {'incomplete_videos': 3}, 'scoring_version': 1,
    })}]
    db._migrate_rule_analysis_runs_mysql(cur)
    sql, params = cur.execute.call_args.args
    assert 'updated_at = updated_at' in sql and '?' not in sql
    assert params[:4] == (1, 3, 1, 'old')


def test_mysql_unchanged(monkeypatch):
    run = create()
    assert ra.claim_pending_run(run)
    monkeypatch.setattr(ra, '_use_mysql', lambda: True)
    monkeypatch.setattr(ra, '_execute', Mock(return_value=(0, 0)))
    assert ra.touch_run_heartbeat(run) and ra.update_run_progress(run, status='collecting')
    assert not ra.touch_run_heartbeat('missing')


def test_profile_upsert():
    key = dict(**SCOPE, video_sha256='abc', profile_version='v2')
    def save(status):
        return ra.save_video_feature_profile(**key, schema_version=1, prompt_version=1,
                                             features={'state': status}, evidence_summary={}, status=status)
    original = save('failed')
    for state in ('completed', 'incomplete', 'failed'):
        assert save(state) == original
    assert ra.get_reusable_video_profile(**key)['features'] == {'state': 'completed'}
