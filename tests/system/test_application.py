from datetime import date, datetime, timedelta
from io import StringIO
import json
import re
import uuid
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from tests.auth import login_admin, login_reader
from tests.devices.pc.helpers import add_analysis_issue, analysis_task_url, create_log_file
from tests.payloads import bootstrap as page_bootstrap
from tests.payloads import payload_text

from net.devices.pc.checks import check_activation, check_system_version
from net.devices.pc.snapshot import extract_computer_snapshot
from net.devices.security.api import collect_security_api
from net.devices.server.windows_http import collect_windows_http
from net.domain.sync import sync_domain
from net.models import (
    Computer,
    ComputerAnalysis,
    Domain_Account,
    Domain_Computer,
    Domain_Controller_Config,
    WeakCurrentDevice,
    Monitor_Inspection,
    Network_Device,
    Network_Device_Inspection,
    People,
    RecordStatus,
    Server,
    Server_Inspection,
    TaskRun,
)
from domain.connection_form import DomainControllerConfigForm


def records_bootstrap(response):
    """The record tables hydrate rows as JSON; assertions read that payload."""
    match = re.search(
        r'id="records-bootstrap"[^>]*>(.*?)</script>', response.content.decode(), re.S,
    )
    return json.loads(match.group(1)) if match else {"rows": []}


def create_computer_analysis(
    computer_name=None,
    *,
    computer=None,
    user_name='',
    modified_at=None,
    status=RecordStatus.SUCCESS,
    summary='',
    details=None,
    exceptions=None,
):
    if computer is None:
        computer = Computer.objects.create(
            computer_name=computer_name,
            user_name=user_name,
        )
    log_file = create_log_file(
        source_path=f'test://{computer.computer_name}/{uuid.uuid4()}.json',
        modified_at=modified_at or timezone.now(),
        content_hash=uuid.uuid4().hex * 2,
        import_status='success',
        payload=details or {},
    )
    return ComputerAnalysis.objects.create(
        computer=computer,
        log_file=log_file,
        status=status,
        summary=summary,
        details=details or {},
        exceptions=exceptions or [],
    )


class InspectionRuleTests(TestCase):
    def test_activation_and_release_rules(self):
        issues = []
        check_activation({'Windows激活信息': {'许可证状态': '已授权', '描述': 'RETAIL'}}, issues)
        self.assertEqual(issues, [])
        check_system_version({'系统信息概览': {'系统主要版本名': '22H2'}}, issues, '23H2')
        self.assertEqual(issues[0]['问题类型'], '系统版本过旧')


class ComputerSnapshotTests(TestCase):
    def test_extracts_static_snapshot_from_powershell_sections(self):
        snapshot = extract_computer_snapshot(
            {
                '当前登录用户工号': 'DOMAIN\\u001',
                '系统主要版本名': '23H2',
                '系统详细版本': '10.0.22631.5189',
                '系统安装日期': '2025-01-02 03:04:05',
                '开机时间': '2026-08-30 08:00:00',
            },
            [
                {'IP地址': '192.0.2.10', 'MAC地址': 'AA-BB-CC-DD-EE-01'},
                {'IP地址': '192.0.2.11', 'MAC地址': 'AA-BB-CC-DD-EE-02'},
            ],
            {
                '当前CPU温度': '48°C', '当前CPU占用率': '23%',
                '当前内存容量': '16GB', '当前内存使用率': '61%',
            },
        )
        self.assertEqual(snapshot['login_account'], 'DOMAIN\\u001')
        self.assertEqual(snapshot['ip_addresses'], '192.0.2.10, 192.0.2.11')
        self.assertEqual(snapshot['mac_addresses'], 'AA-BB-CC-DD-EE-01, AA-BB-CC-DD-EE-02')
        self.assertEqual(snapshot['os_version'], '23H2')
        self.assertEqual(snapshot['os_build'], '10.0.22631.5189')
        self.assertEqual(snapshot['system_installed_at'], '2025-01-02 03:04:05')
        self.assertFalse({
            'last_boot_at', 'cpu_temperature', 'cpu_usage',
            'memory_total', 'memory_usage',
        } & snapshot.keys())

    def test_backfill_uses_the_latest_inspection_and_is_idempotent(self):
        computer = Computer.objects.create(computer_name='PC-BACKFILL')
        create_computer_analysis(
            computer=computer,
            details={'system_info': {'当前登录用户工号': 'OLD'}},
            modified_at=timezone.now() - timedelta(minutes=1),
        )
        create_computer_analysis(
            computer=computer,
            details={
                'system_info': {'当前登录用户工号': 'NEW'},
                'network_info': [{'IP地址': '192.0.2.20', 'MAC地址': 'AA-BB-CC-DD-EE-20'}],
                'computer_info': {'当前CPU占用率': '44%'},
            },
            modified_at=timezone.now(),
        )

        first_output = StringIO()
        call_command('backfill_computer_snapshots', stdout=first_output)
        computer.refresh_from_db()

        self.assertEqual(computer.login_account, 'NEW')
        self.assertEqual(computer.ip_addresses, '192.0.2.20')
        self.assertEqual(computer.mac_addresses, 'AA-BB-CC-DD-EE-20')
        self.assertIn('updated: 1', first_output.getvalue())

        second_output = StringIO()
        call_command('backfill_computer_snapshots', stdout=second_output)
        self.assertIn('updated: 0', second_output.getvalue())


