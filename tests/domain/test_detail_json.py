"""域控详情的 JSON 端点：详情弹窗取数据的那条路径。

迁移到 workspace_table 后，详情不再由 detail_modal.js 抓 HTML 片段，
而是由 detail_modal.mjs 请求 `{base}{pk}/detail.json`。这里守住三件事：
端点存在、返回的是 JSON 而不是 HTML、内容和整页详情用的是同一个构造器。
"""

import json

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from net.models import Domain_Account, Domain_Computer, Domain_Group


class DomainDetailJsonTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username='domain-json-reader', password='x')
        self.client.force_login(self.user)
        self.account = Domain_Account.objects.create(
            account_name='域账户', login_name='domain.user', is_active=True,
        )
        self.computer = Domain_Computer.objects.create(
            computer_name='DOMAIN-PC',
            distinguished_name='CN=DOMAIN-PC,DC=example,DC=test',
            is_active=True,
        )
        # Domain_Group 没有 is_active：分组的存废由 distinguished_name 的存在表示。
        self.group = Domain_Group.objects.create(
            group_name='域分组',
            distinguished_name='CN=域分组,DC=example,DC=test',
        )

    def _json(self, url_name, pk):
        response = self.client.get(reverse(url_name, args=[pk]))
        self.assertEqual(response.status_code, 200, url_name)
        self.assertEqual(response['Content-Type'], 'application/json', url_name)
        return json.loads(response.content)

    def test_three_object_types_serve_json(self):
        """账户/计算机/分组三类都要有端点，少一个弹窗就 404。"""
        for url_name, obj in (
            ('domain_account_detail_json', self.account),
            ('domain_computer_detail_json', self.computer),
            ('domain_group_detail_json', self.group),
        ):
            with self.subTest(url_name=url_name):
                payload = self._json(url_name, obj.pk)
                self.assertIsInstance(payload, dict)
                self.assertTrue(payload, '详情 payload 不应该为空')

    def test_json_matches_the_full_detail_page_payload(self):
        """JSON 和整页详情共用构造器：两边的键必须一致，否则弹窗和详情页会漂开。"""
        json_payload = self._json('domain_account_detail_json', self.account.pk)
        page = self.client.get(reverse('domain_account_detail', args=[self.account.pk]))
        self.assertEqual(page.status_code, 200)
        page_detail = page.context['detail']
        self.assertEqual(set(json_payload), set(page_detail))

    def test_unknown_pk_is_404_not_500(self):
        import uuid
        response = self.client.get(
            reverse('domain_account_detail_json', args=[uuid.uuid4()]),
        )
        self.assertEqual(response.status_code, 404)
