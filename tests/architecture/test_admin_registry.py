"""Admin 的凭据面：机密字段不得出现在列表、搜索或表单明文里。"""
import json

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.forms.models import model_to_dict
from django.test import TestCase
from django.urls import reverse

from net.models import (
    AlertChannel,
    Domain_Controller_Config,
    Network_Device,
    Server,
    WeakCurrentDevice,
)
from net.models.domain import DomainOperationSecret

MASK = '••••••••'


def form_data(instance, **overrides):
    """表单提交数据：模型现值 + 覆盖，不用手抄每一个可选字段。"""
    data = {
        name: '' if value is None else value
        for name, value in model_to_dict(instance).items()
    }
    data.update(overrides)
    return data


class AdminRegistryTests(TestCase):
    def test_domain_operation_secret_is_never_registered(self):
        """加密的一次性密码载荷没有 admin 入口。"""
        self.assertNotIn(DomainOperationSecret, admin.site._registry)

    def test_device_credentials_are_not_in_admin_lists_or_searches(self):
        """以后扩列/加搜索字段时不能把凭据带出去。"""
        credential_fields = {
            Network_Device: {
                'username', 'password', 'snmp_community',
                'snmp_auth_password', 'snmp_priv_password',
            },
            Server: {'username', 'password', 'api_token'},
            WeakCurrentDevice: {'api_username', 'api_password', 'api_token'},
        }
        for model, forbidden in credential_fields.items():
            with self.subTest(model=model.__name__):
                model_admin = admin.site._registry[model]
                visible = set(model_admin.list_display) | set(model_admin.search_fields)
                self.assertFalse(forbidden & visible)

    def test_domain_bind_password_is_masked_and_preserved_by_admin_form(self):
        """固定掩码必须保留原值，又不把真值送出去。"""
        config = Domain_Controller_Config.objects.create(
            name='Primary domain', host='ldap.example.test', port=636,
            use_ssl=True, base_dn='DC=example,DC=test', bind_username='svc-domain',
            bind_password='stored-secret',
        )
        form_class = admin.site._registry[Domain_Controller_Config].get_form(
            request=None, obj=config)
        form = form_class(instance=config)

        self.assertEqual(form.initial['bind_password'], MASK)
        self.assertFalse(form.fields['bind_password'].required)
        self.assertTrue(form.fields['bind_password'].widget.render_value)

        bound = form_class(data=form_data(config, name='Renamed domain'), instance=config)
        self.assertTrue(bound.is_valid(), bound.errors)
        self.assertEqual(bound.save().bind_password, 'stored-secret')


class AdminSecretFormTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username='admin-secret-test', email='admin@example.test', password='unused',
        )
        self.client.force_login(self.user)

    def change_url(self, instance):
        meta = instance._meta
        return reverse(f'admin:{meta.app_label}_{meta.model_name}_change', args=(instance.pk,))

    def test_device_change_pages_hide_secrets_and_preserve_or_replace_them(self):
        cases = (
            (
                Network_Device.objects.create(
                    device_name='admin-network', ip='192.0.2.41', username='network-user',
                    password='network-password-private', connection_type='hybrid',
                    snmp_version='v3', snmp_community='network-community-private',
                    snmp_security_level='authPriv', snmp_username='snmp-user',
                    snmp_auth_protocol='sha256',
                    snmp_auth_password='network-auth-private',
                    snmp_priv_protocol='aes128',
                    snmp_priv_password='network-priv-private',
                ),
                {
                    'password': 'network-password-private',
                    'snmp_community': 'network-community-private',
                    'snmp_auth_password': 'network-auth-private',
                    'snmp_priv_password': 'network-priv-private',
                },
            ),
            (
                Server.objects.create(
                    name='admin-server', ip='192.0.2.42', username='server-user',
                    password='server-password-private', api_token='server-token-private',
                ),
                {'password': 'server-password-private', 'api_token': 'server-token-private'},
            ),
            (
                WeakCurrentDevice.objects.create(
                    device_name='admin-monitor', ip='192.0.2.43', api_username='monitor-user',
                    api_password='monitor-password-private', api_token='monitor-token-private',
                ),
                {'api_password': 'monitor-password-private', 'api_token': 'monitor-token-private'},
            ),
        )
        for instance, secrets in cases:
            with self.subTest(model=type(instance).__name__):
                response = self.client.get(self.change_url(instance))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, MASK)
                for value in secrets.values():
                    self.assertNotContains(response, value)

                masked = form_data(instance, **{field: MASK for field in secrets})
                response = self.client.post(self.change_url(instance), masked)
                self.assertEqual(response.status_code, 302, response.content.decode())
                instance.refresh_from_db()
                for field, value in secrets.items():
                    self.assertEqual(getattr(instance, field), value)

                replacements = {field: f'replaced-{field}' for field in secrets}
                response = self.client.post(
                    self.change_url(instance), form_data(instance, **replacements))
                self.assertEqual(response.status_code, 302, response.content.decode())
                instance.refresh_from_db()
                for field, value in replacements.items():
                    self.assertEqual(getattr(instance, field), value)

    def test_alert_channel_change_page_hides_settings_secrets_and_merges_updates(self):
        secret = 'alert-password-private'
        channel = AlertChannel.objects.create(
            name='admin-email', channel_type=AlertChannel.ChannelType.EMAIL,
            settings={
                'smtp_host': 'smtp.example.test', 'smtp_port': 587, 'use_tls': True,
                'use_ssl': False, 'username': 'mail-user', 'password': secret,
                'from_email': 'alerts@example.test',
                'recipients': ['ops@example.test', 'removed@example.test'],
            },
        )
        response = self.client.get(self.change_url(channel))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, secret)
        self.assertContains(response, 'smtp.example.test')

        safe_settings = {
            'smtp_host': 'smtp.example.test', 'smtp_port': 587, 'use_tls': True,
            'use_ssl': False, 'username': 'mail-user', 'from_email': 'alerts@example.test',
            'recipients': ['ops@example.test'],
        }
        response = self.client.post(self.change_url(channel), {
            'name': 'admin-email', 'channel_type': AlertChannel.ChannelType.EMAIL,
            'is_enabled': 'on', 'settings': json.dumps(safe_settings),
        })
        self.assertEqual(response.status_code, 302, response.content.decode())
        channel.refresh_from_db()
        self.assertEqual(channel.settings['password'], secret)
        self.assertEqual(channel.settings['smtp_host'], 'smtp.example.test')
        self.assertEqual(channel.settings['recipients'], ['ops@example.test'])

        replacement = {
            **safe_settings, 'smtp_host': 'smtp.replaced.test',
            'password': 'alert-password-replaced',
        }
        response = self.client.post(self.change_url(channel), {
            'name': 'admin-email', 'channel_type': AlertChannel.ChannelType.EMAIL,
            'is_enabled': 'on', 'settings': json.dumps(replacement),
        })
        self.assertEqual(response.status_code, 302, response.content.decode())
        channel.refresh_from_db()
        self.assertEqual(channel.settings['password'], 'alert-password-replaced')
        self.assertEqual(channel.settings['smtp_host'], 'smtp.replaced.test')
