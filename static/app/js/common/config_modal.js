/* 配置类弹窗底部的「重置」：把表单里的字段清空，回到"还没填"的状态。

   注意它不读服务端、也不改数据库：点完还得点「保存」才会写。
   和"撤销改动"不是一回事——撤销是回到上次保存的内容，这里是清空。

   有一类字段要留住，否则重置会变成"切换对象"：
   - 配置下拉（策略/分析配置/巡检配置）保持当前选中，用户是在清空这一条的字段；
   - hidden 字段（csrf、policy_id、profile_id、next）必须留，清了就保存到错误的地方。
   清空后派发 change，让依赖选择联动的区块（模板行、定时方式等）跟着更新。 */
(function () {
    'use strict';

    var IDENTITY_SELECTOR = [
        '[data-alert-policy-picker]',
        '[data-pc-profile-switch]',
        '[data-profile-switch]',
        '#config-profile',
        '#task-profile',
    ].join(',');

    function clearErrors(modal) {
        modal.querySelectorAll('[data-form-ajax-errors], [data-form-ajax-notice]').forEach(function (box) {
            box.remove();
        });
    }

    function clearFields(modal) {
        var keepSelect = new Map();
        modal.querySelectorAll(IDENTITY_SELECTOR).forEach(function (select) {
            keepSelect.set(select, select.value);
        });
        modal.querySelectorAll('input, select, textarea').forEach(function (field) {
            if (field.type === 'hidden' || field.type === 'submit'
                || field.type === 'button' || field.type === 'reset') return;
            if (keepSelect.has(field)) return;
            if (field.type === 'file') return;
            if (field.type === 'checkbox' || field.type === 'radio') {
                field.checked = false;
                return;
            }
            if (field.tagName === 'SELECT') {
                var blank = Array.from(field.options).find(function (option) { return option.value === ''; });
                field.value = blank ? '' : (field.options.length ? field.options[0].value : '');
                return;
            }
            field.value = '';
        });
        keepSelect.forEach(function (value, select) { select.value = value; });
        clearErrors(modal);
        // 只给真正变过的控件派发 change，让联动区块（模板行、定时方式）跟上。
        // 配置下拉必须排除：它的值没变，而 policy_modal.js 的 change 监听会把它
        // 当成"切换策略"，重新取一次内容——刚清空的字段会被原样打回来。
        modal.querySelectorAll('input, select, textarea').forEach(function (field) {
            if (field.type === 'hidden' || keepSelect.has(field)) return;
            field.dispatchEvent(new Event('change', { bubbles: true }));
        });
    }

    document.addEventListener('click', function (event) {
        var button = event.target.closest && event.target.closest('[data-config-reset]');
        if (!button) return;
        event.preventDefault();
        var modal = button.closest('.modal');
        if (modal) clearFields(modal);
    });
}());
