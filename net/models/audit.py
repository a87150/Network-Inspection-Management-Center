"""操作审计与登录日志。

一张表同时装两类记录，用 category 区分：登录是"谁进得来"，操作是"进来的人
改了什么"。两者排查时总是一起看，分两张表只会让"这个 IP 刚才干了什么"要查
两次。

刻意不存请求提交上来的值。这些表单里有账号密码、AI API 密钥、设备凭据，
审计表要是把它们抄一份，等于把机密复制到一个更容易被翻到的地方——原本只有
运维知道密钥，出事时翻审计的人也能看到。所以只记字段名。
"""
from django.conf import settings
from django.db import models


class AuditLog(models.Model):
    LOGIN = 'login'
    OPERATION = 'operation'
    CATEGORIES = [(LOGIN, '登录'), (OPERATION, '操作')]

    created_at = models.DateTimeField('时间', auto_now_add=True, db_index=True)
    category = models.CharField('类别', max_length=16, choices=CATEGORIES)
    action = models.CharField('动作', max_length=64)
    # 账号存两份：user 供关联查询，username 是快照——账号被删掉之后，
    # 审计里仍然看得出当时是谁干的。
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name='用户', null=True, blank=True,
        on_delete=models.SET_NULL, related_name='audit_logs',
    )
    username = models.CharField('账号', max_length=150, blank=True)
    ip = models.GenericIPAddressField('来源地址', null=True, blank=True)
    view_name = models.CharField('视图', max_length=128, blank=True)
    method = models.CharField('方法', max_length=8, blank=True)
    path = models.CharField('路径', max_length=512, blank=True)
    status = models.PositiveSmallIntegerField('状态码', null=True, blank=True)
    succeeded = models.BooleanField('成功', default=True)
    fields = models.JSONField('提交字段名', default=list, blank=True)
    note = models.CharField('说明', max_length=255, blank=True)

    class Meta:
        verbose_name = '审计日志'
        verbose_name_plural = '审计日志'
        ordering = ('-created_at', '-id')
        indexes = (models.Index(fields=('category', '-created_at')),)

    def __str__(self):
        return '%s %s %s' % (self.created_at, self.username or '匿名', self.action)
