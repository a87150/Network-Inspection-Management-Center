/* 配置类弹窗底部的「重置」：丢掉未保存的改动，按服务端当前保存的值重来。
   为什么不复用 AppModalTransport.navigate：它按 contentKey 命中就把当前 DOM
   原样放回去（那是给「切换配置」省草稿用的），拿它做重置等于什么都没改。
   所以整页重载，并带回"当前在编辑哪一个"的参数，让服务端重新渲染弹窗内容、
   页面加载后自动重新打开——视觉上就是「弹窗没关、内容复原」。 */
(function () {
    'use strict';

    function resetUrl(win) {
        var url = new URL(win.location.href);
        var config = win.document.querySelector('.inspection-config-modal.show');
        if (config) {
            url.searchParams.set('task_modal', 'profile');
            var profile = config.querySelector(
                '[data-pc-profile-switch], [data-profile-switch], #config-profile');
            if (profile && profile.value) url.searchParams.set('task_profile', profile.value);
            return url.toString();
        }
        var policy = win.document.querySelector('#alertPolicyModal.show');
        if (policy) {
            url.searchParams.set('alert_modal', 'policy');
            var picker = policy.querySelector('[data-alert-policy-picker]');
            if (picker) {
                if (picker.value === 'new') {
                    url.searchParams.set('alert_new', '1');
                    url.searchParams.delete('alert_policy');
                } else if (picker.value === 'default') {
                    url.searchParams.delete('alert_policy');
                    url.searchParams.delete('alert_new');
                } else {
                    url.searchParams.set('alert_policy', picker.value);
                    url.searchParams.delete('alert_new');
                }
            }
            return url.toString();
        }
        return url.toString();
    }

    document.addEventListener('click', function (event) {
        var button = event.target.closest && event.target.closest('[data-config-reset]');
        if (!button) return;
        event.preventDefault();
        window.location.assign(resetUrl(window));
    });
}());
