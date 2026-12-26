from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from net.models import (
    DeviceCollectionBinding, DeviceCollectionTemplate, Network_Device, WeakCurrentDevice,
)
from net.devices.collection_profiles import resolve_collection_settings
from tests.auth import login_admin
from tests.payloads import asset_table_text


class CollectionProfilesTests(TestCase):
    def setUp(self):
        self.device = Network_Device.objects.create(
            ip='192.0.2.10', vendor='华为', device_type='交换机', connection_type='ssh')
        login_admin(self.client)

    def template(self, name, **fields):
        fields.setdefault('kind', 'networks')
        return DeviceCollectionTemplate.objects.create(name=name, **fields)

    def save_template(self, kind='networks', **values):
        base = {'item_mode': 'inherit', 'alert_mode': 'inherit'}
        return self.client.post(reverse('collection_templates', args=[kind]),
                                {**base, **values})

    def test_vendor_type_and_device_override_precedence(self):
        self.template('all', vendor='', subtype='',
                      settings={'thresholds': {'cpu': 80, 'memory': 85}})
        parent = self.template('vendor', vendor='huawei', subtype='',
                               settings={'thresholds': {'cpu': 75, 'memory': 85}})
        self.template('switch', vendor='huawei', subtype='switch', parent=parent,
                      settings={'thresholds': {'cpu': 70}})
        DeviceCollectionBinding.objects.create(
            kind='networks', target_id=self.device.pk,
            overrides={'thresholds': {'cpu': 60}})

        result = resolve_collection_settings('networks', self.device)

        self.assertEqual(result['thresholds'], {'cpu': 60, 'memory': 85})
        self.template('router', vendor='huawei', subtype='router',
                      settings={'thresholds': {'cpu': 1}})
        sibling = Network_Device.objects.create(ip='192.0.2.11', vendor='huawei',
                                                device_type='交换机')
        # 同型号设备走交换机模板；另一台设备的绑定不串台。
        self.assertEqual(resolve_collection_settings('networks', sibling)['thresholds'],
                         {'cpu': 70, 'memory': 85})

    def test_plain_credentials_and_malformed_rules_are_rejected(self):
        from net.devices.collection_profiles import validate_settings
        row = DeviceCollectionTemplate(name='bad', kind='weakcurrent',
                                       settings={'snmp': {'snmp_community': 'secret'}})
        with self.assertRaises(ValidationError):
            row.full_clean()
        for settings in ({'thresholds': []}, {'thresholds': {'cpu': 101}},
                         {'selected_items': ['storage_status']},
                         {'snmp': {'snmp_community': 'private'}}):
            with self.subTest(settings=settings), self.assertRaises(ValidationError):
                validate_settings('networks', settings)

    def test_queue_freezes_settings_and_executor_uses_per_target_selection(self):
        from net.models import InspectionProfile, TaskRun
        from net.inspections.queue import enqueue_task
        from net.inspections.executor import _device_task
        template = self.template('cpu', vendor='huawei', subtype='switch',
                                 settings={'selected_items': ['cpu'],
                                           'thresholds': {'cpu': 65}, 'alert_items': []})
        profile = InspectionProfile.objects.create(
            name='profile', device_type='network_device', selected_items=['cpu', 'memory'])
        task = enqueue_task(profile, [str(self.device.pk)], TaskRun.Source.MANUAL)
        target = task.target_runs.get()
        template.settings = {'selected_items': ['memory']}
        template.save()
        local = _device_task(target, task)

        self.assertEqual(local.selected_items_snapshot, ['cpu', 'memory', 'config_info'])
        self.assertEqual(local.profile_snapshot['issue_thresholds']['cpu'], 65)
        self.assertNotIn('device_alert_items', local.profile_snapshot)
        self.assertEqual(task.selected_items_snapshot, ['cpu', 'memory', 'config_info'])

    def test_template_and_binding_views_enforce_admin_and_reject_stale_forms(self):
        from django.contrib.auth import get_user_model
        reader = get_user_model().objects.create_user(username='r')
        admin = get_user_model().objects.create_user(username='a', is_staff=True)
        url = reverse('device_collection_settings', args=['networks', self.device.pk])
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(reader)
        self.assertEqual(self.client.post(url, {}).status_code, 403)
        self.client.force_login(admin)
        self.assertEqual(self.client.get(url).status_code, 200)
        response = self.client.post(url, {
            'version': '', 'item_mode': 'custom', 'selected_items': ['cpu'],
            'alert_mode': 'custom', 'alert_items': [], 'threshold_cpu': '60'})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(DeviceCollectionBinding.objects.filter(target_id=self.device.pk).exists())
        conflict = self.client.post(url, {'version': '', 'item_mode': 'inherit',
                                         'alert_mode': 'inherit'})
        self.assertContains(conflict, '已被修改')

    def test_security_snmp_secrets_are_encrypted_and_not_in_snapshot(self):
        from cryptography.fernet import Fernet
        from django.test import override_settings
        from net.devices.collection_profiles import encrypt_credentials, attach_live_credentials
        with override_settings(DEVICE_BACKUP_ENCRYPTION_KEY=Fernet.generate_key().decode()):
            asset = WeakCurrentDevice.objects.create(ip='192.0.2.20', device_type='门禁')
            binding = DeviceCollectionBinding.objects.create(
                kind='weakcurrent', target_id=asset.pk,
                overrides={'protocol': 'snmp', 'snmp': {'snmp_version': 'v2c'}},
                encrypted_credentials=encrypt_credentials(
                    {'snmp_community': 'private-community'}))
            snapshot = resolve_collection_settings('weakcurrent', asset)
            self.assertNotIn('private-community', str(snapshot))
            self.assertNotIn('private-community', binding.encrypted_credentials)
            self.assertEqual(
                attach_live_credentials('weakcurrent', asset.pk, snapshot)['snmp']['snmp_community'],
                'private-community')
            binding.encrypted_credentials = encrypt_credentials({'snmp_community': 'changed'})
            binding.save()
            with self.assertRaises(ValidationError):
                attach_live_credentials('weakcurrent', asset.pk, snapshot)

    def test_server_template_matches_only_the_operating_system(self):
        from types import SimpleNamespace
        response = self.client.get(reverse('collection_templates', args=['servers']))
        self.assertNotIn('vendor', response.context['form'].fields)
        self.save_template('servers', name='Linux only', subtype='linux',
                           vendor='huawei', is_enabled='on')
        template = DeviceCollectionTemplate.objects.get(kind='servers')
        self.assertEqual(template.vendor, '')
        template.settings = {'thresholds': {'cpu': 60}}
        template.save()
        linux = SimpleNamespace(pk=self.device.pk, server_type='linux', manufacturer='Dell')
        windows = SimpleNamespace(pk=self.device.pk, server_type='windows', manufacturer='Dell')
        self.assertEqual(resolve_collection_settings('servers', linux)['thresholds']['cpu'], 60)
        self.assertEqual(resolve_collection_settings('servers', windows), {})

    def test_brand_choices_are_category_specific_and_reject_cross_category_post(self):
        from common.asset_forms import device_form
        network = device_form('networks')
        security = device_form('weakcurrent')
        self.assertNotIn('vendor', device_form('servers').fields)
        self.assertIn('huawei', dict(network.fields['vendor'].choices))
        self.assertNotIn('hikvision', dict(network.fields['vendor'].choices))
        self.assertIn('zkteco', dict(security.fields['vendor'].choices))
        self.assertNotIn('cisco', dict(security.fields['vendor'].choices))
        form = device_form('networks', {'ip': '192.0.2.99', 'vendor': 'hikvision'})
        self.assertFalse(form.is_valid())
        self.assertIn('vendor', form.errors)
        response = self.save_template('weakcurrent', name='wrong', vendor='huawei',
                                      subtype='camera')
        self.assertIn('vendor', response.context['form'].errors)
        self.assertFalse(DeviceCollectionTemplate.objects.filter(name='wrong').exists())

    def test_known_aliases_normalize_and_unknown_brands_stay_legacy(self):
        from common.asset_forms import device_form
        from net.devices.collection_profiles import normalize_vendor, vendor_choices
        self.assertEqual(normalize_vendor('h3'), 'h3c')
        self.assertEqual(normalize_vendor('H3C'), 'h3c')
        self.assertEqual(normalize_vendor('华为'), 'huawei')
        self.assertNotIn('h3', [value for value, _ in vendor_choices('networks', 'h3')])

        self.device.vendor = 'zzz-brand'
        self.device.save()
        choices = vendor_choices('networks', 'zzz-brand')
        self.assertIn(('zzz-brand', 'zzz-brand（已有值）'), choices)
        form = device_form('networks', instance=self.device)
        self.assertEqual(dict(form.fields['vendor'].choices)['zzz-brand'],
                         'zzz-brand（已有值）')
        self.assertNotIn('zzz-brand',
                         dict(device_form('networks').fields['vendor'].choices))
        self.assertNotIn('legacy-brand', dict(device_form('networks').fields['vendor'].choices))

    def test_item_command_editor_saves_and_previews_without_saving(self):
        url = reverse('collection_templates', args=['networks'])
        values = {'name': 'CPU template', 'vendor': 'huawei', 'subtype': 'switch',
                  'item_mode': 'inherit', 'alert_mode': 'inherit',
                  'commands_cpu': 'display custom-cpu', 'engine_cpu': 'regex',
                  'template_cpu': r'CPU (?P<usage>\d+)%', 'sample_cpu': 'CPU 37%',
                  'preview_item': 'cpu'}
        response = self.client.post(url, values)
        self.assertIn('usage_percent', response.context['form'].preview_result)
        self.assertFalse(DeviceCollectionTemplate.objects.filter(
            name='CPU template').exists())
        values.pop('preview_item')
        self.client.post(url, values)
        settings = DeviceCollectionTemplate.objects.get(name='CPU template').settings
        self.assertEqual(settings['commands']['cpu'], ['display custom-cpu'])
        self.assertNotIn('sample_cpu', settings)
        self.assertEqual(settings['parsers']['cpu']['engine'], 'regex')

    def test_explicit_parent_only_and_cycle_validation(self):
        parent = self.template('基础', vendor='huawei',
                               settings={'commands': {'cpu': ['display cpu-usage']},
                                         'thresholds': {'cpu': 80, 'memory': 85}})
        child = self.template('交换', vendor='huawei', subtype='switch',
                              settings={'thresholds': {'cpu': 70}})
        self.assertNotIn('commands', resolve_collection_settings('networks', self.device))
        child.parent = parent
        child.full_clean()
        child.save()
        result = resolve_collection_settings('networks', self.device)
        self.assertEqual(result['commands']['cpu'], ['display cpu-usage'])
        self.assertEqual(result['thresholds'], {'cpu': 70, 'memory': 85})
        self.assertEqual(result['_rule_sources']['commands.cpu'], '基础')

        parent.vendor = 'h3c'
        with self.assertRaises(ValidationError):
            parent.full_clean()
        parent.vendor = 'huawei'
        parent.parent = child
        with self.assertRaises(ValidationError):
            parent.full_clean()
        child.parent = child
        with self.assertRaises(ValidationError):
            child.full_clean()
        other = self.template('其他厂商', vendor='h3c')
        child.parent = other
        with self.assertRaises(ValidationError):
            child.full_clean()

    def test_parent_form_and_disabled_items_are_frozen_at_queue(self):
        from net.models import InspectionProfile, TaskRun
        from net.inspections.queue import enqueue_task
        from net.inspections.executor import _device_task
        parent = self.template('华为基础', vendor='huawei',
                               settings={'commands': {'cpu': ['display cpu-usage']},
                                         'item_methods': {'cpu': 'snmp'},
                                         'thresholds': {'cpu': 80}})
        self.save_template(name='交换机', vendor='huawei', subtype='switch',
                           parent=str(parent.pk), is_enabled='on',
                           threshold_cpu='65', enabled_memory='no')
        child = DeviceCollectionTemplate.objects.get(subtype='switch')
        self.assertEqual(child.parent_id, parent.pk)
        self.assertNotIn('cpu', child.settings['item_methods'])
        profile = InspectionProfile.objects.create(
            name='scope', device_type='network_device', selected_items=['cpu', 'memory'])
        task = enqueue_task(profile, [str(self.device.pk)], TaskRun.Source.MANUAL)
        parent.settings['thresholds']['cpu'] = 99
        parent.save()
        child.settings['item_enabled']['memory'] = True
        child.save()
        local = _device_task(task.target_runs.get(), task)

        self.assertEqual(local.selected_items_snapshot, ['cpu', 'config_info'])
        self.assertEqual(local.profile_snapshot['issue_thresholds']['cpu'], 65)
        self.assertEqual(local.profile_snapshot['issue_thresholds'].get('device_alert_items', None),
                         None)
        self.assertEqual(
            task.target_runs.get().target_snapshot['collection_settings']['item_methods']['cpu'],
            'snmp')

    def test_snmp_item_method_and_scalar_conversion_form(self):
        from assets.collection_profiles import CollectionSettingsForm
        form = CollectionSettingsForm(
            {'method_cpu': 'snmp', 'snmp_oid_cpu': '1.3.6.1.4.1.2011.6.1.0',
             'snmp_scale_cpu': '0.01', 'threshold_cpu': '60', 'level_cpu': 'critical'},
            kind='networks')
        self.assertTrue(form.is_valid(), form.errors)
        settings = form.settings_value()
        self.assertEqual(settings['item_methods'], {'cpu': 'snmp'})
        self.assertEqual(settings['snmp_transforms']['cpu']['scale'], 0.01)
        self.assertEqual(settings['severity_overrides']['cpu'], 'critical')
        self.assertNotIn('selected_items', settings)

    def test_inherited_rule_executes_and_persists_parsed_cpu_alarm(self):
        from unittest.mock import patch
        from net.models import InspectionProfile, TaskRun, Network_Device_Inspection
        from net.inspections.queue import enqueue_task, claim_next_task
        from net.inspections.executor import execute_target
        from net.devices.network.collector import collect_network
        from net.devices.network.snmp import collect_network_snmp
        from net.infrastructure.collection import CollectionResult
        from tests.devices.network.test_snmp import MemorySession
        self.save_template(name='基础', vendor='huawei', is_enabled='on',
                           method_cpu='snmp', snmp_oid_cpu='1.3.6.1.4.1.999.1.0',
                           snmp_scale_cpu='0.01', threshold_cpu='60',
                           level_cpu='critical')
        parent = DeviceCollectionTemplate.objects.get(name='基础', vendor='huawei')
        self.template('交换机', vendor='huawei', subtype='switch', parent=parent)
        profile = InspectionProfile.objects.create(
            name='CPU', device_type='network_device', selected_items=['cpu'])
        enqueue_task(profile, [str(self.device.pk)], TaskRun.Source.MANUAL)
        claimed = claim_next_task('inheritance-test', 30)

        def collect(asset, timeout=12, selected_items=None):
            def snmp(asset, timeout, selected_items, total_timeout=None):
                return collect_network_snmp(
                    asset, timeout, selected_items=selected_items,
                    session_factory=lambda *args: MemorySession(
                        scalars={'1.3.6.1.4.1.999.1.0': 6400}))
            return collect_network(
                asset, timeout, selected_items, snmp_collector=snmp,
                ssh_collector=lambda *args, **kwargs: CollectionResult(
                    True, 'partial', 'test: no config backup'))

        with patch('net.inspections.executor.collect_network', side_effect=collect):
            execute_target(claimed.target_runs.get(), worker_id='inheritance-test')
        record = Network_Device_Inspection.objects.get()
        self.assertEqual(record.details['cpu']['usage_percent'], 64)
        cpu = [finding for finding in record.details['issue_findings']
               if finding['analysis_item'] == 'cpu']
        self.assertEqual(len(cpu), 1)
        self.assertEqual(cpu[0]['severity'], 'critical')

    def test_inherit_mode_discards_local_values_and_custom_keeps_only_edited_rule(self):
        from assets.collection_profiles import CollectionSettingsForm
        form = CollectionSettingsForm(
            {'rule_mode_cpu': 'inherit', 'threshold_cpu': 'invalid',
             'method_cpu': 'ssh', 'commands_cpu': 'display cpu',
             'rule_mode_memory': 'custom', 'threshold_memory': '75'}, kind='networks')
        self.assertTrue(form.is_valid(), form.errors)
        value = form.settings_value()
        self.assertEqual(value['thresholds'], {'memory': 75})
        self.assertNotIn('cpu', value['item_methods'])
        self.assertNotIn('cpu', value.get('commands', {}))

    def test_parent_preview_without_name_does_not_save_or_copy_parent_values(self):
        parent = self.template('base', vendor='huawei',
                               settings={'thresholds': {'cpu': 80}})
        response = self.save_template(parent=str(parent.pk), preview_inheritance='1',
                                      rule_mode_cpu='inherit')
        self.assertEqual(DeviceCollectionTemplate.objects.filter(name='base').count(), 1)
        self.assertIsNone(response.context['form']['threshold_cpu'].value())

    def test_device_collection_settings_are_linked_from_the_list_rows(self):
        response = self.client.get(reverse('asset_list', args=['networks']))
        table = asset_table_text(response)
        self.assertIn(reverse('device_collection_settings',
                              args=['networks', self.device.pk]), table)

    def test_reset_one_project_to_parent_keeps_other_project_and_updates_new_snapshot(self):
        from net.models import InspectionProfile, TaskRun
        from net.inspections.queue import enqueue_task
        parent = self.template('基础', vendor='huawei',
                               settings={'thresholds': {'cpu': 80},
                                         'item_methods': {'cpu': 'snmp'}})
        child = self.template('交换', vendor='huawei', subtype='switch', parent=parent,
                              settings={'thresholds': {'cpu': 60, 'memory': 75},
                                        'item_methods': {'cpu': 'ssh'}})
        self.client.post(
            reverse('collection_templates', args=['networks']) + '?edit=' + str(child.pk),
            {'name': child.name, 'vendor': 'huawei', 'subtype': 'switch',
             'parent': str(parent.pk), 'is_enabled': 'on',
             'version': child.updated_at.isoformat(), 'rule_mode_cpu': 'inherit',
             'rule_mode_memory': 'custom', 'threshold_memory': '75'})
        child.refresh_from_db()
        self.assertEqual(child.settings['thresholds'], {'memory': 75})
        effective = resolve_collection_settings('networks', self.device)
        self.assertEqual(effective['thresholds'], {'cpu': 80, 'memory': 75})
        self.assertEqual(effective['item_methods']['cpu'], 'snmp')
        profile = InspectionProfile.objects.create(
            name='检查', device_type='network_device', selected_items=['cpu', 'memory'])
        task = enqueue_task(profile, [self.device.pk], TaskRun.Source.MANUAL)
        self.assertEqual(
            task.target_runs.get().target_snapshot['collection_settings']['thresholds'],
            {'cpu': 80, 'memory': 75})

    def test_network_form_limits_connection_fields_and_preserves_inactive_values(self):
        from common.asset_forms import device_form, device_form_sections
        api = device_form('networks', {
            'ip': '192.0.2.77', 'vendor': 'sangfor', 'device_type': 'ac_gateway',
            'connection_type': 'sangfor_api', 'api_url': 'https://ac.example.invalid:443',
            'api_shared_secret': 'secret', 'snmp_port': '70000'})
        self.assertTrue(api.is_valid(), api.errors)
        sections = device_form_sections(api)
        self.assertEqual(
            {section.get('network_fields') for section in sections
             if section.get('network_fields')},
            {'sangfor_api', 'standard'})
        existing = Network_Device.objects.create(
            ip='192.0.2.78', connection_type='ssh', username='reader', password='secret',
            api_url='https://saved.example.invalid', api_shared_secret='saved-api-secret',
            verify_ssl=False)
        standard = device_form('networks', {
            'ip': existing.ip, 'connection_type': 'ssh', 'username': 'next-reader',
            'api_url': 'not a URL', 'api_shared_secret': 'untrusted', 'verify_ssl': 'on',
        }, instance=existing)
        self.assertTrue(standard.is_valid(), standard.errors)
        self.assertEqual(standard.cleaned_data['api_url'], existing.api_url)
        self.assertEqual(standard.cleaned_data['api_shared_secret'],
                         existing.api_shared_secret)
        self.assertFalse(standard.cleaned_data['verify_ssl'])

    PREVIEW_VALUES = {
        'item_mode': 'inherit', 'alert_mode': 'inherit',
        'commands_cpu': 'display custom-cpu', 'engine_cpu': 'regex',
        'template_cpu': r'CPU (?P<usage>\d+)%', 'sample_cpu': 'CPU 37%',
    }

    def test_inline_preview_reply_is_json_and_never_saves(self):
        url = reverse('collection_templates', args=['networks'])
        values = dict(self.PREVIEW_VALUES, name='CPU template', vendor='huawei',
                      subtype='switch', preview_item='cpu')
        response = self.client.post(url, values, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'].split(';')[0], 'application/json')
        self.assertIn('usage_percent', response.json()['result'])
        self.assertFalse(DeviceCollectionTemplate.objects.filter(
            name='CPU template').exists())

        broken = dict(values, name='no parser')
        broken.pop('engine_cpu')
        broken.pop('template_cpu')
        failed = self.client.post(url, broken, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(failed.status_code, 400)
        self.assertIn('message', failed.json())

        device_url = reverse('device_collection_settings',
                             args=['networks', self.device.pk])
        inline = self.client.post(device_url, dict(self.PREVIEW_VALUES, preview_item='cpu'),
                                  HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(inline.status_code, 200)
        self.assertIn('usage_percent', inline.json()['result'])
        self.assertFalse(DeviceCollectionBinding.objects.filter(
            target_id=self.device.pk).exists())

    def test_item_transports_follow_each_device_not_the_possible_methods(self):
        from net.devices.collection_profiles import (
            collection_settings_for_assets, item_transports, supported_collection_items)
        from net.models import Server
        ssh_device = Network_Device.objects.create(
            ip='198.51.100.10', vendor='华为', device_type='交换机', connection_type='ssh')
        snmp_device = Network_Device.objects.create(
            ip='198.51.100.11', vendor='华为', device_type='交换机', connection_type='snmp')
        objs = [ssh_device, snmp_device]
        effective = collection_settings_for_assets('networks', objs)
        notes = {obj.pk: item_transports('networks', obj, effective[str(obj.pk)])
                 for obj in objs}
        for obj in objs:
            with self.subTest(device=obj.ip):
                transports = notes[obj.pk]
                self.assertEqual(set(transports), set(
                    supported_collection_items('networks', obj, effective[str(obj.pk)])))
                self.assertTrue(all(transports.values()), transports)
        self.assertNotEqual(notes[ssh_device.pk], notes[snmp_device.pk])
        # docs/device-inspection.md 写明实时接口流量固定走 SNMP，SSH 设备也不例外。
        self.assertEqual(notes[ssh_device.pk]['traffic'], 'SNMP')

        linux = Server.objects.create(ip='198.51.100.20', server_type='linux',
                                      username='u', password='p')
        windows = Server.objects.create(ip='198.51.100.21', server_type='windows',
                                        api_token='t')
        windows_ssh = Server.objects.create(ip='198.51.100.22', server_type='windows',
                                            connection_type='ssh', username='u', password='p')
        effective = collection_settings_for_assets('servers', [linux, windows, windows_ssh])
        self.assertEqual(
            set(item_transports('servers', linux, effective[str(linux.pk)]).values()), {'SSH'})
        self.assertEqual(
            set(item_transports('servers', windows, effective[str(windows.pk)]).values()),
            {'HTTP'})
        self.assertEqual(
            set(item_transports('servers', windows_ssh, effective[str(windows_ssh.pk)]).values()),
            {'SSH'})


class DeviceEnumGuardTests(TestCase):
    """台账的厂商与设备类型不允许随便写。

    这两个字段是自由文本（不同类别的取值集合不同，挂不了模型级 choices），
    所以拦截在 clean() 里；表单和 CSV 导入都走 full_clean()，同一条路。
    """

    def assertAccepts(self, model, vendor, device_type, expect_vendor, expect_type):
        obj = model(ip='192.0.2.99', vendor=vendor, device_type=device_type)
        obj.clean()
        self.assertEqual(obj.vendor, expect_vendor)
        self.assertEqual(obj.device_type, expect_type)

    def assertRejects(self, model, vendor, device_type, field):
        obj = model(ip='192.0.2.99', vendor=vendor, device_type=device_type)
        with self.assertRaises(ValidationError) as caught:
            obj.clean()
        self.assertIn(field, caught.exception.message_dict)

    def test_aliases_are_normalized_to_codes(self):
        self.assertAccepts(Network_Device, 'H3C', '核心交换机', 'h3c', 'switch')
        self.assertAccepts(Network_Device, '华三', '接入交换机', 'h3c', 'switch')
        self.assertAccepts(WeakCurrentDevice, 'Hikvision', '硬盘录像机', 'hikvision', 'nvr')
        self.assertAccepts(WeakCurrentDevice, '海康', '摄像机', 'hikvision', 'camera')

    def test_known_codes_pass_through_unchanged(self):
        self.assertAccepts(Network_Device, 'h3c', 'switch', 'h3c', 'switch')
        self.assertAccepts(Network_Device, '', '', '', '')

    def test_unknown_and_cross_category_values_are_rejected(self):
        self.assertRejects(Network_Device, '随便什么牌子', 'switch', 'vendor')
        self.assertRejects(WeakCurrentDevice, 'zzz', 'camera', 'vendor')
        self.assertRejects(Network_Device, 'h3c', '乱写的类型', 'device_type')
        self.assertRejects(Network_Device, 'hikvision', 'switch', 'vendor')

        obj = Network_Device(ip='192.0.2.99', vendor='zzz', device_type='switch')
        with self.assertRaises(ValidationError) as caught:
            obj.clean()
        message = caught.exception.message_dict['vendor'][0]
        self.assertIn('华三', message)
        self.assertIn('可选', message)
