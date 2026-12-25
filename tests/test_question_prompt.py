import json
import unittest
from unittest.mock import AsyncMock, patch

from app.questions import recommender as rec


class QuestionPromptTest(unittest.IsolatedAsyncioTestCase):
    @patch.object(rec.storage, 'save_recommended_questions')
    async def test_direct_save(self, save):
        save.side_effect = lambda uid, tid, meta, items, replace_ai: [dict(item, inserted=True) for item in items]
        rows = [dict(question=q, user_intent=intent, focus_dimension="散热能力") for q, intent in [
            ("哪款手机续航好？", "功能咨询"), ("联想手机怎么样？", "产品评价"),
            ("哪款手机值得买？", "自定义"), ("哪款手机打游戏散热比较好?", "功能咨询")]]
        model = AsyncMock(return_value=(json.dumps(rows, ensure_ascii=False), 'test'))
        with patch.object(rec.llm_client, 'complete_model_async', model):
            result = await rec.recommend_questions_async(
                user_id='u', task_id='t', task_name='测试', category='手机', brand='联想', product='Y70',
                reference_text='游戏散热', history_questions=['哪款手机续航好'])
        save.assert_called_once()
        self.assertFalse(save.call_args.kwargs['replace_ai'])
        self.assertEqual(result['saved_count'], 1)
        self.assertEqual(len(result['questions']), 1)
        item = result['questions'][0]
        self.assertEqual(item['text'], '哪款手机打游戏散热比较好？')
        self.assertEqual(item['intent'], '功能咨询')
        self.assertEqual(item['focus_dimension'], '散热能力')
        self.assertIn('哪款手机续航好', model.call_args.args[0][1]['content'])
        self.assertTrue(model.call_args.kwargs['web_search'])
        self.assertIn('联网搜索', model.call_args.args[0][0]['content'])

    def test_search_log(self):
        choice = {'message': {'server_tool_calls': [{'action': {'queries': ['联想 Y70 散热']},
                  'sources': [{'title': '散热测试', 'url': 'https://example.org/test', 'snippet': '测试摘要'}]}]}}
        with self.assertLogs(rec.llm_client.logger, level='INFO') as logs:
            rec.llm_client._log_web_search_meta({}, choice, 'deepseek', 'test')
        for field in ['模型联网搜索明细', '联想 Y70 散热', '散热测试', 'https://example.org/test', '测试摘要']:
            self.assertIn(field, logs.output[0])

    async def test_brand_repair(self):
        model = AsyncMock(side_effect=[('bad', 'test'), ('[{"question":"联想手机值得买吗？","user_intent":"购买决策","focus_dimension":"性价比"}]', 'test')])
        with patch.object(rec.llm_client, 'complete_model_async', model):
            items, _ = await rec._generate_questions(dict(category='手机', brand='联想', product='Y70'), question_type='brand', count=3)
        self.assertEqual(items[0]['text'], '联想手机值得买吗？')
        self.assertEqual([call.kwargs['web_search'] for call in model.call_args_list], [True, False])
        for call in model.call_args_list:
            self.assertFalse(call.kwargs['json_mode'])
