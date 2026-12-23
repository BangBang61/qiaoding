"""长章节提示词只走向量检索，避免 BM25 关键词检索拖慢数分钟。"""
import os
import unittest
from unittest.mock import patch

from app.generation.weknora_client import _agent_chat_body


class WeKnoraQueryGuardTest(unittest.TestCase):
    def test_short_query_keeps_hybrid_search(self):
        body = _agent_chat_body('短查询', 'agent-1')
        self.assertNotIn('disable_keywords_match', body)

    def test_long_query_disables_keywords(self):
        with patch.dict(os.environ, {'WEKNORA_LONG_QUERY_CHARS': '10'}):
            body = _agent_chat_body('12345678901', 'agent-1')
        self.assertTrue(body['disable_keywords_match'])

    def test_zero_limit_disables_guard(self):
        with patch.dict(os.environ, {'WEKNORA_LONG_QUERY_CHARS': '0'}):
            body = _agent_chat_body('x' * 100000, 'agent-1')
        self.assertNotIn('disable_keywords_match', body)

    def test_knowledge_base_ids_are_preserved(self):
        body = _agent_chat_body('短查询', 'agent-1', ['kb-1'])
        self.assertEqual(body['knowledge_base_ids'], ['kb-1'])
        self.assertEqual(body['agent_id'], 'agent-1')

    def test_empty_knowledge_base_ids_skip_agent_internal_retrieval(self):
        body = _agent_chat_body('长提示词', 'agent-1', [])
        self.assertNotIn('knowledge_base_ids', body)


if __name__ == '__main__':
    unittest.main()