class DashboardTests(TestCase):
    def setUp(self):
        login_reader(self.client)

    def test_empty_dashboard_and_record_workspace_do_not_crash(self):
        response = self.client.get(reverse('index'))
        self.assertEqual(response.status_code, 200)
        self.assertIn('弱电设备', payload_text(response, 'dashboard-index-bootstrap'))
        # 记录工作区顶上带任务统计；没有任务时也不能崩。
        metrics = self.client.get(reverse('computer_analysis_list')).context['task_metrics']
        self.assertEqual(metrics['task_count'], 0)

    def test_multiple_errors_count_as_one_abnormal_computer(self):
        computer = Computer.objects.create(computer_name='PC-COUNT')
        inspection = create_computer_analysis(
            computer=computer,
            details={'system_info': {'计算机名': computer.computer_name}},
        )
        add_analysis_issue(inspection, 'A', 'a')
        add_analysis_issue(inspection, 'B', 'b')
        response = self.client.get(reverse('index'))
        computers = next(item for item in response.context['items'] if item['key'] == 'computers')
        self.assertEqual(computers['checked'], 1)
        self.assertEqual(computers['bad'], 1)


class PeopleUploadTests(TestCase):
    def test_removed_upload_endpoint_does_not_deactivate_people(self):
        person = People.objects.create(employee_id='H1', is_active=True)
        response = APIClient().post('/api/upload_people/', [], format='json')
        self.assertEqual(response.status_code, 404)
        person.refresh_from_db()
        self.assertTrue(person.is_active)


class NetworkCheckCommandTests(TestCase):
    def setUp(self):
        login_admin(self.client)

    def test_command_and_page_action_only_enqueue(self):
        Network_Device.objects.create(device_name='SW-1', ip='192.0.2.1')
        Server.objects.create(ip='192.0.2.2')
        WeakCurrentDevice.objects.create(device_name='CAM-1', ip='192.0.2.3')

        output = StringIO()
        call_command('run_network_checks', stdout=output)

        self.assertEqual(TaskRun.objects.filter(status=TaskRun.Status.QUEUED).count(), 3)
        self.assertEqual(Network_Device_Inspection.objects.count(), 0)
        self.assertEqual(Server_Inspection.objects.count(), 0)
        self.assertEqual(Monitor_Inspection.objects.count(), 0)
        self.assertIn('已创建 3 个巡检任务', output.getvalue())

        device = Network_Device.objects.create(device_name='SW-WEB', ip='192.0.2.20')
        response = self.client.post(reverse('run_infrastructure_inspection'), {
            'asset_type': 'networks',
            'asset_id': str(device.pk),
        })
        self.assertRedirects(response, reverse('asset_list', args=['networks']))
        self.assertEqual(Network_Device_Inspection.objects.filter(device=device).count(), 0)
        self.assertEqual(TaskRun.objects.filter(status=TaskRun.Status.QUEUED).count(), 4)

    def test_command_snapshot_excludes_network_credentials(self):
        device = Network_Device.objects.create(
            device_name='SW-SSH', ip='192.0.2.30', username='reader', password='secret', vendor='Cisco',
        )
        call_command('run_network_checks', asset_type='networks', asset_id=str(device.pk), stdout=StringIO())
        target = TaskRun.objects.get().target_runs.get()
        self.assertEqual(target.target_snapshot['ip'], '192.0.2.30')
        self.assertNotIn('username', target.target_snapshot)
        self.assertNotIn('password', target.target_snapshot)


class ProtocolCollectorTests(TestCase):
    @patch('net.infrastructure.http_collectors.requests.get')
    def test_windows_http_collector_maps_agent_payload(self, get_mock):
        response = Mock()
        response.headers = {'content-type': 'application/json'}
        response.json.return_value = {
            'computer_name': 'WIN-SRV-01', 'cpu': {'usage_percent': 11},
            'memory': {'used_percent': 40}, 'storage_status': [{'device': 'C:'}],
        }
        response.raise_for_status.return_value = None
        get_mock.return_value = response
        server = Server(ip='192.0.2.40', server_type='windows', api_token='token')
        result = collect_windows_http(server, selected_items=['computer_name', 'cpu', 'memory', 'storage_status'])
        self.assertEqual(result.status, 'success')
        self.assertEqual(result.data['computer_name'], 'WIN-SRV-01')
        called_url = get_mock.call_args.args[0]
        self.assertEqual(called_url, 'http://192.0.2.40:9180/inspection')

    @patch('net.infrastructure.http_collectors.requests.get')
    def test_security_api_collector_supports_vendor_json(self, get_mock):
        response = Mock()
        response.headers = {'content-type': 'application/json'}
        response.json.return_value = {
            'device_info': {'model': 'NVR'}, 'channels': [{'id': 1, 'online': True}],
            'storage': [{'name': 'HDD1', 'status': 'normal'}],
        }
        response.raise_for_status.return_value = None
        get_mock.return_value = response
        device = WeakCurrentDevice(ip='192.0.2.50', vendor='generic', api_url='http://192.0.2.50/api/status')
        result = collect_security_api(device)
        self.assertEqual(result.status, 'success')
        self.assertTrue(result.data['channel_status'][0]['online'])


