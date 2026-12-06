"""PostgreSQL / MariaDB 双后端的向量能力探测、距离表达式与写入路。

本机 PG 上装不了 pgvector（要管理员权限），真 PG 验证不了向量路，所以这里用假
连接把分派钉死：探测的三个条件、SQL 文本、参数形态。

MariaDB 那一半用字面量断言防回退：SQL 必须与改动前逐字节一致，参数形态不变。
"""
import io
from contextlib import redirect_stdout
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

from django.test import TestCase, override_settings

from ai_assistant.models import KnowledgeDoc, vector_column_available
from tests.ai.test_assistant import KEYWORD_CONFIG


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

    def test_postgresql_with_pgvector_and_the_column_has_vector_search(self):
        self.assertIs(self._probe(vendor="postgresql"), True)

    def test_pgvector_extension_is_what_switches_it(self):
        # 列在不在都可能（迁移在没装扩展时会跳过它），扩展缺了就没有 <=> 算子。
        self.assertIs(self._probe(vendor="postgresql", pgvector=False), False)
        self.assertIs(self._probe(vendor="postgresql", pgvector=True), True)

    def test_the_embedding_column_must_exist_too(self):
        self.assertIs(
            self._probe(vendor="postgresql", columns=("id", "title")), False)
        self.assertIs(
            self._probe(vendor="postgresql", columns=("id", "embedding")), True)

    def test_mariadb_with_the_column_can(self):
        self.assertIs(self._probe(vendor="mysql"), True)

    def test_mysql_that_is_not_mariadb_cannot(self):
        # MySQL 9 能建 VECTOR 列，但没有 VEC_DISTANCE_COSINE 这个函数。
        self.assertIs(self._probe(vendor="mysql", mariadb=False), False)

    def test_sqlite_never(self):
        self.assertIs(self._probe(vendor="sqlite", columns=()), False)


class DistanceSqlTests(TestCase):
    """距离表达式按后端分派；两边都是余弦距离，越小越相似。"""

    # 改动前 retrieval._SEARCH_SQL 的原文。MariaDB 上必须逐字节不变。
    MARIADB_SEARCH_SQL = """
SELECT id, title, content, category,
       VEC_DISTANCE_COSINE(embedding, VEC_FromText(%s)) AS distance
FROM ai_assistant_knowledgedoc
WHERE embedding IS NOT NULL
ORDER BY distance
LIMIT %s
"""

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
        # psycopg 不替 Python list 做 vector 转换，参数必须还是那个字面量字符串，
        # 由 ::vector 就地转换。
        self.assertEqual(params, ["[0.1,0.2]", 3])

    def test_mariadb_search_sql_and_params_are_unchanged(self):
        sql, params = self._search("mysql")
        self.assertEqual(sql, self.MARIADB_SEARCH_SQL)
        self.assertEqual(params, ["[0.1,0.2]", 3])


@override_settings(AI_CONFIG={**KEYWORD_CONFIG, "RAG_BACKEND": "vector"})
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


class PostgresWriteTests(TestCase):
    """写入路：PG 上参数还是同一个字面量，靠 ::vector 就地转成 vector 类型。"""

    VECTOR = [0.1] * 1536

    def test_store_casts_the_literal_to_vector(self):
        from ai_assistant.management.commands import build_knowledge

        doc = KnowledgeDoc.objects.create(title="在 PG 上写向量", content="正文")
        conn = MagicMock()
        conn.vendor = "postgresql"
        conn.features.has_native_uuid_field = True
        cursor = conn.cursor.return_value.__enter__.return_value
        failed = []
        with (
            patch.object(build_knowledge, "connection", conn),
            patch.object(build_knowledge, "_column_dims", return_value=1536),
        ):
            self.assertIs(build_knowledge._store(doc, self.VECTOR, failed), True)

        self.assertEqual(failed, [])
        sql, params = cursor.execute.call_args.args
        self.assertIn("%s::vector", sql)
        self.assertEqual(params, ["[" + ",".join(["0.1"] * 1536) + "]", str(doc.pk)])


