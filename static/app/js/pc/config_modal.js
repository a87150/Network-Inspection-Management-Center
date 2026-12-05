/* PC 分析配置弹窗的局部行为。
   「重置」= 丢掉未保存的改动、按服务端当前保存的值重来，弹窗不关：整页重载，
   带回 task_modal=profile 与当前选中的 task_profile，服务端重新渲染弹窗内容并自动打开。
   「选择配置」切换后用 AppModalTransport.navigate 重取弹窗内容，和巡检配置弹窗一致。 */
(function () {
    'use strict';

    function modalUrl(win) {
        var url = new URL(win.location.href);
        url.searchParams.set('task_modal', 'profile');
        var modal = win.document.getElementById('profileConfigModal');
        var select = modal ? modal.querySelector('[data-pc-profile-switch]') : null;
        if (select && select.value) url.searchParams.set('task_profile', select.value);
        return url.toString();
    }

    /* 「重置」由 common/config_modal.js 统一处理，这里只管切换配置。 */

    document.addEventListener('change', function (event) {
        var select = event.target.closest && event.target.closest('[data-pc-profile-switch]');
        if (!select) return;
        var navigate = window.AppModalTransport && window.AppModalTransport.navigate;
        if (typeof navigate !== 'function') {
            window.location.assign(modalUrl(window));
            return;
        }
        navigate(select.closest('.modal'), modalUrl(window));
    });
}());