class InventoryImportExportTests(TestCase):
    def setUp(self):
        login_admin(self.client)

    def test_people_csv_template_import_and_filtered_export(self):
        template_response = self.client.get(reverse('download_inventory_template', args=['people']))
        self.assertEqual(template_response.status_code, 200)
        self.assertTrue(template_response.content.startswith(b'\xef\xbb\xbf'))
        self.assertIn('姓名,工号', template_response.content.decode('utf-8-sig'))

        upload = SimpleUploadedFile(
            'people.csv',
            '姓名,工号,邮箱,部门,上级,是否在职\n张三,H10001,zhang@example.com,信息部,李经理,是\n'.encode('utf-8-sig'),
            content_type='text/csv',
        )
        response = self.client.post(reverse('import_inventory', args=['people']), {'file': upload})
        self.assertRedirects(response, reverse('asset_list', args=['people']))
        self.assertTrue(People.objects.filter(employee_id='H10001', name='张三').exists())

        export_response = self.client.get(reverse('table_export', args=['people']))
        self.assertContains(export_response, 'H10001')

    def test_invalid_ip_rejects_whole_import(self):
        upload = SimpleUploadedFile(
            'servers.csv',
            'IP地址,操作系统\nnot-an-ip,Linux\n'.encode('utf-8-sig'),
            content_type='text/csv',
        )
        self.client.post(reverse('import_inventory', args=['servers']), {'file': upload})
        self.assertEqual(Server.objects.count(), 0)

    def test_protocol_settings_import_but_secrets_do_not_export(self):
        upload = SimpleUploadedFile(
            'servers.csv',
            '服务器名称,IP地址,服务器类型,管理端口,SSH账号,SSH密码,校验HTTPS证书\n'
            'LINUX-01,192.0.2.60,Linux,22,inspector,secret,是\n'.encode('utf-8-sig'),
            content_type='text/csv',
        )
        response = self.client.post(reverse('import_inventory', args=['servers']), {'file': upload})
        self.assertRedirects(response, reverse('asset_list', args=['servers']))
        server = Server.objects.get(ip='192.0.2.60')
        self.assertEqual(server.username, 'inspector')
        self.assertEqual(server.password, 'secret')
        from tests import response_body
        exported = response_body(self.client.get(
            reverse('table_export', args=['servers']),
        )).decode('utf-8-sig')
        self.assertNotIn('secret', exported)

    def test_reported_computers_do_not_accept_manual_import(self):
        upload = SimpleUploadedFile(
            'computers.csv',
            '计算机名,操作系统\nMANUAL-PC,Windows 11\n'.encode('utf-8-sig'),
            content_type='text/csv',
        )
        response = self.client.post(reverse('import_inventory', args=['computers']), {'file': upload})
        self.assertRedirects(response, reverse('asset_list', args=['computers']))
        self.assertFalse(Computer.objects.filter(computer_name='MANUAL-PC').exists())


class ImportModalTests(TestCase):
    def setUp(self):
        login_admin(self.client)

    def test_invalid_csv_import_reopens_import_modal_once(self):
        upload = SimpleUploadedFile(
            'servers.csv',
            'IP地址,操作系统\nnot-an-ip,Linux\n'.encode('utf-8-sig'),
            content_type='text/csv',
        )

        response = self.client.post(
            reverse('import_inventory', args=['servers']),
            {'file': upload},
            follow=True,
        )

        self.assertContains(response, '导入失败：')
        self.assertTrue(response.context['open_import_modal'])
        next_response = self.client.get(reverse('item_list', args=['servers']))
        self.assertFalse(next_response.context['open_import_modal'])


