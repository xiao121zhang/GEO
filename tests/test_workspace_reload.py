import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.requests import Request

import config
from app.api.auth import api_bootstrap
from app.core import storage


class WorkspaceReloadTest(unittest.IsolatedAsyncioTestCase):
    async def test_bootstrap_only_returns_current_users_task_and_last_generation(self):
        with tempfile.TemporaryDirectory() as tmp, patch.multiple(
            config, LINGHU_STORE='sqlite', DB_PATH=Path(tmp) / 'geo.db', DATA_DIR=Path(tmp)
        ):
            for owner, task, batch in [('alice', 'one', 'old'), ('alice', 'one', 'new'),
                                       ('alice', 'two', 'other'), ('bob', 'one', 'private')]:
                storage.sync_task_questions(owner, task, {'task_name': batch}, [{'text': batch}])
                storage.save_generated_scripts(
                    user_id=owner, task_id=task, request_id=batch, duration='60秒', rule_files=[],
                    extra_rules=[], reference_filename=None, requirements='',
                    scripts=[{'text': batch + '1'}, {'text': batch + '2'}],
                )
            request = Request({'type': 'http', 'headers': [(b'x-task-id', b'one')]})
            user = {'id': 1, 'username': 'alice', 'role': 'admin'}
            data = json.loads((await api_bootstrap(request, user)).body)
            self.assertEqual(data.get('question_task', {}).get('name'), 'new')
            self.assertEqual([w['text'] for w in data['question_task']['words']], ['new'])
            self.assertEqual([s['text'] for s in data['scripts']], ['new1', 'new2'])
            storage.sync_task_questions('alice', 'one', {}, [])
            data = json.loads((await api_bootstrap(request, user)).body)
            self.assertIsNone(data['question_task'])
