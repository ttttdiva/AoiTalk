(() => {
  // Only rendered, public UI. No fetch, cookies, private endpoints or auth workarounds.
  const channelPattern = /^https:\/\/claude\.ai\/duet\/chan_[A-Za-z0-9]+$/;
  const usageUrl = 'https://claude.ai/new#settings/usage';
  const accountUrl = 'https://claude.ai/new';
  let accountProof = null;
  const fail = code => { throw new Error(code); };
  const text = el => (el?.innerText || el?.textContent || '').trim();
  // Match the established Browser adapter's rendered accessible label,
  // including adjacent text nodes (e.g. account name followed by plan).
  const normalize = value => String(value || '').replace(/\s+/g, ' ').trim();
  function labelText(el) {
    if (!el) return '';
    if (!document.createTreeWalker) return normalize(text(el));
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let value = '', node, visited = 0;
    while ((node = walker.nextNode()) && visited++ < 12000 && value.length < 1000) {
      const parent = node.parentElement;
      if (parent && !parent.closest('input,textarea,select,[contenteditable],script,style,[hidden],[aria-hidden="true"]')
          && parent.getClientRects().length && getComputedStyle(parent).visibility !== 'hidden')
        value += ' ' + node.textContent;
    }
    return normalize(value);
  }
  const name = el => normalize(el?.getAttribute('aria-label') ||
    (el?.getAttribute('aria-labelledby') || '').split(/\s+/)
      .map(id => labelText(el?.getRootNode?.().getElementById?.(id) || document.getElementById(id))).join(' ').trim() ||
    Array.from(el?.labels || []).map(labelText).join(' ') ||
    el?.getAttribute('placeholder') || el?.getAttribute('title') || labelText(el));
  const visible = el => !!el?.isConnected && el.getClientRects().length > 0 &&
    getComputedStyle(el).visibility !== 'hidden' &&
    (!el.checkVisibility || el.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}));
  const all = selector => Array.from(document.querySelectorAll(selector)).filter(visible);
  const unique = (list, error) => list.length === 1 ? list[0] : fail(error);
  const names = {
    weekly: ['Claude Duet クレジット', 'Claude Duet credits', 'Claude Duet Credits'],
    daily: ['24 時間の上限', '24時間の上限', '24-hour limit', '24-Hour Limit'],
    send: ['送信', 'Send', 'Send message'],
    extra: ['使用クレジット', 'Usage credits', '追加使用量', '追加の使用量', '追加利用', 'Extra usage', 'Extra Usage'],
  };
  const exact = (el, list) => list.includes(name(el));
  function verifyAccount(account) {
    if (typeof account !== 'string' || !account || account.length > 200)
      fail('duet_account_unconfigured');
    // Require the exact owner-approved visible account label, not a cookie or token.
    const matches = all('button,[role="button"],[role="menuitem"]')
      .filter(el => name(el) === normalize(account));
    if (matches.length !== 1) fail('duet_account_unverified');
  }
  function verifyPage(url) {
    if (location.href.replace(/\/$/, '') !== url ||
        !(url === usageUrl || url === accountUrl || channelPattern.test(url))) fail('duet_page_changed');
    if (document.visibilityState !== 'hidden') fail('duet_tab_active');
  }
  const amount = /\$([\d,]+(?:\.\d+)?)\s*\/\s*\$([\d,]+(?:\.\d+)?)/;
  function meter(labels) {
    let candidates = all('[role="meter"],meter,[role="progressbar"],progress').filter(el => exact(el, labels));
    if (!candidates.length) {
      candidates = all('h1,h2,h3,h4,[role="heading"],label,p,span,div')
        .filter(el => labels.includes(labelText(el)) && !el.children.length);
    }
    if (candidates.length !== 1) return null;
    const el = candidates[0];
    let value = el.getAttribute('aria-valuetext') || '';
    let scope = el.parentElement;
    // Limit to a small meter container; never return arbitrary surrounding text.
    for (let i = 0; scope && i < 6 && !amount.test(value); ++i, scope = scope.parentElement) {
      const candidate = text(scope);
      const pairs = [...candidate.matchAll(new RegExp(amount.source, 'g'))];
      if (candidate.length > 600 || pairs.length > 1) break;
      if (pairs.length === 1) value = candidate;
    }
    const m = amount.exec(value);
    if (!m) return null;
    const used = Number(m[1].replace(/,/g, '')), limit = Number(m[2].replace(/,/g, ''));
    if (!Number.isFinite(used) || !Number.isFinite(limit) || used < 0 || limit <= 0) return null;
    // The existing backend recognizes only verified reset strings. No reset is invented.
    let reset = '';
    for (let parent = el.parentElement, i = 0; parent && i < 6; parent = parent.parentElement, ++i) {
      const t = text(parent);
      if (t.length > 600 || [...t.matchAll(new RegExp(amount.source, 'g'))].length > 1) break;
      const lines = t.split(/\n/).filter(line => /リセット|reset/i.test(line));
      if (lines.length === 1) { reset = lines[0].slice(0, 180); break; }
    }
    return {used, limit, reset};
  }
  function quota() {
    const weekly = meter(names.weekly), daily = meter(names.daily);
    if (!weekly) fail('duet_weekly_unverified');
    // Base UI renders a switch and a hidden form input for the same control.
    const toggles = all('[role="switch"],input[type="checkbox"]').filter(el =>
      el.getAttribute('aria-hidden') !== 'true' && exact(el, names.extra));
    const toggle = toggles.length === 1 ? toggles[0] : null;
    const aria = toggle?.getAttribute('aria-checked');
    const mirror = toggle?.parentElement?.querySelector?.('input[type="checkbox"][aria-hidden="true"]');
    const extraOff = !!toggle && (!mirror || mirror.checked === false) && (aria === 'false'
      ? toggle.tagName !== 'INPUT' || toggle.checked === false
      : aria === null && toggle.tagName === 'INPUT' && toggle.checked === false);
    const extraOn = !!toggle && (aria === 'true' || toggle.checked === true);
    const noLimit = !daily && all('p,span,label').some(el =>
      ['24時間の上限なし', '24 時間の上限なし', 'No 24-hour limit'].includes(text(el)));
    const planUsage = /現在、Claude\s*Duet\s*ではプランの利用上限が使われ/.test(document.body.innerText);
    return {weekly, daily, no_daily_limit: noLimit, plan_usage: planUsage,
      extra_usage_off: extraOff ? true : extraOn ? false : null};
  }
  const editorSelector = 'textarea,input[type="text"],[contenteditable="true"]';
  function composer() {
    return unique(all(editorSelector)
      .filter(el => /^(?:#[\p{L}\p{M}\p{N}_-]+へのメッセージ|Message #[\p{L}\p{M}\p{N}_-]+)$/u.test(
        name(el) || el.getAttribute('placeholder') || '')),
      'duet_composer_unverified');
  }
  function sendControl(el) {
    const form = el.closest('form,[role="form"]');
    if (el.form && el.form !== form) return {failure:'duet_composer_boundary'};
    // A channel editor can be a textbox without a form. Stop at the first
    // local send control, never search the channel, history or another form.
    const boundary = 'body,main,nav,aside,dialog,[role="main"],[role="navigation"],[role="dialog"],[role="log"],' +
      '[role="group"][aria-label],[role="group"][aria-labelledby]';
    let scope = form || el.parentElement;
    for (let depth = 0; scope && depth < 6; depth++, scope = scope.parentElement) {
      if (!form) {
        if (scope.matches(boundary) || scope.querySelector(boundary + ',form,[role="form"]'))
          return {failure:'duet_composer_boundary'};
        const editors = scope.querySelectorAll(editorSelector);
        if (editors.length !== 1 || editors[0] !== el) return {failure:'duet_composer_ambiguous'};
      }
      const buttons = Array.from(scope.querySelectorAll('button,[role="button"]'))
        .filter(candidate => visible(candidate) && exact(candidate, names.send));
      if (buttons.length || form) {
        const button = buttons[0];
        if (buttons.length !== 1 || (button.form && button.form !== form))
          return {failure:'duet_send_unverified'};
        return {button};
      }
    }
    return {failure:'duet_form_unverified'};
  }
  const draft = el => typeof el.value === 'string' ? el.value : text(el);
  const busy = () => all('[role="status"],[aria-live], [role="alert"]').some(el =>
    /^(?:作業中、Claude が入力中です|Claude is typing.*|Claude is working.*)$/i.test(text(el)));
  function groups() {
    // Match the accessibility groups observed for Duet, never generic page text.
    return all('[role="group"][aria-label],[role="group"][aria-labelledby]')
      .map(el => ({el, label: name(el)}))
      .filter(row => row.label === 'Claude' || /^(?:あなた：|You:)/.test(row.label));
  }
  function correlated(marker) {
    const rows = groups(), ref = 'AoiTalk task reference: ' + marker;
    const userRows = rows.map((row, i) => /^(?:あなた：|You:)/.test(row.label) &&
      (row.label.includes(ref) || text(row.el).includes(ref)) ? i : -1).filter(i => i >= 0);
    if (userRows.length > 1) fail('duet_duplicate_reference');
    if (!userRows.length) return {sent: false, answer: null};
    const replies = [];
    for (const row of rows.slice(userRows[0]+1)) {
      if (/^(?:あなた：|You:)/.test(row.label)) fail('duet_interleaved_turn');
      if (row.label === 'Claude') replies.push(text(row.el));
    }
    const begin = 'DUET_BEGIN_' + marker, end = 'DUET_END_' + marker;
    const matches = replies.filter(value => value.split(begin).length === 2 && value.split(end).length === 2)
      .map(value => value.match(new RegExp('(?:^|\\n)' + begin + '[ \\t]*\\r?\\n([\\s\\S]*?)\\r?\\n' + end + '[ \\t]*(?:$|\\n)')))
      .filter(Boolean);
    if (matches.length > 1) fail('duet_duplicate_answer');
    return {sent: true, answer: !busy() && matches.length === 1 ? matches[0][1].trim() || null : null};
  }
  // Read only a visible system notice. Text quoted inside a conversation
  // or the channel sidebar cannot change whether the pinned channel sends.
  function verifyChannelWritable() {
    const archiveNotice = /^(?:this channel (?:is|has been) archived|channel (?:is |has been )?archived|(?:this )?channel is read-only|(?:\u3053\u306e)?\u30c1\u30e3\u30f3\u30cd\u30eb\u306f\u30a2\u30fc\u30ab\u30a4\u30d6(?:\u3055\u308c\u307e\u3057\u305f|\u3055\u308c\u3066\u3044\u307e\u3059|\u6e08\u307f\u3067\u3059))[.!。]?$/i;
    const notices = all('[role="status"],[role="alert"],[role="banner"],h1,h2,p');
    if (notices.some(el => !el.closest?.('nav,aside,[role="navigation"],[role="group"][aria-label],[role="group"][aria-labelledby]')
        && archiveNotice.test(text(el).replace(/\s+/g, ' ').trim()
            .replace(/\s*メッセージを送信するには、\s*アーカイブを解除してください[.!。]?$/u, '').trim()))) {
      fail('duet_channel_archived');
    }
  }
  function selectedModel() {
    const controls = all('[data-testid="duet-model-selector"],[data-testid="duet-selected-model"],' +
      '[role="combobox"][aria-label="Model"],[role="combobox"][aria-label="\u30e2\u30c7\u30eb"],' +
      'button[aria-label^="Model: "],button[aria-label^="\u30e2\u30c7\u30eb: "]');
    const exact = new Set();
    for (const el of controls) {
      if (el.closest?.('nav,aside,[role="menu"],[role="listbox"],[role="group"][aria-label],[role="group"][aria-labelledby]') ||
          el.getAttribute('aria-expanded')==='true') continue;
      const labels = [name(el),normalize(text(el))].map(v=>v.replace(/^(?:Model|\u30e2\u30c7\u30eb):\s*/i,''));
      if (labels.some(v=>/^(?:Claude )?Opus 5\.6$/i.test(v)))exact.add('claude-opus-5-6');
    }
    return exact.size===1 ? [...exact][0] : null;
  }
  function verifySelectedModel(expected) {
    if (expected && selectedModel()!==expected) fail('duet_selected_model_unverified');
  }
  function ready() {
    verifyChannelWritable();
    const el = composer();
    if (el.disabled || el.readOnly || el.getAttribute('aria-disabled') === 'true' ||
        el.getAttribute('aria-readonly') === 'true') fail('duet_composer_unverified');
    if (busy()) fail('duet_busy');
    if (draft(el)) fail('duet_unsent_draft');
    return el;
  }
  globalThis.__aoitalkDuetBrowser = (action, params) => {
    verifyPage(params.url);
    if (action === 'account') {
      accountProof = null;
      if (params.url !== accountUrl) fail('duet_page_changed');
      verifyAccount(params.account_label);
      accountProof = {account:params.account_label, at:Date.now()};
      return {account_verified:true};
    }
    if (action === 'quota') {
      if (params.url !== usageUrl || accountProof?.account !== params.account_label ||
          Date.now() - accountProof.at > 30000 || Date.now() < accountProof.at)
        fail('duet_account_unverified');
      const result = quota();
      // Let the worker retry while credit controls hydrate. Only a final
      // reading consumes the proof, and partial meters never leave the page.
      if (params.wait_for_credits && result.extra_usage_off === null && !result.plan_usage)
        fail('duet_credits_pending');
      accountProof = null;
      return result;
    }
    if (!channelPattern.test(params.url)) fail('duet_page_changed');
    verifyAccount(params.account_label);
    if (action === 'ready') { ready(); return {ready: true, selected_model:selectedModel()}; }
    if (!/^[a-f0-9]{32}$/.test(params.marker || '')) fail('duet_marker_invalid');
    if (action === 'receive') return correlated(params.marker);
    if (action !== 'send') fail('duet_action_invalid');
    const el = ready();
    verifySelectedModel(params.expected_model);
    if (correlated(params.marker).sent) fail('duet_duplicate_reference');
    const message = params.message;
    if (typeof message !== 'string' || !message || message.length > 90000 ||
        !message.includes('AoiTalk task reference: ' + params.marker)) fail('duet_message_invalid');
    const {button, failure} = sendControl(el);
    if (failure) fail(failure); // Only these pre-input failures prove no dispatch.
    // No focus(), keyboard/mouse events, tab activation or window manipulation.
    // If the app rejects synthetic input, leave the draft for reconciliation.
    if (typeof el.value === 'string') {
      const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, message);
    } else {
      el.textContent = message;
    }
    el.dispatchEvent(new InputEvent('input', {bubbles: true, inputType: 'insertText', data: message}));
    verifyPage(params.url);
    verifyAccount(params.account_label);
    verifyChannelWritable();
    verifySelectedModel(params.expected_model);
    if (draft(el) !== message || !visible(el) || !visible(button) ||
        sendControl(el).button !== button || button.disabled ||
        button.getAttribute('aria-disabled') === 'true' || busy()) fail('duet_draft_preserved');
    button.click(); // one dispatch only; uncertain outcomes must not be replayed.
    return {dispatched: true};
  };
})();
