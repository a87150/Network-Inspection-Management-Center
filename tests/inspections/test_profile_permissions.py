"""巡检/PC 分析配置的归属权限。

规则：超级管理员可删除；管理员只能改自己建的；普通用户只能看。
"""
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from net.models import ComputerAnalysisProfile, InspectionProfile
from tests.auth import login_admin, login_reader

User = get_user_model()


class ProfileOwnershipTests(TestCase):
    def setUp(self):
        self.owner = login_admin(self.client, username='owner-admin')
        self.other = User.objects.create_user(
            username='other-admin', password='x', is_staff=True)
        self.superuser = User.objects.create_superuser(
            username='root-admin', password='x', email='root@example.com')
        self.profile = InspectionProfile.objects.create(
            name='网络巡检配置', device_type='network_device',
            selected_items=['device_info'], record_retention='180',
            created_by=self.owner)
        self.pc_profile = ComputerAnalysisProfile.objects.create(
            name='PC 分析配置', created_by=self.owner)

    def edit(self, client, **overrides):
        data = {
            'profile_id': str(self.profile.pk), 'name': '网络巡检配置',
            'device_type': 'network_device', 'selected_items': ['device_info'],
            'timeout_seconds': '60', 'concurrent_workers': '2',
            'target_rule_mode': 'all',
        }
        data.update(overrides)
        return client.post(reverse('inspection_profile_configure'), data)

    def test_creator_can_edit_own_profile(self):
        response = self.edit(self.client, timeout_seconds='90')
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.timeout_seconds, 90)
        self.assertEqual(response.status_code, 302)

    def test_other_admin_cannot_edit_someone_elses_profile(self):
        self.client.force_login(self.other)
        self.edit(self.client, timeout_seconds='90')
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.timeout_seconds, 60)

    def test_superuser_can_edit_any_profile(self):
        self.client.force_login(self.superuser)
        self.edit(self.client, timeout_seconds='90')
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.timeout_seconds, 90)

    def test_only_superuser_can_delete(self):
        self.client.force_login(self.other)
        self.client.post(reverse('inspection_profile_delete'),
                         {'profile_id': str(self.profile.pk)})
        self.assertTrue(InspectionProfile.objects.filter(pk=self.profile.pk).exists())

        self.client.force_login(self.owner)
        self.client.post(reverse('inspection_profile_delete'),
                         {'profile_id': str(self.profile.pk)})
        self.assertTrue(InspectionProfile.objects.filter(pk=self.profile.pk).exists())

        self.client.force_login(self.superuser)
        self.client.post(reverse('inspection_profile_delete'),
                         {'profile_id': str(self.profile.pk)})
        self.assertFalse(InspectionProfile.objects.filter(pk=self.profile.pk).exists())

    def test_pc_profile_follows_the_same_rules(self):
        self.client.force_login(self.other)
        self.client.post(reverse('computer_analysis_profile_delete'),
                         {'profile_id': str(self.pc_profile.pk)})
        self.assertTrue(
            ComputerAnalysisProfile.objects.filter(pk=self.pc_profile.pk).exists())

        self.client.force_login(self.superuser)
        self.client.post(reverse('computer_analysis_profile_delete'),
                         {'profile_id': str(self.pc_profile.pk)})
        self.assertFalse(
            ComputerAnalysisProfile.objects.filter(pk=self.pc_profile.pk).exists())

    def test_new_profile_records_the_creator(self):
        self.client.force_login(self.other)
        self.client.post(reverse('inspection_profile_configure'), {
            'name': '别人的新配置', 'device_type': 'server',
            'selected_items': ['cpu'], 'timeout_seconds': '60',
            'concurrent_workers': '2', 'target_rule_mode': 'all',
        })
        created = InspectionProfile.objects.get(name='别人的新配置')
        self.assertEqual(created.created_by, self.other)

    def test_reader_sees_no_delete_button(self):
        login_reader(self.client)
        body = self.client.get(reverse('asset_list', args=['networks'])).content.decode()
        self.assertNotIn(
            reverse('inspection_profile_delete'), body)

    def test_superuser_sees_the_delete_button(self):
        # 默认配置（本项目最早创建的那条）永远不可删，所以另建一条再断言。
        second = InspectionProfile.objects.create(
            name='网络巡检配置二', device_type='network_device',
            selected_items=['device_info'], record_retention='180',
            created_by=self.owner)
        self.client.force_login(self.superuser)
        body = self.client.get(
            reverse('asset_list', args=['networks']) + '?task_profile=%s' % second.pk,
        ).content.decode()
        self.assertIn(reverse('inspection_profile_delete'), body)

    def test_default_profile_cannot_be_deleted_from_the_dialog(self):
        # 只有一条配置时它就是默认配置：不许出现删除入口，只给一句说明。
        self.client.force_login(self.superuser)
        body = self.client.get(reverse('asset_list', args=['networks'])).content.decode()
        self.assertNotIn(reverse('inspection_profile_delete'), body)
        self.assertIn('这是默认配置', body)
