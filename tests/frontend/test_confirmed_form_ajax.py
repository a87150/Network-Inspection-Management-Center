"""二次确认过的表单必须走 ajax，不能退回原生提交整页刷新。

这条契约靠两个文件配合：confirm_dialog 点「确认」后给表单打 confirmApproved
标记，form_ajax 见到标记才发请求。少了任何一半，带 data-confirm-message 的
表单就会整页 POST——用户看到列表闪一下，弹窗被关掉。浏览器里才看得出来，
服务端渲染断言不到，所以这里直接检查两条 JS 的契约。
"""
from pathlib import Path

from django.test import SimpleTestCase

BASE = Path(__file__).resolve().parents[2]


def read(relative):
    return (BASE / relative).read_text(encoding='utf-8')


class ConfirmedFormUsesAjaxTests(SimpleTestCase):
    def setUp(self):
        self.confirm_js = read('static/app/js/common/confirm_dialog.js')
        self.ajax_js = read('static/app/js/common/form_ajax.js')

    def test_confirm_dialog_marks_the_form_before_resubmitting(self):
        self.assertIn("form.dataset.confirmApproved = '1'", self.confirm_js)
        self.assertIn('requestSubmit', self.confirm_js)

    def test_form_ajax_accepts_a_confirmed_form(self):
        """带 confirmMessage 的表单，只有在确认过之后才由这里发请求。"""
        self.assertIn('form.dataset.confirmApproved === undefined', self.ajax_js)
        self.assertIn('delete form.dataset.confirmApproved', self.ajax_js)

    def test_the_mark_is_cleared_so_the_next_click_confirms_again(self):
        self.assertIn('delete form.dataset.confirmApproved', self.ajax_js)
