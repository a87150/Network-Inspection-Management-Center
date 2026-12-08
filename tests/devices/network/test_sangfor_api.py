from hashlib import md5
from uuid import UUID
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase


class SangforApiCollectorTests(SimpleTestCase):
    def device(self):
        return SimpleNamespace(
            api_url='https://ac.example.invalid:9999/',
            api_shared_secret='shared-secret', verify_ssl=False,
        )

    @patch('net.devices.network.sangfor.uuid.uuid4', return_value=UUID(hex='a' * 32))
    def test_collects_documented_status_endpoints_with_signed_requests(self, _uuid):
        from net.devices.network.sangfor import collect_sangfor_ac

        payloads = {
            'version': 'AC12.0.9', 'online-user': 3, 'session-num': 9,
            'cpu-usage': 20, 'mem-usage': 30, 'disk-usage': 40,
            'sys-time': '2026-09-14 12:00:00', 'bandwidth-usage': 50, 'throughput': {'send': 1, 'recv': 2, 'unit': 'bytes'},
            'log': {'block': 2, 'record': 4}, 'insidelib': [],
        }
        seen = []
        def request(method, url, **kwargs):
            seen.append((method, url, kwargs))
            endpoint = url.split('/v1/status/', 1)[1].split('?', 1)[0]
            return {'code': 0, 'message': 'Successfully', 'data': payloads[endpoint]}

        result = collect_sangfor_ac(self.device(), selected_items=None, request=request)

        self.assertEqual(result.status, 'success')
        self.assertEqual(result.data['cpu']['usage_percent'], 20)
        self.assertEqual(result.data['memory']['usage_percent'], 30)
        self.assertEqual(result.data['disk_usage']['usage_percent'], 40)
        self.assertEqual(result.data['device_info']['version'], 'AC12.0.9')
        self.assertEqual(result.data['bandwidth_usage']['usage_percent'], 50)
        self.assertEqual(result.data['throughput']['recv'], 2)
        post = [row for row in seen if '/throughput?' in row[1]][0]
        self.assertEqual(post[0], 'POST')
        self.assertIn('_method=GET', post[1])
        signature = md5(('shared-secret' + 'a' * 32).encode()).hexdigest()
        self.assertTrue(all('random=' + 'a' * 32 in url and 'md5=' + signature in url for method, url, _ in seen if method == 'GET'))
        self.assertTrue(all(kwargs['verify'] is False for _, _, kwargs in seen))
        self.assertEqual(post[2]['json']['random'], str(UUID(hex='a' * 32).int))
        self.assertEqual(post[2]['json']['md5'], md5(('shared-secret' + str(UUID(hex='a' * 32).int)).encode()).hexdigest())
        self.assertNotIn('random=', post[1])

    def test_marks_undocumented_network_items_unsupported_without_requesting_them(self):
        from net.devices.network.sangfor import collect_sangfor_ac

        requested = []
        result = collect_sangfor_ac(self.device(), selected_items=['temperature', 'interface_status'], request=lambda *_a, **_k: requested.append(1))

        self.assertEqual(requested, [])
        self.assertEqual(result.status, 'partial')
        self.assertEqual(result.data['temperature']['status'], 'unsupported')
        self.assertEqual(result.data['interface_status']['status'], 'unsupported')


class SangforApiConfigurationTests(TestCase):
    def test_api_connection_requires_endpoint_and_secret(self):
        from django.core.exceptions import ValidationError
        from net.models import Network_Device
        device = Network_Device(ip='192.0.2.88', connection_type='sangfor_api')
        with self.assertRaises(ValidationError) as raised:
            device.full_clean()
        self.assertIn('api_url', raised.exception.message_dict)
        self.assertIn('api_shared_secret', raised.exception.message_dict)

    def test_sangfor_template_matches_gateway_and_excludes_wireless_items(self):
        from net.devices.collection_profiles import resolve_collection_settings
        from net.models import DeviceCollectionTemplate, Network_Device
        device = Network_Device.objects.create(
            ip='192.0.2.89', vendor='sangfor', device_type='ac_gateway',
            connection_type='sangfor_api', api_url='https://ac.example.invalid:9999',
            api_shared_secret='secret',
        )
        settings = resolve_collection_settings('networks', device)
        self.assertEqual(settings['thresholds']['disk_usage'], 90)
        self.assertIn('throughput', settings['selected_items'])
        self.assertNotIn('wireless_aps', settings['selected_items'])
        self.assertNotIn('config_info', settings['selected_items'])
        self.assertEqual(DeviceCollectionTemplate.objects.filter(kind='networks', vendor='sangfor').count(), 2)



    def test_mixed_network_task_keeps_configuration_backup_off_api_target(self):
        from inspections.forms import InspectionProfileConfigForm
        from net.inspections.executor import _device_task
        from net.inspections.queue import enqueue_task
        from net.models import InspectionProfile, Network_Device, TaskRun

        api = Network_Device.objects.create(
            ip='192.0.2.92', vendor='sangfor', device_type='ac_gateway',
            connection_type='sangfor_api', api_url='https://ac.example.invalid:9999',
            api_shared_secret='mixed-secret',
        )
        ssh = Network_Device.objects.create(
            ip='192.0.2.93', vendor='huawei', device_type='switch',
            connection_type='ssh', username='reader', password='secret',
        )
        form = InspectionProfileConfigForm({
            'name': 'Mixed network profile', 'selected_items': ['cpu'],
            'timeout_seconds': '30', 'concurrent_workers': '1', 'target_rule_mode': 'selected',
            'target_rule_ids': [str(api.pk), str(ssh.pk)],
        }, device_type=InspectionProfile.DeviceType.NETWORK_DEVICE)
        self.assertTrue(form.is_valid(), form.errors)
        profile = InspectionProfile(**form.profile_values())
        profile.full_clean()
        profile.save()
        task = enqueue_task(profile, [str(api.pk), str(ssh.pk)], TaskRun.Source.MANUAL)
        targets = {target.target_snapshot['connection_type']: target for target in task.target_runs.all()}
        self.assertIn('config_info', task.selected_items_snapshot)
        self.assertNotIn('config_info', _device_task(targets['sangfor_api'], task).selected_items_snapshot)
        self.assertIn('config_info', _device_task(targets['ssh'], task).selected_items_snapshot)


class SangforAdminSecretTests(TestCase):
    def test_admin_masks_and_preserves_api_shared_secret(self):
        from net.admin.assets import NetworkDeviceAdminForm
        from net.models import Network_Device
        from net.secret_masks import MASKED_SECRET
        device = Network_Device.objects.create(
            ip='192.0.2.97', connection_type='sangfor_api',
            api_url='https://fixture.invalid:9999', api_shared_secret='admin-private-key')
        display = NetworkDeviceAdminForm(instance=device)
        self.assertNotIn('admin-private-key', str(display['api_shared_secret']))
        self.assertEqual(display.initial['api_shared_secret'], MASKED_SECRET)
        values = display.initial.copy()
        values['api_shared_secret'] = MASKED_SECRET
        bound = NetworkDeviceAdminForm(values, instance=device)
        self.assertTrue(bound.is_valid(), bound.errors)
        bound.save()
        device.refresh_from_db()
        self.assertEqual(device.api_shared_secret, 'admin-private-key')
