"""台账文本搜索的 pg_trgm 索引必须和 table_definitions 保持一致。

0095 的列清单是手写 SQL 的输入，刻意不从 table_definitions 动态生成——迁移一旦
发布就是历史，行为不能随应用代码漂移。这个测试把两份事实钉在一起：给台账表加了
文本筛选项却忘了加索引，或者删了字段还留着索引，都会红。

只覆盖那 8 张台账表里 `kind == 'text'` 且 `filterable` 的字段，也就是
`table_query_apply` 里 `f'{source}__icontains'` 会命中的列。source 落在关联
列或 JSON 路径上的字段（`computer__computer_name`、
`details__enrichment__department`）不是普通列，建不了这样的索引，按"不在
模型列里就跳过"处理。
"""
import importlib

from django.db import ProgrammingError
from django.test import SimpleTestCase
from unittest import mock
from unittest.mock import MagicMock, Mock

from net import models as net_models
from net.infrastructure.table_definitions import TABLE_DEFINITIONS

MIGRATION = importlib.import_module('net.migrations.0095_text_search_trigram_indexes')

LEDGER_MODELS = {
    'people': net_models.People,
    'computers': net_models.Computer,
    'networks': net_models.Network_Device,
    'servers': net_models.Server,
    'weakcurrent': net_models.WeakCurrentDevice,
    'domain_accounts': net_models.Domain_Account,
    'domain_computers': net_models.Domain_Computer,
    'domain_groups': net_models.Domain_Group,
}


class TrigramTextIndexTests(SimpleTestCase):
    def test_every_ledger_text_filter_column_is_indexed(self):
        expected = set()
        for key, model in LEDGER_MODELS.items():
            columns = {field.name for field in model._meta.concrete_fields}
            for field in TABLE_DEFINITIONS[key].fields:
                if field.kind != 'text' or not field.filterable:
                    continue
                source = field.query_source or field.source
                if source in columns:
                    expected.add((model._meta.db_table, source))
        self.assertEqual(expected, set(MIGRATION.TRIGRAM_COLUMNS))

    def test_index_names_are_unique_and_fit_postgres_identifiers(self):
        names = [MIGRATION.index_name(table, column)
                 for table, column in MIGRATION.TRIGRAM_COLUMNS]
        self.assertEqual(len(names), len(set(names)))
        for name in names:
            self.assertLessEqual(len(name), 63, name)

    def test_other_backends_are_a_no_op(self):
        # MariaDB / SQLite 上没有 pg_trgm，迁移必须一条语句都不发。
        for vendor in ('mysql', 'sqlite'):
            with self.subTest(vendor=vendor):
                editor = Mock()
                editor.connection.vendor = vendor
                MIGRATION.install(None, editor)
                MIGRATION.uninstall(None, editor)
                editor.execute.assert_not_called()

    def test_extension_failure_is_reported_instead_of_swallowed(self):
        # 普通账号没权限新建扩展时必须带着可操作的提示报错。这里不连数据库：
        # 事务和游标都是 mock，只验证"不静默吞掉"这条行为。
        editor = MagicMock()
        editor.connection.alias = 'default'
        editor.connection.cursor.return_value.__enter__.return_value.fetchone.return_value = None
        editor.execute.side_effect = ProgrammingError(
            'permission denied to create extension "pg_trgm"')
        with mock.patch.object(MIGRATION, 'transaction'), \
                self.assertRaises(RuntimeError) as caught:
            MIGRATION.ensure_extension(editor)
        self.assertIn('CREATE EXTENSION pg_trgm', str(caught.exception))
        self.assertIn('permission denied', str(caught.exception))