import '@testing-library/jest-dom/vitest';

import { cleanup, configure } from '@solidjs/testing-library';
import { afterEach } from 'vitest';
import { clearFeedback } from './src/shell/copyFeedback';

// globals: false では自動クリーンアップが登録されないため明示する。
afterEach(() => {
  cleanup();
  clearFeedback();
});

// jsdom does not implement modal top-layer handling. Only the open state and events are modeled here.
// Keyboard focus and background interaction are verified in the browser.
if (!HTMLDialogElement.prototype.showModal) {
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
}
if (!HTMLDialogElement.prototype.close) {
  HTMLDialogElement.prototype.close = function (value = '') {
    if (!this.open) return;
    this.returnValue = value;
    this.open = false;
    this.dispatchEvent(new Event('close'));
  };
}

// A screen loaded on demand can take over a second while the machine is busy.
configure({ asyncUtilTimeout: 5000 });
