"""Central application authorization; new routes are administrator-only by default."""
from functools import wraps
from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.http import HttpResponseForbidden
from django.utils.cache import add_never_cache_headers, patch_vary_headers
from django.utils.deprecation import MiddlewareMixin


# 资产台账（PC / 网络设备 / 服务器 / 弱电设备 / 人员部门）统一要求登录：
# 匿名只发登录页，不再给脱敏列表。
# item_list 是例外，且是有意的公开入口：它按 public_views.PUBLIC_INVENTORIES
# 的字段白名单投影（people 只出 name/department/is_active，不含工号、邮箱、电话），
# 不是 asset_list 的匿名别名；契约由 tests/system/test_public_privacy.py 守护。
PUBLIC_VIEWS = frozenset({'index', 'people_statistics', 'item_list'})
READER_VIEWS = PUBLIC_VIEWS | frozenset({
    'asset_list', 'asset_detail', 'asset_detail_json', 'pc_task_page', 'pc_task_stats',
    'access_record_list',
    'person_detail',
    'computer_analysis_list', 'computer_log_list',
    'computer_log_detail', 'computer_analysis_detail', 'computer_error_list',
    'task_list', 'task_detail', 'alert_list', 'alert_detail',
    'dashboard_tasks', 'operations_ip_lookup',
    'table_export', 'table_export_scoped', 'domain_account_list', 'domain_account_detail',
    'domain_computer_list', 'domain_computer_detail', 'domain_group_list', 'domain_group_detail',
    'domain_account_detail_json', 'domain_computer_detail_json', 'domain_group_detail_json',
    'inspection_records', 'error_records', 'record_list', 'record_detail',
    'infrastructure_inspection_detail', 'analysis_problem_list',
    'inspection_problem_list',
    'operations_overview', 'operations_overview_data', 'operations_overview_node',
    'ip_management', 'maintenance_list',
    'ai_page', 'ai_chat', 'ai_history', 'ai_reset',
    'topology_data', 'topology_batches', 'topology_interfaces', 'topology_links', 'topology_evidence',
})
AUTH_VIEWS = frozenset({
    'login', 'logout', 'admin_password_reset', 'password_reset_done',
    'password_reset_confirm', 'password_reset_complete',
})
# 探活端点：部署脚本不登录，所以必须匿名可达。它只回 200/503 与原因，
# 不查业务数据、不回任何配置；一旦它开始回别的东西，就该按视图重新授权。
HEALTH_VIEWS = frozenset({'healthz'})
SAFE_METHODS = frozenset({'GET', 'HEAD', 'OPTIONS'})


def can_read_private(user):
    return bool(user.is_authenticated and user.is_active)


def is_admin(user):
    return bool(can_read_private(user) and (user.is_staff or user.is_superuser))


def is_superuser(user):
    return bool(can_read_private(user) and user.is_superuser)


def can_edit_profile(user, profile):
    """巡检/PC 分析配置的编辑权：管理员只能改自己建的，超级管理员不受限。

    created_by 为空的老配置（迁移前的）没有归属人，只有超级管理员能动。
    profile 为 None 表示还没建配置，弹窗里只在新建，编辑权限不适用。
    """
    if profile is None:
        return False
    if not is_admin(user):
        return False
    if user.is_superuser:
        return True
    return profile.created_by_id is not None and profile.created_by_id == user.pk


def can_delete_profile(user, profile):
    """删除只有超级管理员可以。profile 为 None 表示还没建配置，没有可删的。"""
    return bool(profile is not None and is_superuser(user))


def can_edit_policy(user, policy):
    """告警策略的编辑权：管理员只能改自己建的，超级管理员不受限。

    和 can_edit_profile 同一套规则；policy 为 None 表示还没建策略（新建）。
    """
    if policy is None:
        return is_admin(user)
    if not is_admin(user):
        return False
    if user.is_superuser:
        return True
    return policy.created_by_id is not None and policy.created_by_id == user.pk


def can_delete_policy(user, policy):
    """删除策略只有超级管理员可以；默认策略永远不能删。"""
    if policy is None or policy.is_default:
        return False
    return is_superuser(user)


def can_cancel_task(user, task):
    """谁有权中断任务。

    - 超级管理员：任何任务
    - 普通管理员 / 普通用户：只有自己发起的
    - 定时或命令行发起（requested_by 为空）：只有超级管理员
    """
    if not can_read_private(user):
        return False
    if user.is_superuser:
        return True
    return task.requested_by_id is not None and task.requested_by_id == user.pk


def access_context(request):
    return {'can_administer': is_admin(request.user),
            'can_view_private': can_read_private(request.user)}


def admin_required(view):
    @wraps(view)
    def protected(request, *args, **kwargs):
        if not can_read_private(request.user):
            return redirect_to_login(request.get_full_path(), settings.LOGIN_URL)
        if not is_admin(request.user):
            return HttpResponseForbidden('此功能仅管理员可使用。')
        return view(request, *args, **kwargs)
    return protected


class AccessMiddleware(MiddlewareMixin):
    def process_view(self, request, view_func, view_args, view_kwargs):
        match = request.resolver_match
        if match.namespace == 'admin':
            # Django's admin site independently enforces staff/model permissions.
            return None
        name = match.url_name
        if request.path.startswith('/api/'):
            # 前缀不等于 DRF：ai_assistant 的 13 个端点是普通函数视图，不是 ViewSet。
            # 想把这里改成「只放行 DRF」是不行的——ai_chat 是 POST 且 reader 可用，
            # 落到下面「非安全方法必须管理员」那条会被 403，问答页直接坏掉。
            # 所以整段放行，代价是：**/api/ 下新加的非 DRF 视图必须自带
            # @login_required 或 @admin_required**，这是它唯一的保护。
            # tests/api 里的匿名访问用例会在漏掉装饰器时报出来。
            return None
        if name == 'pc_log_upload':
            # Endpoint enforces a write-only bearer token, independently of sessions.
            return None
        if name in AUTH_VIEWS or name in HEALTH_VIEWS:
            return None
        if is_admin(request.user):
            return None
        if not can_read_private(request.user):
            if request.method in SAFE_METHODS and name in PUBLIC_VIEWS:
                from .public_views import public_response
                return public_response(request, name, view_kwargs)
            return redirect_to_login(request.get_full_path(), settings.LOGIN_URL)
        if request.method not in SAFE_METHODS or name not in READER_VIEWS:
            return HttpResponseForbidden('此功能仅管理员可使用。')
        return None

    def process_response(self, request, response):
        # Never let a shared/browser cache reuse a private page after logout.
        add_never_cache_headers(response)
        patch_vary_headers(response, ('Cookie',))
        return response

