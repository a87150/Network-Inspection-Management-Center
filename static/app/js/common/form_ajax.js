/* 模态框表单的 fetch 提交。
   失败时把错误留在框里，成功后关弹窗 + 页内刷新表格 + 派发 app:modal-updated，
   地址栏保持不动。普通表单（没有 data-form-ajax）不受影响。 */
(function () {
    'use strict';

    function flashText(html) {
        try {
            var page = new DOMParser().parseFromString(html, 'text/html');
            return String(page.querySelector('[data-flash-message]')?.textContent || '').trim();
        } catch (_error) {
            return '';
        }
    }

    /* 保存成功：关掉弹窗，页内换掉表格内容，并通知页面自己重取。
       payload.keepOpen 是「操作成功了但不要关窗」：删除模板之后弹窗要留在原地、
       换成剩下的模板继续编辑，关掉窗口反而是把用户赶出去。 */
    /* 配置类弹窗要「保存完还留在原地」：用户大概率接着改下一项，弹窗一关
       就得重新找到入口、重新选中那条配置。提示放在弹窗顶部，四秒后淡出。 */
    function showNotice(form, message) {
        var modal = form.closest('.modal');
        var host = modal ? modal.querySelector('.modal-body') : null;
        if (!host) return;
        var box = modal.querySelector('[data-form-ajax-notice]');
        if (!box) {
            box = document.createElement('div');
            box.className = 'alert alert-success py-2';
            box.setAttribute('role', 'status');
            box.setAttribute('data-form-ajax-notice', '');
            host.insertBefore(box, host.firstChild);
        }
        box.textContent = message;
        box.hidden = false;
        clearTimeout(box._noticeTimer);
        box._noticeTimer = setTimeout(function () { box.hidden = true; }, 4000);
    }

    function refreshTables(doc, win) {
        var controller = win.AppTableWorkspace;
        if (doc.querySelector('[data-table-workspace]')
            && typeof controller?.refreshTableWorkspaces === 'function') {
            var storage = null;
            try {
                storage = win.localStorage;
            } catch (_error) {
                storage = null;
            }
            controller.refreshTableWorkspaces(doc, win.location.href, storage, win);
        }
    }

    function afterSave(form, message, payload) {
        var doc = form.ownerDocument || document;
        var win = doc.defaultView || window;
        var modal = form.closest('.modal');
        var region = doc.getElementById('app-live-region');
        /* data-form-ajax-stay-open：保存成功只提示，不关窗也不换内容。 */
        if (form.dataset.formAjaxStayOpen !== undefined) {
            showNotice(form, message || '已保存。');
            refreshTables(doc, win);
            /* 服务端可以在 JSON 里给 redirect 指定「保存后落在哪一条」。带
               stay-open 的表单原来直接 return，把它丢了：新建策略保存成功却
               停在「新建」空表单上，再点一次保存就会重复建一条。 */
            var stayTo = payload && payload.redirect;
            if (modal && stayTo && win.AppModalTransport?.navigate) {
                /* force 绕过草稿复用，否则弹窗会拿回保存前那份内容。 */
                win.AppModalTransport.navigate(modal, stayTo, {force: true});
            }
            doc.dispatchEvent(new win.CustomEvent('app:modal-updated', {detail: {modal: modal || null}}));
            return;
        }
        /* 删除类操作统一「确认后执行、执行完留在弹窗里」：表单一律带
           data-confirm-message 和 data-keep-open，服务端回 JSON 时也可以用
           keepOpen 覆盖。留在弹窗里靠重载当前地址，用户接着改剩下的那条。 */
        var keepOpen = (payload && payload.keepOpen) || form.dataset.keepOpen !== undefined;
        if (keepOpen) {
            if (region && message) region.textContent = message;
            var reloadTo = (payload && payload.reload) || form.getAttribute('action');
            if (modal && reloadTo && win.AppModalTransport?.navigate) {
                win.AppModalTransport.navigate(modal, reloadTo);
            }
            return;
        }
        if (modal) win.bootstrap?.Modal.getInstance?.(modal)?.hide();
        var region = doc.getElementById('app-live-region');
        if (region && message) region.textContent = message;
        var controller = win.AppTableWorkspace;
        if (doc.querySelector('[data-table-workspace]')
            && typeof controller?.refreshTableWorkspaces === 'function') {
            var storage = null;
            try {
                storage = win.localStorage;
            } catch (_error) {
                storage = null;
            }
            controller.refreshTableWorkspaces(doc, win.location.href, storage, win);
        }
        doc.dispatchEvent(new win.CustomEvent('app:modal-updated', {detail: {modal: modal || null}}));
    }

    function errorBox(form) {
        /* .modal-body 是表单的祖先，querySelector 只查后代，原来这里永远 fallback
           到 form 本身，删除表单那种 flex 行会把错误框挤成一个小方块。 */
        var body = form.closest('.modal')?.querySelector('.modal-body') || form;
        var box = body.querySelector('[data-form-ajax-errors]');
        if (!box) {
            box = document.createElement('div');
            box.className = 'alert alert-danger';
            box.setAttribute('role', 'alert');
            box.setAttribute('data-form-ajax-errors', '');
            body.insertBefore(box, body.firstChild);
        }
        return box;
    }

    function showErrors(form, title, errors) {
        var box = errorBox(form);
        box.textContent = '';
        var heading = document.createElement('strong');
        heading.textContent = title;
        box.appendChild(heading);
        if (errors.length) {
            var list = document.createElement('ul');
            list.className = 'mb-0';
            errors.forEach(function (message) {
                var item = document.createElement('li');
                item.textContent = message;
                list.appendChild(item);
            });
            box.appendChild(list);
        }
        box.scrollIntoView({ block: 'nearest' });
    }

    function clearErrors(form) {
        var box = form.querySelector('[data-form-ajax-errors]');
        if (box) {
            box.remove();
        }
    }

    document.addEventListener('submit', function (event) {
        var form = event.target.closest('form[data-form-ajax]');
        if (!form) {
            return;
        }
        /* 需要二次确认的表单先交给 confirm_dialog：这里抢先发 POST 的话，
           用户点「取消」也拦不住已经发出去的请求。用户点过「确认」之后
           confirm_dialog 会打上 confirmApproved，这时才由这里发请求——
           否则表单退回原生提交，整页刷新。 */
        if (form.dataset.confirmMessage !== undefined
            && form.dataset.confirmApproved === undefined) {
            return;
        }
        delete form.dataset.confirmApproved;
        event.preventDefault();
        /* 用 event.submitter：保存按钮可能在 form 之外、靠 form= 属性关联
           （告警模板、PC 配置、巡检项设置三处真模板都是这样）。这时
           querySelector('[type="submit"]') 要么拿到 null（防重复完全失效，
           双击就发两份 POST），要么拿到表单里另一个 submit（比如「测试发送」），
           禁用的是根本没在提交的那个按钮。 */
        var submitter = event.submitter || form.querySelector('[type="submit"]');
        if (submitter) {
            if (submitter.disabled) {
                return;
            }
            submitter.disabled = true;
        }
        clearErrors(form);
        /* 按钮可以用 formaction 覆盖表单地址（「保存并测试连接」就是这样）。
           地址一律走 getAttribute：表单里出现同名控件（如 <input name="action">）时，
           HTMLFormElement 的 action 属性会被那个控件遮蔽，读出来是 "[object HTMLInputElement]"。 */
        var url = (submitter && submitter.getAttribute('formaction'))
            || form.getAttribute('action')
            || form.action;
        fetch(url, {
            method: 'POST',
            body: new FormData(form),
            headers: { 'X-Form-Ajax': '1' },
            credentials: 'same-origin',
        }).then(function (response) {
            var type = response.headers.get('content-type') || '';
            if (type.indexOf('application/json') === -1) {
                /* 非 JSON 不等于成功：视图未捕获异常是 500 HTML，CSRF 拒绝是 403 HTML，
                   反代/网关错误是 502 HTML。原来一律走 afterSave，用户填的内容随
                   弹窗关闭消失，界面一句提示都没有。先看状态码再决定。 */
                if (!response.ok) {
                    return response.text().then(function () {
                        showErrors(form, '保存失败', [
                            '服务器返回 ' + response.status + '，内容未保存，请重试或联系管理员。',
                        ]);
                    });
                }
                /* 成功：服务端重定向到了带 flash 消息的页面，只取那条消息播报。 */
                return response.text().then(function (html) {
                    afterSave(form, flashText(html));
                });
            }
            return response.json().then(function (payload) {
                if (payload.ok) {
                    afterSave(form, payload.message || '', payload);
                    return;
                }
                showErrors(form, '保存失败', payload.errors || []);
            });
        }).catch(function () {
            showErrors(form, '保存失败', ['网络异常，请重试。']);
        }).then(function () {
            if (submitter) {
                submitter.disabled = false;
            }
        });
    });
})();
