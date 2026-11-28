"""审计日志的 admin，只读。"""
from django.contrib import admin

from net.models import AuditLog


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    """能改的审计日志等于没有审计，所以这里连删除都不给。

    has_view_permission 必须显式返回 True：Django 的默认实现会回落到
    has_change_permission，上面关了改权限之后列表会整个看不见。
    """

    list_display = ('created_at', 'category', 'action', 'username', 'ip',
                    'view_name', 'status', 'succeeded')
    list_filter = ('category', 'succeeded', 'action')
    search_fields = ('username', 'ip', 'path', 'view_name', 'action', 'note')
    # 刻意不设 date_hierarchy：它按 DateTimeField 分组时 MariaDB 要走 CONVERT_TZ，
    # 而这台数据库没装时区表（settings 启动时的 net.W001），整个列表页会 500。
    # 时间列仍在 list_display 里，按类别/动作/结果筛选够用。
    ordering = ('-created_at',)
    readonly_fields = tuple(field.name for field in AuditLog._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_view_permission(self, request, obj=None):
        return True

    def has_delete_permission(self, request, obj=None):
        return False
