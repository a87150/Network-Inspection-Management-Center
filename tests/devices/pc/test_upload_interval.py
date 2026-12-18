from io import BytesIO
from types import SimpleNamespace
import zipfile
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase

from inspections.forms import ComputerAnalysisProfileConfigForm
from net.models import ComputerAnalysisProfile
from net.scripts.generator import generate_pc_download


def saved_namespace(**values):
    return SimpleNamespace(_state=SimpleNamespace(adding=False), pk=1, **values)


class UploadIntervalModelTests(TestCase):
    def test_default_is_two_hours(self):
        self.assertEqual(ComputerAnalysisProfile().upload_interval_hours, 2)
        profile = ComputerAnalysisProfile.objects.create(
            name='默认间隔', analysis_items=['cpu_health'])
        self.assertEqual(profile.upload_interval_hours, 2)

    def test_validator_accepts_one_and_twenty_four_hours(self):
        for hours in (1, 24):
            profile = ComputerAnalysisProfile(
                name=f'边界 {hours}', analysis_items=['cpu_health'],
                upload_interval_hours=hours)
            profile.full_clean()

    def test_validator_rejects_zero_and_twenty_five_hours(self):
        for hours in (0, 25):
            profile = ComputerAnalysisProfile(
                name=f'越界 {hours}', analysis_items=['cpu_health'],
                upload_interval_hours=hours)
            with self.assertRaises(ValidationError) as caught:
                profile.full_clean()
            self.assertIn('upload_interval_hours', caught.exception.message_dict)


class UploadIntervalFormTests(TestCase):
    def data(self, hours=None):
        data = {'name': '间隔配置', 'analysis_items': ['cpu_health'], 'concurrent_workers': 2}
        if hours is not None:
            data['upload_interval_hours'] = hours
        return data

    def test_form_accepts_one_and_twenty_four_hours(self):
        for hours in (1, 24):
            form = ComputerAnalysisProfileConfigForm(data=self.data(hours))
            self.assertTrue(form.is_valid(), form.errors)
            self.assertEqual(form.profile_values()['upload_interval_hours'], hours)

    def test_form_rejects_zero_and_twenty_five_hours(self):
        for hours in (0, 25):
            form = ComputerAnalysisProfileConfigForm(data=self.data(hours))
            self.assertFalse(form.is_valid())
            self.assertIn('upload_interval_hours', form.errors)

    def test_omitted_value_keeps_stored_interval(self):
        profile = ComputerAnalysisProfile.objects.create(
            name='保留间隔', analysis_items=['cpu_health'], upload_interval_hours=7)
        form = ComputerAnalysisProfileConfigForm(data=self.data(), instance=profile)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.profile_values()['upload_interval_hours'], 7)


class UploadIntervalDownloadTests(TestCase):
    def setUp(self):
        # 发布产物（PCCollectorHost.exe、传感器 DLL、PawnIO_setup.exe）不进 Git，
        # CI 上没有这些文件。安装脚本的生成不依赖它们的字节内容，打桩避免测试
        # 只能在装了本地产物的机器上跑。
        for target, value in (
            ('net.scripts.executable.prebuilt_host', b'MZ' + b'\0' * 32),
            ('net.scripts.sensors.sensor_bundle', b'sensor-bundle'),
            ('net.scripts.sensors.verified_bytes', b'pawnio-setup'),
        ):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def profile(self, hours=None):
        values = {'kms_servers': ['kms.example.invalid']}
        if hours is not None:
            values['upload_interval_hours'] = hours
        return saved_namespace(**values)

    def source(self):
        return saved_namespace(
            endpoint_url='https://monitor.example.invalid/api/pc/logs/',
            get_token=lambda: 'test-token-with-at-least-thirty-two-characters')

    def install_script(self, profile):
        _filename, _content_type, content = generate_pc_download(profile, self.source(), 'windows')
        with zipfile.ZipFile(BytesIO(content)) as archive:
            self.assertIn('Install-PCCollector.ps1', archive.namelist())
            return archive.read('Install-PCCollector.ps1').decode('utf-8-sig')

    def test_installer_uses_configured_interval(self):
        script = self.install_script(self.profile(5))
        self.assertNotIn('__PC_UPDATE_INTERVAL_HOURS__', script)
        self.assertIn('$IntervalHours = 5', script)
        # 安装脚本里只替换占位符，Description 用变量插值；生成文本是 $IntervalHours，
        # 安装时 PowerShell 才渲染成 "every 5 hours"。
        self.assertIn('every $IntervalHours hours', script)
        self.assertNotIn('AddHours(2)', script)
        self.assertNotIn('every two hours', script)

    def test_installer_falls_back_to_two_hours_without_the_field(self):
        self.assertIn('$IntervalHours = 2', self.install_script(self.profile()))

    def test_out_of_range_interval_is_rejected(self):
        for hours in (0, 25):
            with self.assertRaisesMessage(ValueError, '发送间隔必须是 1-24 小时。'):
                generate_pc_download(self.profile(hours), self.source(), 'windows')


class UploadIntervalModalTests(TestCase):
    def test_configuration_modal_exposes_the_interval_field(self):
        user = get_user_model().objects.create_user('interval-admin', is_staff=True)
        self.client.force_login(user)
        ComputerAnalysisProfile.objects.create(
            name='间隔配置', analysis_items=['cpu_health'], upload_interval_hours=5)
        response = self.client.get('/assets/computers/', {'task_modal': 'profile'})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '发送间隔（小时）')
        self.assertContains(response, 'name="upload_interval_hours"')
        self.assertContains(response, 'value="5"')
