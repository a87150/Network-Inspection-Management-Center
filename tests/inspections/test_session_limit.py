"""「巡检配置」弹窗里的全局会话上限：页面值优先、环境变量兜底。"""
from django.test import TestCase, override_settings
from django.urls import reverse

from net.inspections import budget
from net.models import InspectionProfile, Network_Device, TaskHistoryConfig
from tests.auth import login_admin, login_reader


class SessionLimitAuthorizationTests(TestCase):
    """这个视图本身没有 @admin_required，靠 AccessMiddleware 兜底。

    profile 弹窗在模板里是 {% if can_administer %} 包着的，但后端不应依赖
    前端隐藏。中间件的规则是「非安全方法且不在 READER_VIEWS 就 403」，这条
    用例把那个假设钉住：哪天有人把这个路由加进 READER_VIEWS 或改成 GET，
    普通账号就能改全局会话上限了。
    """

    def test_a_reader_cannot_post_the_profile_configuration(self):
        login_reader(self.client)
        response = self.client.post(
            reverse('inspection_profile_configure'),
            {'ssh_concurrency': '1'},
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(TaskHistoryConfig.objects.exists())

    def test_anonymous_gets_sent_to_login(self):
        response = self.client.post(
            reverse('inspection_profile_configure'),
            {'ssh_concurrency': '1'},
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn('/login', response['Location'])
        self.assertFalse(TaskHistoryConfig.objects.exists())


class SessionLimitResolutionTests(TestCase):
    def setUp(self):
        budget.reset()

    def tearDown(self):
        budget.reset()

    def save_row(self, value):
        TaskHistoryConfig.objects.update_or_create(
            pk=1, defaults={'ssh_concurrency': value})

    def test_saved_page_value_wins_over_the_environment(self):
        self.save_row(3)
        with override_settings(NET_SSH_CONCURRENCY=7):
            self.assertEqual(budget.limit(), 3)

    def test_blank_page_value_falls_back_to_the_environment(self):
        self.save_row(None)
        with override_settings(NET_SSH_CONCURRENCY=7):
            self.assertEqual(budget.limit(), 7)

    def test_no_config_row_falls_back_to_the_environment(self):
        with override_settings(NET_SSH_CONCURRENCY=7):
            self.assertEqual(budget.limit(), 7)
        self.assertFalse(TaskHistoryConfig.objects.exists())

    def test_out_of_range_values_are_treated_as_unset(self):
        # 0 能存进库里（PositiveSmallIntegerField），但不在 1..200 内，按没填处理。
        self.save_row(0)
        with override_settings(NET_SSH_CONCURRENCY=7):
            self.assertEqual(budget.limit(), 7)
        self.save_row(201)
        with override_settings(NET_SSH_CONCURRENCY=7):
            self.assertEqual(budget.limit(), 7)

    def test_unusable_environment_still_defaults_to_ten(self):
        with override_settings(NET_SSH_CONCURRENCY='not-a-number'):
            self.assertEqual(budget.limit(), budget.DEFAULT_CONCURRENCY)

    def test_the_semaphore_uses_the_page_value(self):
        # 环境变量给 2、页面给 1：拿到第二个槽位会超时，说明信号量按页面值建的。
        self.save_row(1)
        budget.reset()
        with override_settings(NET_SSH_CONCURRENCY=2):
            with budget.cli_budget():
                with self.assertRaises(budget.BudgetTimeout):
                    with budget.cli_budget(timeout=0.05):
                        pass


class SessionLimitFormTests(TestCase):
    def setUp(self):
        self.admin = login_admin(self.client)
        Network_Device.objects.create(device_name='edge', ip='192.0.2.10')
        self.profile = InspectionProfile.objects.create(
            name='limit-ui', device_type='network_device',
            selected_items=['device_info'], record_retention='180',
            created_by=self.admin,
        )

    def save(self, **overrides):
        data = {
            'profile_id': str(self.profile.pk), 'name': 'limit-ui',
            'device_type': 'network_device', 'selected_items': ['device_info'],
            'timeout_seconds': '60', 'concurrent_workers': '2',
            'target_rule_mode': 'all',
        }
        data.update(overrides)
        return self.client.post(reverse('inspection_profile_configure'), data, follow=True)

    def test_the_modal_offers_the_global_limit_after_the_worker_count(self):
        body = self.client.get(reverse('asset_list', args=['networks'])).content.decode()
        self.assertIn('name="ssh_concurrency"', body)
        self.assertIn('全局会话上限', body)
        self.assertLess(body.index('name="concurrent_workers"'),
                        body.index('name="ssh_concurrency"'))

    def test_the_modal_shows_the_saved_value(self):
        TaskHistoryConfig.objects.create(ssh_concurrency=12)
        body = self.client.get(reverse('asset_list', args=['networks'])).content.decode()
        at = body.index('name="ssh_concurrency"')
        self.assertIn('value="12"', body[at:at + 160])

    def test_saving_the_page_value_persists_it_and_budget_uses_it(self):
        self.save(ssh_concurrency='3')
        self.assertEqual(TaskHistoryConfig.objects.get(pk=1).ssh_concurrency, 3)
        budget.reset()
        with override_settings(NET_SSH_CONCURRENCY=9):
            self.assertEqual(budget.limit(), 3)

    def test_blank_page_value_clears_the_saved_value_and_env_takes_over(self):
        self.save(ssh_concurrency='3')
        self.save(ssh_concurrency='')
        self.assertIsNone(TaskHistoryConfig.objects.get(pk=1).ssh_concurrency)
        with override_settings(NET_SSH_CONCURRENCY=9):
            self.assertEqual(budget.limit(), 9)

    def test_invalid_page_value_is_treated_as_unset(self):
        self.save(ssh_concurrency='abc')
        self.assertIsNone(TaskHistoryConfig.objects.get(pk=1).ssh_concurrency)
        self.save(ssh_concurrency='201')
        self.assertIsNone(TaskHistoryConfig.objects.get(pk=1).ssh_concurrency)
        with override_settings(NET_SSH_CONCURRENCY=9):
            self.assertEqual(budget.limit(), 9)

    def test_saving_the_limit_keeps_the_retention_setting(self):
        TaskHistoryConfig.objects.create(retention_days='30')
        self.save(ssh_concurrency='4')
        config = TaskHistoryConfig.objects.get(pk=1)
        self.assertEqual(config.ssh_concurrency, 4)
        self.assertEqual(config.retention_days, '30')
        self.assertEqual(TaskHistoryConfig.objects.count(), 1)
