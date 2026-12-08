"""任务页「要不要自轮询」由服务端的 task_pending 决定：只有排队/运行中的任务值得刷。"""
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from net.models import TaskRun
from tests.auth import login_reader


def domain_sync_task(**fields):
    """域控同步任务不需要配置档案，正好满足任务绑定形状约束。"""
    return TaskRun.objects.create(
        task_type=TaskRun.TaskType.DOMAIN_SYNC,
        **fields,
    )


class TaskPendingFlagTests(TestCase):
    def setUp(self):
        login_reader(self.client)

    def pending(self, **params):
        return self.client.get(reverse('task_list'), params).context['task_pending']

    def test_pending_flag_follows_queued_tasks(self):
        self.assertFalse(self.pending())

        domain_sync_task(status=TaskRun.Status.QUEUED)
        self.assertTrue(self.pending())

    def test_finished_tasks_do_not_keep_the_page_polling(self):
        domain_sync_task(
            status=TaskRun.Status.SUCCESS,
            finished_at=timezone.now(),
            progress=100,
        )
        self.assertFalse(self.pending())

    def test_errors_view_never_polls(self):
        domain_sync_task(status=TaskRun.Status.QUEUED)
        response = self.client.get(reverse('task_list'), {'object': 'errors'})

        self.assertEqual(response.context['view'], 'errors')
        self.assertFalse(response.context['task_pending'])
