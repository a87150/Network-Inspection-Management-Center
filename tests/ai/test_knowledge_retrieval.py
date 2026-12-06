"""AI 知识库与检索的回归测试。

对应 docs/functional-review-2.32.md 的 6、7、12、14。
"""
import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext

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


class SplitChunksTests(TestCase):
    """7：超长段落切完要清空缓冲，否则同一段会入库两次。"""

    def test_a_paragraph_is_not_emitted_twice(self):
        from ai_assistant.views import split_chunks

        # 一段正常长度的段落，后面紧跟一段超长的（触发按行切的分支）。
        text = "第一段" * 4 + "\n\n" + ("超长段落的一行内容\n" * 40)
        chunks = split_chunks(text, limit=100)

        self.assertGreater(len(chunks), 1)
        first = "第一段" * 4
        hits = sum(chunk.count(first) for chunk in chunks)
        self.assertEqual(hits, 1, "同一段内容出现了 %d 次：%r" % (hits, chunks))


class ParseTableTests(TestCase):
    """12：表格导入要保留字段内的换行。"""

    def test_newline_inside_a_quoted_field_survives(self):
        from ai_assistant.views import _parse_table

        text = '标题,正文,分类\n"排查","第一步：登录取日志\n第二步：看端口","网络"\n'
        rows = _parse_table(text)

        self.assertEqual(len(rows), 1)
        self.assertIn("\n", rows[0]["content"])
        self.assertIn("第一步", rows[0]["content"])
        self.assertIn("第二步", rows[0]["content"])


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

    def test_empty_id_is_a_404_not_a_crash(self):
        response = self._post({"id": ""})

        self.assertEqual(response.status_code, 404)
        self.assertIn("error", json.loads(response.content))

    def test_unknown_id_is_a_404(self):
        response = self._post({"id": "00000000000000000000000000000000"})

        self.assertEqual(response.status_code, 404)


class ColumnDimsTests(TestCase):
    """向量维度以数据库列定义为准，不再信 settings 里那个可能过期的常量。"""

    def test_reads_the_real_column_definition(self):
        from ai_assistant.management.commands.build_knowledge import _column_dims

        # MariaDB 的迁移建的是 VECTOR(1536)，information_schema 报 "vector(1536)"；
        # PostgreSQL / SQLite 上没有这一列，维度只能是 None。判据是真实列，不是 vendor。
        with connection.cursor() as cursor:
            columns = {
                field.name
                for field in connection.introspection.get_table_description(
                    cursor, "ai_assistant_knowledgedoc")
            }
        if "embedding" in columns:
            self.assertEqual(_column_dims(), 1536)
        else:
            self.assertIsNone(_column_dims())

    def test_unknown_column_yields_none(self):
        from ai_assistant.management.commands import build_knowledge

        build_knowledge._column_dims.cache_clear()
        try:
            with patch.object(build_knowledge.connection, "cursor", side_effect=Exception("no schema")):
                self.assertIsNone(build_knowledge._column_dims())
        finally:
            build_knowledge._column_dims.cache_clear()


class VectorCapabilityTests(TestCase):
    """向量能力按 vendor + 实际列判断，缺列时退回关键词而不是抛 SQL 错。"""

    def test_probe_reflects_the_actual_column(self):
        from ai_assistant.models import vector_column_available

        with connection.cursor() as cursor:
            columns = {
                field.name
                for field in connection.introspection.get_table_description(
                    cursor, "ai_assistant_knowledgedoc")
            }
        self.assertEqual(vector_column_available(), "embedding" in columns)

    @override_settings(AI_CONFIG={**KEYWORD_CONFIG, "RAG_BACKEND": "vector"})
    def test_vector_backend_degrades_to_keyword_without_a_column(self):
        from ai_assistant.retrieval import retrieve

        KnowledgeDoc.objects.create(
            title="交换机端口 CRC 错误排查",
            content="先查光模块和跳线。",
        )
        with (
            patch("ai_assistant.retrieval.vector_column_available", return_value=False),
            patch("ai_assistant.retrieval.embed") as embed,
        ):
            hits = retrieve("端口 CRC 错误")

        embed.assert_not_called()
        self.assertTrue(hits)
        self.assertIn("端口", hits[0]["title"])

    def test_search_returns_empty_without_a_column(self):
        from ai_assistant.retrieval import search

        with (
            patch("ai_assistant.retrieval.vector_column_available", return_value=False),
            patch("ai_assistant.retrieval.embed") as embed,
        ):
            self.assertEqual(search("端口"), [])

        embed.assert_not_called()


class VectorFallbackTests(TestCase):
    """14：没配 AI 服务要上抛，其他故障才降级。"""

    def test_missing_configuration_propagates(self):
        from unittest.mock import patch

        from ai_assistant.client import AiNotConfigured
        from ai_assistant.retrieval import _safe_vector_search

        with (
            patch("ai_assistant.retrieval.search", side_effect=AiNotConfigured),
            self.assertRaises(AiNotConfigured),
        ):
            _safe_vector_search("问题", 5, 1.0)

    def test_other_failures_degrade_to_empty(self):
        from unittest.mock import patch

        from ai_assistant.retrieval import _safe_vector_search

        with patch("ai_assistant.retrieval.search", side_effect=RuntimeError("boom")):
            self.assertEqual(_safe_vector_search("问题", 5, 1.0), [])


@override_settings(AI_CONFIG=KEYWORD_CONFIG)
class KeywordSearchBoundsTests(TestCase):
    """P2-05：关键词路只取有界的候选，问题只分词一次。"""

    def test_keyword_sql_limits_candidates_and_ranks_by_hit_count(self):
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

        with CaptureQueriesContext(connection) as queries:
            hits = search_keyword('端口 CRC 错误', top_k=3)

        keyword_queries = [
            query for query in queries
            if 'ai_assistant_knowledgedoc' in query['sql'].lower()
        ]
        self.assertEqual(len(keyword_queries), 1)
        # 候选上限跟着 top_k 走，不再把全库文档和正文 fetchall 出来。
        self.assertIn('LIMIT 20', keyword_queries[0]['sql'].upper())
        self.assertTrue(hits)
        self.assertLessEqual(len(hits), 3)
        # 命中词数在 SQL 里算并参与排序：两词都命中的条目排在只中一词的前面。
        self.assertEqual(hits[0]['title'], exact.title)
        self.assertEqual(hits[0]['distance'], 0.0)
        self.assertEqual(hits[-1]['title'], partial.title)
        self.assertEqual(hits[-1]['distance'], round(1 - 1 / 3, 4))

    def test_fuse_tokenizes_the_question_once(self):
        from ai_assistant.retrieval import _tokenize, fuse

        rows = [
            {
                'id': str(index), 'title': f'端口排查 {index}',
                'content': '', 'category': '', 'distance': 0.2,
            }
            for index in range(4)
        ]
        with patch('ai_assistant.retrieval._tokenize', wraps=_tokenize) as tokenize:
            fuse('端口排查', [('vector', rows)], 3)

        self.assertEqual(tokenize.call_count, 1)

