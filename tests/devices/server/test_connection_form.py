from django.test import TestCase
from django.urls import reverse
from common.asset_forms import device_form, device_form_sections, preserve_empty_secrets
from net.models import Server
from tests.auth import login_admin


class ServerConnectionFormTests(TestCase):
    def test_windows_read_only_collection_still_uses_the_default_address(self):
        form=device_form('servers',{'ip':'192.0.2.44','server_type':'windows','port':'bad'})
        self.assertTrue(form.is_valid(),form.errors)
        server=form.save()
        self.assertEqual(server.connection_type,'http_agent')
        self.assertFalse(server.api_url)
        self.assertEqual(server.port,22)

    def test_windows_rejects_a_token_over_the_default_plaintext_address(self):
        """留空 api_url 等于 http://<IP>:9180，令牌在链路上是明文。"""
        form=device_form('servers',{'ip':'192.0.2.44','server_type':'windows','api_token':'token'})
        self.assertFalse(form.is_valid())
        self.assertIn('api_url',form.errors)

    def test_windows_accepts_a_token_over_https(self):
        form=device_form('servers',{'ip':'192.0.2.44','server_type':'windows',
                                   'api_url':'https://agent.example/inspection','api_token':'token'})
        self.assertTrue(form.is_valid(),form.errors)

    def test_linux_ignores_invalid_windows_values_and_preserves_saved_configuration(self):
        server=Server.objects.create(ip='192.0.2.45',api_url='https://agent.example/inspection',api_token='existing')
        form=device_form('servers',{'ip':server.ip,'server_type':'linux','port':'2222','api_url':'invalid','api_token':'changed'},instance=server)
        self.assertTrue(form.is_valid(),form.errors)
        preserve_empty_secrets(form)
        form.save()
        server.refresh_from_db()
        self.assertEqual(server.port,2222)
        self.assertEqual(server.api_token,'existing')
        self.assertEqual(server.api_url,'https://agent.example/inspection')

    def test_linux_defaults_to_ssh_and_windows_ssh_collects_without_an_agent_token(self):
        linux = device_form('servers', {'ip': '192.0.2.46'})
        self.assertTrue(linux.is_valid(), linux.errors)
        self.assertEqual(linux.save().connection_type, 'ssh')

        form = device_form('servers', {
            'ip': '192.0.2.47', 'server_type': 'windows', 'connection_type': 'ssh',
            'port': '2222', 'username': 'inspect', 'password': 'secret',
            'api_url': 'http://off.example/inspection', 'api_token': 'token',
        })
        self.assertTrue(form.is_valid(), form.errors)
        server = form.save()
        self.assertEqual(server.connection_type, 'ssh')
        self.assertEqual(server.port, 2222)
        self.assertEqual(server.username, 'inspect')
        self.assertFalse(server.api_url)
        self.assertFalse(server.api_token)

    def test_windows_ssh_edit_without_connection_type_keeps_mode_and_agent_settings(self):
        server = Server.objects.create(
            ip='192.0.2.48', server_type='windows', connection_type='ssh',
            name='旧名称', port=2222, username='inspect', password='secret',
            api_url='https://agent.example/inspection', api_token='existing-token',
        )
        form = device_form('servers', {
            'ip': server.ip, 'name': '新名称', 'server_type': 'windows',
            'port': server.port, 'username': server.username, 'password': server.password,
            'api_url': server.api_url, 'api_token': server.api_token,
        }, instance=server)
        self.assertTrue(form.is_valid(), form.errors)
        preserve_empty_secrets(form)
        form.save()
        server.refresh_from_db()
        self.assertEqual(server.connection_type, 'ssh')
        self.assertEqual(server.name, '新名称')
        self.assertEqual(server.api_url, 'https://agent.example/inspection')
        self.assertEqual(server.api_token, 'existing-token')

    def test_server_sections_render_each_connection_field_once(self):
        form = device_form('servers', {'ip': '192.0.2.49', 'server_type': 'windows', 'connection_type': 'ssh'})
        sections = device_form_sections(form)
        names = [field.name for section in sections for field in section['fields']]
        self.assertEqual(len(names), len(set(names)))
        connection = next(section for section in sections if section['title'] == 'Windows 采集方式')
        self.assertEqual(connection['server_type'], 'windows')
        self.assertEqual([field.name for field in connection['fields']], ['connection_type'])
        ssh = next(section for section in sections if section['title'] == 'SSH 连接')
        self.assertEqual(ssh['connection_type'], 'ssh')
        self.assertEqual([field.name for field in ssh['fields']], ['port', 'username', 'password'])

    def test_server_page_renders_connection_mode_controls_and_conditional_groups(self):
        login_admin(self.client)
        response = self.client.get(reverse('asset_list', args=['servers']))
        self.assertContains(response, 'data-server-connection-type')
        self.assertContains(response, 'data-server-connection="ssh"')
        self.assertContains(response, 'data-server-connection="http_agent"')
        self.assertContains(response, 'data-server-fields="windows"')
        self.assertContains(response, 'Windows 采集方式')
