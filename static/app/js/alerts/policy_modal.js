/* 策略弹窗：模板与等级只属于「选中的那个通知方式」。
   一条策略只绑一个渠道，但弹窗里按渠道各渲染了一组模板框；不联动的话
   用户会看到三组一模一样的输入框，不知道填哪一组。这里按选择切显隐，
   并且把没显示的整组禁用，避免连带提交别的渠道的值。 */
(function () {
    'use strict';

    function sync(modal) {
        if (!modal) return;
        const select = modal.querySelector('select[name="channel"]');
        if (!select) return;
        const value = select.value;
        modal.querySelectorAll('[data-alert-policy-template-row]').forEach(row => {
            const enabled = value !== '' && row.dataset.alertPolicyTemplateRow === value;
            row.hidden = !enabled;
            row.querySelectorAll('select, input, textarea').forEach(control => {
                control.disabled = !enabled;
            });
        });
    }

    /* 保存/删除成功后，页面派发 app:modal-updated。策略库不是
       data-table-workspace 那种可刷新表格，但它就是一块静态区，重取一次
       当前地址、把这一块换掉即可——列表不整页重载，新策略立刻出现。 */
    function refreshLibrary(doc) {
        const win = doc.defaultView;
        const root = doc.querySelector('[data-policy-library]');
        if (!win || !root) return;
        win.fetch(win.location.href, {credentials: 'same-origin'})
            .then(response => (response.ok ? response.text() : ''))
            .then(html => {
                if (!html) return;
                const fresh = new win.DOMParser()
                    .parseFromString(html, 'text/html')
                    .querySelector('[data-policy-library]');
                if (fresh && root.isConnected) root.replaceWith(fresh);
            })
            .catch(() => {});
    }

    function bind(doc) {
        doc.addEventListener('change', event => {
            const modal = event.target?.closest?.('#alertPolicyModal');
            if (!modal) return;
            if (event.target.matches('select[name="channel"]')) sync(modal);
        });
        // 弹窗内容是局部替换来的，替换后要按当前选择重新同步一次。
        doc.addEventListener('shown.bs.modal', event => {
            if (event.target?.id === 'alertPolicyModal') sync(event.target);
        });
        doc.addEventListener('app:modal-updated', () => refreshLibrary(doc));
        if (doc.readyState === 'loading') {
            doc.addEventListener('DOMContentLoaded', () => sync(doc.getElementById('alertPolicyModal')));
        } else {
            sync(doc.getElementById('alertPolicyModal'));
        }
    }

    if (typeof module === 'object' && module.exports) module.exports = {bind, sync};
    if (typeof window !== 'undefined') window.AppAlertPolicyModal = {bind, sync};
    if (typeof document !== 'undefined') bind(document);
}());