class RealVectorDistanceTests(TestCase):
    """真写进去、真查出来：有向量列的后端才跑。

    CI 的 postgres 镜像没装 pgvector，那里会自动跳过；MariaDB 和装好扩展的
    PostgreSQL 上，这条用例同时验证写入路（VEC_FromText / ::vector）和检索路
    （VEC_DISTANCE_COSINE / <=>）的整条链路。
    """

    EXACT = [1.0] + [0.0] * 1535      # 与查询向量同向：余弦距离 0
    FAR = [0.0, 1.0] + [0.0] * 1534   # 与查询向量正交：余弦距离 1

    def setUp(self):
        from ai_assistant.management.commands import build_knowledge
        vector_column_available.cache_clear()
        build_knowledge._column_dims.cache_clear()
        self.addCleanup(vector_column_available.cache_clear)
        self.addCleanup(build_knowledge._column_dims.cache_clear)
        if not vector_column_available():
            self.skipTest("当前后端没有能算距离的 embedding 列")

    def test_stored_vector_round_trips_through_the_distance_expression(self):
        from ai_assistant.management.commands.build_knowledge import _store
        from ai_assistant.retrieval import search

        exact = KnowledgeDoc.objects.create(title="精确命中", content="正文")
        far = KnowledgeDoc.objects.create(title="无关条目", content="另一篇")
        failed = []
        self.assertIs(_store(exact, self.EXACT, failed), True, failed)
        self.assertIs(_store(far, self.FAR, failed), True, failed)
        self.assertEqual(failed, [])

        with (
            patch("ai_assistant.retrieval.ai_config",
                  return_value={"RETRIEVAL_TOP_K": 5}),
            patch("ai_assistant.retrieval.embed", return_value=[self.EXACT]),
        ):
            hits = search("随便问一句", top_k=2)

        self.assertEqual([hit["title"] for hit in hits], ["精确命中", "无关条目"])
        self.assertAlmostEqual(hits[0]["distance"], 0.0, places=5)
        self.assertAlmostEqual(hits[1]["distance"], 1.0, places=4)


class PgvectorMigrationTests(TestCase):
    """新迁移按「扩展可创建」分派；MariaDB / SQLite 完全不动。"""

    def _module(self):
        return import_module("ai_assistant.migrations.0009_pgvector_embedding")

    def _editor(self, vendor, creatable=True):
        editor = MagicMock()
        editor.connection.vendor = vendor
        editor.connection.cursor.return_value.__enter__.return_value.fetchone.return_value = (
            (1,) if creatable else None)
        return editor

    def test_postgresql_with_creatable_extension_builds_extension_and_column(self):
        editor = self._editor("postgresql")
        self._module().install_pgvector(None, editor)
        self.assertEqual(editor.execute.call_args_list, [
            call("CREATE EXTENSION IF NOT EXISTS vector"),
            call("ALTER TABLE ai_assistant_knowledgedoc ADD COLUMN IF NOT EXISTS "
                 "embedding vector(1536)"),
        ])

    def test_postgresql_without_extension_is_a_no_op_with_a_visible_message(self):
        editor = self._editor("postgresql", creatable=False)
        out = io.StringIO()
        with redirect_stdout(out):
            self._module().install_pgvector(None, editor)
        editor.execute.assert_not_called()
        self.assertIn("pgvector", out.getvalue())
        self.assertIn("关键词", out.getvalue())
        # 迁移记录成已应用之后，重跑 migrate 不会再来一次，消息里得写清怎么补。
        self.assertIn("migrate ai_assistant 0008", out.getvalue())

    def test_mysql_is_not_even_probed(self):
        editor = self._editor("mysql")
        self._module().install_pgvector(None, editor)
        editor.execute.assert_not_called()
        editor.connection.cursor.assert_not_called()

    def test_reverse_drops_the_column_only_on_postgresql(self):
        pg = self._editor("postgresql")
        self._module().uninstall_pgvector(None, pg)
        pg.execute.assert_called_once_with(
            "ALTER TABLE ai_assistant_knowledgedoc DROP COLUMN IF EXISTS embedding")

        mysql = self._editor("mysql")
        self._module().uninstall_pgvector(None, mysql)
        mysql.execute.assert_not_called()
