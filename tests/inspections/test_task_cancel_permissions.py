"""中断任务的权限：超级管理员随时，其他人只能停自己发起的。"""
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from net.models import InspectionProfile, Server, TaskRun
from net.inspections.queue import enqueue_task
from tests.auth import login_admin, login_reader

User = get_user_model()


class TaskCancelPermissionTests(TestCase):
    def setUp(self):
        self.owner = login_admin(self.client, username='task-owner')
        self.other = User.objects.create_user(
            username='task-other', password='x', is_staff=True)
        self.superuser = User.objects.create_superuser(
            username='task-root', password='x', email='root@example.com')
        self.reader = User.objects.create_user(
            username='task-reader', password='x')
        self.profile = InspectionProfile.objects.create(
            name='服务器巡检', device_type='server',
            selected_items=['cpu'], created_by=self.owner)
        self.server = Server.objects.create(
            name='srv', ip='192.0.2.77', server_type='linux')

    def make_task(self, requested_by):
        return enqueue_task(
            self.profile, [self.server.pk], TaskRun.Source.MANUAL,
            overrides={'requested_by': requested_by})

    def cancel(self, user, task):
        self.client.force_login(user)
        return self.client.post(reverse('task_cancel', args=[task.pk]))

    def test_creator_can_cancel_own_task(self):
        task = self.make_task(self.owner)
        self.cancel(self.owner, task)
        task.refresh_from_db()
        self.assertEqual(task.status, TaskRun.Status.CANCELLED)

    def test_other_admin_cannot_cancel(self):
        task = self.make_task(self.owner)
        response = self.cancel(self.other, task)
        self.assertEqual(response.status_code, 403)
        task.refresh_from_db()
        self.assertEqual(task.status, TaskRun.Status.QUEUED)

    def test_reader_cannot_cancel_own_task(self):
        """普通用户只能查看，任何任务都不能中断。"""
        task = self.make_task(self.reader)
        response = self.cancel(self.reader, task)
        self.assertEqual(response.status_code, 403)
        task.refresh_from_db()
        self.assertEqual(task.status, TaskRun.Status.QUEUED)

    def test_superuser_can_cancel_anyone_task(self):
        task = self.make_task(self.owner)
        self.cancel(self.superuser, task)
        task.refresh_from_db()
        self.assertEqual(task.status, TaskRun.Status.CANCELLED)

    def test_scheduled_task_without_owner_is_superuser_only(self):
        """定时任务没有发起人，只有超级管理员能停。"""
        task = self.make_task(None)
        self.assertEqual(self.cancel(self.owner, task).status_code, 403)
        task.refresh_from_db()
        self.assertEqual(task.status, TaskRun.Status.QUEUED)
        self.cancel(self.superuser, task)
        task.refresh_from_db()
        self.assertEqual(task.status, TaskRun.Status.CANCELLED)
