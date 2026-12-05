/* 配置类弹窗底部的「重置」：丢掉未保存的改动，按服务端当前保存的值重来。

   两条路：
   1) 弹窗是用 data-modal-load 打开过的（PC/巡检/告警策略这类）——
      modal.dataset.loadedUrl 记着当初那个地址，直接 {force:true} 重新取一次，
      弹窗不关、列表不动、滚动位置不变。force 会跳过草稿复用，否则等于没重置。
   2) 弹窗是随页面一起渲染的（通知渠道、问题等级这类）—— 只能整页重载，
      但重载后要把它重新打开，否则用户看到的是"点重置把窗口点没了"。
      ？open_modal=<id> 就是干这个的，打开后顺手从地址栏抹掉。 */
(function () {
    'use strict';

    var OPEN_PARAM = 'open_modal';

    function resetUrl(win, modal) {
        var url = new URL(win.location.href);
        var config = win.document.querySelector('.inspection-config-modal.show');
        if (config) {
            url.searchParams.set('task_modal', 'profile');
            var profile = config.querySelector(
                '[data-pc-profile-switch], [data-profile-switch], #config-profile');
            if (profile && profile.value) url.searchParams.set('task_profile', profile.value);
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
        }
        if (modal && modal.id) url.searchParams.set(OPEN_PARAM, modal.id);
        return url.toString();
    }

    function reopenFromUrl(win) {
        var id = new URL(win.location.href).searchParams.get(OPEN_PARAM);
        if (!id) return;
        var element = win.document.getElementById(id);
        var Modal = win.bootstrap && win.bootstrap.Modal;
        var url = new URL(win.location.href);
        url.searchParams.delete(OPEN_PARAM);
        win.history.replaceState({}, '', url.toString());
        if (element && Modal) Modal.getOrCreateInstance(element).show();
    }

    document.addEventListener('click', function (event) {
        var button = event.target.closest && event.target.closest('[data-config-reset]');
        if (!button) return;
        event.preventDefault();
        var win = button.ownerDocument.defaultView || window;
        var modal = button.closest('.modal');
        var transport = win.AppModalTransport;
        if (modal && modal.dataset.loadedUrl && transport
            && typeof transport.navigate === 'function') {
            transport.navigate(modal, modal.dataset.loadedUrl, { force: true });
            return;
        }
        win.location.assign(resetUrl(win, modal));
    });

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', function () { reopenFromUrl(window); });
    } else {
        reopenFromUrl(window);
    }
}());
