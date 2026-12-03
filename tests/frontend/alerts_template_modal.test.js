'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');

let controller = {};
try {
    controller = require('../../static/app/js/alerts/template_modal.js');
} catch (_error) {
    controller = {};
}

test('insertAtCaret inserts at the caret without replacing the rest', () => {
    let fired = 0;
    let focused = false;
    const field = {
        value: '前文后文',
        selectionStart: 2,
        selectionEnd: 2,
        setRangeText(text, start, end) {
            this.value = this.value.slice(0, start) + text + this.value.slice(end);
        },
        dispatchEvent() { fired += 1; },
        focus() { focused = true; },
    };

    assert.equal(controller.insertAtCaret(field, '{task_status}'), true);
    assert.equal(field.value, '前文{task_status}后文');
    assert.equal(fired, 1, '要派发 input，别的地方靠它感知改动');
    assert.equal(focused, true);
});

test('insertAtCaret replaces the selected span', () => {
    const field = {
        value: 'abcXYZdef',
        selectionStart: 3,
        selectionEnd: 6,
        setRangeText(text, start, end) {
            this.value = this.value.slice(0, start) + text + this.value.slice(end);
        },
        dispatchEvent() {},
        focus() {},
    };

    controller.insertAtCaret(field, '{task_name}');
    assert.equal(field.value, 'abc{task_name}def');
});

test('insertAtCaret falls back to appending when there is no caret', () => {
    const field = {
        value: '已有正文',
        dispatchEvent() {},
        focus() {},
    };

    controller.insertAtCaret(field, '{total}');
    assert.equal(field.value, '已有正文{total}');
});

test('notification template modal loads settings in the current dialog', () => {
    assert.equal(typeof controller.installTemplateModalLoader, 'function');
    const listeners = new Map();
    const document = {addEventListener(type, listener) { listeners.set(type, listener); }};
    const modal = {id: 'alertTemplateModal', dataset: {templateSettingsUrl: '/alerts/template/'}};
    const calls = [];

    controller.installTemplateModalLoader(document, {
        navigate(value, url) { calls.push([value, url]); },
    });
    listeners.get('show.bs.modal')({target: modal});

    assert.deepEqual(calls, [[modal, '/alerts/template/']]);
});
