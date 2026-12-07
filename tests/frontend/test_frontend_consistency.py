from pathlib import Path

from django.contrib.staticfiles import finders
from django.template.loader import render_to_string
from django.test import SimpleTestCase

from tests.frontend.template_root import TemplateRoot


class FrontendConsistencyTests(SimpleTestCase):
    def test_design_tokens_cover_shared_glass_and_status_semantics(self):
        css = Path(finders.find('app/css/tokens.css')).read_text(encoding='utf-8')

        for token in (
            '--color-surface-glass',
            '--color-border-glass',
            '--color-focus-ring',
            '--color-status-info',
            '--color-status-neutral',
            '--control-height',
            '--modal-backdrop',
        ):
            with self.subTest(token=token):
                self.assertIn(token, css)

    def test_status_badge_covers_async_and_delivery_states(self):
        cases = {
            'queued': 'text-bg-info',
            'running': 'text-bg-info',
            'sent': 'text-bg-success',
            'delivered': 'text-bg-success',
            'retry': 'text-bg-warning',
            'enabled': 'text-bg-success',
            'disabled': 'text-bg-secondary',
        }
        for status, css_class in cases.items():
            with self.subTest(status=status):
                html = render_to_string('common/status_badge.html', {
                    'status': status,
                    'label': status,
                })
                self.assertIn(css_class, html)
                self.assertIn(f'data-status="{status}"', html)

    def test_alert_list_renders_shared_status_and_severity_badges(self):
        """告警行搬进 Vue 后，徽章只剩两条出处：payload 生产 + 组件渲染。"""
        root = Path(__file__).resolve().parents[2] / 'alerts' / 'templates' / 'alerts'
        self.assertIn('data-vue-page="alert-list"',
                      (root / 'list.html').read_text(encoding='utf-8'))

        component = Path(finders.find('app/vue/pages/alert_list.mjs')).read_text(
            encoding='utf-8')
        self.assertIn('class="badge status-badge"', component)
        self.assertIn(':data-status="row.severity.status"', component)
        self.assertIn(':data-status="row.status.status"', component)

        # 徽章改由 payload 生产，列表页仍然只认这一套助手。
        payloads = (Path(__file__).resolve().parents[2]
                    / 'alerts' / 'payloads.py').read_text(encoding='utf-8')
        self.assertIn('from index.common.badges import severity_badge, status_badge', payloads)
        self.assertIn('"severity": severity_badge(event.severity)', payloads)
        self.assertIn('"status": status_badge(event.status, event.get_status_display())', payloads)

        # 徽章外观的唯一出处是样式表，不再散在模板里。
        css = Path(finders.find('app/css/operations.css')).read_text(encoding='utf-8')
        for tone in ('.status-badge--success', '.status-badge--danger', '.status-badge--warning'):
            self.assertIn(tone, css)

    def test_operational_tables_do_not_duplicate_bootstrap_status_badges(self):
        paths = (
            'inspections/results_table.html',
            'inspections/errors.html',
            'pc/error_list.html',
        )
        for relative_path in paths:
            with self.subTest(template=relative_path):
                source = (TemplateRoot.default() / relative_path).read_text(encoding='utf-8')
                self.assertNotIn('badge text-bg-success', source)
                self.assertNotIn('badge text-bg-danger', source)
                self.assertNotIn('badge text-bg-warning', source)

    def test_shared_shell_has_persistent_live_region_and_confirmation_dialog(self):
        root = Path(__file__).resolve().parents[2] / 'index' / 'templates' / 'common'
        source = (root / 'base.html').read_text(encoding='utf-8')

        self.assertIn('id="app-live-region"', source)
        self.assertIn('aria-live="polite"', source)
        self.assertIn('id="appConfirmModal"', source)
        self.assertIn('app/js/common/confirm_dialog.js', source)

    def test_alert_channel_boolean_options_use_aligned_toggle_component(self):
        project_root = Path(__file__).resolve().parents[2]
        source = (
            project_root / 'alerts' / 'templates' / 'alerts' / 'channel_modal.html'
        ).read_text(encoding='utf-8')
        css = (project_root / 'static' / 'app' / 'css' / 'operations.css').read_text(
            encoding='utf-8'
        )

        self.assertEqual(source.count('class="alert-channel-toggle"'), 3)
        for field in ('is_enabled', 'use_tls', 'use_ssl'):
            with self.subTest(field=field):
                self.assertNotIn(f'{{{{ alert_channel_form.{field} }}}}', source)
                self.assertIn(
                    f'class="form-check-input" type="checkbox" '
                    f'name="{{{{ alert_channel_form.{field}.html_name }}}}"',
                    source,
                )
        self.assertIn('.alert-channel-toggle .form-check-input', css)
        self.assertIn('align-items: center;', css)

    def test_ajax_form_submits_to_the_clicked_formaction(self):
        """按钮用 formaction 改道时（「保存并测试连接」），ajax 提交必须跟着走。"""
        project_root = Path(__file__).resolve().parents[2]
        script = (
            project_root / 'static' / 'app' / 'js' / 'common' / 'form_ajax.js'
        ).read_text(encoding='utf-8')
        template = (
            project_root / 'weakcurrent' / 'templates' / 'access' / 'source_modal.html'
        ).read_text(encoding='utf-8')

        # 这条路径真的存在：按钮靠 formaction 改道，而它所在的表单由 form_ajax 接管。
        self.assertIn("formaction=\"{% url 'access_source_test' %}\"", template)
        self.assertIn('id="accessSourceForm" method="post" data-form-ajax', template)
        # 只读 form.action 会把它当成普通保存，测试根本不会执行。
        self.assertIn("submitter.getAttribute('formaction')", script)
        self.assertNotIn('fetch(form.action,', script)
