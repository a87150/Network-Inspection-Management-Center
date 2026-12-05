(function (factory) {
    'use strict';

    const controller = factory();
    if (typeof module === 'object' && module.exports) module.exports = controller;
    if (typeof document !== 'undefined') {
        document.addEventListener('DOMContentLoaded', () => {
            controller.installConfirmDialog(document, window.bootstrap);
        });
    }
}(function () {
    'use strict';

    function installConfirmDialog(documentRoot, bootstrapApi) {
        const modal = documentRoot.getElementById('appConfirmModal');
        const message = modal?.querySelector('[data-confirm-text]');
        const confirmButton = modal?.querySelector('[data-confirm-submit]');
        if (!modal || !message || !confirmButton || !bootstrapApi?.Modal) return null;

        const modalController = bootstrapApi.Modal.getOrCreateInstance(modal);
        const bypass = new WeakSet();
        let pending = null;

        documentRoot.addEventListener('submit', (event) => {
            /* 已经被别的处理器接管（弹窗 transport、表格工作区）就不要再弹确认框：
               那些处理器已经把 POST 发出去了，这个框只是装饰，点「取消」拦不住任何东西。 */
            if (event.defaultPrevented) return;
            const form = event.target;
            if (!form?.dataset?.confirmMessage || bypass.has(form)) {
                if (form) bypass.delete(form);
                return;
            }
            event.preventDefault();
            pending = {form, submitter: event.submitter};
            message.textContent = form.dataset.confirmMessage;
            modalController.show();
        });

        confirmButton.addEventListener('click', () => {
            if (!pending) return;
            const {form, submitter} = pending;
            pending = null;
            bypass.add(form);
            /* requestSubmit 会再触发一次 submit：form_ajax 那边因为表单带
               data-confirm-message 会跳过它，结果退回原生提交、整页刷新。
               留一个「这次已经确认过」的标记，让 ajax 处理器接手。 */
            form.dataset.confirmApproved = '1';
            modalController.hide();
            form.requestSubmit(submitter || undefined);
        });
        modal.addEventListener?.('hidden.bs.modal', () => { pending = null; });
        return modalController;
    }

    return {installConfirmDialog};
}));
