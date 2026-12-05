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

        /* 「通知时机」切到单设备时，变量集要跟着换：汇总的 {task_name} 在设备
           模板里是未知变量，选错了保存会被拒。两套列表都渲染在页面里，这里只切显隐。 */
        documentRoot.addEventListener('change', event => {
            if (!event.target.matches('[name="trigger"]')) return;
            const scope = event.target.closest('.modal') || documentRoot;
            const wanted = event.target.value;
            scope.querySelectorAll('[data-variable-trigger]').forEach(list => {
                list.classList.toggle('d-none', list.dataset.variableTrigger !== wanted);
            });
            scope.querySelectorAll('[data-preset-trigger]').forEach(group => {
                group.classList.toggle('d-none', group.dataset.presetTrigger !== wanted);
            });
        });

        /* 「简洁示例 / 详细示例」直接把内容填进字段，不用再猜档位和自定义谁优先。 */
        documentRoot.addEventListener('click', event => {
            const button = event.target.closest('[data-preset-title]');
            if (!button) return;
            const scope = button.closest('.modal') || documentRoot;
            const title = scope.querySelector('[name="title_template"]');
            const body = scope.querySelector('[name="body_template"]');
            if (title) title.value = button.dataset.presetTitle;
            if (body) body.value = button.dataset.presetBody;
        });

        /* 模板改了以后，页面上其他弹窗的模板下拉还是页面加载时渲染的旧列表，
           不刷新就看不到新建的模板——告警策略、巡检配置都有这个问题。

           不能用 app:modal-updated 来判定：modal_transport 每次换内容都会派发它，
           打开弹窗时也会触发，跟着刷新就会变成「弹窗闪一下就关」。
           改成记下「这次打开里提交过表单」，在弹窗关闭之后再刷新。 */
        let submitted = false;
        documentRoot.addEventListener('submit', event => {
            if (event.target?.closest?.('#alertTemplateModal')) submitted = true;
        });
        documentRoot.addEventListener('hidden.bs.modal', event => {
            if (event.target?.id !== 'alertTemplateModal' || !submitted) return;
            submitted = false;
            documentRoot.defaultView?.location.reload();
        });

        /* 切换会整版替换弹窗内容，没保存的修改会一起没掉。
           先问一句再切，取消就把下拉拨回原来那一条。 */
        function originalValue(picker) {
            const option = Array.from(picker.options).find(item => item.defaultSelected);
            return option ? option.value : picker.value;
        }
        function isDirty(form) {
            return Array.from(form.elements).some(element => {
                if (!element.name || element.type === 'hidden' || element.type === 'submit') return false;
                if (element.tagName === 'SELECT') {
                    const option = Array.from(element.options).find(item => item.defaultSelected);
                    return element.value !== (option ? option.value : '');
                }
                if (element.type === 'checkbox' || element.type === 'radio') {
                    return element.checked !== element.defaultChecked;
                }
                return element.value !== element.defaultValue;
            });
        }
        /* 下拉切换模板：换一整版弹窗内容，框不关、地址栏不动。 */
        documentRoot.addEventListener('change', event => {
            const picker = event.target.closest('[data-template-switch]');
            if (!picker) return;
            const modal = picker.closest('.modal');
            if (!modal) return;
            const base = modal.dataset.templateSettingsUrl;
            if (!base) return;
            const form = modal.querySelector('#alert-template-form');
            if (form && isDirty(form)) {
                const confirmed = documentRoot.defaultView?.confirm(
                    '当前模板的修改还没保存，切换后这些修改会丢失。确定切换吗？');
                if (!confirmed) {
                    picker.value = originalValue(picker);
                    return;
                }
            }
            const target = picker.value === 'new'
                ? base + '?new=1'
                : base + '?template=' + encodeURIComponent(picker.value);
            modalTransport?.navigate(modal, target);
        });
    }

    return {installTemplateModalLoader, insertAtCaret};
}));