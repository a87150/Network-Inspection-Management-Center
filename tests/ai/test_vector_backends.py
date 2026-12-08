"""向量能力探测与降级。

本机 PG 上装不了 pgvector（要管理员权限），所以这里用假连接把「能不能算距离」
的判定钉死；真后端的整条链路（写入 + <=> / VEC_DISTANCE_COSINE）已由
test_knowledge_retrieval 的关键词降级用例从反面钉住。
"""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import TestCase

from ai_assistant.models import KnowledgeDoc, vector_column_available


def _fake_connection(vendor, columns=("id", "title", "embedding"), mariadb=True,
                     pgvector=True):
    """只有探测会读到的那几个属性和游标，别的一概是 MagicMock。"""
    conn = MagicMock()
    conn.vendor = vendor
    conn.mysql_is_mariadb = mariadb
    conn.introspection.get_table_description.return_value = [
        SimpleNamespace(name=name) for name in columns
    ]
    conn.cursor.return_value.__enter__.return_value.fetchone.return_value = (
        (1,) if pgvector else None)
    return conn


class VectorCapabilityProbeTests(TestCase):
    """探测回答「这个连接上能不能真的算向量距离」，而不是「后端是不是 mysql」。"""

    def setUp(self):
        vector_column_available.cache_clear()
        self.addCleanup(vector_column_available.cache_clear)

    def _probe(self, **kwargs):
        vector_column_available.cache_clear()
        with patch("ai_assistant.models.connection", _fake_connection(**kwargs)):
            return vector_column_available()

    def test_probe_requires_the_extension_and_the_column(self):
        cases = (
            ({'vendor': 'postgresql'}, True),
            # 列在不在都可能（迁移在没装扩展时会跳过它），扩展缺了就没有 <=> 算子。
            ({'vendor': 'postgresql', 'pgvector': False}, False),
            ({'vendor': 'postgresql', 'columns': ('id', 'title')}, False),
            ({'vendor': 'mysql'}, True),
            # MySQL 9 能建 VECTOR 列，但没有 VEC_DISTANCE_COSINE 这个函数。
            ({'vendor': 'mysql', 'mariadb': False}, False),
            ({'vendor': 'sqlite', 'columns': ()}, False),
        )
        for kwargs, expected in cases:
            with self.subTest(kwargs=kwargs):
                self.assertIs(self._probe(**kwargs), expected)


class PostgresFallbackTests(TestCase):
    """PG 没装 pgvector 时探测为假，retrieve 退回关键词，不调 embedding。"""

    def setUp(self):
        vector_column_available.cache_clear()
        self.addCleanup(vector_column_available.cache_clear)

    def test_postgresql_without_pgvector_degrades_to_keyword(self):
        from ai_assistant.retrieval import retrieve

        KnowledgeDoc.objects.create(
            title="交换机端口 CRC 错误排查",
            content="先查光模块和跳线。",
        )
        with (
            patch("ai_assistant.models.connection",
                  _fake_connection("postgresql", pgvector=False)),
            patch("ai_assistant.retrieval.embed") as embed,
        ):
            hits = retrieve("端口 CRC 错误")

        embed.assert_not_called()
        self.assertTrue(hits)
        self.assertIn("端口", hits[0]["title"])

class DistanceSqlTests(TestCase):
    """距离表达式按后端分派：两边都是余弦距离，越小越相似。"""

    def _search(self, vendor):
        from ai_assistant.retrieval import search

        conn = MagicMock()
        conn.vendor = vendor
        cursor = conn.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = []
        with (
            patch("ai_assistant.retrieval.connection", conn),
            patch("ai_assistant.retrieval.vector_column_available", return_value=True),
            patch("ai_assistant.retrieval.ai_config", return_value={"RETRIEVAL_TOP_K": 5}),
            patch("ai_assistant.retrieval.embed", return_value=[[0.1, 0.2]]),
        ):
            search("端口断线了", top_k=3)
        return cursor.execute.call_args.args

    def test_postgresql_search_uses_the_cosine_operator(self):
        sql, params = self._search("postgresql")
        self.assertIn("<=>", sql)
        self.assertIn("%s::vector", sql)
        self.assertNotIn("VEC_DISTANCE_COSINE", sql)
        # psycopg 不替 Python list 做 vector 转换，参数必须是那个字面量字符串，
        # 由 ::vector 就地转换。
        self.assertEqual(params, ["[0.1,0.2]", 3])

    def test_mariadb_search_uses_vec_distance(self):
        sql, params = self._search("mysql")
        self.assertIn("VEC_DISTANCE_COSINE", sql)
        self.assertNotIn("::vector", sql)
        self.assertEqual(params, ["[0.1,0.2]", 3])
