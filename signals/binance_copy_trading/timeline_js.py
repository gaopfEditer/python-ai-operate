# coding=utf-8
"""币安带单详情页：Tab 切换与时间线抽取（Chrome CDP execute_script）。"""

# 币安 Tab 为 div.bn-tab[role=tab]；勿用「操作记录」模糊匹配（会误点「仓位历史记录」）。
CLICK_LATEST_OPS_TAB_JS = """
return (function () {
  const TARGET = '最新操作记录';
  const lists = document.querySelectorAll('.bn-tab-list.bn-tab-list__default');
  for (const list of lists) {
    const tabs = list.querySelectorAll('.bn-tab[role="tab"], [role="tab"].bn-tab');
    for (const t of tabs) {
      const txt = (t.textContent || '').replace(/\\s+/g, '').trim();
      if (txt === TARGET) {
        t.click();
        t.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
        return true;
      }
    }
    for (const t of tabs) {
      const txt = (t.textContent || '').replace(/\\s+/g, '').trim();
      if (txt.indexOf(TARGET) >= 0) {
        t.click();
        return true;
      }
    }
  }
  const pane = document.getElementById('bn-tab-2');
  if (pane && (pane.textContent || '').indexOf(TARGET) >= 0) {
    pane.click();
    return true;
  }
  return false;
})();
"""

EXTRACT_TIMELINE_JS = """
return (function () {
  const out = [];
  const pane =
    document.querySelector('#bn-tab-pane-2:not([hidden])') ||
    document.querySelector('.bn-tab-pane.active:not([hidden])') ||
  null;
  const nodes = pane
    ? pane.querySelectorAll('div.item.flex')
    : document.querySelectorAll(
        '#bn-tab-pane-2 .item.flex, .bn-tab-pane.active .item.flex'
      );
  nodes.forEach(function (node) {
    const time = ((node.querySelector('.time') || {}).textContent || '').trim();
    const typeEl = node.querySelector('.RecordType, [class*="RecordType"]');
    const action = (typeEl ? typeEl.textContent : '').trim();
    let body = '';
    const typeCol = node.querySelector('.type');
    if (typeCol) {
      const clone = typeCol.cloneNode(true);
      const rt = clone.querySelector('.RecordType, [class*="RecordType"]');
      if (rt) rt.remove();
      body = (clone.textContent || '').replace(/\\s+/g, ' ').trim();
    } else {
      body = (node.textContent || '').replace(/\\s+/g, ' ').trim();
    }
    if (!time && !action && !body) return;
    out.push({ time_label: time, action_type: action, body: body });
  });
  return out;
})();
"""

SCROLL_TIMELINE_JS = """
return (function () {
  const pane =
    document.querySelector('#bn-tab-pane-2:not([hidden])') ||
    document.querySelector('.bn-tab-pane.active') ||
    document.querySelector('[class*="timeline"]');
  const scrollEl = pane || document.scrollingElement;
  if (scrollEl) {
    const prev = scrollEl.scrollTop;
    scrollEl.scrollTop = scrollEl.scrollHeight;
    if (scrollEl.scrollTop !== prev) {
      return { scrolled: true, top: scrollEl.scrollTop };
    }
  }
  const y = window.scrollY;
  window.scrollTo(0, document.body.scrollHeight);
  return { scrolled: window.scrollY !== y, top: window.scrollY };
})();
"""

TAB_PROBE_JS = """
return (function () {
  const list = document.querySelector('.bn-tab-list.bn-tab-list__default');
  if (!list) return { hasList: false, tabs: [] };
  return {
    hasList: true,
    tabs: [...list.querySelectorAll('[role="tab"]')].map(function (t) {
      return {
        text: (t.textContent || '').trim(),
        selected: t.getAttribute('aria-selected') === 'true',
      };
    }),
    items: document.querySelectorAll('div.item.flex').length,
  };
})();
"""