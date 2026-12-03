(function (factory) {
    'use strict';

    const controller = factory();
    if (typeof module === 'object' && module.exports) module.exports = controller;
    if (typeof document !== 'undefined') {
        controller.installTemplateModalLoader(document, window.AppModalTransport);
    }
}(function () {
    'use strict';

    /* 在光标处插入，替换掉可能的选中段；没有光标就追加到末尾。 */
    function insertAtCaret(field, text) {
        if (!field) return false;
        const start = typeof field.selectionStart === 'number'
            ? field.selectionStart : String(field.value || '').length;
        const end = typeof field.selectionEnd === 'number' ? field.selectionEnd : start;
        if (typeof field.setRangeText === 'function') {
            field.setRangeText(text, start, end, 'end');
        } else {
            const value = String(field.value || '');
            field.value = value.slice(0, start) + text + value.slice(end);
        }
        field.dispatchEvent(new Event('input', {bubbles: true}));
        field.focus();
        return true;
    }

    function installTemplateModalLoader(documentRoot, modalTransport) {
        documentRoot.addEventListener('show.bs.modal', event => {
            const modal = event.target;
            if (modal.id !== 'alertTemplateModal') return;
            modalTransport?.navigate(modal, modal.dataset.templateSettingsUrl);
        });

        /* 字段旁的「插入变量」：插到光标处，不覆盖已填内容。
           以前变量是单独一块只读代码，只能手抄。 */
        documentRoot.addEventListener('click', event => {
            const button = event.target.closest('[data-insert-variable]');
            if (!button) return;
            const field = button.ownerDocument?.getElementById(button.dataset.insertInto);
            if (!field) return;
            insertAtCaret(field, '{' + button.dataset.insertVariable + '}');
        });

        /* 下拉切换模板：换一整版弹窗内容，框不关、地址栏不动。 */
        documentRoot.addEventListener('change', event => {
            const picker = event.target.closest('[data-template-switch]');
            if (!picker) return;
            const modal = picker.closest('.modal');
            if (!modal) return;
            const base = modal.dataset.templateSettingsUrl;
            if (!base) return;
            const target = picker.value === 'new'
                ? base + '?new=1'
                : base + '?template=' + encodeURIComponent(picker.value);
            modalTransport?.navigate(modal, target);
        });
    }

    return {installTemplateModalLoader, insertAtCaret};
}));