"""后端表格能力的行为契约：导出认页签前缀、只导所选、失败回弹原弹窗。

页面外观（class、data-* 钩子、组件/样式源码字符串）的断言已删除：UI 天天变，
维护成本高、抓到 bug 的价值低。剩下这些能改变导出结果或错误回弹路径。
"""
import csv
from io import StringIO
from pathlib import Path

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from net.models import Domain_Account, People
from tests.auth import login_admin


def _csv_rows(response):
    """StreamingHttpResponse 没有 .content，导出结果只能顺着流读一遍。"""
    return list(csv.DictReader(StringIO(
        b''.join(response.streaming_content).decode('utf-8-sig'),
    )))


class TableExportBehaviourTests(TestCase):
    def setUp(self):
        login_admin(self.client)

    def test_domain_export_honours_the_tab_prefixed_filters(self):
        """页签用 accounts_filter_* 互不打架，导出端点也要按同一份条件筛。"""
        Domain_Account.objects.create(account_name='启用账号', login_name='on.user', is_active=True)
        Domain_Account.objects.create(account_name='停用账号', login_name='off.user', is_active=False)
        response = self.client.get(
            reverse('table_export', args=['domain_accounts']),
            {'accounts_filter_is_active': 'false'},
        )
        self.assertEqual([row['账户名称'] for row in _csv_rows(response)], ['停用账号'])

    def test_export_endpoint_limits_rows_to_the_selected_ids(self):
        """「导出所选」传 target_ids（逗号分隔主键），只导勾中的行。"""
        kept = People.objects.create(name='选中的', employee_id='E1')
        People.objects.create(name='没选中的', employee_id='E2')
        response = self.client.get(
            reverse('table_export', args=['people']), {'target_ids': str(kept.pk)},
        )
        self.assertEqual([row['姓名'] for row in _csv_rows(response)], ['选中的'])


class InvalidDomainOperationFeedbackTests(TestCase):
    def setUp(self):
        login_admin(self.client)

    def test_invalid_domain_operation_reopens_the_operation_dialog(self):
        response = self.client.post(reverse('domain_operation_create'), {
            'object_type': 'account',
            'action': 'disable',
        })

        self.assertRedirects(
            response,
            reverse('domain_account_list') + '?domain_modal=operation',
            fetch_redirect_response=False,
        )


class WorkspaceTableConsumerTests(SimpleTestCase):
    """后端算出的 logsView 必须真有人渲染。

    只定义不消费时页签只剩任务栏和统计卡，记录表整块不可达——后端 payload 测试
    全绿也发现不了。这条只能读组件源码：渲染发生在浏览器里。
    """

    def test_device_workspace_consumes_the_logs_view(self):
        source = (Path(__file__).resolve().parents[2] / 'static' / 'app' / 'vue'
                  / 'pages' / 'device_workspace.mjs').read_text(encoding='utf-8')

        self.assertIn('logsView.endpoint', source,
                      '巡检记录页签要挂 workspace-table，否则记录表不可达')
        self.assertIn('url-prefix="logs"', source,
                      '巡检记录表的参数前缀要和后端 _records_table 的 prefix 一致')