class DomainControllerSettingsTests(TestCase):
    def setUp(self):
        self.operator = get_user_model().objects.create_user(
            username='domain-settings-operator', password='test-password', is_staff=True,
        )
        self.operator.user_permissions.add(
            Permission.objects.get(
                content_type__app_label='net', codename='manage_domain_operations',
            ),
        )
        self.client.force_login(self.operator)

    def test_ldap_single_value_lists_are_normalized(self):
        from net.domain.sync import _entry_attributes
        attrs = _entry_attributes({'attributes': {
            'userAccountControl': ['512'], 'displayName': [], 'memberOf': ['A', 'B'],
        }})
        self.assertEqual(attrs['userAccountControl'], '512')
        self.assertIsNone(attrs['displayName'])
        self.assertEqual(attrs['memberOf'], ['A', 'B'])

    def test_domain_form_rejects_implicit_ldaps_on_ldap_port(self):
        form = DomainControllerConfigForm(data={
            'name': '公司域控', 'host': 'dc.example.com', 'port': 389, 'use_ssl': 'on',
            'base_dn': 'DC=example,DC=com', 'bind_username': 'sync', 'bind_password': 'password',
            'user_filter': '(&(objectCategory=person)(objectClass=user))',
            'computer_filter': '(objectCategory=computer)',
            'group_filter': '(objectCategory=group)',
        })
        self.assertFalse(form.is_valid())
        self.assertIn('port', form.errors)

    @patch('ldap3.Connection')
    @patch('ldap3.Server')
    def test_bare_ad_username_is_converted_to_upn(self, server_mock, connection_mock):
        config = Domain_Controller_Config(
            host='dc.example.com', port=636, use_ssl=True,
            base_dn='DC=example,DC=com', bind_username='sync', bind_password='password',
        )
        from net.domain.sync import _connect
        _connect(config)
        self.assertEqual(connection_mock.call_args.kwargs['user'], 'sync@example.com')

    @patch('net.domain.sync._connect', side_effect=AssertionError('HTTP must only queue synchronization'))
    def test_domain_actions_save_test_and_queue_without_connecting(self, connect_mock):
        form = {
            'name': '公司域控', 'host': 'dc.example.com', 'port': 389,
            'base_dn': 'DC=example,DC=com', 'bind_username': 'EXAMPLE\\sync',
            'bind_password': 'password', 'user_filter': '(&(objectCategory=person)(objectClass=user))',
            'computer_filter': '(objectCategory=computer)',
            'group_filter': '(objectCategory=group)',
        }
        with patch('domain.views.test_domain_connection', return_value='连接成功') as connection_mock:
            response = self.client.post(reverse('domain_controller_settings'), dict(form, action='test'))
        self.assertRedirects(response, reverse('domain_controller_settings') + '?modal=1')
        self.assertTrue(self.client.get(response.url).context['open_domain_modal'])
        self.assertTrue(Domain_Controller_Config.objects.filter(host='dc.example.com').exists())
        connection_mock.assert_called_once()

        response = self.client.post(reverse('domain_controller_settings'), dict(form, action='sync'))
        self.assertRedirects(response, reverse('domain_controller_settings') + '?modal=1')
        task = TaskRun.objects.get(task_type='domain_sync')
        self.assertEqual(task.status, 'queued')
        self.assertEqual(task.source, 'manual')
        target = task.target_runs.get()
        self.assertEqual(target.target_type, 'domain_config')
        self.assertEqual(target.target_id, '1')
        connect_mock.assert_not_called()

    @patch('net.domain.sync._connect')
    def test_domain_entries_are_mapped_to_accounts_and_computers(self, connect_mock):
        connection = connect_mock.return_value
        connection.extend.standard.paged_search.side_effect = [
            iter([{'type': 'searchResEntry', 'attributes': {
                'displayName': ['域用户'], 'sAMAccountName': ['domain.user'],
                'userAccountControl': ['512'], 'distinguishedName': ['CN=域用户,OU=Users,DC=example,DC=com'],
                'userWorkstations': ['PC-AD'], 'lastLogonTimestamp': ['0'],
            }}]),
            iter([{'type': 'searchResEntry', 'attributes': {
                'name': ['PC-AD'], 'operatingSystem': ['Windows 11'],
                'userAccountControl': ['4096'], 'distinguishedName': ['CN=PC-AD,OU=Computers,DC=example,DC=com'],
                'lastLogonTimestamp': ['0'],
            }}]),
            iter([]),
            iter([]),  # organizational units, including empty OUs
        ]
        config = Domain_Controller_Config(
            host='dc.example.com', base_dn='DC=example,DC=com',
            bind_username='EXAMPLE\\sync', bind_password='password',
        )
        counts = sync_domain(config)
        self.assertEqual(counts, (1, 1, 0))
        self.assertTrue(Domain_Account.objects.filter(login_name='domain.user', ou__contains='OU=Users').exists())
        self.assertTrue(Domain_Computer.objects.filter(computer_name='PC-AD', os='Windows 11').exists())
        connection.unbind.assert_called_once()


class DomainWorkspaceTests(TestCase):
    def setUp(self):
        login_reader(self.client)
        self.account = Domain_Account.objects.create(
            account_name='域账户', login_name='domain.user', is_active=True,
        )
        self.domain_computer = Domain_Computer.objects.create(
            computer_name='DOMAIN-PC', os='Windows 11', is_active=True,
        )

    def test_domain_account_and_computer_routes_are_separate(self):
        account_response = self.client.get(reverse('domain_account_list'))

        # 三个视图同屏，页签只切显示；互不串数据要按各自的 payload 验。
        accounts = payload_text(account_response, 'domain-objects-accounts-bootstrap')
        computers = payload_text(account_response, 'domain-objects-computers-bootstrap')
        self.assertIn(self.account.login_name, accounts)
        self.assertNotIn(self.domain_computer.computer_name, accounts)
        self.assertIn(self.domain_computer.computer_name, computers)
        self.assertNotIn(self.account.login_name, computers)

        export = self.client.get(reverse('table_export', args=['domain_accounts']))
        self.assertEqual(export.status_code, 200)
        self.assertTrue(export['Content-Type'].startswith('text/csv'))

    def test_invalid_domain_settings_submission_is_forbidden(self):
        response = self.client.post(reverse('domain_controller_settings'), {'name': ''})

        self.assertEqual(response.status_code, 403)

    def test_unauthorized_overview_sync_does_not_queue_task(self):
        response = self.client.post(reverse('domain_controller_settings'), {'action': 'sync'})

        self.assertEqual(response.status_code, 403)
        self.assertFalse(TaskRun.objects.exists())


