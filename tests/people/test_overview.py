from datetime import date
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from assets.overview import department_totals, people_overview
from net.models import People
from people.payloads import _department_block
from tests.auth import login_reader
from tests.payloads import payload_text


class PeopleOverviewTests(TestCase):
    """人员方块与部门方块共用的口径：在职率、当年进出、平均司龄、部门归并。"""

    as_of = date(2026, 9, 2)

    def setUp(self):
        login_reader(self.client)
        People.objects.bulk_create([
            People(
                employee_id='P-001', name='甲', department='运维部',
                is_active=True, hire_date=date(2020, 1, 1),
            ),
            People(
                employee_id='P-002', name='乙', department='研发部',
                is_active=True, hire_date=date(2024, 1, 1),
            ),
            People(
                employee_id='P-003', name='丙', department='研发部',
                is_active=True, hire_date=date(2026, 2, 1),
            ),
            People(
                employee_id='P-004', name='丁', department='运维部',
                is_active=False, hire_date=date(2019, 1, 1),
                departure_date=date(2026, 3, 1),
            ),
            People(
                employee_id='P-005', name='戊', department='',
                is_active=False, departure_date=date(2026, 12, 1),
            ),
            People(
                employee_id='P-006', name='未来员工', department=None,
                is_active=True, hire_date=date(2026, 12, 1),
            ),
        ])

    @patch('django.utils.timezone.localdate', return_value=as_of)
    def test_people_overview_uses_documented_people_metrics(self, _localdate):
        metrics = people_overview()

        expected_average = round(sum(
            (self.as_of - hired).days
            for hired in (date(2020, 1, 1), date(2024, 1, 1), date(2026, 2, 1))
        ) / 3 / 365.25, 1)
        self.assertEqual(metrics, {
            'total': 6,
            'active': 4,
            'departed': 2,
            'active_rate': 66.7,
            'average_active_tenure_years': expected_average,
            'tenure_sample_count': 3,
            'hires_this_year': 1,
            'departures_this_year': 1,
        })

    def test_department_totals_merges_blank_departments_and_counts_status(self):
        departments = {
            row['department']: row for row in department_totals()
        }
        self.assertEqual(departments, {
            '研发部': {
                'department': '研发部', 'total': 2, 'active': 2,
                'departed': 0, 'active_rate': 100.0,
            },
            '运维部': {
                'department': '运维部', 'total': 2, 'active': 1,
                'departed': 1, 'active_rate': 50.0,
            },
            '未分配部门': {
                'department': '未分配部门', 'total': 2, 'active': 1,
                'departed': 1, 'active_rate': 50.0,
            },
        })

    def test_department_block_adds_department_level_status_line(self):
        # 多一个人让「人数最多」有唯一答案（同为 2 人时按部门名排序）。
        People.objects.create(employee_id='P-007', name='己', department='研发部',
                              is_active=True, hire_date=date(2025, 6, 1))

        block = _department_block()
        lines = [[part['text'] for part in line['parts']] for line in block['lines']]

        # 部门维度只出三行文本：覆盖 / 部门分布 / 人数最多。第二行是「多少个部门
        # 有在职人员、多少个部门只有离职人员」——不能再报一遍在职/离职人数，
        # 那和人员方块逐字相同（覆盖人数等于人员总数），没有新信息。
        self.assertEqual(lines, [
            ['覆盖 7 人 · 平均每部门 2.3 人'],
            ['在职涉及 ', 3, ' 个部门 · 离职涉及 ', 2, ' 个部门'],
            ['人数最多 研发部（3 人）'],
        ])
        self.assertEqual(
            [part.get('tone') for part in block['lines'][1]['parts']],
            [None, 'success', None, 'danger', None],
        )
        # 方块里的 metric 仍是部门个数，不是人数。
        self.assertEqual((block['metric'], block['unit']), (3, '个'))

    def test_department_block_keeps_department_count_metric_and_empty_lines(self):
        People.objects.all().delete()

        block = _department_block()

        self.assertEqual((block['metric'], block['unit']), (0, '个'))
        lines = [[part['text'] for part in line['parts']] for line in block['lines']]
        # 空库时不能除零：平均每部门人数与部门分布都退回 0。
        self.assertEqual(lines, [
            ['覆盖 0 人 · 平均每部门 0 人'],
            ['在职涉及 ', 0, ' 个部门 · 离职涉及 ', 0, ' 个部门'],
        ])

    def test_empty_ledger_returns_zero_values(self):
        People.objects.all().delete()

        metrics = people_overview()

        self.assertEqual(metrics['total'], 0)
        self.assertEqual(metrics['active_rate'], 0.0)
        self.assertEqual(
            metrics['average_active_tenure_years'], 0.0,
        )
        self.assertEqual(department_totals(), [])

    def test_home_people_card_links_to_workspace_without_a_statistics_page(self):
        response = self.client.get(reverse('index'))
        people = next(
            item for item in response.context['items'] if item['key'] == 'people'
        )

        # 主按钮进人员，灰色按钮进部门，是同一页的两个视图。
        self.assertEqual(
            people['list_url'], reverse('asset_list', args=['people']),
        )
        self.assertEqual(
            people['department_url'],
            reverse('asset_list', args=['people']) + '?object=departments',
        )
        self.assertEqual(people['primary_action']['label'], '手动同步人员')
        # 部门视图（?object=departments）承接原来的统计内容，独立统计页已删除。
        self.assertIn(people['department_url'],
                      payload_text(response, 'dashboard-index-bootstrap'))
        self.assertEqual(self.client.get('/people/statistics/').status_code, 404)
