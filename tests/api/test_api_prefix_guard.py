"""`/api/` 前缀在 AccessMiddleware 里整段放行。

DRF 视图自带权限类，问题不大；ai_assistant 那 13 个端点是普通函数视图，
保护只剩各自的 @login_required / @admin_required。这条约定靠人记，漏一次就是
匿名可打，而且中间件不会报错——所以用匿名请求把每个 /api/ 端点打一遍锁住。

反过来也必须成立：reader 账号要能正常用问答页，否则说明有人把这条放行改成
「只放行 DRF」，那会把 ai_chat 一起打死。
"""
import re

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import get_resolver


def _walk(patterns, prefix=''):
    for entry in patterns:
        if hasattr(entry, 'url_patterns'):
            yield from _walk(entry.url_patterns, prefix + str(entry.pattern))
        else:
            yield prefix + str(entry.pattern)


def _api_paths():
    paths = []
    for raw in _walk(get_resolver().url_patterns):
        if not raw.startswith('api/'):
            continue
        path = re.sub(r'<[^>]+>', '1', raw)
        if '<' in path:
            continue
        paths.append('/' + path)
    return sorted(set(paths))


class ApiPrefixGuardTests(TestCase):
    def test_every_api_endpoint_rejects_anonymous(self):
        paths = _api_paths()
        self.assertTrue(paths, '没有扫到任何 /api/ 路由，name 或前缀可能变了')
        client = Client()
        leaked = []
        for path in paths:
            for method in ('get', 'post'):
                response = getattr(client, method)(path)
                if response.status_code == 200:
                    leaked.append('%s %s' % (method.upper(), path))
        self.assertEqual(leaked, [], '这些端点匿名就能拿到 200，检查是否漏了装饰器：')

    def test_reader_can_still_open_the_chat_page(self):
        user = get_user_model().objects.create_user(
            username='reader-ai', password='x', is_staff=False, is_superuser=False,
        )
        client = Client()
        client.force_login(user)
        # 页面本身要能开，端点不能因为「读者不能 POST」被中间件 403。
        self.assertIn(client.get('/ai/').status_code, (200, 302))
        response = client.post('/api/ai/chat/', data='{}', content_type='application/json')
        self.assertNotEqual(response.status_code, 403,
                            'reader 被中间件挡了：/api/ 放行被改成只认 DRF 了？')