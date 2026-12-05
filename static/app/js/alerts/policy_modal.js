/* 策略弹窗：模板与等级只属于「选中的那个通知方式」。
   一条策略可以绑多个渠道，弹窗里按渠道各渲染了一组模板框；不联动的话
   用户会看到三组一模一样的输入框，不知道填哪一组。这里按选择切显隐，
   并且把没显示的整组禁用，避免连带提交别的渠道的值。 */
(function () {
    'use strict';

    /* 勾了哪些通知方式，就显示哪些渠道的模板行；没勾的整组禁用，
       免得连带提交别的渠道的值。 */
    function sync(modal) {
        if (!modal) return;
        const checked = new Set(
            Array.from(modal.querySelectorAll('input[name="channels"]:checked'))
                .map(input => input.value));
        modal.querySelectorAll('[data-alert-policy-template-row]').forEach(row => {
            const enabled = checked.has(row.dataset.alertPolicyTemplateRow);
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

    /* 顶上那个「策略」下拉：选谁就编辑谁。
       换的是整张表单的编辑对象（默认策略 / 某条具名策略 / 新建），整张表单
       要按新对象重算，所以重新取一次弹窗内容——但只在弹窗里换，不整页重载：
       整页刷新会把列表、滚动位置、筛选条件一起冲掉，用户会觉得"窗口重启了"。
       有 AppModalTransport 就局部替换，没有（老浏览器/脚本异常）才退回导航。 */
    function switchPolicy(select) {
        const url = new URL(window.location.href);
        url.searchParams.set('alert_modal', 'policy');
        const value = select.value;
        if (value === 'default') {
            url.searchParams.delete('alert_policy');
            url.searchParams.delete('alert_new');
        } else if (value === 'new') {
            url.searchParams.delete('alert_policy');
            url.searchParams.set('alert_new', '1');
        } else {
            url.searchParams.set('alert_policy', value);
            url.searchParams.delete('alert_new');
        }
        const modal = select.closest('.modal');
        const navigate = window.AppModalTransport && window.AppModalTransport.navigate;
        if (modal && typeof navigate === 'function') {
            navigate(modal, url.toString());
            return;
        }
        window.location.assign(url.toString());
    }

    function bind(doc) {
        doc.addEventListener('change', event => {
            const modal = event.target?.closest?.('#alertPolicyModal');
            if (!modal) return;
            if (event.target.matches('input[name="channels"]')) { sync(modal); return; }
            if (event.target.matches('[data-alert-policy-picker]')) switchPolicy(event.target);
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
