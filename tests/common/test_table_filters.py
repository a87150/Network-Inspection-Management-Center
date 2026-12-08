import csv
from io import StringIO

from tests import response_body
from django.test import TestCase
from django.urls import reverse
from tests.auth import login_reader

from index.common.table_options import build_field_option_context, build_field_options
from index.common.table_registry import TABLE_DEFINITIONS, get_table_definition
from net.models import Network_Device, Network_Device_Inspection, People, RecordStatus, Server

class TableOptionGenerationTests(TestCase):
    def test_distinct_options_are_deduplicated_sorted_and_ignore_blanks(self):
        People.objects.bulk_create([
            People(name='甲', employee_id='P001', department='运维部'),
            People(name='乙', employee_id='P002', department='研发部'),
            People(name='丙', employee_id='P003', department='运维部'),
            People(name='丁', employee_id='P004', department=''),
            People(name='戊', employee_id='P005', department=None),
        ])

        options = build_field_options(
            People.objects.all(), get_table_definition('people'),
        )

        self.assertEqual(
            options['department'],
            (('研发部', '研发部'), ('运维部', '运维部')),
        )

    def test_distinct_options_fall_back_to_suggestions_above_limit(self):
        People.objects.bulk_create([
            People(
                name=f'人员{number:03d}',
                employee_id=f'P{number:03d}',
                department=f'部门{number:03d}',
            )
            for number in range(101)
        ])

        options, modes = build_field_option_context(
            People.objects.all(), get_table_definition('people'),
        )

        self.assertEqual(len(options['department']), 100)
        self.assertEqual(modes['department'], 'suggest')

    def test_secret_fields_can_never_be_option_sources(self):
        secret_sources = {
            'password', 'api_password', 'api_token', 'bind_password',
        }

        for definition in TABLE_DEFINITIONS.values():
            with self.subTest(table=definition.key):
                self.assertFalse(
                    secret_sources & {field.source for field in definition.fields},
                )


class CompactFilterWorkspaceTests(TestCase):
    def setUp(self):
        login_reader(self.client)
        People.objects.bulk_create([
            People(
                name='张三', employee_id='P001', department='研发部',
                email='zhang@example.test', leader='李经理',
            ),
            People(
                name='李四', employee_id='P002', department='运维部',
                email='li@example.test', leader='王经理',
            ),
        ])

    def test_non_default_filter_still_uses_allowlisted_backend_filter(self):
        definition = get_table_definition('people')
        email = next(field for field in definition.fields if field.key == 'email')
        self.assertTrue(email.filterable)
        self.assertFalse(email.default_filter)

        response = self.client.get(reverse('asset_list', args=['people']), {
            'filter_email': 'li@example.test',
        })

        self.assertEqual(
            [person.employee_id for person in response.context['page_obj']],
            ['P002'],
        )

    def test_unregistered_filters_and_orm_traversal_sort_are_ignored(self):
        response = self.client.get(reverse('asset_list', args=['people']), {
            'filter_password': 'anything',
            'filter_department__contains': '研发',
            'sort': 'analyses__details',
            'order': 'desc',
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['table_state']['sort'], 'name')
        # 这里要验的是「非法排序被忽略、回落到默认列」，不是中文名的排序规则：
        # 字节序(MariaDB utf8mb4_bin / PostgreSQL LC_COLLATE=C) 和 locale 序对
        # 「甲」「乙」的先后正好相反，两种后端各按各的来，比集合更稳。
        self.assertCountEqual(
            [person.employee_id for person in response.context['page_obj']],
            ['P001', 'P002'],
        )

    def test_invalid_value_for_allowlisted_numeric_choice_does_not_crash(self):
        Server.objects.create(name='应用服务器', ip='192.0.2.30', port=22)

        response = self.client.get(reverse('asset_list', args=['servers']), {
            'filter_port': 'not-a-number',
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['page_obj'].paginator.count, 1)
        self.assertNotIn('port', response.context['table_state']['filters'])


class FilteredCsvExportTests(TestCase):
    def setUp(self):
        login_reader(self.client)

    def test_export_uses_all_filtered_rows_and_escapes_formula_prefixes(self):
        People.objects.bulk_create([
            People(
                name='=2+3' if number == 0 else f'运维人员{number:02d}',
                employee_id=f'OPS{number:03d}',
                department='运维部',
            )
            for number in range(25)
        ] + [
            People(
                name=f'研发人员{number:02d}',
                employee_id=f'RD{number:03d}',
                department='研发部',
            )
            for number in range(3)
        ])

        response = self.client.get(reverse('table_export', args=['people']), {
            'filter_department': '运维部',
            'sort': 'employee_id',
            'order': 'asc',
            'page': '2',
            'page_size': '20',
        })

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response_body(response).startswith(b'\xef\xbb\xbf'))
        rows = list(csv.DictReader(StringIO(response_body(response).decode('utf-8-sig'))))
        self.assertEqual(len(rows), 25)
        self.assertEqual({row['部门'] for row in rows}, {'运维部'})
        self.assertEqual(rows[0]['姓名'], "'=2+3")
        self.assertNotIn('password', response_body(response).decode('utf-8-sig').lower())

    def test_target_scope_is_preserved_in_infrastructure_record_export(self):
        first = Network_Device.objects.create(
            device_name='核心交换机', ip='192.0.2.20',
        )
        second = Network_Device.objects.create(
            device_name='接入交换机', ip='192.0.2.21',
        )
        Network_Device_Inspection.objects.create(
            device=first, status=RecordStatus.SUCCESS, summary='核心正常',
        )
        Network_Device_Inspection.objects.create(
            device=second, status=RecordStatus.FAILED, summary='接入异常',
        )

        response = self.client.get(
            reverse(
                'table_export_scoped',
                args=['inspection_records', 'networks'],
            ),
            {'target': str(first.pk)},
        )

        rows = list(csv.DictReader(StringIO(response_body(response).decode('utf-8-sig'))))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['设备名称'], '核心交换机 (192.0.2.20)')
        self.assertEqual(rows[0]['摘要'], '核心正常')

    def test_unknown_table_and_scope_are_rejected(self):
        self.assertEqual(
            self.client.get(reverse('table_export', args=['passwords'])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse(
                'table_export_scoped', args=['inspection_records', 'unknown'],
            )).status_code,
            404,
        )