class TableFilteringAndSortingTests(TestCase):
    def setUp(self):
        login_reader(self.client)

    def test_invalid_asset_sort_field_is_ignored(self):
        People.objects.create(name='安全测试', employee_id='H1')
        response = self.client.get(reverse('item_list', args=['people']), {'sort': 'password'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('table_state', response.context)
        self.assertEqual(response.context['table_state']['sort'], 'name')

    def test_infrastructure_asset_lists_ignore_dynamic_record_query_keys(self):
        cases = (
            ('networks', Network_Device, Network_Device_Inspection, 'device', 'device_name', '192.0.2.71'),
            ('servers', Server, Server_Inspection, 'server', 'name', '192.0.2.81'),
            ('weakcurrent', WeakCurrentDevice, Monitor_Inspection, 'monitor', 'device_name', '192.0.2.91'),
        )
        for item, model, inspection_model, fk, name_field, ip in cases:
            with self.subTest(item=item):
                normal, abnormal, unchecked = (
                    model.objects.create(**{name_field: f'{item}-{state}', 'ip': ip[:-1] + digit})
                    for state, digit in (('正常', '1'), ('异常', '2'), ('未巡检', '3'))
                )
                inspection_model.objects.create(**{fk: normal}, is_reachable=True, status='success')
                inspection_model.objects.create(**{fk: abnormal}, is_reachable=True, status='failed')

                filtered = self.client.get(
                    reverse('item_list', args=[item]), {'filter_latest_status': 'abnormal'},
                )
                sorted_response = self.client.get(
                    reverse('item_list', args=[item]), {'sort': 'latest_status', 'order': 'asc'},
                )

                self.assertEqual(set(filtered.context['page_obj'].object_list), {normal, abnormal, unchecked})
                self.assertNotIn('latest_status', filtered.context['table_state']['filters'])
                self.assertEqual(sorted_response.context['table_state']['sort'],
                                 'name' if item == 'servers' else 'device_name')
                self.assertIn(unchecked, sorted_response.context['page_obj'].object_list)


class TableRegistryTests(TestCase):
    def setUp(self):
        login_reader(self.client)

    def test_computer_registry_exposes_snapshot_fields_without_credentials(self):
        response = self.client.get(reverse('item_list', args=['computers']))

        fields = {
            field.key
            for field in response.context['table_state']['field_definitions']
        }
        self.assertTrue({
            'ip_addresses', 'mac_addresses', 'os_version',
            'system_installed_at',
        }.issubset(fields))
        self.assertFalse({
            'last_boot_at', 'cpu_temperature', 'cpu_usage',
            'memory_total', 'memory_usage',
        } & fields)
        self.assertNotIn('password', fields)
        self.assertNotIn('api_token', fields)
        self.assertNotIn('login_account', fields)


class TableWorkspaceTemplateTests(TestCase):
    def setUp(self):
        login_admin(self.client)

    def test_pc_datetime_field_is_formatted_without_enabled_state(self):
        Computer.objects.create(
            computer_name='PC-001',
            is_active=False,
            last_report_at=timezone.make_aware(datetime(2026, 8, 30, 9, 5, 7)),
        )

        response = self.client.get(reverse('item_list', args=['computers']))

        table = page_bootstrap(response, 'asset-workspace-bootstrap')
        self.assertNotIn('is_active', [column['key'] for column in table['columns']])
        self.assertEqual(
            table['rows'][0]['cells']['last_report_at']['text'], '2026-08-30 09:05:07',
        )


class DynamicTableQueryTests(TestCase):
    def setUp(self):
        login_reader(self.client)
        self.ops_user = People.objects.create(
            name='运维人员', employee_id='H200', department='运维', is_active=True,
        )
        People.objects.create(
            name='运维离职人员', employee_id='H300', department='运维', is_active=False,
        )
        People.objects.create(
            name='运维中心人员', employee_id='H100', department='运维中心', is_active=True,
        )

    def test_dynamic_field_filters_apply_to_whole_queryset(self):
        response = self.client.get(reverse('item_list', args=['people']), {
            'filter_department': '运维',
            'filter_is_active': 'true',
            'sort': 'employee_id',
            'order': 'desc',
            'page_size': '50',
        })

        self.assertEqual(list(response.context['page_obj'].object_list), [self.ops_user])
        self.assertEqual(response.context['table_state']['page_size'], 50)

        # 文本筛选走注册的字段来源：只有名字带「中心」的人留下。
        response = self.client.get(reverse('item_list', args=['people']), {'filter_name': '中心'})
        self.assertEqual(
            [person.employee_id for person in response.context['page_obj'].object_list],
            ['H100'],
        )

    def test_date_range_filters_use_registered_fields_and_include_the_end_date(self):
        Domain_Account.objects.create(account_name='旧账号', login_name='old.user', last_login_date=date(2026, 1, 1))
        Domain_Account.objects.create(account_name='新账号', login_name='new.user', last_login_date=date(2026, 1, 15))
        Computer.objects.create(computer_name='PC-IN-RANGE',
                                last_report_at=timezone.make_aware(datetime(2026, 1, 15, 12, 0)))
        Computer.objects.create(computer_name='PC-OUT-RANGE',
                                last_report_at=timezone.make_aware(datetime(2026, 1, 16, 0, 0)))

        response = self.client.get(reverse('domain_account_list'), {
            'filter_last_login_date_from': '2026-01-10', 'filter_last_login_date_to': '2026-01-20',
        })
        self.assertEqual([account.login_name for account in response.context['page_obj'].object_list], ['new.user'])

        response = self.client.get(reverse('item_list', args=['computers']), {
            'filter_last_report_at_from': '2026-01-15', 'filter_last_report_at_to': '2026-01-15',
        })
        self.assertEqual([computer.computer_name for computer in response.context['page_obj'].object_list],
                         ['PC-IN-RANGE'])

    def test_impossible_date_filter_is_ignored_without_server_error(self):
        Domain_Account.objects.create(
            account_name='日期账号', login_name='date.user',
            last_login_date=date(2026, 2, 1),
        )
        self.client.raise_request_exception = False

        response = self.client.get(reverse('domain_account_list'), {
            'filter_last_login_date_from': '2026-02-31',
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [account.login_name for account in response.context['page_obj'].object_list],
            ['date.user'],
        )
        self.assertNotIn('last_login_date', response.context['table_state']['filters'])

    def test_valid_date_bound_remains_active_when_other_bound_is_impossible(self):
        Domain_Account.objects.create(
            account_name='较早账号', login_name='older.user',
            last_login_date=date(2026, 1, 5),
        )
        Domain_Account.objects.create(
            account_name='较新账号', login_name='newer.user',
            last_login_date=date(2026, 1, 20),
        )
        cases = (
            (
                {
                    'filter_last_login_date_from': '2026-01-10',
                    'filter_last_login_date_to': '2026-02-31',
                },
                ['newer.user'],
            ),
            (
                {
                    'filter_last_login_date_from': '2026-02-31',
                    'filter_last_login_date_to': '2026-01-10',
                },
                ['older.user'],
            ),
        )

        for query, expected_logins in cases:
            with self.subTest(query=query):
                response = self.client.get(reverse('domain_account_list'), query)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    [
                        account.login_name
                        for account in response.context['page_obj'].object_list
                    ],
                    expected_logins,
                )

    def test_unregistered_filter_and_sort_are_ignored(self):
        response = self.client.get(reverse('item_list', args=['people']), {
            'filter_password': 'secret', 'sort': 'password', 'page_size': '9999',
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['table_state']['sort'], 'name')
        self.assertEqual(response.context['table_state']['page_size'], 500)

    def test_verify_ssl_field_filters_as_boolean(self):
        secure = Server.objects.create(name='安全服务器', ip='192.0.2.201', verify_ssl=True)
        Server.objects.create(name='非安全服务器', ip='192.0.2.202', verify_ssl=False)
        secure_monitor = WeakCurrentDevice.objects.create(
            device_name='安全监控', ip='192.0.2.203', verify_ssl=True,
        )
        WeakCurrentDevice.objects.create(device_name='非安全监控', ip='192.0.2.204', verify_ssl=False)

        for item, expected, default_filter in (
            ('servers', secure, True),
            # 弱电页的「验证 TLS 证书」按需求收进「更多筛选」。
            ('weakcurrent', secure_monitor, False),
        ):
            with self.subTest(item=item):
                response = self.client.get(
                    reverse('item_list', args=[item]), {'filter_verify_ssl': 'true'},
                )
                fields = [
                    field for field in response.context['table_state']['field_definitions']
                    if field.key == 'verify_ssl'
                ]
                self.assertEqual(len(fields), 1)
                self.assertEqual(list(response.context['page_obj'].object_list), [expected])
                field = fields[0]
                self.assertEqual(
                    (field.kind, field.default_visible, field.default_filter, field.sortable),
                    ('boolean', True, default_filter, True),
                )


class TablePaginationTests(TestCase):
    def setUp(self):
        login_reader(self.client)

    def test_page_size_controls_page_object_count_on_every_workspace(self):
        People.objects.bulk_create([
            People(name=f'人员{number}', employee_id=f'P{number:03d}')
            for number in range(51)
        ])
        Domain_Account.objects.bulk_create([
            Domain_Account(account_name=f'账户{number}', login_name=f'account{number:03d}')
            for number in range(51)
        ])
        Domain_Computer.objects.bulk_create([
            Domain_Computer(computer_name=f'DOMAIN-PC-{number:03d}')
            for number in range(101)
        ])
        [
            create_computer_analysis(f'RECORD-PC-{number:03d}')
            for number in range(100)
        ]
        [
            add_analysis_issue(create_computer_analysis(f'ERROR-PC-{number:03d}'), '测试异常', '异常')
            for number in range(51)
        ]

        for url, size in (
            (reverse('item_list', args=['people']), 50),
            (reverse('domain_account_list'), 50),
            (reverse('domain_computer_list'), 100),
            (reverse('inspection_records'), 100),
            (reverse('error_records'), 50),
        ):
            with self.subTest(url=url):
                response = self.client.get(url, {'page_size': str(size)})
                self.assertEqual(len(response.context['page_obj'].object_list), size)

    def test_aggregate_filters_include_records_older_than_the_100_row_boundary(self):
        # 两条聚合列表都从 UNION 投影里取「最新 100 条」，筛选不能只看这一段。
        inspection = create_computer_analysis('BOUNDARY-INSPECTION')
        error = create_computer_analysis('BOUNDARY-ERROR')
        add_analysis_issue(error, '边界异常', '目标历史异常')
        ComputerAnalysis.objects.filter(pk__in=[inspection.pk, error.pk]).update(
            created_at=timezone.now() - timedelta(days=30),
        )
        [create_computer_analysis(f'NEW-PC-{number:03d}') for number in range(100)]
        newer = [create_computer_analysis(f'NEW-ERROR-PC-{number:03d}') for number in range(100)]
        [add_analysis_issue(record, '测试异常', '较新异常') for record in newer]

        for url, asset in (
            (reverse('inspection_records'), 'BOUNDARY-INSPECTION'),
            (reverse('error_records'), 'BOUNDARY-ERROR'),
        ):
            with self.subTest(url=url):
                response = self.client.get(url, {'filter_asset': asset})
                self.assertEqual(
                    [record['asset'] for record in response.context['page_obj'].object_list],
                    [asset],
                )


class RecordTableDefinitionTests(TestCase):
    def setUp(self):
        login_reader(self.client)

    @patch('inspections.records._inspection_records', return_value=[])
    def test_empty_inspection_list_keeps_its_explicit_definition(self, inspection_records_mock):
        response = self.client.get(reverse('inspection_records'))

        fields = {
            field.key for field in response.context['table_state']['field_definitions']
        }
        self.assertIn('status', fields)
        self.assertNotIn('type', fields)


class RecordWorkspaceTests(TestCase):
    def setUp(self):
        login_reader(self.client)

    def test_computer_record_list_does_not_duplicate_analysis_with_multiple_errors(self):
        analysis = create_computer_analysis('PC-MULTI-ERROR')
        add_analysis_issue(analysis, '磁盘异常', '空间不足')
        add_analysis_issue(analysis, '网络异常', '连接超时')

        response = self.client.get(analysis_task_url(analysis))

        self.assertEqual(list(response.context['page_obj'].object_list), [analysis])

    def test_dictionary_record_filters_use_registered_comparisons(self):
        def record(asset, hour, **extra):
            return {'category': '计算机', 'asset': asset, 'ok': False, 'summary': '发现异常',
                    'time': timezone.make_aware(datetime(2026, 8, 29, hour, 0)),
                    'url': f'/records/{asset}/', **extra}

        cases = (
            ('inspections.records._inspection_records', reverse('inspection_records'),
             [record('目标-B', 10), record('目标-A', 9), record('目标-C', 8, category='服务器')],
             {'filter_category': '计算机', 'filter_asset': '目标', 'filter_status': 'abnormal'},
             ['目标-A', '目标-B']),
            ('inspections.records._error_records', reverse('error_records'),
             [record('PC-B', 10, type='磁盘异常', message='空间不足'),
              record('PC-A', 9, type='磁盘异常', message='磁盘离线'),
              record('SRV-A', 8, type='采集异常', message='连接超时', category='服务器')],
             {'filter_category': '计算机', 'filter_asset': 'PC', 'filter_type': '磁盘异常'},
             ['PC-A', 'PC-B']),
        )
        for source, url, records, query, expected in cases:
            with self.subTest(url=url), patch(source, return_value=records):
                response = self.client.get(url, dict(
                    query, filter_time_from='2026-08-29', filter_time_to='2026-08-29',
                    sort='asset', order='asc',
                ))
                self.assertEqual(
                    [record['asset'] for record in response.context['page_obj'].object_list],
                    expected,
                )

    def test_dictionary_record_queries_ignore_unusable_filter_and_sort_keys(self):
        records = [
            {'category': '计算机', 'asset': 'PC-A', 'ok': True, 'summary': '巡检正常',
             'time': timezone.now() - timedelta(hours=1), 'url': '/inspection/a/',
             'secret': 'do-not-filter'},
            {'category': '服务器', 'asset': 'SERVER-B', 'ok': False, 'summary': '采集异常',
             'time': timezone.now(), 'url': '/inspection/b/'},
        ]
        for query, expected in (
            ({'filter_secret': 'missing', 'sort': 'secret'}, ['SERVER-B', 'PC-A']),
            # A registered choice with an unsupported value must not filter either.
            ({'filter_status': 'not-a-supported-status', 'order': 'asc'}, ['PC-A', 'SERVER-B']),
        ):
            with (
                self.subTest(query=query),
                patch('inspections.records._inspection_records', return_value=records),
            ):
                response = self.client.get(reverse('inspection_records'), query)

                self.assertEqual(
                    [record['asset'] for record in response.context['page_obj'].object_list],
                    expected,
                )
                self.assertEqual(response.context['table_state']['sort'], 'time')
                self.assertNotIn('secret', response.context['table_state']['filters'])
                self.assertNotIn('status', response.context['table_state']['filters'])

    def test_aggregate_record_pages_render_distinct_configurable_workspaces(self):
        inspection = {
            'category': '计算机', 'asset': 'PC-INSPECTION', 'ok': False,
            'summary': '发现异常', 'time': timezone.now(),
            'url': '/inspection/detail/',
        }
        error = {
            'category': '计算机', 'asset': 'PC-ERROR', 'type': '磁盘异常',
            'message': '空间不足', 'time': timezone.now(),
            'url': '/error/detail/',
        }
        with patch('inspections.records._inspection_records', return_value=[inspection]):
            inspection_response = self.client.get(reverse('inspection_records'))
        with patch('inspections.records._error_records', return_value=[error]):
            error_response = self.client.get(reverse('error_records'))

        inspection_rows = records_bootstrap(inspection_response)['rows']
        self.assertEqual(inspection_rows[0]['url'], '/inspection/detail/')
        self.assertEqual(inspection_rows[0]['cells']['status']['badge']['status'], 'abnormal')
        error_rows = records_bootstrap(error_response)['rows']
        self.assertEqual(error_rows[0]['url'], '/error/detail/')
        self.assertEqual(error_rows[0]['cells']['type']['text'], '磁盘异常')

    def test_dedicated_computer_record_pages_have_unique_registered_workspaces(self):
        inspection = create_computer_analysis('PC-DEDICATED', user_name='测试用户')
        error = add_analysis_issue(inspection, '磁盘异常', '空间不足')

        inspection_response = self.client.get(analysis_task_url(inspection))
        error_response = self.client.get(reverse('computer_error_list'))

        self.assertIn('"workspace": "computer_inspections"',
                      payload_text(inspection_response, 'detail-bootstrap'))
        detail_url = reverse('computer_analysis_detail', args=[inspection.pk])
        # 任务详情的操作列直接给原始日志，不再绕去分析详情页。
        log_url = reverse('computer_log_detail', args=[inspection.log_file_id])
        self.assertIn(log_url, payload_text(inspection_response, 'detail-bootstrap'))
        # 徽章由 payload 输出，组件按 {status, tone, label} 渲染成同一套 class。
        self.assertIn('"status": "warning"',
                      payload_text(inspection_response, 'detail-bootstrap'))
        error_rows = records_bootstrap(error_response)['rows']
        self.assertIn(detail_url, [action['url'] for action in error_rows[0]['actions']])
        badge = error_rows[0]['cells']['type']['badge']
        self.assertEqual(badge['status'], 'abnormal')
        self.assertEqual(badge['label'], error.report_problem_types)

    def test_computer_inspection_workspace_filters_registered_fields(self):
        abnormal = create_computer_analysis('PC-ABNORMAL')
        normal = create_computer_analysis('PC-NORMAL')
        add_analysis_issue(abnormal, '测试异常', '异常')
        task_url = analysis_task_url(abnormal, normal)

        # 状态筛选按「有没有异常发现」判定，不是只看记录自身的 status。
        for value, expected in (('normal', [normal]), ('abnormal', [abnormal])):
            with self.subTest(status=value):
                response = self.client.get(task_url, {'filter_status': value})
                self.assertEqual(list(response.context['page_obj'].object_list), expected)

        response = self.client.get(task_url, {
            'filter_computer_name': 'ABNORMAL',
            'filter_status': 'abnormal',
            'filter_created_at_from': timezone.localdate().isoformat(),
            'sort': 'computer_name',
            'order': 'asc',
        })
        self.assertEqual(list(response.context['page_obj'].object_list), [abnormal])
        self.assertNotIn(normal, response.context['page_obj'].object_list)

    def test_computer_error_workspace_filters_registered_fields(self):
        matching = create_computer_analysis('PC-SEARCH-MATCH')
        other = create_computer_analysis('PC-SEARCH-OTHER')
        matching_error = add_analysis_issue(matching, '磁盘异常', '空间不足')
        add_analysis_issue(other, '网络异常', '连接超时')

        self.client.raise_request_exception = False
        for query in (
            {'filter_computer_name': 'PC-SEARCH-MATCH'},
            {'filter_computer_name': 'MATCH', 'filter_type': '硬件',
             'filter_time_from': timezone.localdate().isoformat(),
             'sort': 'computer_name', 'order': 'asc'},
        ):
            with self.subTest(query=query):
                response = self.client.get(reverse('computer_error_list'), query)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(list(response.context['page_obj'].object_list), [matching_error])

    def test_computer_severity_filters_include_findings_without_error_rows(self):
        normal = create_computer_analysis('PC-NORMAL')
        info = create_computer_analysis('PC-INFO', exceptions=[{'severity': 'info'}])
        warning = create_computer_analysis('PC-WARNING', exceptions=[{'severity': 'warning'}])
        critical = create_computer_analysis('PC-CRITICAL', exceptions=[{'severity': 'critical'}])
        failed = create_computer_analysis('PC-FAILED', status=RecordStatus.FAILED)
        task_url = analysis_task_url(normal, info, warning, critical, failed)
        for value, expected in (
            ('normal', [normal]), ('info', [info]), ('warning', [warning]),
            ('critical', [critical, failed]), ('abnormal', [warning, critical, failed]),
        ):
            with self.subTest(status=value):
                response = self.client.get(task_url, {'filter_status': value})
                self.assertCountEqual(response.context['page_obj'].object_list, expected)
                self.assertEqual(response.context['table_state']['filters']['status'], value)


class DemoDataCommandTests(TestCase):
    def test_seed_demo_data_is_idempotent_and_keeps_existing_rows(self):
        existing = People.objects.create(name='真实人员', employee_id='REAL-1')
        call_command('seed_demo_data', stdout=StringIO())
        first_counts = {
            'people': People.objects.count(), 'computers': Computer.objects.count(),
            'networks': Network_Device.objects.count(), 'servers': Server.objects.count(),
            'weakcurrent': WeakCurrentDevice.objects.count(),
        }
        call_command('seed_demo_data', stdout=StringIO())
        second_counts = {
            'people': People.objects.count(), 'computers': Computer.objects.count(),
            'networks': Network_Device.objects.count(), 'servers': Server.objects.count(),
            'weakcurrent': WeakCurrentDevice.objects.count(),
        }
        self.assertEqual(first_counts, second_counts)
        self.assertEqual(People.objects.get(pk=existing.pk).name, '真实人员')
