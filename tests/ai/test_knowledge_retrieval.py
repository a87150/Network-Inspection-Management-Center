"""AI 知识库与检索的回归测试。

对应 docs/functional-review-2.32.md 的 6、7、12、14。
"""
import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings

from ai_assistant.client import AiNotConfigured
from ai_assistant.models import KnowledgeDoc
from tests.ai.test_assistant import KEYWORD_CONFIG

User = get_user_model()

CONFIGURED = {
    "BASE_URL": "https://ai.invalid/v1", "API_KEY": "k", "CHAT_MODEL": "m",
    "EMBED_MODEL": "e", "EMBED_DIMS": 1536, "TIMEOUT": 5,
    "MAX_HISTORY": 10, "SUMMARY_TRIGGER": 20, "RETRIEVAL_TOP_K": 5,
    "RETRIEVAL_MAX_DISTANCE": 0.55, "KEYWORD_MAX_DISTANCE": 0.75,
    "MAX_QUESTION_LEN": 2000, "MAX_ANSWER_LEN": 4000,
}


@override_settings(AI_CONFIG=CONFIGURED)
class KnowledgeDeleteTests(TestCase):
    """6：删除接口要读 JSON body，非法 id 不能变成 500。"""

    def setUp(self):
        self.admin = User.objects.create_user(
            "kb-admin", password="x", is_staff=True, is_superuser=True,
        )
        self.client = Client(SERVER_NAME="127.0.0.1")
        self.client.force_login(self.admin)

    def _post(self, body):
        return self.client.post(
            "/api/ai/knowledge/delete/",
            data=json.dumps(body),
            content_type="application/json",
        )

    def test_json_body_deletes_the_row(self):
        doc = KnowledgeDoc.objects.create(title="要删的", content="内容")

        response = self._post({"id": doc.id.hex})

        self.assertEqual(response.status_code, 200)
        self.assertFalse(KnowledgeDoc.objects.filter(pk=doc.pk).exists())

    def test_bad_id_is_a_404_not_a_crash(self):
        for body in ({"id": ""}, {"id": "00000000000000000000000000000000"}):
            with self.subTest(body=body):
                response = self._post(body)

                self.assertEqual(response.status_code, 404)
                self.assertIn("error", json.loads(response.content))


class VectorFallbackTests(TestCase):
    """14：没配 AI 服务要上抛，其他故障才降级。"""

    def test_missing_configuration_propagates(self):
        from ai_assistant.retrieval import _safe_vector_search

        with (
            patch("ai_assistant.retrieval.search", side_effect=AiNotConfigured),
            self.assertRaises(AiNotConfigured),
        ):
            _safe_vector_search("问题", 5, 1.0)

    def test_other_failures_degrade_to_empty(self):
        from ai_assistant.retrieval import _safe_vector_search

        with patch("ai_assistant.retrieval.search", side_effect=RuntimeError("boom")):
            self.assertEqual(_safe_vector_search("问题", 5, 1.0), [])


@override_settings(AI_CONFIG=KEYWORD_CONFIG)
class KeywordSearchBoundsTests(TestCase):
    """P2-05：关键词路只取有界的候选，并按命中词数排序。"""

    def test_keyword_ranks_by_hit_count_within_the_candidate_limit(self):
        from ai_assistant.retrieval import search_keyword

        exact = KnowledgeDoc.objects.create(
            title='交换机端口 CRC 错误排查',
            content='先看光模块，再看端口计数。',
        )
        partial = KnowledgeDoc.objects.create(
            title='交换机端口说明',
            content='与校验无关的说明。',
        )
        KnowledgeDoc.objects.bulk_create([
            KnowledgeDoc(title=f'无关条目{index}', content='巡检模板继承规则。')
            for index in range(30)
        ])

        hits = search_keyword('端口 CRC 错误', top_k=3)

        self.assertTrue(hits)
        self.assertLessEqual(len(hits), 3)
        # 两词都命中的条目排在只中一词的前面。
        self.assertEqual(hits[0]['title'], exact.title)
        self.assertEqual(hits[0]['distance'], 0.0)
        self.assertEqual(hits[-1]['title'], partial.title)
