# coding=utf-8
"""币安广场 CDP 发布：文本 + 图片 + 视频（需 Chrome 已登录）。"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from public.platforms.cdp_common import (
    connect_cdp,
    invalidate_cdp_driver,
    current_href,
    find_file_inputs,
    human_pause,
    ensure_site_navigation,
    navigate_or_activate,
    normalize_media_paths,
    open_url_new_tab,
    sanitize_typed_text,
    split_media,
    type_text_human,
    wait_landed,
)

logger = logging.getLogger(__name__)

DEFAULT_SQUARE_URL = "https://www.binance.com/zh-CN/square"

_COMPOSE_LABELS = (
    "发帖",
    "发布",
    "发帖子",
    "写点什么",
    "分享你的想法",
    "Share your idea",
    "Create post",
    "Post",
    "New post",
    "发推",
    "发动态",
)

_SUBMIT_LABELS = (
    "发布",
    "发文",
    "发帖",
    "发送",
    "发表",
    "确认发布",
    "立即发布",
    "Post",
    "Publish",
    "Submit",
    "Send",
    "Post now",
    "Share",
)

_PLATFORM_SITE = {
    "binance_square": (("binance.com",), ("/square",)),
    "okx": (("okx.com",), ("/orbit",)),
    "bitget": (("bitget.com",), ("/insights",)),
    "gate": (("gate.com",), ("/post",)),
}

_PLATFORM_COMPOSE_EXTRA = {
    "okx": ("发文", "发动态", "写动态"),
    "bitget": ("发动态", "发布动态", "写动态", "动态", "Share"),
    "gate": ("分享您的看法", "发帖", "发布"),
}

_PLATFORM_SUBMIT_EXTRA = {
    "okx": ("确认发布", "确认", "发送动态", "Post now", "Submit"),
    "bitget": ("确认发布", "确认", "Post", "Submit", "发送", "发表"),
    "gate": ("发布", "Post", "Publish"),
}

_PLATFORM_POST_MARKERS = {
    "binance_square": ("/square/post/",),
    "okx": ("/orbit/post/", "/orbit/insight/"),
    "bitget": ("/insights/", "/post/", "/article/"),
    "gate": ("/post/", "/square/", "/feed/"),
}

_DISMISS_COOKIE_JS = r"""
(function() {
  const words = ['接受', '同意', 'Allow', 'Accept', 'OK', '确定', 'Got it'];
  const nodes = document.querySelectorAll('button, a, [role="button"]');
  for (const el of nodes) {
    const t = (el.innerText || el.textContent || '').trim();
    if (!t || t.length > 24) continue;
    if (words.some(w => t === w || t.includes(w))) {
      try { el.click(); return true; } catch (_) {}
    }
  }
  return false;
})();
"""

_FIND_COMPOSE_JS = r"""
// 找「打开发文框」的按钮：节点本身不能是 contenteditable。
// 之前在 base 里 mix 了 placeholder 兜底，结果把广场上的"分享你的想法"输入框当作 compose，
// 点击它不会真的开弹框。因此严格限定：button/[role=button]/a + 文本命中。
const labels = arguments[0];
function visible(el) {
  if (!el || !el.getBoundingClientRect) return false;
  const r = el.getBoundingClientRect();
  if (r.width < 8 || r.height < 8) return false;
  const st = window.getComputedStyle(el);
  if (st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity) < 0.05) return false;
  return true;
}
function badLink(el) {
  if (el.tagName !== 'A') return false;
  const h = (el.getAttribute('href') || el.href || '').toLowerCase();
  if (!h || h === '#' || h.startsWith('javascript:')) return false;
  const bad = ['ventures', '/trade', '/learn', '/support', '/about', '/download', '/campaign'];
  return bad.some(b => h.includes(b));
}
function insideEditable(el) {
  let n = el;
  while (n) {
    if (n.isContentEditable || n.getAttribute && n.getAttribute('contenteditable') === 'true') return true;
    n = n.parentElement;
  }
  return false;
}
function rejectCompose(t) {
  const n = (t || '').replace(/\s+/g, '');
  if (n.includes('发布文章') || n.includes('发文章') || n.includes('写文章')) return true;
  if (n.includes('写洞察') && !n.includes('动态')) return true;
  return false;
}
function score(el) {
  const t = (el.innerText || el.textContent || el.getAttribute('aria-label') || '').trim();
  if (!t || t.length > 30) return 0;
  if (rejectCompose(t)) return 0;
  for (let i = 0; i < labels.length; i++) {
    const lab = labels[i];
    if (t === lab || t.replace(/\s+/g, '') === lab) return 150 - i;
    if (lab.length >= 2 && t.includes(lab)) return 100 - i;
  }
  return 0;
}
const candidates = Array.from(document.querySelectorAll('button, a, [role="button"], div[role="button"]'));
let best = null, bestSc = 0;
for (const el of candidates) {
  if (!visible(el) || badLink(el)) continue;
  if (insideEditable(el)) continue;  // 排除 contenteditable 内部的同名文本
  let sc = score(el);
  if (!sc) continue;
  if (el.tagName === 'BUTTON' || el.getAttribute('role') === 'button') sc += 15;
  if (sc > bestSc) { bestSc = sc; best = el; }
}
if (!best) return null;
best.setAttribute('data-pai-compose', '1');
return true;
"""

_FIND_OKX_COMPOSE_JS = r"""
function visible(el) {
  if (!el || !el.getBoundingClientRect) return false;
  const r = el.getBoundingClientRect();
  if (r.width < 8 || r.height < 8) return false;
  const st = window.getComputedStyle(el);
  if (st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity) < 0.05) return false;
  return true;
}
function inBadAnchor(el) {
  let n = el;
  while (n) {
    if (n.tagName === 'A') {
      const h = (n.getAttribute('href') || n.href || '').toLowerCase();
      if (!h || h === '#' || h.startsWith('javascript:')) {
        n = n.parentElement;
        continue;
      }
      if (h.includes('ventures')) return true;
      if (h.includes('/trade') || h.includes('/learn') || h.includes('/earn')) return true;
      if (h.includes('okx.com') && !h.includes('/orbit')) return true;
    }
    n = n.parentElement;
  }
  return false;
}
function norm(t) {
  return (t || '').trim().replace(/\s+/g, '');
}
const prefer = ['发文', '发动态'];
const selectors = ['button', '[role="button"]'];
let best = null, bestSc = 0;
for (const sel of selectors) {
  for (const el of document.querySelectorAll(sel)) {
    if (!visible(el) || inBadAnchor(el)) continue;
    if (el.tagName === 'A') continue;
    const t = norm(el.innerText || el.textContent || el.getAttribute('aria-label') || '');
    if (!t || t.length > 8) continue;
    for (let i = 0; i < prefer.length; i++) {
      if (t !== prefer[i]) continue;
      let sc = 300 - i * 10;
      if (el.tagName === 'BUTTON') sc += 20;
      if (sc > bestSc) { bestSc = sc; best = el; }
      break;
    }
  }
}
if (!best) return false;
best.setAttribute('data-pai-compose', '1');
return true;
"""

_FIND_BITGET_COMPOSE_JS = r"""
function visible(el) {
  if (!el || !el.getBoundingClientRect) return false;
  const r = el.getBoundingClientRect();
  if (r.width < 8 || r.height < 8) return false;
  const st = window.getComputedStyle(el);
  if (st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity) < 0.05) return false;
  return true;
}
function norm(t) {
  return (t || '').trim().replace(/\s+/g, '');
}
function label(el) {
  return norm(el.innerText || el.textContent || el.getAttribute('aria-label') || '');
}
function isArticleEntry(t) {
  if (!t) return true;
  const bad = ['发布文章', '发文章', '写文章', '写洞察', '长文', 'article', 'Article', '洞察'];
  if (bad.some((w) => t.includes(norm(w)))) return true;
  if (t.includes('文章') && !t.includes('动态')) return true;
  return false;
}
const prefer = ['发动态', '发布动态', '动态', '写动态', 'Post'];
let best = null, bestSc = 0;
for (const el of document.querySelectorAll('button, [role="button"], [role="tab"]')) {
  if (!visible(el)) continue;
  if ((el.tagName || '').toLowerCase() === 'a') continue;
  const t = label(el);
  if (!t || t.length > 16) continue;
  if (isArticleEntry(t)) continue;
  for (let i = 0; i < prefer.length; i++) {
    const p = norm(prefer[i]);
    if (t !== p && !t.includes(p)) continue;
    let sc = 400 - i * 15;
    if (el.tagName === 'BUTTON') sc += 25;
    if (sc > bestSc) { bestSc = sc; best = el; }
    break;
  }
}
if (!best) return false;
best.setAttribute('data-pai-compose', '1');
return true;
"""

_CLICK_BITGET_DYNAMIC_TAB_JS = r"""
function visible(el) {
  if (!el || !el.getBoundingClientRect) return false;
  const r = el.getBoundingClientRect();
  if (r.width < 4 || r.height < 4) return false;
  const st = window.getComputedStyle(el);
  if (st.display === 'none' || st.visibility === 'hidden') return false;
  return true;
}
function norm(t) { return (t || '').trim().replace(/\s+/g, ''); }
function bad(t) {
  if (!t) return true;
  if (t.includes('文章') && !t.includes('动态')) return true;
  return ['发布文章', '发文章', '写文章', '写洞察', '长文'].some((w) => t.includes(w));
}
const scope = document.querySelector('[role="dialog"], [class*="modal" i], [class*="Modal"]') || document.body;
for (const el of scope.querySelectorAll('button, [role="button"], [role="tab"], div, span')) {
  if (!visible(el)) continue;
  const t = norm(el.innerText || el.textContent || el.getAttribute('aria-label') || '');
  if (!t || t.length > 12 || bad(t)) continue;
  if (t === '发动态' || t === '动态' || t === '发布动态' || t === '写动态') {
    try { (el.closest('button,[role="button"],[role="tab"]') || el).click(); return true; } catch (_) {}
  }
}
return false;
"""

_FIND_BITGET_DYNAMIC_EDITOR_JS = r"""
function visible(el) {
  if (!el || !el.getBoundingClientRect) return false;
  const r = el.getBoundingClientRect();
  if (r.width < 24 || r.height < 8) return false;
  const st = window.getComputedStyle(el);
  if (st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity) < 0.05) return false;
  return true;
}
function hintText(el) {
  return (el.getAttribute('placeholder') || el.getAttribute('aria-label')
    || el.getAttribute('data-placeholder') || '').trim().toLowerCase();
}
function isTitleHint(el) {
  const h = hintText(el);
  return ['标题', 'title', 'topic', '主题', 'heading'].some(x => h.includes(x));
}
document.querySelectorAll('[data-pai-title]').forEach(el => el.removeAttribute('data-pai-title'));
document.querySelectorAll('[data-pai-editor]').forEach(el => el.removeAttribute('data-pai-editor'));
document.querySelectorAll('[data-pai-editor-root]').forEach(el => el.removeAttribute('data-pai-editor-root'));
let body = null, bodyArea = 0, bodyScore = 0;
for (const el of document.querySelectorAll(
  '[contenteditable="true"], .ProseMirror, [role="textbox"], textarea'
)) {
  if (!visible(el)) continue;
  if (isTitleHint(el)) continue;
  if (el.closest('[class*="title" i], [class*="Title"]')) continue;
  const tag = (el.tagName || '').toLowerCase();
  if (tag === 'input') continue;
  const h = hintText(el);
  let score = 0;
  if (h.includes('分享') || h.includes('看法') || h.includes('动态') || h.includes('share')) score += 80;
  const r = el.getBoundingClientRect();
  const area = r.width * r.height;
  if (area > bodyArea) { body = el; bodyArea = area; bodyScore = score; }
  else if (area === bodyArea && score > bodyScore) { body = el; bodyScore = score; }
}
if (!body) return false;
body.setAttribute('data-pai-editor', '1');
const root = body.closest('[class*="editor" i], [class*="Editor"], [role="dialog"]');
if (root) root.setAttribute('data-pai-editor-root', '1');
return true;
"""

_ACTIVATE_BITGET_DYNAMIC_JS = r"""
function visible(el) {
  if (!el || !el.getBoundingClientRect) return false;
  const r = el.getBoundingClientRect();
  if (r.width < 24 || r.height < 12) return false;
  const st = window.getComputedStyle(el);
  if (st.visibility === 'hidden' || st.display === 'none') return false;
  return true;
}
function hint(el) {
  return (el.getAttribute('placeholder') || el.getAttribute('aria-label') || '').toLowerCase();
}
const sels = [
  '[contenteditable="true"]',
  '.ProseMirror',
  'textarea',
  '[role="textbox"]',
];
for (const sel of sels) {
  for (const el of document.querySelectorAll(sel)) {
    if (!visible(el)) continue;
    const h = hint(el);
    if (h.includes('标题') || h.includes('title')) continue;
    if (el.closest('[class*="title" i], [class*="Title"]')) continue;
    if (h.includes('分享') || h.includes('看法') || h.includes('动态') || h.includes('share') || h.includes('idea')) {
      try { el.click(); el.focus(); } catch (_) {}
      el.setAttribute('data-pai-editor', '1');
      const root = el.closest('[class*="editor" i], [class*="compose" i]') || el.parentElement;
      if (root) root.setAttribute('data-pai-editor-root', '1');
      return true;
    }
  }
}
return false;
"""

_OKX_ENSURE_ORBIT_JS = r"""
try {
  const p = (location.pathname || '').toLowerCase();
  if (p.includes('/orbit')) return true;
} catch (_) {}
return false;
"""

_FIND_EDITOR_JS = r"""
function visible(el) {
  if (!el || !el.getBoundingClientRect) return false;
  const r = el.getBoundingClientRect();
  if (r.width < 24 || r.height < 12) return false;
  const st = window.getComputedStyle(el);
  if (st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity) < 0.05) return false;
  return true;
}
function markEditor(ed, root) {
  ed.setAttribute('data-pai-editor', '1');
  if (root) root.setAttribute('data-pai-editor-root', '1');
  return true;
}
function pickEditable(root) {
  if (!root || !visible(root)) return null;
  if (root.isContentEditable || root.getAttribute('contenteditable') === 'true') return root;
  return root.querySelector(
    '[contenteditable="true"], [role="textbox"], textarea, .ProseMirror, .ql-editor'
  );
}
// 币安新版发文弹框（short-editor）：
// 真实 DOM: <div class="short-editor-editor-wrapper focus css-15owl46">
//                           <div class="short-editor-content focus css-1ggi3f3">
//                             <div class="short-editor-editor ...">
//                               <div class="css-gdk4go">
//                                 <div class="json-article-editor ...">
//                                   <div data-pai-editor-root="1">
//                                     <div contenteditable="true" class="tiptap ProseMirror" data-pai-editor="1">...</div>
//                                   </div>
//                                 </div>
//                               </div>
//                             </div>
//                           </div>
//                         </div>
// .focus 在 .short-editor-editor-wrapper 和 .short-editor-content 上（弹框已开时有 focus class）
const BINANCE_MODAL_EDITOR = '.short-editor-editor-wrapper.focus .short-editor-inner [contenteditable="true"], .short-editor-editor-wrapper.focus .short-editor-inner .ProseMirror, .short-editor-content.focus [contenteditable="true"], .short-editor-content.focus .ProseMirror';
// OKX 入口（.composerEntry-vGyBD 里的入口编辑框）
const OKX_ENTRY_EDITOR = '.composerEntry-vGyBD [contenteditable="true"], .composerEntry-vGyBD .ProseMirror';
// 通用弹框内编辑器
const MODAL_EDITORS = '[role="dialog"] [contenteditable="true"], [role="dialog"] .ProseMirror, [class*="modal" i] [contenteditable="true"], [class*="PublishBox" i] [contenteditable="true"]';

// 1) 优先找币安编辑器（弹框 .focus class = 已开弹窗；否则是广场上方静态入口编辑器）
const binanceModalEd = document.querySelector('.short-editor-editor-wrapper [contenteditable="true"], .short-editor-editor-wrapper .ProseMirror, .short-editor-content [contenteditable="true"], .short-editor-content .ProseMirror');
if (binanceModalEd) {
  const root = binanceModalEd.closest('.short-editor-inner, [class*="short-editor" i]') || binanceModalEd.parentElement;
  return markEditor(binanceModalEd, root);
}
// 2) OKX 入口编辑器
const okxEd = document.querySelector('.composerEntry-vGyBD [contenteditable="true"], .composerEntry-vGyBD .ProseMirror');
if (okxEd) {
  return markEditor(okxEd, okxEd.closest('.composerEntry-vGyBD') || okxEd.parentElement);
}
// Gate 广场：入口即编辑器（和币安 short-editor / OKX composerEntry 同一套路）
// 真实 DOM: .editor-container.editor-container--page > .editor-compose > .editor-input-row
//            > .editor-container-wrapper > .editor-container-div[contenteditable=true]
//            旁路 span.editor-placeholder「分享您的看法」
const gateEd = document.querySelector(
  '.editor-container-div[contenteditable="true"], .editor-compose [contenteditable="true"], .editor-container--page [contenteditable="true"]'
);
if (gateEd && visible(gateEd)) {
  return markEditor(
    gateEd,
    gateEd.closest('.editor-container, .editor-container--page, .editor-compose') || gateEd.parentElement
  );
}
// 3) 通用 modal/dialog 内的编辑器
const MODAL_SEL = '[role="dialog"], [class*="modal" i], [class*="Modal"], [class*="drawer" i], [class*="popup" i], [class*="sheet" i], [class*="PublishBox" i], [class*="dialog" i]';
function pickInModal() {
  const roots = document.querySelectorAll(MODAL_SEL);
  for (const root of roots) {
    if (!visible(root)) continue;
    const ed = pickEditable(root);
    if (ed && visible(ed)) return { ed, root };
  }
  return null;
}
const inModal = pickInModal();
if (inModal) return markEditor(inModal.ed, inModal.root);
// 4) fallback: 没有真正的 modal/dialog，但页面有明显的编辑器（视口中部、宽度≥480）
//    → 说明弹框已开、只是没用 modal 容器包装
const vw = window.innerWidth || 1024;
const vh = window.innerHeight || 768;
const candidates = Array.from(document.querySelectorAll('[contenteditable="true"], .ProseMirror, .ql-editor, [role="textbox"], textarea'));
let best = null;
let bestScore = 0;
for (const ed of candidates) {
  if (!visible(ed)) continue;
  const r = ed.getBoundingClientRect();
  // 排除：页面顶部 fixed/sticky 区域（外边的小编辑器）
  const fix = window.getComputedStyle(ed).position;
  if (fix === 'fixed' && r.top < 100) continue;
  // 排除：宽度太小（侧栏小框）
  if (r.width < 280) continue;
  // 排除：在视口边缘外
  if (r.right < 200 || r.left > vw - 200) continue;
  // 排除：在顶部导航栏/侧栏（y < 80）
  if (r.top < 80) continue;
  // 排除：位置在屏幕上方 1/3 的 small 区域
  if (r.width < 400 && r.height < 80 && r.top < vh * 0.3) continue;
  // 评分：宽度大、靠中间、靠下（弹框一般在中部）
  const score = r.width * (r.top > vh * 0.2 ? 1.2 : 1) * (r.left > 100 && r.right < vw - 100 ? 1.5 : 1);
  if (score > bestScore) { best = ed; bestScore = score; }
}
if (best) return markEditor(best, best.closest('[role="dialog"],[class*="PublishBox" i]') || best.parentElement || best);
// 3) 否则标记为没找到（宁可返回 false 让上层去点左侧"发文"开弹框）
return false;
"""

_FIND_GATE_EDITOR_JS = r"""
function visible(el) {
  if (!el || !el.getBoundingClientRect) return false;
  const r = el.getBoundingClientRect();
  if (r.width < 24 || r.height < 8) return false;
  const st = window.getComputedStyle(el);
  if (st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity) < 0.05) return false;
  return true;
}
function markEditor(ed, root) {
  ed.setAttribute('data-pai-editor', '1');
  if (root) root.setAttribute('data-pai-editor-root', '1');
  return true;
}
document.querySelectorAll('[data-pai-editor]').forEach(el => el.removeAttribute('data-pai-editor'));
document.querySelectorAll('[data-pai-editor-root]').forEach(el => el.removeAttribute('data-pai-editor-root'));
const sels = [
  '.editor-container-div[contenteditable="true"]',
  '.editor-compose [contenteditable="true"]',
  '.editor-container--page [contenteditable="true"]',
  '.editor-container-wrapper [contenteditable="true"]',
];
for (const sel of sels) {
  const ed = document.querySelector(sel);
  if (!ed || !visible(ed)) continue;
  const root = document.querySelector('.editor-container--page')
    || ed.closest('.editor-container--page')
    || ed.closest('.editor-compose')?.parentElement
    || ed.parentElement;
  return markEditor(ed, root);
}
return false;
"""

_FIND_BITGET_TITLE_JS = r"""
function visible(el) {
  if (!el || !el.getBoundingClientRect) return false;
  const r = el.getBoundingClientRect();
  if (r.width < 24 || r.height < 8) return false;
  const st = window.getComputedStyle(el);
  if (st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity) < 0.05) return false;
  return true;
}
function hintText(el) {
  return (el.getAttribute('placeholder') || el.getAttribute('aria-label')
    || el.getAttribute('data-placeholder') || '').trim().toLowerCase();
}
function isTitleHint(el) {
  const h = hintText(el);
  return ['标题', 'title', 'topic', '主题', 'heading'].some(x => h.includes(x));
}
function markTitle(el) {
  el.setAttribute('data-pai-title', '1');
  return true;
}
for (const sel of [
  'input[placeholder*="标题" i]',
  'input[placeholder*="title" i]',
  'textarea[placeholder*="标题" i]',
  '[contenteditable="true"][placeholder*="标题" i]',
  '[contenteditable="true"][data-placeholder*="标题" i]',
  '[class*="title" i] input',
  '[class*="Title"] input',
  '[class*="title" i] textarea',
  '[class*="title" i] [contenteditable="true"]',
  '[class*="Title"] [contenteditable="true"]',
]) {
  for (const el of document.querySelectorAll(sel)) {
    if (visible(el)) return markTitle(el);
  }
}
const modal = document.querySelector('[role="dialog"], [class*="modal" i], [class*="Modal"]');
const scope = modal || document.body;
for (const el of scope.querySelectorAll('input[type="text"], input:not([type]), textarea, [contenteditable="true"]')) {
  if (!visible(el)) continue;
  if (isTitleHint(el)) return markTitle(el);
}
return false;
"""

_FIND_BITGET_FIELDS_JS = r"""
function visible(el) {
  if (!el || !el.getBoundingClientRect) return false;
  const r = el.getBoundingClientRect();
  if (r.width < 24 || r.height < 8) return false;
  const st = window.getComputedStyle(el);
  if (st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity) < 0.05) return false;
  return true;
}
function hintText(el) {
  return (el.getAttribute('placeholder') || el.getAttribute('aria-label')
    || el.getAttribute('data-placeholder') || '').trim().toLowerCase();
}
function isTitleHint(el) {
  const h = hintText(el);
  return ['标题', 'title', 'topic', '主题', 'heading'].some(x => h.includes(x));
}
document.querySelectorAll('[data-pai-title]').forEach(el => el.removeAttribute('data-pai-title'));
document.querySelectorAll('[data-pai-editor]').forEach(el => el.removeAttribute('data-pai-editor'));
document.querySelectorAll('[data-pai-editor-root]').forEach(el => el.removeAttribute('data-pai-editor-root'));
for (const sel of [
  'input[placeholder*="标题" i]',
  'input[placeholder*="title" i]',
  'textarea[placeholder*="标题" i]',
  '[contenteditable="true"][placeholder*="标题" i]',
  '[class*="title" i] input',
  '[class*="title" i] textarea',
  '[class*="title" i] [contenteditable="true"]',
]) {
  for (const el of document.querySelectorAll(sel)) {
    if (!visible(el)) continue;
    el.setAttribute('data-pai-title', '1');
    break;
  }
}
if (!document.querySelector('[data-pai-title="1"]')) {
  const modal = document.querySelector('[role="dialog"], [class*="modal" i], [class*="Modal"]');
  const scope = modal || document.body;
  for (const el of scope.querySelectorAll('input[type="text"], input:not([type]), textarea, [contenteditable="true"]')) {
    if (!visible(el)) continue;
    if (isTitleHint(el)) {
      el.setAttribute('data-pai-title', '1');
      break;
    }
  }
}
let body = null, bodyArea = 0;
for (const el of document.querySelectorAll(
  '[contenteditable="true"], .ProseMirror, [role="textbox"], textarea'
)) {
  if (!visible(el)) continue;
  if (el.getAttribute('data-pai-title') === '1') continue;
  if (el.closest('[class*="title" i], [class*="Title"]')) continue;
  if (isTitleHint(el)) continue;
  const r = el.getBoundingClientRect();
  const area = r.width * r.height;
  if (area > bodyArea) { body = el; bodyArea = area; }
}
if (!body) return false;
body.setAttribute('data-pai-editor', '1');
const root = body.closest('[class*="editor" i], [class*="Editor"], [role="dialog"]');
if (root) root.setAttribute('data-pai-editor-root', '1');
return true;
"""

_ACTIVATE_SHORT_EDITOR_JS = r"""
function visible(el) {
  if (!el || !el.getBoundingClientRect) return false;
  const r = el.getBoundingClientRect();
  if (r.width < 24 || r.height < 12) return false;
  const st = window.getComputedStyle(el);
  if (st.visibility === 'hidden' || st.display === 'none') return false;
  return true;
}
// 币安编辑器（弹框 .focus class = 已开弹窗；否则是广场上方静态入口编辑器）
const binanceEd = document.querySelector('.short-editor-editor-wrapper [contenteditable="true"], .short-editor-editor-wrapper .ProseMirror, .short-editor-content [contenteditable="true"], .short-editor-content .ProseMirror');
if (binanceEd) {
  try { binanceEd.click(); binanceEd.focus(); } catch (_) {}
  binanceEd.setAttribute('data-pai-editor', '1');
  (binanceEd.closest('.short-editor-inner') || binanceEd.parentElement).setAttribute('data-pai-editor-root', '1');
  return true;
}
// OKX 入口编辑器
const okxEd = document.querySelector('.composerEntry-vGyBD [contenteditable="true"], .composerEntry-vGyBD .ProseMirror');
if (okxEd) {
  try { okxEd.click(); okxEd.focus(); } catch (_) {}
  okxEd.setAttribute('data-pai-editor', '1');
  (okxEd.closest('.composerEntry-vGyBD') || okxEd.parentElement).setAttribute('data-pai-editor-root', '1');
  return true;
}
const gateEd = document.querySelector(
  '.editor-container-div[contenteditable="true"], .editor-compose [contenteditable="true"], .editor-container--page [contenteditable="true"]'
);
if (gateEd && visible(gateEd)) {
  try { gateEd.click(); gateEd.focus(); } catch (_) {}
  gateEd.setAttribute('data-pai-editor', '1');
  (document.querySelector('.editor-container--page') || gateEd.closest('.editor-container--page') || gateEd.parentElement).setAttribute('data-pai-editor-root', '1');
  return true;
}
const gateEntry = document.querySelector('.editor-compose, .editor-input-row, .editor-placeholder');
if (gateEntry && visible(gateEntry)) {
  try { gateEntry.click(); } catch (_) {}
  const after = document.querySelector('.editor-container-div[contenteditable="true"], .editor-compose [contenteditable="true"]');
  if (after && visible(after)) {
    try { after.focus(); } catch (_) {}
    after.setAttribute('data-pai-editor', '1');
    (document.querySelector('.editor-container--page') || after.closest('.editor-container--page') || after.parentElement).setAttribute('data-pai-editor-root', '1');
    return true;
  }
}
// 通用 modal
const MODAL_SEL = '[role="dialog"], [class*="modal" i], [class*="drawer" i], [class*="popup" i], [class*="PublishBox" i]';
function pickEditable(root) {
  if (!root || !visible(root)) return null;
  if (root.isContentEditable || root.getAttribute('contenteditable') === 'true') return root;
  return root.querySelector('[contenteditable="true"], [role="textbox"], textarea');
}
const modals = document.querySelectorAll(MODAL_SEL);
for (const m of modals) {
  if (!visible(m)) continue;
  const ed = pickEditable(m);
  if (!ed) continue;
  try { ed.click(); ed.focus(); } catch (_) {}
  ed.setAttribute('data-pai-editor', '1');
  m.setAttribute('data-pai-editor-root', '1');
  return true;
}
return false;
"""

_SET_EDITOR_TEXT_JS = r"""
const text = arguments[0];
const el = document.querySelector('[data-pai-editor="1"]');
if (!el) return false;
el.focus();
if (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT') {
  el.value = text;
  el.dispatchEvent(new Event('input', { bubbles: true }));
  el.dispatchEvent(new Event('change', { bubbles: true }));
} else {
  try {
    document.execCommand('selectAll', false, null);
    document.execCommand('insertText', false, text);
  } catch (_) {
    el.innerText = text;
  }
  el.dispatchEvent(new InputEvent('input', { bubbles: true, data: text }));
}
return true;
"""

_COUNT_EDITOR_MEDIA_JS = r"""
const prefer = arguments[0] || 'image';
const editor = document.querySelector('[data-pai-editor="1"]');
const host = (location.hostname || '').toLowerCase();
function countStagedImg(root, img, seenG) {
  if (!img || seenG.has(img) || !visible(img) || isUiIcon(img)) return false;
  const src = (img.getAttribute('src') || img.src || '').toLowerCase();
  if (!(src.startsWith('blob:') || src.startsWith('data:') || src.includes('upload')
      || src.includes('/api/file'))) return false;
  seenG.add(img);
  return true;
}
function countStagedInRoot(root) {
  if (!root) return 0;
  let gn = 0;
  const seenG = new Set();
  const bump = (img) => { if (countStagedImg(root, img, seenG)) gn++; };
  const boxes = root.querySelectorAll(
    '[class*="preview" i], [class*="thumb" i], [class*="upload" i], [class*="attach" i], '
    + '[class*="media-list" i], [class*="image-list" i], [class*="pic-list" i], [class*="staged" i]'
  );
  if (boxes.length) {
    for (const box of boxes) {
      for (const img of box.querySelectorAll('img')) bump(img);
    }
  }
  if (gn === 0) {
    for (const img of root.querySelectorAll('img')) bump(img);
  }
  for (const el of root.querySelectorAll('[style*="blob:"], [style*="data:image"]')) {
    const r = el.getBoundingClientRect();
    if (r.width > 48 && r.height > 48) gn++;
  }
  return gn;
}
const gateRoot = document.querySelector('.editor-container--page');
if (host.includes('gate.com') && gateRoot && prefer !== 'video') {
  return countStagedInRoot(gateRoot);
}
if (host.includes('bitget.com') && prefer !== 'video') {
  const bgRoot = document.querySelector('[data-pai-editor-root="1"]')
    || document.querySelector('[class*="publish" i] [class*="editor" i], [class*="composer" i], [class*="insight" i] [class*="edit" i]');
  if (bgRoot) return countStagedInRoot(bgRoot);
}
const root = (host.includes('gate.com') && gateRoot)
  ? gateRoot
  : (document.querySelector('[data-pai-editor-root="1"]')
    || (editor ? editor.closest('[role="dialog"], [class*="modal" i], [class*="editor" i], [class*="Editor"]') : null)
    || editor?.parentElement
    || document.body);
function visible(el) {
  if (!el || !el.getBoundingClientRect) return false;
  const r = el.getBoundingClientRect();
  return r.width > 24 && r.height > 24;
}
function isUiIcon(img) {
  const src = (img.getAttribute('src') || img.src || '').toLowerCase();
  const cls = String(img.className || '') + ' ' + (img.getAttribute('class') || '');
  if (src.includes('avatar') || src.includes('icon') || src.includes('logo') || src.includes('emoji')) return true;
  if (cls.includes('avatar') || cls.includes('icon') || cls.includes('logo')) return true;
  const r = img.getBoundingClientRect();
  if (r.width < 48 || r.height < 48) return true;
  return false;
}
let n = 0;
if (prefer === 'video') {
  for (const v of root.querySelectorAll('video')) {
    if (visible(v)) n++;
  }
  return n;
}
const seen = new Set();
for (const img of root.querySelectorAll('img')) {
  if (!visible(img) || isUiIcon(img)) continue;
  const src = (img.getAttribute('src') || img.src || '').toLowerCase();
  // 匹配所有动态加载的图片（blob、data URI、CDN 上传图）
  if (src.startsWith('blob:') || src.startsWith('data:') || src.includes('upload')
      || src.includes('cdn') || src.includes('media') || src.includes('/api/file')
      || src.includes('bitget') || src.includes('okex') || src.includes('binance')
      || src.includes('s3.') || src.includes('cloudfront')) {
    n++;
    seen.add(img);
  }
}
for (const el of root.querySelectorAll('[style*="blob:"], [style*="data:image"]')) {
  const r = el.getBoundingClientRect();
  if (r.width > 48 && r.height > 48) n++;
}
if (!host.includes('gate.com') && !host.includes('bitget.com')) {
  const edBox = editor ? editor.getBoundingClientRect() : null;
  for (const img of document.querySelectorAll('img')) {
    if (seen.has(img) || !visible(img) || isUiIcon(img)) continue;
    const src = (img.getAttribute('src') || img.src || '').toLowerCase();
    if (!(src.startsWith('blob:') || src.startsWith('data:') || src.includes('upload')
        || src.includes('/api/file') || src.includes('okex'))) continue;
    const r = img.getBoundingClientRect();
    if (r.width < 72 || r.height < 72) continue;
    if (!edBox || (r.top >= edBox.top - 40 && r.top <= edBox.bottom + 420)) n++;
  }
}
return n;
"""

_CLICK_MEDIA_BUTTON_JS = r"""
const prefer = arguments[0] || 'image';
const imageWords = ['图片', '图像', '添加图片', '上传图片', '上传本地图片', '本地图片', 'Photo', 'Image', '相册', 'Add image'];
const videoWords = ['视频', '添加视频', '上传视频', 'Video', 'Add video', '影片'];
const words = prefer === 'video' ? videoWords.concat(imageWords) : imageWords;
const hints = prefer === 'video'
  ? ['video', 'media', 'upload', 'attach']
  : ['image', 'photo', 'picture', 'upload', 'media', 'attach', 'album'];
function visible(el) {
  if (!el || !el.getBoundingClientRect) return false;
  const r = el.getBoundingClientRect();
  if (r.width < 8 || r.height < 8) return false;
  const st = window.getComputedStyle(el);
  if (st.visibility === 'hidden' || st.display === 'none') return false;
  return true;
}
function tryClick(el) {
  try { el.click(); return true; } catch (_) { return false; }
}
function matchBtn(el) {
  const t = (el.innerText || el.textContent || '').trim();
  const label = (el.getAttribute('aria-label') || el.getAttribute('title') || '').trim();
  const cls = String(el.className || '') + ' ' + (el.getAttribute('class') || '');
  const blob = (t + ' ' + label + ' ' + cls).toLowerCase();
  if (words.some(w => t.includes(w) || label.includes(w))) return true;
  return hints.some(h => blob.includes(h));
}
const gateIcon = prefer === 'video'
  ? document.querySelector('.editor-bar [data-icon-id="icon-CEX_Video2"]')
  : document.querySelector('.editor-bar [data-icon-id="icon-icon_image"]');
if (gateIcon) {
  const hit = gateIcon.closest('button, [role="button"], label') || gateIcon.parentElement;
  if (hit && tryClick(hit)) return true;
}
const root = document.querySelector('.editor-container--page')
  || document.querySelector('[data-pai-editor-root="1"]')
  || document.querySelector('[class*="short-editor"]');
const scopes = root ? [root, document] : [document];
for (const scope of scopes) {
  const nodes = scope.querySelectorAll('button, [role="button"], label');
  for (const el of nodes) {
    if (!visible(el)) continue;
    if (matchBtn(el) && tryClick(el)) return true;
  }
}
return false;
"""

_CLICK_EXACT_PUBLISH_JS = r"""
const allowDisabled = !!arguments[0];
function vis(el) {
  if (!el || !el.getBoundingClientRect) return false;
  const r = el.getBoundingClientRect();
  if (r.width < 8 || r.height < 8) return false;
  const st = window.getComputedStyle(el);
  if (st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity) < 0.05) return false;
  return true;
}
function disabled(el) {
  if (!el) return true;
  if (el.disabled) return true;
  if (el.getAttribute('aria-disabled') === 'true') return true;
  const st = window.getComputedStyle(el);
  if (st.pointerEvents === 'none') return true;
  if (/\bdisabled\b/i.test(String(el.className || ''))) return true;
  return false;
}
function isTab(el) {
  if (!el) return false;
  if (el.getAttribute('role') === 'tab') return true;
  if (el.closest('[role="tablist"]')) return true;
  const sel = el.getAttribute('aria-selected');
  if (sel === 'true' || sel === 'false') return true;
  return false;
}
function clickable(el) {
  return el.closest('button, [role="button"], [type="submit"], a, [class*="btn" i], [class*="button" i]') || el;
}
function ownShort(el) {
  // 优先读 aria-label/title（OKX/币安发布按钮的文本常在这里）
  const aria = (el.getAttribute('aria-label') || el.getAttribute('title') || '').replace(/\s+/g, '').trim();
  if (aria && aria.length <= 20) return aria;
  // 再读 innerText
  let t = '';
  for (const n of el.childNodes) {
    if (n.nodeType === 3) t += n.textContent || '';
  }
  t = (t || '').replace(/\s+/g, '').trim();
  if (t && t.length <= 20) return t;
  if (el.childElementCount === 1) {
    const c = el.firstElementChild;
    const ct = (c.innerText || c.textContent || '').replace(/\s+/g, '').trim();
    if (ct && ct.length <= 20) return ct;
  }
  const inner = (el.innerText || '').replace(/\s+/g, '').trim();
  if (inner && inner.length <= 20) return inner;
  return '';
}
function isPublishWord(t) {
  const n = (t || '').toLowerCase();
  // 编辑器外的「发文/发帖/发帖子/发动态」是开帖按钮，但币安广场新版编辑器内它就是提交按钮
  if (insideEditor && (t === '发文' || t === '发帖' || t === '发帖子' || t === '发动态')) return true;
  return n === '发布' || n === '发送' || n === '确认发布' || n === '立即发布'
    || n === 'post' || n === 'publish' || n === 'submit' || n === 'send' || n === 'postnow' || n === 'share'
    || t === '发布' || t === '发送' || t === 'Post' || t === 'Publish' || t === 'Send' || t === 'Share';
}
const _COMPOSE_WORDS = new Set(['发文','发帖','发帖子','发动态','写动态']);
const editor = document.querySelector('[data-pai-editor="1"]');
const markedRoot = document.querySelector('[data-pai-editor-root="1"]');
const cluster = (markedRoot && editor && markedRoot.contains(editor))
  ? markedRoot
  : (editor && editor.closest(
      '.editor-container--page, .editor-container, [role="dialog"], [class*="modal" i], [class*="drawer" i], [class*="popup" i], [class*="sheet" i], [class*="composer" i], [class*="short-editor"], [class*="editor" i], [class*="PublishBox" i], [class*="post-editor" i], [class*="draftEditor" i]'
    ));
// 判断是否已进入编辑器：①有 data-pai-editor 或 ②有常见编辑器类名
                const insideEditor = !!editor || !!(
                  document.querySelector('[class*="editor" i][class*="content" i]') ||
                  document.querySelector('[contenteditable="true"]') ||
                  document.querySelector('[role="textbox"]') ||
                  document.querySelector('[class*="short-editor" i]') ||
                  document.querySelector('[class*="composer" i]') ||
                  document.querySelector('[class*="ProseMirror" i]') ||
                  document.querySelector('[class*="PublishBox" i]') ||
                  document.querySelector('[class*="post-editor" i]') ||
                  document.querySelector('[class*="draftEditor" i]') ||
                  document.querySelector('[class*="editor-toolbar" i]') ||
                  document.querySelector('#shortPostEditorImageUploaderBox') ||
                  document.querySelector('#post-editor-more-icon')
                );
const roots = [];
if (cluster) roots.push(cluster);
if (editor && editor.parentElement) roots.push(editor.parentElement);
if (editor && editor.parentElement && editor.parentElement.parentElement) {
  roots.push(editor.parentElement.parentElement);
}
roots.push(document.body);
const seen = new Set();
const hits = [];
function consider(el) {
  if (!el || seen.has(el) || !vis(el) || isTab(el)) return;
  seen.add(el);
  const t = ownShort(el);
  if (!t) return;
  // 编辑器外的「发文/发帖/发帖子/发动态」是开帖按钮；编辑器内一律当作提交按钮（币安新版如此）
  if (!insideEditor && _COMPOSE_WORDS.has(t)) return;
  if (!isPublishWord(t)) return;
  const btn = clickable(el);
  if (isTab(btn)) return;
  let sc = 80;
  if (cluster && cluster.contains(el)) sc += 80;
  if (btn.tagName === 'BUTTON' || btn.getAttribute('role') === 'button' || btn.getAttribute('data-bn-type') === 'button') sc += 20;
  if (/primary|solid|bn-button/i.test(String(btn.className || ''))) sc += 20;
  // 编辑器内的"发文"按钮加分，避免被顶部工具栏里其它按钮干扰
  if (insideEditor && (t === '发文' || t === '发帖' || t === '发帖子' || t === '发动态')) sc += 60;
  try {
    const r = btn.getBoundingClientRect();
    const er = editor ? editor.getBoundingClientRect() : r;
    if (r.left > (er.left + er.width * 0.3)) sc += 25;
    const dist = Math.hypot(r.left - er.right, r.top - er.top);
    if (dist < 420) sc += 15;
  } catch (_) {}
  hits.push({ el: btn, sc, label: t, disabled: disabled(btn) });
}
for (const root of roots) {
  const xp = document.evaluate(
    ".//*[self::button or self::span or self::div or @role='button'][normalize-space(.)='发布' or normalize-space(.)='Post' or normalize-space(.)='Publish' or normalize-space(.)='发送' or normalize-space(.)='立即发布' or normalize-space(.)='确认发布' or normalize-space(.)='Submit' or normalize-space(.)='Send' or normalize-space(.)='Post now' or normalize-space(.)='Share' or normalize-space(.)='发文' or normalize-space(.)='发帖' or normalize-space(.)='发帖子' or normalize-space(.)='发动态']",
    root, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null
  );
  for (let i = 0; i < xp.snapshotLength; i++) consider(xp.snapshotItem(i));
  // 编辑器内：扫描所有 button（含 className 是 css-xxx 的样式化按钮）
  if (insideEditor) {
    root.querySelectorAll('button, [role="button"], [type="submit"], [data-bn-type="button"]').forEach(consider);
  } else {
    root.querySelectorAll('button, [role="button"], [type="submit"], [class*="btn" i]').forEach(consider);
  }
}
hits.sort((a, b) => b.sc - a.sc);
const nearby = hits.slice(0, 8).map(h => ({ label: h.label, score: h.sc, disabled: h.disabled }));
if (!hits.length) return { ok: false, label: '', waiting: false, candidates: nearby };
const best = hits[0];
if (best.disabled && !allowDisabled) {
  return { ok: false, label: best.label, waiting: true, disabled: true, candidates: nearby };
}
try {
  best.el.scrollIntoView({block:'center', inline:'center'});
  try { best.el.focus(); } catch (_) {}
  best.el.click();
  return { ok: true, label: best.label, score: best.sc, candidates: nearby };
} catch (_) {
  try {
    best.el.dispatchEvent(new MouseEvent('click', {bubbles:true, cancelable:true, view:window}));
    return { ok: true, label: best.label, score: best.sc, candidates: nearby };
  } catch (e) {
    return { ok: false, label: best.label, waiting: false, candidates: nearby };
  }
}
}
function labelOf(el) {
  if (!el) return '';
  const aria = (el.getAttribute('aria-label') || el.getAttribute('title') || el.getAttribute('data-bn-toast') || '').trim();
  const an = norm(aria);
  if (an && isSubmitWord(an)) return aria.replace(/\s+/g, ' ').trim();
  let own = '';
  for (const node of el.childNodes) {
    if (node.nodeType === 3) own += node.textContent || '';
  }
  own = own.replace(/\s+/g, ' ').trim();
  if (own && isSubmitWord(norm(own))) return own;
  for (const c of el.children || []) {
    if (c.closest && c.closest('[data-pai-editor="1"]')) continue;
    const ct = (c.innerText || c.textContent || '').replace(/\s+/g, ' ').trim();
    if (ct && ct.length <= 16 && isSubmitWord(norm(ct))) return ct;
  }
  const inner = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
  if (inner.length <= 16) return inner;
  return an || own || '';
}
function clickTarget(el) {
  return el.closest('button, [role="button"], [type="submit"], a, [class*="btn" i], [class*="button" i]') || el;
}
function eachNode(root, cb) {
  if (!root) return;
  cb(root);
  const walk = (node) => {
    if (!node || !node.querySelectorAll) return;
    node.querySelectorAll('*').forEach((el) => {
      cb(el);
      if (el.shadowRoot) walk(el.shadowRoot);
    });
  };
  walk(root);
}
function subtreeHasSubmit(root, editor) {
  if (!root) return false;
  let hit = false;
  eachNode(root, (el) => {
    if (hit) return;
    if (!el.matches) return;
    if (!el.matches('button, [role="button"], [type="submit"], [class*="btn" i], [class*="button" i]')) return;
    if (editor && editor.contains(el)) return;
    if (!visible(el)) return;
    if (isSubmitWord(norm(labelOf(el)))) hit = true;
  });
  return hit;
}
function editorCluster(editor) {
  if (!editor) return null;
  const dialog = editor.closest(
    '[role="dialog"], [class*="modal" i], [class*="Modal"], [class*="drawer" i], [class*="popup" i], [class*="overlay" i], [class*="sheet" i], [class*="composer" i], [class*="compose" i]'
  );
  if (dialog) return dialog;
  const marked = document.querySelector('[data-pai-editor-root="1"]');
  if (marked && marked.contains(editor) && subtreeHasSubmit(marked.parentElement || marked, editor)) {
    return marked.parentElement && subtreeHasSubmit(marked.parentElement, editor) ? marked.parentElement : marked;
  }
  let n = editor.parentElement;
  for (let i = 0; i < 10 && n && n !== document.body && n !== document.documentElement; i++) {
    const box = n.getBoundingClientRect();
    if (box.height > window.innerHeight * 0.9 && box.width > window.innerWidth * 0.9) break;
    if (subtreeHasSubmit(n, editor)) return n;
    n = n.parentElement;
  }
  return (marked && marked.contains(editor) ? marked : null) || editor.parentElement;
}
function inSiteChrome(el, cluster) {
  const chrome = el.closest('header, nav, [class*="navbar" i], [class*="Navbar"], [class*="top-nav" i], [class*="side-nav" i], [class*="sidenav" i]');
  if (!chrome) return false;
  if (cluster && cluster.contains(el)) return false;
  return true;
}
function nearScore(el, editor, cluster) {
  if (!editor) return 0;
  if (cluster && cluster.contains(el)) return 100;
  if (editor.contains(el)) return 20;
  const er = editor.getBoundingClientRect();
  const r = el.getBoundingClientRect();
  const dist = Math.hypot(
    (r.left + r.width/2) - (er.left + er.width/2),
    (r.top + r.height/2) - (er.top + er.height/2)
  );
  if (dist < 520) return 70;
  if (dist < 860) return 40;
  return 0;
}
function wordBoost(n, editorFilled) {
  const low = n.toLowerCase();
  if (editorFilled && (n === '发文' || n === '发帖' || n === '发帖子' || n === '发动态')) return -200;
  if (n === '发布' || n === '确认发布' || n === '立即发布' || low === 'post' || low === 'publish' || low === 'submit') return 50;
  if (n.includes('发布') || low.includes('publish') || low === 'send') return 35;
  if (n === '发文' || n === '发帖' || n === '发送') return 20;
  return 10;
}
function scoreBtn(el, editor, cluster, editorFilled) {
  if (inBadAnchor(el)) return 0;
  if (inSiteChrome(el, cluster)) return 0;
  if (el.getAttribute('role') === 'tab' || el.closest('[role="tablist"]')) return 0;
  const raw = labelOf(el);
  const n = norm(raw);
  const iconHit = /post|publish|submit|send|发布|发送/.test(
    String(el.getAttribute('aria-label') || el.getAttribute('title') || '')
  );
  if (!isSubmitWord(n) && !iconHit) return 0;
  const near = nearScore(el, editor, cluster);
  if (!near) return 0;
  let sc = 30 + near + wordBoost(n || norm(el.getAttribute('aria-label') || ''), editorFilled);
  const t = clickTarget(el);
  if (t.tagName === 'BUTTON' || t.getAttribute('role') === 'button' || t.getAttribute('type') === 'submit') sc += 16;
  const cls = String(t.className || '');
  if (/primary|submit|confirm|bn-button|solid/i.test(cls)) sc += 18;
  try {
    const r = el.getBoundingClientRect();
    const er = editor.getBoundingClientRect();
    if (r.left > er.left + er.width * 0.35) sc += 12;
    if (r.top <= er.top + 8) sc += 10;
  } catch (_) {}
  return sc;
}
const editor = document.querySelector('[data-pai-editor="1"]');
const cluster = editorCluster(editor);
const scopes = [];
const seenScope = new Set();
function pushScope(el) {
  if (!el || seenScope.has(el)) return;
  seenScope.add(el);
  scopes.push(el);
}
pushScope(cluster);
pushScope(document.querySelector('[data-pai-editor-root="1"]'));
if (editor) {
  pushScope(editor.parentElement);
  if (editor.parentElement) pushScope(editor.parentElement.parentElement);
}
const sel = 'button, [role="button"], [type="submit"], a, [class*="btn" i], [class*="button" i], span, div';
let best = null, bestSc = 0;
const ranked = [];
const nearby = [];
for (const scope of (scopes.length ? scopes : [document.body])) {
  eachNode(scope, (el) => {
    if (!el.matches || !el.matches(sel)) return;
    if (!visible(el)) return;
    if (editor && editor.contains(el) && el !== editor) {
      if (el.closest('[data-pai-editor="1"]') === editor && el !== clickTarget(el)) return;
    }
    const lab = labelOf(el);
    if (el.matches('button, [role="button"], [type="submit"]')) {
      nearby.push({
        label: (lab || el.getAttribute('aria-label') || '(icon)').slice(0, 24),
        tag: el.tagName,
        disabled: hardDisabled(el),
        inHeader: !!el.closest('header'),
        inCluster: !!(cluster && cluster.contains(el))
      });
    }
    if (!allowDisabled && hardDisabled(clickTarget(el))) return;
    const sc = scoreBtn(el, editor, cluster, editorFilled);
    if (sc <= 0) return;
    ranked.push({ el, sc, label: (lab || '').slice(0, 24) });
    if (sc > bestSc) { bestSc = sc; best = el; }
  });
}
document.querySelectorAll('button, [role="button"], [type="submit"]').forEach((el) => {
  if (!visible(el)) return;
  if (editor && editor.contains(el)) return;
  const lab = labelOf(el);
  nearby.push({
    label: (lab || el.getAttribute('aria-label') || '(icon)').slice(0, 24),
    tag: el.tagName,
    disabled: hardDisabled(el),
    inHeader: !!el.closest('header'),
    inCluster: !!(cluster && cluster.contains(el))
  });
  if (!allowDisabled && hardDisabled(el)) return;
  const sc = scoreBtn(el, editor, cluster, editorFilled);
  if (sc <= 0) return;
  ranked.push({ el, sc, label: (lab || '').slice(0, 24) });
  if (sc > bestSc) { bestSc = sc; best = el; }
});
ranked.sort((a, b) => b.sc - a.sc);
const candidates = ranked.slice(0, 8).map((x) => ({ label: x.label, score: x.sc }));
const nearbyOut = nearby.slice(0, 12);
if (!best || bestSc < 50) {
  return { ok: false, label: '', score: bestSc, candidates, nearby: nearbyOut };
}
const target = clickTarget(best);
try {
  target.scrollIntoView({block:'center', inline:'center'});
  try { target.focus(); } catch (_) {}
  target.click();
  return { ok: true, label: (labelOf(best) || textOfSafe(best)).slice(0, 24), score: bestSc, candidates, nearby: nearbyOut };
} catch (_) {
  try {
    target.dispatchEvent(new MouseEvent('click', {bubbles:true, cancelable:true, view:window}));
    return { ok: true, label: (labelOf(best) || '').slice(0, 24), score: bestSc, candidates, nearby: nearbyOut };
  } catch (_) {
    return { ok: false, label: '', score: bestSc, candidates, nearby: nearbyOut };
  }
}
function textOfSafe(el) {
  return (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
}
"""

_SUBMIT_STATE_JS = r"""
const editor = document.querySelector('[data-pai-editor="1"]');
function vis(el) {
  if (!el || !el.getBoundingClientRect) return false;
  const r = el.getBoundingClientRect();
  if (r.width < 4 || r.height < 4) return false;
  const st = window.getComputedStyle(el);
  if (st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) < 0.05) return false;
  return true;
}
let modalOpen = false;
if (editor && vis(editor)) {
  // 只看有明确 modal/dialog/drawer 包裹的：去掉 overlay（容易被全屏滤镜误判）
  // 必须 editor 在 modal 内（避免 overlay 全屏陷阱）
  const modal = editor.closest('[role="dialog"], [class*="modal" i], [class*="Modal"], [class*="drawer" i], [class*="popup" i], [class*="sheet" i], [class*="PublishBox" i]');
  if (modal && modal.contains(editor)) {
    modalOpen = vis(modal);
  } else {
    // Gate / 币安全页发帖：编辑器一直在页面上，不能算「弹窗未关」
    modalOpen = false;
  }
}
const toasts = [];
for (const el of document.querySelectorAll('[role="alert"], [class*="toast" i], [class*="snackbar" i], [class*="notify" i]')) {
  if (!vis(el)) continue;
  const t = (el.innerText || el.textContent || '').trim().replace(/\s+/g, ' ');
  if (t && t.length < 80) toasts.push(t);
}
// textContent 兼容 contenteditable（币安新版编辑器 innerText 取不到）
const edText = editor ? String(editor.textContent || editor.innerText || editor.value || '').replace(/\u200b/g, '').trim() : '';
return {
  href: String(location.href || ''),
  editorPresent: !!(editor && vis(editor)),
  editorLen: edText.length,
  modalOpen,
  toasts: toasts.slice(0, 6)
};
"""

_CLICK_BITGET_SUBMIT_JS = r"""
function visible(el) {
  if (!el || !el.getBoundingClientRect) return false;
  const r = el.getBoundingClientRect();
  if (r.width < 8 || r.height < 8) return false;
  const st = window.getComputedStyle(el);
  if (st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity) < 0.05) return false;
  if (st.pointerEvents === 'none') return false;
  return true;
}
function norm(t) {
  return (t || '').trim().replace(/\s+/g, '');
}
function textOf(el) {
  if (!el || typeof el === 'string') return norm(el || '');
  return norm(el.innerText || el.textContent || el.getAttribute('aria-label') || el.getAttribute('title') || '');
}
function hardDisabled(el) {
  if (!el) return true;
  if (el.disabled) return true;
  if (el.getAttribute('aria-disabled') === 'true') return true;
  const st = window.getComputedStyle(el);
  if (st.pointerEvents === 'none') return true;
  return false;
}
function inTopSiteNav(el) {
  const r = el.getBoundingClientRect();
  if (r.top > window.innerHeight * 0.22) return false;
  return !!el.closest('header, nav, [class*="navbar" i], [class*="Navbar"], [class*="top-nav" i], [class*="TopNav"]');
}
function rejectLabel(t) {
  return !t || t.includes('发布文章') || t.includes('发文章') || t.includes('文章');
}
function publishLabel(t) {
  return t === '发布' || t === 'Publish' || t === 'Post';
}
function modalScope() {
  const editor = document.querySelector('[data-pai-editor="1"]');
  const root = document.querySelector('[data-pai-editor-root="1"]');
  const scopes = [];
  const seen = new Set();
  const push = (el) => {
    if (!el || seen.has(el)) return;
    seen.add(el);
    scopes.push(el);
  };
  if (editor) {
    push(editor.closest(
      '[role="dialog"], [class*="modal" i], [class*="Modal"], [class*="drawer" i], [class*="popup" i], [class*="overlay" i], [class*="sheet" i], [class*="editor" i], [class*="Editor"]'
    ));
  }
  if (root) push(root);
  document.querySelectorAll('[role="dialog"], [class*="modal" i], [class*="Modal"]').forEach(push);
  if (!scopes.length) scopes.push(document.body);
  return scopes;
}
function eachNode(root, cb) {
  if (!root) return;
  cb(root);
  root.querySelectorAll('*').forEach(el => {
    cb(el);
    if (el.shadowRoot) eachNode(el.shadowRoot, cb);
  });
}
function scorePublish(el, allowDisabled) {
  const t = textOf(el);
  if (!publishLabel(t) || rejectLabel(t)) return -1;
  let sc = 200;
  const r = el.getBoundingClientRect();
  if (el.tagName === 'BUTTON' || el.getAttribute('role') === 'button') sc += 40;
  const cls = String(el.className || '');
  if (/btn|button|submit|primary/i.test(cls)) sc += 25;
  if (r.top > window.innerHeight * 0.45) sc += 60;
  if (inTopSiteNav(el)) sc -= 200;
  for (const scope of modalScope()) {
    if (scope.contains(el)) sc += 100;
  }
  if (hardDisabled(el)) {
    if (!allowDisabled) return -1;
    sc -= 40;
  }
  return sc;
}
function clickTarget(el) {
  return el.closest('button, [role="button"], a, [class*="btn" i], [class*="button" i]') || el;
}
function doClick(el) {
  const clickEl = clickTarget(el);
  clickEl.scrollIntoView({block:'center', inline:'center'});
  try { clickEl.focus(); } catch (_) {}
  try {
    clickEl.click();
    return true;
  } catch (_) {}
  try {
    const r = clickEl.getBoundingClientRect();
    const x = r.left + r.width / 2;
    const y = r.top + r.height / 2;
    const hit = document.elementFromPoint(x, y);
    if (hit) {
      hit.dispatchEvent(new MouseEvent('mousedown', {bubbles:true, cancelable:true, view:window, clientX:x, clientY:y}));
      hit.dispatchEvent(new MouseEvent('mouseup', {bubbles:true, cancelable:true, view:window, clientX:x, clientY:y}));
      hit.dispatchEvent(new MouseEvent('click', {bubbles:true, cancelable:true, view:window, clientX:x, clientY:y}));
      return true;
    }
  } catch (_) {}
  try {
    clickEl.dispatchEvent(new MouseEvent('click', {bubbles:true, cancelable:true, view:window}));
    return true;
  } catch (_) {
    return false;
  }
}
const sel = 'button, [role="button"], a, div, span, p';
const allowDisabled = !!arguments[0];
let best = null, bestSc = 0;
for (const scope of modalScope()) {
  eachNode(scope, (el) => {
    if (!el.matches || !el.matches(sel)) return;
    if (!visible(el)) return;
    const sc = scorePublish(el, allowDisabled);
    if (sc > bestSc) { bestSc = sc; best = el; }
  });
}
if (!best || bestSc < 30) {
  const xpath = document.evaluate(
    "//*[normalize-space(.)='发布' and not(contains(normalize-space(.),'发布文章'))]",
    document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null
  );
  for (let i = 0; i < xpath.snapshotLength; i++) {
    const el = xpath.snapshotItem(i);
    if (!visible(el)) continue;
    const sc = scorePublish(el, allowDisabled);
    if (sc > bestSc) { bestSc = sc; best = el; }
  }
}
if (!best || bestSc < 30) return false;
return doClick(best);
"""

_SYNC_BITGET_FORM_JS = r"""
function fire(el) {
  if (!el) return;
  try { el.dispatchEvent(new Event('input', {bubbles:true})); } catch (_) {}
  try { el.dispatchEvent(new Event('change', {bubbles:true})); } catch (_) {}
  try { el.dispatchEvent(new Event('blur', {bubbles:true})); } catch (_) {}
}
fire(document.querySelector('[data-pai-title="1"]'));
fire(document.querySelector('[data-pai-editor="1"]'));
return true;
"""

_CLICK_GATE_SUBMIT_JS = r"""
function visible(el) {
  if (!el || !el.getBoundingClientRect) return false;
  const r = el.getBoundingClientRect();
  if (r.width < 8 || r.height < 8) return false;
  const st = window.getComputedStyle(el);
  if (st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity) < 0.05) return false;
  if (st.pointerEvents === 'none') return false;
  return true;
}
function norm(t) {
  return (t || '').trim().replace(/\s+/g, '');
}
function textOf(el) {
  if (!el) return '';
  const aria = (el.getAttribute('aria-label') || el.getAttribute('title') || '').trim();
  if (aria) return norm(aria);
  return norm(el.innerText || el.textContent || '');
}
function hardDisabled(el) {
  if (!el) return true;
  if (el.disabled) return true;
  if (el.getAttribute('aria-disabled') === 'true') return true;
  const st = window.getComputedStyle(el);
  if (st.pointerEvents === 'none') return true;
  return false;
}
function inSidebarOrNav(el) {
  if (el.closest(
    'aside, nav, header, [class*="sidebar" i], [class*="side-nav" i], [class*="sidenav" i], '
    + '[class*="left-nav" i], [class*="LeftNav" i], [class*="menu-list" i], [class*="MenuList" i]'
  )) return true;
  const r = el.getBoundingClientRect();
  const cx = r.left + r.width / 2;
  if (cx < window.innerWidth * 0.22 && r.top > 60) return true;
  return false;
}
function gateComposeRoot() {
  const marked = document.querySelector('[data-pai-editor-root="1"]');
  if (marked) return marked;
  return document.querySelector('.editor-container--page')
    || (document.querySelector('.editor-compose') && document.querySelector('.editor-compose').closest('.editor-container--page'))
    || document.querySelector('.editor-compose');
}
function isPublishLabel(t) {
  const low = (t || '').toLowerCase();
  return t === '发布' || low === 'post' || low === 'publish';
}
function clickTarget(el) {
  return el.closest('button, [role="button"], [type="submit"]') || el;
}
function doClick(el) {
  const btn = clickTarget(el);
  try { btn.scrollIntoView({block:'center', inline:'center'}); } catch (_) {}
  try { btn.focus(); } catch (_) {}
  try { btn.click(); return true; } catch (_) {}
  try {
    btn.dispatchEvent(new MouseEvent('click', {bubbles:true, cancelable:true, view:window}));
    return true;
  } catch (_) { return false; }
}
const allowDisabled = !!arguments[0];
const root = gateComposeRoot();
if (!root) return false;
const barSelectors = [
  '.editor-bar button',
  '.editor-bar [role="button"]',
  '.editor-actions button',
  '.editor-actions [role="button"]',
];
for (const sel of barSelectors) {
  for (const el of root.querySelectorAll(sel)) {
    if (!visible(el) || inSidebarOrNav(el)) continue;
    const t = textOf(el);
    if (!isPublishLabel(t)) continue;
    if (hardDisabled(el) && !allowDisabled) continue;
    if (doClick(el)) return true;
  }
}
let best = null, bestSc = 0;
root.querySelectorAll('button, [role="button"], [type="submit"]').forEach((el) => {
  if (!visible(el) || inSidebarOrNav(el)) return;
  const t = textOf(el);
  if (!isPublishLabel(t)) return;
  if (hardDisabled(el) && !allowDisabled) return;
  let sc = 100;
  const r = el.getBoundingClientRect();
  if (el.closest('.editor-bar, .editor-actions')) sc += 120;
  if (r.top > window.innerHeight * 0.35) sc += 40;
  if (r.left > window.innerWidth * 0.25) sc += 30;
  if (sc > bestSc) { bestSc = sc; best = el; }
});
if (best && bestSc >= 80) return doClick(best);
return false;
"""

_DEBUG_BITGET_SUBMIT_JS = r"""
function norm(t) { return (t || '').trim().replace(/\s+/g, ''); }
const out = [];
for (const el of document.querySelectorAll('button, [role="button"], a, span, div')) {
  const t = norm(el.innerText || el.textContent || '');
  if (!t || !t.includes('发')) continue;
  const r = el.getBoundingClientRect();
  if (r.width < 8 || r.height < 8) continue;
  out.push({
    tag: el.tagName,
    text: t.slice(0, 12),
    top: Math.round(r.top),
    disabled: !!(el.disabled || el.getAttribute('aria-disabled') === 'true'),
    inModal: !!el.closest('[role="dialog"], [class*="modal" i], [class*="Modal"]'),
  });
}
return out.slice(0, 20);
"""

_CLICK_SUBMIT_JS = r"""
const labels = arguments[0] || [];
const allowDisabled = !!arguments[1];
const editorForFill = document.querySelector('[data-pai-editor="1"]');
const editorFilled = !!(editorForFill && String(editorForFill.innerText || editorForFill.value || '').replace(/\u200b/g, '').trim().length >= 8);
function visible(el) {
  if (!el || !el.getBoundingClientRect) return false;
  const r = el.getBoundingClientRect();
  if (r.width < 6 || r.height < 6) return false;
  const st = window.getComputedStyle(el);
  if (st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity) < 0.05) return false;
  return true;
}
function hardDisabled(el) {
  if (!el) return true;
  if (el.disabled) return true;
  if (el.getAttribute('aria-disabled') === 'true') return true;
  return false;
}
function norm(t) {
  return String(t || '').replace(/\s+/g, '').replace(/\u200b/g, '').trim();
}
function inBadAnchor(el) {
  let n = el;
  while (n) {
    if (n.tagName === 'A') {
      const h = (n.getAttribute('href') || n.href || '').toLowerCase();
      if (!h || h === '#' || h.startsWith('javascript:')) {
        n = n.parentElement;
        continue;
      }
      if (h.includes('ventures') || h.includes('/trade') || h.includes('/learn')) return true;
    }
    n = n.parentElement;
  }
  return false;
}
function isOpenerText(n) {
  const openers = ['写点什么','分享你的想法','说点什么','有什么新鲜事','shareyouridea','whatshappening','startapost','createpost','newpost'];
  const low = n.toLowerCase();
  return openers.some(x => low === x || low.includes(x));
}
function isSubmitWord(n) {
  if (!n || n.length > 16) return false;
  if (n.includes('文章')) return false;
  if (isOpenerText(n)) return false;
  if (editorFilled && ['发文','发帖','发帖子','发动态','写动态'].includes(n)) return false;
  const zh = ['发布','发送','发表','确认发布','立即发布','发送动态'];
  if (!editorFilled) zh.push('发文','发帖','发帖子','发动态');
  if (zh.some(z => n === z || (z.length >= 2 && n.includes(z)))) return true;
  const en = n.toLowerCase();
  if (['post','publish','submit','send','postnow','share'].includes(en)) return true;
  if (/^(post|publish|submit|send)([!.]?)$/i.test(n)) return true;
  for (const lab of labels) {
    const ln = norm(lab);
    if (!ln) continue;
    if (editorFilled && ['发文','发帖','发帖子','发动态','写动态'].includes(ln)) continue;
    if (n === ln || n.toLowerCase() === ln.toLowerCase()) return true;
  }
  return false;
}
function labelOf(el) {
  if (!el) return '';
  const aria = (el.getAttribute('aria-label') || el.getAttribute('title') || el.getAttribute('data-bn-toast') || '').trim();
  const an = norm(aria);
  if (an && isSubmitWord(an)) return aria.replace(/\s+/g, ' ').trim();
  let own = '';
  for (const node of el.childNodes) {
    if (node.nodeType === 3) own += node.textContent || '';
  }
  own = own.replace(/\s+/g, ' ').trim();
  if (own && isSubmitWord(norm(own))) return own;
  for (const c of el.children || []) {
    if (c.closest && c.closest('[data-pai-editor="1"]')) continue;
    const ct = (c.innerText || c.textContent || '').replace(/\s+/g, ' ').trim();
    if (ct && ct.length <= 16 && isSubmitWord(norm(ct))) return ct;
  }
  const inner = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
  if (inner.length <= 16) return inner;
  return an || own || '';
}
function clickTarget(el) {
  return el.closest('button, [role="button"], [type="submit"], a, [class*="btn" i], [class*="button" i]') || el;
}
function eachNode(root, cb) {
  if (!root) return;
  cb(root);
  const walk = (node) => {
    if (!node || !node.querySelectorAll) return;
    node.querySelectorAll('*').forEach((el) => {
      cb(el);
      if (el.shadowRoot) walk(el.shadowRoot);
    });
  };
  walk(root);
}
function subtreeHasSubmit(root, editor) {
  if (!root) return false;
  let hit = false;
  eachNode(root, (el) => {
    if (hit) return;
    if (!el.matches) return;
    if (!el.matches('button, [role="button"], [type="submit"], [class*="btn" i], [class*="button" i]')) return;
    if (editor && editor.contains(el)) return;
    if (!visible(el)) return;
    if (isSubmitWord(norm(labelOf(el)))) hit = true;
  });
  return hit;
}
function editorCluster(editor) {
  if (!editor) return null;
  const dialog = editor.closest(
    '[role="dialog"], [class*="modal" i], [class*="Modal"], [class*="drawer" i], [class*="popup" i], [class*="overlay" i], [class*="sheet" i], [class*="composer" i], [class*="compose" i]'
  );
  if (dialog) return dialog;
  const marked = document.querySelector('[data-pai-editor-root="1"]');
  if (marked && marked.contains(editor) && subtreeHasSubmit(marked.parentElement || marked, editor)) {
    return marked.parentElement && subtreeHasSubmit(marked.parentElement, editor) ? marked.parentElement : marked;
  }
  let n = editor.parentElement;
  for (let i = 0; i < 10 && n && n !== document.body && n !== document.documentElement; i++) {
    const box = n.getBoundingClientRect();
    if (box.height > window.innerHeight * 0.9 && box.width > window.innerWidth * 0.9) break;
    if (subtreeHasSubmit(n, editor)) return n;
    n = n.parentElement;
  }
  return (marked && marked.contains(editor) ? marked : null) || editor.parentElement;
}
function inSiteChrome(el, cluster) {
  const chrome = el.closest('header, nav, [class*="navbar" i], [class*="Navbar"], [class*="top-nav" i], [class*="side-nav" i], [class*="sidenav" i]');
  if (!chrome) return false;
  if (cluster && cluster.contains(el)) return false;
  return true;
}
function nearScore(el, editor, cluster) {
  if (!editor) return 0;
  if (cluster && cluster.contains(el)) return 100;
  if (editor.contains(el)) return 20;
  const er = editor.getBoundingClientRect();
  const r = el.getBoundingClientRect();
  const dist = Math.hypot(
    (r.left + r.width/2) - (er.left + er.width/2),
    (r.top + r.height/2) - (er.top + er.height/2)
  );
  if (dist < 520) return 70;
  if (dist < 860) return 40;
  return 0;
}
function wordBoost(n, editorFilled) {
  const low = n.toLowerCase();
  if (editorFilled && (n === '发文' || n === '发帖' || n === '发帖子' || n === '发动态')) return -200;
  if (n === '发布' || n === '确认发布' || n === '立即发布' || low === 'post' || low === 'publish' || low === 'submit') return 50;
  if (n.includes('发布') || low.includes('publish') || low === 'send') return 35;
  if (n === '发文' || n === '发帖' || n === '发送') return 20;
  return 10;
}
function scoreBtn(el, editor, cluster, editorFilled) {
  if (inBadAnchor(el)) return 0;
  if (inSiteChrome(el, cluster)) return 0;
  if (el.getAttribute('role') === 'tab' || el.closest('[role="tablist"]')) return 0;
  const raw = labelOf(el);
  const n = norm(raw);
  const iconHit = /post|publish|submit|send|发布|发送/.test(
    String(el.getAttribute('aria-label') || el.getAttribute('title') || '')
  );
  if (!isSubmitWord(n) && !iconHit) return 0;
  const near = nearScore(el, editor, cluster);
  if (!near) return 0;
  let sc = 30 + near + wordBoost(n || norm(el.getAttribute('aria-label') || ''), editorFilled);
  const t = clickTarget(el);
  if (t.tagName === 'BUTTON' || t.getAttribute('role') === 'button' || t.getAttribute('type') === 'submit') sc += 16;
  const cls = String(t.className || '');
  if (/primary|submit|confirm|bn-button|solid/i.test(cls)) sc += 18;
  try {
    const r = el.getBoundingClientRect();
    const er = editor.getBoundingClientRect();
    if (r.left > er.left + er.width * 0.35) sc += 12;
    if (r.top <= er.top + 8) sc += 10;
  } catch (_) {}
  return sc;
}
const editor = document.querySelector('[data-pai-editor="1"]');
const cluster = editorCluster(editor);
const scopes = [];
const seenScope = new Set();
function pushScope(el) {
  if (!el || seenScope.has(el)) return;
  seenScope.add(el);
  scopes.push(el);
}
pushScope(cluster);
pushScope(document.querySelector('[data-pai-editor-root="1"]'));
if (editor) {
  pushScope(editor.parentElement);
  if (editor.parentElement) pushScope(editor.parentElement.parentElement);
}
const sel = 'button, [role="button"], [type="submit"], a, [class*="btn" i], [class*="button" i], span, div';
let best = null, bestSc = 0;
const ranked = [];
const nearby = [];
for (const scope of (scopes.length ? scopes : [document.body])) {
  eachNode(scope, (el) => {
    if (!el.matches || !el.matches(sel)) return;
    if (!visible(el)) return;
    if (editor && editor.contains(el) && el !== editor) {
      if (el.closest('[data-pai-editor="1"]') === editor && el !== clickTarget(el)) return;
    }
    const lab = labelOf(el);
    if (el.matches('button, [role="button"], [type="submit"]')) {
      nearby.push({
        label: (lab || el.getAttribute('aria-label') || '(icon)').slice(0, 24),
        tag: el.tagName,
        disabled: hardDisabled(el),
        inHeader: !!el.closest('header'),
        inCluster: !!(cluster && cluster.contains(el))
      });
    }
    if (!allowDisabled && hardDisabled(clickTarget(el))) return;
    const sc = scoreBtn(el, editor, cluster, editorFilled);
    if (sc <= 0) return;
    ranked.push({ el, sc, label: (lab || '').slice(0, 24) });
    if (sc > bestSc) { bestSc = sc; best = el; }
  });
}
document.querySelectorAll('button, [role="button"], [type="submit"]').forEach((el) => {
  if (!visible(el)) return;
  if (editor && editor.contains(el)) return;
  const lab = labelOf(el);
  nearby.push({
    label: (lab || el.getAttribute('aria-label') || '(icon)').slice(0, 24),
    tag: el.tagName,
    disabled: hardDisabled(el),
    inHeader: !!el.closest('header'),
    inCluster: !!(cluster && cluster.contains(el))
  });
  if (!allowDisabled && hardDisabled(el)) return;
  const sc = scoreBtn(el, editor, cluster, editorFilled);
  if (sc <= 0) return;
  ranked.push({ el, sc, label: (lab || '').slice(0, 24) });
  if (sc > bestSc) { bestSc = sc; best = el; }
});
ranked.sort((a, b) => b.sc - a.sc);
const candidates = ranked.slice(0, 8).map((x) => ({ label: x.label, score: x.sc }));
const nearbyOut = nearby.slice(0, 12);
if (!best || bestSc < 50) {
  return { ok: false, label: '', score: bestSc, candidates, nearby: nearbyOut };
}
const target = clickTarget(best);
try {
  target.scrollIntoView({block:'center', inline:'center'});
  try { target.focus(); } catch (_) {}
  target.click();
  return { ok: true, label: (labelOf(best) || textOfSafe(best)).slice(0, 24), score: bestSc, candidates, nearby: nearbyOut };
} catch (_) {
  try {
    target.dispatchEvent(new MouseEvent('click', {bubbles:true, cancelable:true, view:window}));
    return { ok: true, label: (labelOf(best) || '').slice(0, 24), score: bestSc, candidates, nearby: nearbyOut };
  } catch (_) {
    return { ok: false, label: '', score: bestSc, candidates, nearby: nearbyOut };
  }
}
function textOfSafe(el) {
  return (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
}
"""

_SUBMIT_STATE_JS = r"""
const editor = document.querySelector('[data-pai-editor="1"]');
function vis(el) {
  if (!el || !el.getBoundingClientRect) return false;
  const r = el.getBoundingClientRect();
  if (r.width < 4 || r.height < 4) return false;
  const st = window.getComputedStyle(el);
  if (st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) < 0.05) return false;
  return true;
}
let modalOpen = false;
if (editor && vis(editor)) {
  // 只看有明确 modal/dialog/drawer 包裹的：去掉 overlay（容易被全屏滤镜误判）
  // 必须 editor 在 modal 内（避免 overlay 全屏陷阱）
  const modal = editor.closest('[role="dialog"], [class*="modal" i], [class*="Modal"], [class*="drawer" i], [class*="popup" i], [class*="sheet" i], [class*="PublishBox" i]');
  if (modal && modal.contains(editor)) {
    modalOpen = vis(modal);
  } else {
    // Gate / 币安全页发帖：编辑器一直在页面上，不能算「弹窗未关」
    modalOpen = false;
  }
}
const toasts = [];
for (const el of document.querySelectorAll('[role="alert"], [class*="toast" i], [class*="snackbar" i], [class*="notify" i]')) {
  if (!vis(el)) continue;
  const t = (el.innerText || el.textContent || '').trim().replace(/\s+/g, ' ');
  if (t && t.length < 80) toasts.push(t);
}
// textContent 兼容 contenteditable（币安新版编辑器 innerText 取不到）
const edText = editor ? String(editor.textContent || editor.innerText || editor.value || '').replace(/\u200b/g, '').trim() : '';
return {
  href: String(location.href || ''),
  editorPresent: !!(editor && vis(editor)),
  editorLen: edText.length,
  modalOpen,
  toasts: toasts.slice(0, 6)
};
"""

_CLICK_BITGET_SUBMIT_JS = r"""
function visible(el) {
  if (!el || !el.getBoundingClientRect) return false;
  const r = el.getBoundingClientRect();
  if (r.width < 8 || r.height < 8) return false;
  const st = window.getComputedStyle(el);
  if (st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity) < 0.05) return false;
  if (st.pointerEvents === 'none') return false;
  return true;
}
function norm(t) {
  return (t || '').trim().replace(/\s+/g, '');
}
function textOf(el) {
  if (!el || typeof el === 'string') return norm(el || '');
  return norm(el.innerText || el.textContent || el.getAttribute('aria-label') || el.getAttribute('title') || '');
}
function hardDisabled(el) {
  if (!el) return true;
  if (el.disabled) return true;
  if (el.getAttribute('aria-disabled') === 'true') return true;
  const st = window.getComputedStyle(el);
  if (st.pointerEvents === 'none') return true;
  return false;
}
function inTopSiteNav(el) {
  const r = el.getBoundingClientRect();
  if (r.top > window.innerHeight * 0.22) return false;
  return !!el.closest('header, nav, [class*="navbar" i], [class*="Navbar"], [class*="top-nav" i], [class*="TopNav"]');
}
function rejectLabel(t) {
  return !t || t.includes('发布文章') || t.includes('发文章') || t.includes('文章');
}
function publishLabel(t) {
  return t === '发布' || t === 'Publish' || t === 'Post';
}
function modalScope() {
  const editor = document.querySelector('[data-pai-editor="1"]');
  const root = document.querySelector('[data-pai-editor-root="1"]');
  const scopes = [];
  const seen = new Set();
  const push = (el) => {
    if (!el || seen.has(el)) return;
    seen.add(el);
    scopes.push(el);
  };
  if (editor) {
    push(editor.closest(
      '[role="dialog"], [class*="modal" i], [class*="Modal"], [class*="drawer" i], [class*="popup" i], [class*="overlay" i], [class*="sheet" i], [class*="editor" i], [class*="Editor"]'
    ));
  }
  if (root) push(root);
  document.querySelectorAll('[role="dialog"], [class*="modal" i], [class*="Modal"]').forEach(push);
  if (!scopes.length) scopes.push(document.body);
  return scopes;
}
function eachNode(root, cb) {
  if (!root) return;
  cb(root);
  root.querySelectorAll('*').forEach(el => {
    cb(el);
    if (el.shadowRoot) eachNode(el.shadowRoot, cb);
  });
}
function scorePublish(el, allowDisabled) {
  const t = textOf(el);
  if (!publishLabel(t) || rejectLabel(t)) return -1;
  let sc = 200;
  const r = el.getBoundingClientRect();
  if (el.tagName === 'BUTTON' || el.getAttribute('role') === 'button') sc += 40;
  const cls = String(el.className || '');
  if (/btn|button|submit|primary/i.test(cls)) sc += 25;
  if (r.top > window.innerHeight * 0.45) sc += 60;
  if (inTopSiteNav(el)) sc -= 200;
  const editor = document.querySelector('[data-pai-editor="1"]');
  if (editor) {
    const er = editor.getBoundingClientRect();
    if (r.top >= er.bottom - 36 && r.top <= er.bottom + 140) sc += 95;
    if (r.top < er.top - 20) sc -= 160;
  }
  for (const scope of modalScope()) {
    if (scope.contains(el)) sc += 100;
  }
  if (hardDisabled(el)) {
    if (!allowDisabled) return -1;
    sc -= 40;
  }
  return sc;
}
function clickTarget(el) {
  return el.closest('button, [role="button"], a, [class*="btn" i], [class*="button" i]') || el;
}
function doClick(el) {
  const clickEl = clickTarget(el);
  clickEl.scrollIntoView({block:'center', inline:'center'});
  try { clickEl.focus(); } catch (_) {}
  try {
    clickEl.click();
    return true;
  } catch (_) {}
  try {
    const r = clickEl.getBoundingClientRect();
    const x = r.left + r.width / 2;
    const y = r.top + r.height / 2;
    const hit = document.elementFromPoint(x, y);
    if (hit) {
      hit.dispatchEvent(new MouseEvent('mousedown', {bubbles:true, cancelable:true, view:window, clientX:x, clientY:y}));
      hit.dispatchEvent(new MouseEvent('mouseup', {bubbles:true, cancelable:true, view:window, clientX:x, clientY:y}));
      hit.dispatchEvent(new MouseEvent('click', {bubbles:true, cancelable:true, view:window, clientX:x, clientY:y}));
      return true;
    }
  } catch (_) {}
  try {
    clickEl.dispatchEvent(new MouseEvent('click', {bubbles:true, cancelable:true, view:window}));
    return true;
  } catch (_) {
    return false;
  }
}
const sel = 'button, [role="button"], a, div, span, p';
const allowDisabled = !!arguments[0];
let best = null, bestSc = 0;
for (const scope of modalScope()) {
  eachNode(scope, (el) => {
    if (!el.matches || !el.matches(sel)) return;
    if (!visible(el)) return;
    const sc = scorePublish(el, allowDisabled);
    if (sc > bestSc) { bestSc = sc; best = el; }
  });
}
if (!best || bestSc < 30) {
  const xpath = document.evaluate(
    "//*[normalize-space(.)='发布' and not(contains(normalize-space(.),'发布文章'))]",
    document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null
  );
  for (let i = 0; i < xpath.snapshotLength; i++) {
    const el = xpath.snapshotItem(i);
    if (!visible(el)) continue;
    const sc = scorePublish(el, allowDisabled);
    if (sc > bestSc) { bestSc = sc; best = el; }
  }
}
if (!best || bestSc < 30) return false;
return doClick(best);
"""

_SYNC_BITGET_FORM_JS = r"""
function fire(el) {
  if (!el) return;
  try { el.dispatchEvent(new Event('input', {bubbles:true})); } catch (_) {}
  try { el.dispatchEvent(new Event('change', {bubbles:true})); } catch (_) {}
  try { el.dispatchEvent(new Event('blur', {bubbles:true})); } catch (_) {}
}
fire(document.querySelector('[data-pai-title="1"]'));
fire(document.querySelector('[data-pai-editor="1"]'));
return true;
"""

_CLICK_BITGET_CONFIRM_JS = r"""
function visible(el) {
  if (!el || !el.getBoundingClientRect) return false;
  const r = el.getBoundingClientRect();
  if (r.width < 8 || r.height < 8) return false;
  const st = window.getComputedStyle(el);
  if (st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity) < 0.05) return false;
  if (st.pointerEvents === 'none') return false;
  return true;
}
function norm(t) { return (t || '').trim().replace(/\s+/g, ''); }
function confirmLabel(t) {
  return t === '确认发布' || t === '确认' || t === '发表' || t === 'Submit' || t === 'Post' || t === '发送';
}
function clickTarget(el) {
  return el.closest('button, [role="button"], a, [class*="btn" i]') || el;
}
function doClick(el) {
  const clickEl = clickTarget(el);
  clickEl.scrollIntoView({block:'center', inline:'center'});
  try { clickEl.click(); return true; } catch (_) {}
  try {
    clickEl.dispatchEvent(new MouseEvent('click', {bubbles:true, cancelable:true, view:window}));
    return true;
  } catch (_) { return false; }
}
let best = null, bestSc = -1;
for (const el of document.querySelectorAll('button, [role="button"], a, span, div')) {
  if (!visible(el)) continue;
  const t = norm(el.innerText || el.textContent || el.getAttribute('aria-label') || '');
  if (!confirmLabel(t)) continue;
  if (el.disabled || el.getAttribute('aria-disabled') === 'true') continue;
  let sc = 120;
  const r = el.getBoundingClientRect();
  if (el.tagName === 'BUTTON' || el.getAttribute('role') === 'button') sc += 40;
  if (r.top > window.innerHeight * 0.25) sc += 50;
  if (t === '确认发布') sc += 60;
  if (el.closest('[role="dialog"], [class*="modal" i], [class*="Modal"]')) sc += 80;
  if (sc > bestSc) { bestSc = sc; best = el; }
}
if (!best) return false;
return doClick(best);
"""

_DEBUG_BITGET_SUBMIT_JS = r"""
function norm(t) { return (t || '').trim().replace(/\s+/g, ''); }
const out = [];
for (const el of document.querySelectorAll('button, [role="button"], a, span, div')) {
  const t = norm(el.innerText || el.textContent || '');
  if (!t || !t.includes('发')) continue;
  const r = el.getBoundingClientRect();
  if (r.width < 8 || r.height < 8) continue;
  out.push({
    tag: el.tagName,
    text: t.slice(0, 12),
    top: Math.round(r.top),
    disabled: !!(el.disabled || el.getAttribute('aria-disabled') === 'true'),
    inModal: !!el.closest('[role="dialog"], [class*="modal" i], [class*="Modal"]'),
  });
}
return out.slice(0, 20);
"""



class BinanceSquarePublisher:
    def __init__(
        self,
        debugger_url: str = "127.0.0.1:9222",
        square_url: str = DEFAULT_SQUARE_URL,
        close_driver: bool = False,
        wait_sec: float = 8.0,
        media_upload_wait: float = 25.0,
        platform_id: str = "binance_square",
        platform_name: str = "币安广场",
    ):
        self.debugger_url = debugger_url
        self.square_url = square_url
        self.close_driver = close_driver
        self.wait_sec = wait_sec
        self.media_upload_wait = media_upload_wait
        self.platform_id = platform_id
        self.platform_name = platform_name
        extra = _PLATFORM_COMPOSE_EXTRA.get(platform_id, ())
        self.compose_labels = _COMPOSE_LABELS + extra
        extra_submit = _PLATFORM_SUBMIT_EXTRA.get(platform_id, ())
        if platform_id == "binance_square":
            # 「发文」是广场页签，发送按钮叫「发布」
            self.submit_labels = ("发布", "Post", "Publish", "发送")
        elif platform_id == "bitget":
            self.submit_labels = ("发布", "Post", "Publish") + extra_submit
        elif platform_id == "gate":
            self.submit_labels = ("发布", "Post", "Publish")
        else:
            self.submit_labels = tuple(
                x for x in (_SUBMIT_LABELS + extra_submit) if x not in ("发文", "发帖")
            )
        self.post_url_markers = _PLATFORM_POST_MARKERS.get(
            platform_id, ("/square/post/",)
        )
        self.driver = None

    def _site_needles(self) -> tuple:
        return _PLATFORM_SITE.get(self.platform_id, (("example.invalid",), ()))

    def _href_on_site(self, href: str) -> bool:
        low = (href or "").lower()
        hosts, paths = self._site_needles()
        if not any(h in low for h in hosts):
            return False
        if paths and not any(p in low for p in paths):
            return False
        return True

    def _wait_on_site(self, driver, timeout: float = 16.0) -> str:
        hosts, paths = self._site_needles()
        return wait_landed(driver, hosts=hosts, paths=paths, timeout=timeout)

    def publish(
        self,
        text: str = "",
        media_paths: Optional[Sequence[str]] = None,
        *,
        submit: bool = True,
        title: str = "",
    ) -> Dict:
        body = sanitize_typed_text((text or "").strip())
        title_text = sanitize_typed_text((title or "").strip())
        if self.platform_id == "bitget":
            # 动态帖：与其它平台一致只发正文，不填「发文章」标题栏
            if title_text and title_text not in body:
                body = f"{title_text}\n\n{body}".strip() if body else title_text
            title_text = ""
        elif title_text and title_text not in body:
            body = f"{title_text}\n\n{body}".strip() if body else title_text

        media = normalize_media_paths(media_paths)
        images, videos = split_media(media)
        if not body and not media:
            return {
                "success": False,
                "error": "正文与媒体不能同时为空",
                "platform": self.platform_id,
            }

        from public.platforms.cdp_common import PublishAborted, raise_if_publish_aborted

        steps: List[str] = []
        own = self.driver is None
        try:
            raise_if_publish_aborted()
            if own:
                try:
                    self.driver = connect_cdp(self.debugger_url)
                except Exception:
                    invalidate_cdp_driver(self.debugger_url)
                    raise
            driver = self.driver
            logger.info("%s 打开广场 %s", self.platform_name, self.square_url)
            ok_nav, href = ensure_site_navigation(
                driver,
                self.square_url,
                navigate_timeout=8.0,
                land_timeout=20.0,
                for_publish=True,
                refresh_on_reuse=True,
            )
            if not ok_nav:
                href = href or self._wait_on_site(driver, timeout=6.0)
            else:
                href = href or current_href(driver)
            logger.info("%s 当前页 %s", self.platform_name, href or "(空)")
            if not self._href_on_site(href):
                hint = "（未能读取页签地址，可能没切到目标页）" if not href else ""
                return {
                    "success": False,
                    "error": f"{self.platform_name}没有打开，当前是 {href or '未知页面'}{hint}",
                    "steps": steps + ([] if ok_nav else ["navigate_failed"]),
                    "platform": self.platform_id,
                    "last_url": href or "",
                    "failed_step": "navigate",
                }
            steps.append("square")
            human_pause(0.4, 0.8)
            try:
                driver.execute_script(_DISMISS_COOKIE_JS)
            except Exception:
                pass

            if self.platform_id == "okx":
                # OKX：入口编辑器 .composerEntry-vGyBD 就是发布位置，无需点「发文」开弹窗
                steps.append("okx_entry")
            elif self.platform_id == "binance_square":
                # 币安：广场页上方短文编辑器已是真实发布位置，无需点「发文」开弹窗
                steps.append("binance_entry")
            elif self.platform_id == "gate":
                # Gate：https://www.gate.com/zh/post 本身就是发帖页（ensure_site_navigation 已刷新）
                steps.append("gate_entry")
            elif self.platform_id == "bitget":
                steps.append("bitget_entry")
                try:
                    driver.execute_script(_ACTIVATE_BITGET_DYNAMIC_JS)
                except Exception:
                    pass
                if not self._find_body_editor(driver):
                    self._click_bitget_compose(driver, steps)

            if not self._wait_for_editor(driver, self.wait_sec):
                if self.platform_id == "okx":
                    self._click_okx_compose(driver, steps)
                elif self.platform_id == "gate":
                    # Gate /zh/post 本身就是发帖页，点侧栏「发文/发布」会走偏
                    try:
                        driver.execute_script(_ACTIVATE_SHORT_EDITOR_JS)
                    except Exception:
                        pass
                    human_pause(0.5, 0.9)
                elif self.platform_id == "bitget":
                    self._click_bitget_compose(driver, steps)
                else:
                    self._click_compose(driver, steps)
                for alt in self._alt_square_urls():
                    ensure_site_navigation(
                        driver,
                        alt,
                        navigate_timeout=6.0,
                        land_timeout=14.0,
                        for_publish=True,
                        refresh_on_reuse=True,
                    )
                    human_pause(1.0, 1.6)
                    if self._wait_for_editor(driver, self.wait_sec):
                        break
                if not self._find_body_editor(driver):
                    if self.platform_id == "okx":
                        self._click_okx_compose(driver, steps)
                    elif self.platform_id == "gate":
                        try:
                            driver.execute_script(_ACTIVATE_SHORT_EDITOR_JS)
                        except Exception:
                            pass
                    elif self.platform_id == "bitget":
                        self._click_bitget_compose(driver, steps)
                    else:
                        self._click_compose(driver, steps)
                    human_pause(0.8, 1.4)
                    self._wait_for_editor(driver, self.wait_sec)

            href = current_href(driver) or href
            # 防止 CDP 短暂断开导致"未知页面"误报——重试 3 次
            for _retry_href in range(3):
                if href and href != "未知页面" and "unknown" not in href.lower():
                    break
                time.sleep(0.5)
                href = current_href(driver) or ""
            if not self._href_on_site(href):
                return {
                    "success": False,
                    "error": f"打开过程中离开了{self.platform_name}，当前是 {href or '未知页面'}",
                    "steps": steps,
                    "platform": self.platform_id,
                }
            if not self._find_body_editor(driver):
                logger.warning("%s 未找到编辑区 @ %s", self.platform_name, href)
                return {
                    "success": False,
                    "error": f"未找到{self.platform_name}编辑区，请确认已登录（当前 {href}）",
                    "steps": steps,
                    "platform": self.platform_id,
                }
            steps.append("editor")
            logger.info("%s 已找到编辑区 @ %s", self.platform_name, href)

            if self.platform_id in ("bitget", "gate"):
                if body:
                    logger.info("%s 写入正文 %s 字", self.platform_name, len(body))
                    self._type_text(driver, body, clear_first=True)
                    steps.append("text")
                    human_pause(0.4, 0.9)
                    self._sync_editor_state(driver)
                if images:
                    logger.info("%s 上传图片 %s 张", self.platform_name, len(images))
                    # dump 弹框内的 file input（调试用）
                    try:
                        inp_dump = driver.execute_script(r"""
const ed = document.querySelector('[data-pai-editor="1"]');
const root = document.querySelector('.editor-container--page')
  || (ed ? ed.closest('[role="dialog"], [class*="modal" i], [class*="drawer" i], [class*="PublishBox" i], .editor-container--page') : null)
  || (ed ? ed.parentElement : document.body);
const ins = [];
for (const inp of root.querySelectorAll('input[type="file"]')) {
  try {
    const r = inp.getBoundingClientRect();
    ins.push({tag:inp.tagName, type:inp.type, accept:inp.accept||'', disabled:inp.disabled||'',
      hidden: inp.className.includes('hidden')||'', x:Math.round(r.x),y:Math.round(r.y),w:Math.round(r.width),h:Math.round(r.height)});
  } catch(_) {}
}
const editorInModal = ed ? !!ed.closest('[role="dialog"], [class*="modal" i], [class*="PublishBox" i]') : false;
return {hasEditor: !!ed, editorInModal, fileInputs: ins, editorClass: ed ? ed.className.slice(0,80) : ''};
                        """)
                        logger.info("%s 上传前 file input dump: %s", self.platform_name, inp_dump)
                    except Exception as e:
                        logger.debug("%s file input dump 失败: %s", self.platform_name, e)
                    n = self._upload_media(driver, images, prefer="image")
                    steps.append(f"images:{n}")
                    human_pause(1.0, 2.0)
                    self._wait_media_settle(driver, timeout=18.0)
                if videos:
                    n = self._upload_media(driver, videos, prefer="video")
                    steps.append(f"videos:{n}")
                    human_pause(2.0, 4.0)
                    self._wait_media_settle(driver, timeout=max(30.0, self.media_upload_wait))
            else:
                if images:
                    logger.info("%s 上传图片 %s 张", self.platform_name, len(images))
                    n = self._upload_media(driver, images, prefer="image")
                    steps.append(f"images:{n}")
                    human_pause(0.6, 1.0)
                    self._wait_media_settle(driver, timeout=18.0)

                if videos:
                    logger.info("%s 上传视频 %s 个", self.platform_name, len(videos))
                    n = self._upload_media(driver, videos, prefer="video")
                    steps.append(f"videos:{n}")
                    human_pause(0.8, 1.4)
                    self._wait_media_settle(driver, timeout=min(20.0, max(8.0, self.media_upload_wait)))

                if body:
                    logger.info("%s 写入正文 %s 字", self.platform_name, len(body))
                    self._type_text(driver, body)
                    steps.append("text")
                    human_pause(0.2, 0.4)
                    self._sync_editor_state(driver)

            if not submit:
                return {
                    "success": True,
                    "submitted": False,
                    "steps": steps + ["dry_run"],
                    "platform": self.platform_id,
                    "platform_name": self.platform_name,
                }

            human_pause(0.3, 0.6)
            self._sync_editor_state(driver)
            if self.platform_id == "bitget":
                self._find_body_editor(driver)
                self._sync_bitget_form(driver)
                self._wait_bitget_submit_ready(driver, timeout=14.0)
            else:
                self._wait_before_submit(driver, has_media=bool(images or videos))
            urls_before = self._collect_post_urls(driver)
            logger.info("%s 准备点击发布（点击≠发出）", self.platform_name)
            clicked, click_label, cands = self._click_submit(driver)
            logger.info(
                "%s _click_submit 结果: clicked=%s label=%s candidates=%s",
                self.platform_name, clicked, click_label,
                len(cands) if cands else 0,
            )
            if not clicked:
                hint = ""
                if cands:
                    bits = [
                        f"{c.get('label') or '?'}@{c.get('score')}"
                        for c in cands[:4]
                        if isinstance(c, dict)
                    ]
                    if bits:
                        hint = f"（候选: {', '.join(bits)}）"
                err = f"能输入正文，但没点到提交按钮{hint}"
                if self.platform_id == "bitget" and not hint:
                    try:
                        dbg = driver.execute_script(_DEBUG_BITGET_SUBMIT_JS)
                        if dbg:
                            err = f"{err}（候选: {dbg[:3]}）"
                    except Exception:
                        pass
                return {
                    "success": False,
                    "error": err,
                    "steps": steps,
                    "platform": self.platform_id,
                }
            steps.append("submit")
            logger.info(
                "%s 已点击「%s」，正在确认帖子是否发出…",
                self.platform_name,
                click_label or "发布",
            )
            if self.platform_id == "bitget":
                human_pause(0.35, 0.65)
                if self._click_bitget_confirm_submit(driver):
                    steps.append("confirm")
                    human_pause(0.25, 0.45)
            ok, post_url, reason = self._wait_submit_confirmed(
                driver, body=body, urls_before=urls_before
            )
            if not ok and self.platform_id == "bitget":
                logger.info("%s 首击未确认发出（%s），重试确认/发布", self.platform_name, reason)
                human_pause(0.4, 0.7)
                if self._click_bitget_confirm_submit(driver):
                    steps.append("confirm_retry")
                    ok, post_url, reason = self._wait_submit_confirmed(
                        driver, body=body, urls_before=urls_before, timeout=12.0
                    )
                if not ok:
                    self._sync_bitget_form(driver)
                    if self._click_bitget_submit(driver):
                        human_pause(0.35, 0.55)
                        self._click_bitget_confirm_submit(driver)
                        steps.append("submit_retry")
                        ok, post_url, reason = self._wait_submit_confirmed(
                            driver, body=body, urls_before=urls_before, timeout=12.0
                        )
            if not ok:
                err = f"已点击「{click_label or '发布'}」但帖子未发出：{reason}"
                logger.warning("%s %s", self.platform_name, err)
                return {
                    "success": False,
                    "submitted": False,
                    "error": err,
                    "steps": steps + ["submit_unconfirmed"],
                    "platform": self.platform_id,
                    "platform_name": self.platform_name,
                }
            logger.info(
                "%s 已确认发出（%s）%s",
                self.platform_name,
                reason,
                f" {post_url}" if post_url else "",
            )
            return {
                "success": True,
                "submitted": True,
                "url": post_url,
                "steps": steps + ["confirmed"],
                "platform": self.platform_id,
                "platform_name": self.platform_name,
                "media_count": len(media),
            }
        except PublishAborted:
            logger.info("%s 发布已终止", self.platform_name)
            raise
        except Exception as e:
            logger.exception("%s 发布失败", self.platform_name)
            return {
                "success": False,
                "error": str(e),
                "steps": steps,
                "platform": self.platform_id,
            }
        finally:
            if own and self.close_driver and self.driver is not None:
                if not getattr(self.driver, "_cdp_pooled", False):
                    try:
                        self.driver.quit()
                    except Exception:
                        pass
                self.driver = None

    def _alt_square_urls(self) -> List[str]:
        base = self.square_url.rstrip("/").split("?")[0]
        if self.platform_id == "binance_square":
            return [f"{base}?tab=Home"]
        if self.platform_id == "gate":
            return ["https://www.gate.com/zh/post", "https://www.gate.com/post"]
        return []

    def _wait_for_editor(self, driver, timeout: float) -> bool:
        from public.platforms.cdp_common import PublishAborted, raise_if_publish_aborted

        deadline = time.time() + max(6.0, timeout)
        while time.time() < deadline:
            raise_if_publish_aborted()
            if self._find_body_editor(driver):
                return True
            try:
                driver.execute_script(_ACTIVATE_SHORT_EDITOR_JS)
            except Exception:
                pass
            human_pause(0.35, 0.65)
        return False

    def _find_body_editor(self, driver) -> bool:
        try:
            if self.platform_id == "bitget":
                return bool(driver.execute_script(_FIND_BITGET_DYNAMIC_EDITOR_JS))
            if self.platform_id == "gate":
                return bool(driver.execute_script(_FIND_GATE_EDITOR_JS))
            return bool(driver.execute_script(_FIND_EDITOR_JS))
        except Exception as e:
            logger.debug("%s 查找编辑区异常: %s", self.platform_name, e)
            return False

    def _ensure_okx_orbit(self, driver, steps: List[str]) -> None:
        """确保在 orbit 页，再点「发文」。"""
        try:
            cur = (driver.current_url or "").lower()
        except Exception:
            cur = ""
        if "ventures" in cur or (cur and "/orbit" not in cur):
            navigate_or_activate(driver, self.square_url, for_publish=True, refresh_on_reuse=True)
            steps.append("orbit_reset")
            human_pause(1.2, 2.0)
        self._click_okx_compose(driver, steps)

    def _clear_compose_marks(self, driver) -> None:
        try:
            driver.execute_script(
                r"""
                ['data-pai-compose','data-pai-editor','data-pai-editor-root','data-pai-title'].forEach(attr => {
                    document.querySelectorAll('[' + attr + ']').forEach(el => el.removeAttribute(attr));
                });
                """
            )
        except Exception:
            pass

    def _click_okx_compose(self, driver, steps: List[str]) -> bool:
        """OKX 星球：只点 button 型「发文」，禁止点任何外链。"""
        from selenium.webdriver.common.by import By

        self._clear_compose_marks(driver)
        try:
            cur = (driver.current_url or "").lower()
            if "ventures" in cur or "/orbit" not in cur:
                navigate_or_activate(driver, self.square_url, for_publish=True, refresh_on_reuse=True)
                human_pause(1.0, 1.6)
        except Exception:
            pass

        xpaths = (
            "//button[normalize-space(.)='发文']",
            "//button[contains(normalize-space(.),'发文')]",
            "//*[@role='button' and normalize-space(.)='发文']",
        )
        for xp in xpaths:
            try:
                nodes = driver.find_elements(By.XPATH, xp)
            except Exception:
                continue
            for el in nodes:
                try:
                    if not el.is_displayed():
                        continue
                    if (el.tag_name or "").lower() == "a":
                        continue
                    bad = driver.execute_script(
                        """
                        let n = arguments[0];
                        while (n) {
                          if (n.tagName === 'A') {
                            const h = (n.getAttribute('href')||n.href||'').toLowerCase();
                            if (h && h !== '#' && !h.startsWith('javascript:')) return h;
                          }
                          n = n.parentElement;
                        }
                        return '';
                        """,
                        el,
                    )
                    if bad and (
                        "ventures" in str(bad).lower()
                        or ("okx.com" in str(bad).lower() and "/orbit" not in str(bad).lower())
                    ):
                        continue
                    driver.execute_script(
                        "arguments[0].scrollIntoView({block:'center',inline:'center'});"
                        "arguments[0].click();",
                        el,
                    )
                    human_pause(0.9, 1.5)
                    cur2 = (driver.current_url or "").lower()
                    if "ventures" in cur2:
                        logger.warning("OKX Selenium 点击仍跳转 ventures，跳过该元素")
                        try:
                            navigate_or_activate(driver, self.square_url, for_publish=True, refresh_on_reuse=True)
                            human_pause(0.8, 1.2)
                        except Exception:
                            pass
                        continue
                    if "compose" not in steps:
                        steps.append("compose")
                    return True
                except Exception:
                    continue

        if self._find_compose(driver) and self._click_marked(driver, "compose"):
            human_pause(0.9, 1.5)
            cur3 = (driver.current_url or "").lower()
            if "ventures" not in cur3:
                if "compose" not in steps:
                    steps.append("compose")
                return True
            try:
                navigate_or_activate(driver, self.square_url, for_publish=True, refresh_on_reuse=True)
                human_pause(0.8, 1.2)
            except Exception:
                pass
        return False

    def _find_compose(self, driver) -> bool:
        try:
            if self.platform_id == "okx":
                return bool(driver.execute_script(_FIND_OKX_COMPOSE_JS))
            return bool(
                driver.execute_script(_FIND_COMPOSE_JS, list(self.compose_labels))
            )
        except Exception:
            return False

    _CLICK_COMPOSE_XPATH_JS = r"""
// 兜底点击：找「发文」/「发帖」/「发动态」/「发推」按钮并点击，等待直到弹框出现。
// 策略 1：精确文本按钮
const exact = [
  '发文','发帖','发动态','发推','发布','Post','Share'
];
// 策略 2：包含文本的按钮（兼容带图标的混合文本）
const contains = [
  '发文','发帖','发动态','发推','写点什么'
];
function norm(t) { return (t || '').replace(/\\s+/g, ''); }
function score(el) {
  if (el.tagName !== 'BUTTON' && el.getAttribute('role') !== 'button') return 0;
  const t = norm(el.innerText || el.textContent || '');
  if (!t || t.length > 25) return 0;
  for (const s of exact) { if (t === norm(s)) return 100; }
  for (const s of contains) { if (t.includes(norm(s))) return 80; }
  return 0;
}
function clickEl(el) {
  try { el.click(); return true; } catch(_) {}
  try {
    el.removeAttribute('disabled');
    el.dispatchEvent(new MouseEvent('click', {bubbles:true,cancelable:true}));
    return true;
  } catch(_) {}
  return false;
}
const cands = Array.from(document.querySelectorAll('button,[role="button"]'));
cands.sort((a,b) => score(b) - score(a));
for (const el of cands) {
  if (score(el) <= 0) continue;
  if (!el.getBoundingClientRect || el.getBoundingClientRect().width < 8) continue;
  const st = window.getComputedStyle(el);
  if (st.display === 'none' || st.visibility === 'hidden') continue;
  if (clickEl(el)) {
    return { clicked: (el.innerText||'').trim().slice(0,20), score: score(el) };
  }
}
return { clicked: null, score: 0 };
"""

    def _click_compose_xpath(self, driver) -> bool:
        """用 XPath 直接点侧栏「发文」按钮（兜底）。"""
        try:
            res = driver.execute_script(_CLICK_COMPOSE_XPATH_JS)
            if isinstance(res, dict):
                ok = bool(res.get("clicked"))
                if ok:
                    logger.info("%s XPath 直点击侧栏「%s」", self.platform_name, res.get("clicked"))
                return ok
        except Exception as e:
            logger.debug("点击侧栏失败: %s", e)
        return False


    def _click_bitget_compose(self, driver, steps: List[str]) -> bool:
        """Bitget：只走「发动态」，禁止误点「发布文章/写洞察」。"""
        self._clear_compose_marks(driver)
        try:
            driver.execute_script(_CLICK_BITGET_DYNAMIC_TAB_JS)
        except Exception:
            pass
        human_pause(0.2, 0.4)
        clicked = False
        try:
            if driver.execute_script(_FIND_BITGET_COMPOSE_JS):
                clicked = self._click_marked(driver, "compose")
        except Exception:
            clicked = False
        if not clicked:
            try:
                res = driver.execute_script(
                    r"""
                    function norm(t){return (t||'').replace(/\s+/g,'');}
                    function bad(t){
                      if(!t)return true;
                      if(t.includes('文章')&&!t.includes('动态'))return true;
                      return ['发布文章','发文章','写文章','写洞察','长文'].some(w=>t.includes(w));
                    }
                    for (const el of document.querySelectorAll('button,[role="button"]')) {
                      const t = norm(el.innerText||el.textContent||'');
                      if (!t || bad(t)) continue;
                      if (t==='发动态'||t.includes('发动态')||t==='动态'||t==='发布动态') {
                        try{el.click();return {ok:true,label:t};}catch(_){}
                      }
                    }
                    return {ok:false};
                    """
                )
                clicked = isinstance(res, dict) and res.get("ok")
                if clicked:
                    logger.info("Bitget 兜底点击「%s」", res.get("label"))
            except Exception:
                clicked = False
        if not clicked:
            logger.warning("%s 未找到「发动态」入口", self.platform_name)
            return False
        deadline = time.time() + 5.0
        while time.time() < deadline:
            try:
                driver.execute_script(_CLICK_BITGET_DYNAMIC_TAB_JS)
            except Exception:
                pass
            if self._find_body_editor(driver):
                break
            human_pause(0.25, 0.45)
        human_pause(0.35, 0.65)
        if "compose" not in steps:
            steps.append("compose_dynamic")
        return True

    def _click_compose(self, driver, steps: List[str]) -> bool:
        """点击打开发布框（非 OKX）。"""
        if self.platform_id == "okx":
            return self._click_okx_compose(driver, steps)
        if self.platform_id == "bitget":
            return self._click_bitget_compose(driver, steps)
        # 币安：优先 XPath（按钮文本可能有差异），失败再用 JS 匹配
        compose_done = False
        if self.platform_id == "binance_square":
            if self._click_compose_xpath(driver):
                compose_done = True
            elif self._find_compose(driver) and self._click_marked(driver, "compose"):
                compose_done = True
        else:
            # 先用基线 _find_compose；未命中或标记不可点 → XPath 兜底
            if self._find_compose(driver) and self._click_marked(driver, "compose"):
                compose_done = True
            elif self._click_compose_xpath(driver):
                compose_done = True
        if not compose_done:
            # 终极兜底：遍历所有按钮，检测是否包含目标文本
            try:
                res = driver.execute_script(r"""
                    const targets = ['发文','发帖','发动态','发推','Post','Share','发布'];
                    function norm(t) { return (t||'').replace(/\s+/g,''); }
                    function text(el) {
                        // 优先 innerText，再 fallback 到 textContent
                        let t = '';
                        try { t = el.innerText || ''; } catch(_) {}
                        if (!t.trim()) {
                            try { t = el.textContent || ''; } catch(_) {}
                        }
                        return t.trim();
                    }
                    const buttons = Array.from(document.querySelectorAll('button,[role="button"]'));
                    for (const el of buttons) {
                        if (!el.getBoundingClientRect) continue;
                        const r = el.getBoundingClientRect();
                        if (r.width < 8 || r.height < 8) continue;
                        const st = window.getComputedStyle(el);
                        if (st.display === 'none' || st.visibility === 'hidden') continue;
                        const t = norm(text(el));
                        if (!t) continue;
                        for (const target of targets) {
                            if (t === norm(target) || t.includes(norm(target))) {
                                try { el.click(); } catch(_) {}
                                try {
                                    el.removeAttribute('disabled');
                                    el.dispatchEvent(new MouseEvent('click',{bubbles:true,cancelable:true}));
                                } catch(_) {}
                                return { clicked: t, score: 100 };
                            }
                        }
                    }
                    return { clicked: null };
                """)
                if isinstance(res, dict) and res.get('clicked'):
                    logger.info("%s 终极兜底点击「%s」", self.platform_name, res.get('clicked'))
                    compose_done = True
            except Exception as e:
                logger.debug("%s 终极兜底失败: %s", self.platform_name, e)
        if not compose_done:
            return False
        # 等弹框出现
        deadline = time.time() + 4.0
        modal_seen = False
        modal_js = "return !!document.querySelector('[role=\\'dialog\\'], [class*=\\'modal\\' i], [class*=\\'Modal\\']');"
        while time.time() < deadline:
            try:
                if driver.execute_script(modal_js):
                    modal_seen = True
                    break
            except Exception:
                pass
            human_pause(0.18, 0.32)
        if modal_seen:
            logger.info("%s 已点击侧栏「发文」，弹框已出现", self.platform_name)
        else:
            logger.warning("%s 已点「发文」但 4s 内未见弹框", self.platform_name)
        human_pause(0.4, 0.8)
        if "compose" not in steps:
            steps.append("compose")
        return True

    def _open_compose_if_needed(self, driver, steps: List[str]) -> None:
        self._click_compose(driver, steps)

    def _sync_editor_state(self, driver) -> None:
        try:
            driver.execute_script(
                """
                const el = document.querySelector('[data-pai-editor="1"]');
                if (!el) return false;
                el.dispatchEvent(new Event('input', {bubbles:true}));
                el.dispatchEvent(new Event('change', {bubbles:true}));
                el.dispatchEvent(new Event('blur', {bubbles:true}));
                try { el.focus(); } catch (_) {}
                return true;
                """
            )
        except Exception:
            pass
        human_pause(0.25, 0.5)

    def _media_still_busy(self, driver) -> bool:
        try:
            return bool(
                driver.execute_script(
                    """
                    const editor = document.querySelector('[data-pai-editor="1"]');
                    const root = document.querySelector('[data-pai-editor-root="1"]')
                      || (editor && editor.closest('[role="dialog"], [class*="modal" i], [class*="editor" i], [class*="composer" i]'))
                      || (editor && editor.parentElement) || document.body;
                    function vis(el) {
                      if (!el || !el.getBoundingClientRect) return false;
                      const r = el.getBoundingClientRect();
                      if (r.width < 6 || r.height < 6) return false;
                      const st = window.getComputedStyle(el);
                      return !(st.display === 'none' || st.visibility === 'hidden');
                    }
                    const busySel = [
                      '[role="progressbar"]',
                      '[class*="uploading" i]',
                      '[class*="upload-progress" i]',
                      '[class*="loading" i]',
                      '[class*="spinner" i]',
                      '[class*="skeleton" i]'
                    ].join(',');
                    for (const el of root.querySelectorAll(busySel)) {
                      if (vis(el) && el.getBoundingClientRect().width > 8) return true;
                    }
                    for (const img of root.querySelectorAll('img')) {
                      const r = img.getBoundingClientRect();
                      if (r.width < 40 || r.height < 40) continue;
                      const src = (img.getAttribute('src') || img.src || '').toLowerCase();
                      const cls = String(img.className || '');
                      if (src.includes('avatar') || src.includes('icon') || cls.includes('avatar')) continue;
                      if (!img.complete || !img.naturalWidth) return true;
                    }
                    return false;
                    """
                )
            )
        except Exception:
            return False

    def _submit_button_state(self, driver) -> dict:
        try:
            st = driver.execute_script(
                """
                const words = ['发布','Post','Publish','Submit','发送','确认发布','立即发布','Send','Share','Post now','发文','发帖','发帖子','发动态'];
                function vis(el) {
                  if (!el || !el.getBoundingClientRect) return false;
                  const r = el.getBoundingClientRect();
                  if (r.width < 8 || r.height < 8) return false;
                  const st = window.getComputedStyle(el);
                  return !(st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) < 0.05);
                }
                function lab(el) {
                  return (el.getAttribute('aria-label') || el.innerText || el.textContent || '').replace(/\\s+/g, '').trim();
                }
                const editor = document.querySelector('[data-pai-editor="1"]');
                const inEditor = !!editor || !!(
                  document.querySelector('[contenteditable="true"]') ||
                  document.querySelector('[role="textbox"]') ||
                  document.querySelector('[class*="short-editor" i]') ||
                  document.querySelector('[class*="composer" i]') ||
                  document.querySelector('.editor-container-div') ||
                  document.querySelector('.editor-container--page') ||
                  document.querySelector('[class*="ProseMirror" i]') ||
                  document.querySelector('[class*="PublishBox" i]') ||
                  document.querySelector('[class*="post-editor" i]') ||
                  document.querySelector('[class*="draftEditor" i]') ||
                  document.querySelector('[class*="editor-toolbar" i]') ||
                  document.querySelector('#shortPostEditorImageUploaderBox') ||
                  document.querySelector('#post-editor-more-icon')
                );
                const markedRoot = document.querySelector('[data-pai-editor-root="1"]');
                const cluster = (markedRoot && editor && markedRoot.contains(editor))
                  ? markedRoot
                  : (editor && editor.closest(
                      '.editor-container--page, .editor-container, [role="dialog"], [class*="modal" i], [class*="drawer" i], [class*="popup" i], [class*="sheet" i], [class*="composer" i], [class*="editor" i]'
                    ));
                const nodes = (cluster || document).querySelectorAll('button, [role="button"], [type="submit"]');
                let found = null;
                for (const el of nodes) {
                  if (!vis(el)) continue;
                  const t = lab(el);
                  if (!t || t.length > 16) continue;
                  if (t.includes('文章')) continue;
                  // 已进入编辑器时，文/发帖/发动态 等是提交按钮，不排除
                  if (!inEditor && (t === '发文' || t === '发帖')) continue;
                  if (!words.some(w => t === w || t.includes(w) || t.toLowerCase() === w.toLowerCase())) continue;
                  found = el;
                  if (t === '发布' || t.toLowerCase() === 'post' || t.toLowerCase() === 'publish') break;
                }
                if (!found) return { found: false, enabled: false, label: '', disabled: false };
                const disabled = !!(found.disabled || found.getAttribute('aria-disabled') === 'true');
                return { found: true, enabled: !disabled, label: lab(found).slice(0, 16), disabled };
                """
            )
            return st if isinstance(st, dict) else {}
        except Exception:
            return {}

    def _wait_before_submit(self, driver, *, has_media: bool) -> None:
        if has_media:
            logger.info("%s 等待图片加载完成（加载中发布按钮会是灰色）…", self.platform_name)
            self._wait_media_settle(driver, timeout=22.0)
            human_pause(2.4, 4.0)
        deadline = time.time() + (18.0 if has_media else 8.0)
        last = {}
        while time.time() < deadline:
            if has_media and self._media_still_busy(driver):
                time.sleep(0.45)
                continue
            last = self._submit_button_state(driver)
            if last.get("enabled"):
                logger.info("%s 提交按钮已可点「%s」", self.platform_name, last.get("label") or "发布")
                human_pause(0.5, 1.0)
                return
            time.sleep(0.45)
        logger.warning(
            "%s 等待后提交按钮仍未就绪 found=%s enabled=%s label=%s",
            self.platform_name,
            last.get("found"),
            last.get("enabled"),
            last.get("label"),
        )
        if has_media:
            human_pause(2.0, 3.0)

    def _click_result_ok(self, res) -> tuple:
        """点击脚本可能返回 bool 或 {ok, label, score, candidates}。非空 dict 在 Python 里恒为真。"""
        if isinstance(res, dict):
            ok = bool(res.get("ok"))
            label = str(res.get("label") or "").strip()
            compact = label.replace(" ", "")
            cands = res.get("candidates") if isinstance(res.get("candidates"), list) else []
            if ok and compact in {"发文", "发帖", "发帖子", "发动态"}:
                logger.warning(
                    "%s 点到的是开编辑器「%s」，不算提交",
                    self.platform_name,
                    label,
                )
                ok = False
            logger.info(
                "%s 点击结果 ok=%s label=%r score=%s candidates=%s nearby=%s",
                self.platform_name,
                ok,
                label,
                res.get("score"),
                cands[:6] if cands else [],
                (res.get("nearby") or [])[:8],
            )
            return ok, label, cands
        return bool(res), "", []

    def _force_click_binance_publish_button(self, driver) -> str:
        """
        兜底：币安弹框的「发文」提交按钮。
        真实 DOM：<div class="css-1f466lo"><button data-bn-type="button"><span data-bn-type="text">发文</span></button></div>
        OKX：<button class="publishBtn-qrlWy"><span>发文</span></button>
        """
        try:
            res = driver.execute_script(
                r"""
                const SUBMIT_TEXTS = new Set([
                  '发文','发帖','发帖子','发动态','发布','发送','立即发布','确认发布',
                  'Post','Publish','Submit','Send','Share','Post now'
                ]);
                const NAV_TEXTS = new Set(['发文','发帖','发帖子','发动态']);
                const norm = (s) => (s || '').replace(/\s+/g, '').trim();
                function labelOf(el) {
                    return norm(el.getAttribute('aria-label') || el.innerText || el.textContent || '');
                }
                function tryClick(el) {
                    try { el.removeAttribute('disabled'); el.classList.remove('disabled'); } catch(_) {}
                    try { el.style.pointerEvents = 'auto'; } catch(_) {}
                    const r = el.getBoundingClientRect();
                    if (r.width < 4 || r.height < 4) return false;
                    const st = window.getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden') return false;
                    try { el.scrollIntoView({block:'center'}); } catch(_) {}
                    try { el.focus(); } catch(_) {}
                    try { el.click(); return true; } catch(_) {}
                    try {
                      el.dispatchEvent(new MouseEvent('mousedown', {bubbles:true, view:window}));
                      el.dispatchEvent(new MouseEvent('mouseup', {bubbles:true, view:window}));
                      el.dispatchEvent(new MouseEvent('click', {bubbles:true, view:window}));
                      return true;
                    } catch(_) { return false; }
                }
                // 策略 1：币安新版弹框提交按钮
                // button[data-bn-type="button"] 在 .css-1f466lo 里（弹框底部工具栏）
                for (const el of document.querySelectorAll('.css-1f466lo button[data-bn-type="button"], [class*="shortPostEditor" i] button[data-bn-type="button"], [class*="short-editor" i] button[data-bn-type="button"]')) {
                    const t = labelOf(el);
                    if (t && SUBMIT_TEXTS.has(t)) {
                        if (tryClick(el)) return { ok: true, label: t, where: 'bn_submit_btn' };
                    }
                    // span[data-bn-type="text"] 承载文本
                    const span = el.querySelector('span[data-bn-type="text"]');
                    if (span) {
                        const st = labelOf(span);
                        if (st && SUBMIT_TEXTS.has(st)) {
                            if (tryClick(el)) return { ok: true, label: st, where: 'bn_span_submit' };
                        }
                    }
                }
                // 策略 2：OKX 发布按钮
                const okxBtn = document.querySelector('.publishBtn-qrlWy, [class*="publishBtn" i]');
                if (okxBtn) {
                    const t = labelOf(okxBtn);
                    if (t && SUBMIT_TEXTS.has(t) && tryClick(okxBtn)) {
                        return { ok: true, label: t, where: 'okx_publish' };
                    }
                }
                // 策略 2b：Gate 发帖页 .editor-container--page 内 .editor-bar「发布」（排除左侧导航）
                const gateRoot = document.querySelector('.editor-container--page, [data-pai-editor-root="1"]');
                if (gateRoot) {
                    for (const el of gateRoot.querySelectorAll('.editor-bar button, .editor-bar [role="button"], .editor-actions button')) {
                        const r = el.getBoundingClientRect();
                        if (r.left + r.width / 2 < window.innerWidth * 0.22) continue;
                        const t = labelOf(el);
                        if (t === '发布' || t.toLowerCase() === 'post' || t.toLowerCase() === 'publish') {
                            if (tryClick(el)) return { ok: true, label: t, where: 'gate_editor_bar' };
                        }
                    }
                }
                // 策略 3：在弹框容器内找「发文」按钮
                const editor = document.querySelector('[data-pai-editor="1"]');
                if (editor) {
                    const scope = editor.closest('.short-editor-inner, .short-editor-content.focus, [class*="short-editor" i], [class*="shortPostEditor" i], .css-1f466lo, [class*="editor-toolbar" i]');
                    if (scope) {
                        for (const el of scope.querySelectorAll('button, [role="button"]')) {
                            const t = labelOf(el);
                            if (t && SUBMIT_TEXTS.has(t)) {
                                if (tryClick(el)) return { ok: true, label: t, where: 'editor_scope' };
                            }
                        }
                    }
                }
                // 策略 4：document.body（只接受 primary/form footer 类）
                for (const el of document.body.querySelectorAll('button, [role="button"]')) {
                    const t = labelOf(el);
                    if (!t || !SUBMIT_TEXTS.has(t)) continue;
                    // 跳过导航入口
                    if (NAV_TEXTS.has(t)) {
                        // 只接受在弹框/编辑器范围内的
                        const inEditor = el.closest('[class*="short-editor" i], [class*="editor" i], [class*="toolbar" i], [class*="footer" i], [class*="submit" i]');
                        if (!inEditor) continue;
                    }
                    if (tryClick(el)) return { ok: true, label: t, where: 'body_primary' };
                }
                return { ok: false, reason: 'no_match' };
                """
            )
            if isinstance(res, dict) and res.get("ok"):
                logger.info(
                    "%s 兜底点击：%s [%s]",
                    self.platform_name,
                    res.get("label") or "发文",
                    res.get("where"),
                )
                return str(res.get("label") or "发文")
            else:
                logger.debug("force_click_binance_publish_button 未命中: %s", res.get("reason") if isinstance(res, dict) else res)
        except Exception as e:
            logger.warning("force_click_binance_publish_button 异常: %s", e)
        return ""

    def _click_submit(self, driver) -> tuple:
        if self.platform_id == "bitget":
            ok = self._click_bitget_submit(driver)
            return ok, "发布" if ok else "", []
        if self.platform_id == "gate":
            ok = self._click_gate_submit(driver)
            return ok, "发布" if ok else "", []
        labels = list(self.submit_labels)
        last_cands: list = []
        allow_disabled = False

        # 编辑器场景快速兜底：直接根据 [data-pai-editor] 在其祖父链里找「发文/发帖/发布」按钮
        # 解决币安新版广场 DOM 没有 modal/dialog 容器的问题
        for attempt in range(12):
            if attempt == 0:
                fb = self._force_click_binance_publish_button(driver)
                if fb:
                    return True, fb, last_cands

            # 尝试 4 次仍失败 → 允许点 disabled 按钮
            if attempt >= 4 and not allow_disabled:
                logger.info("%s 切换到 allowDisabled=True（强制点击）", self.platform_name)
                allow_disabled = True

            # 策略 1：精确查找
            for strategy in (1, 2):
                try:
                    if strategy == 1:
                        res = driver.execute_script(_CLICK_EXACT_PUBLISH_JS, allow_disabled)
                    else:
                        res = driver.execute_script(_CLICK_SUBMIT_JS, labels, allow_disabled)
                    ok, label, cands = self._click_result_ok(res)
                    if cands:
                        last_cands = cands
                    if isinstance(res, dict) and res.get("waiting"):
                        logger.info(
                            "%s 「%s」还是灰色（%s/12）",
                            self.platform_name,
                            res.get("label") or "发布",
                            attempt + 1,
                        )
                        human_pause(0.9, 1.4)
                        break  # break strategy, retry from top
                    if ok:
                        return True, label or "发布", last_cands
                except Exception as e:
                    logger.debug("点击策略 %s 失败 attempt=%s: %s", strategy, attempt, e)
                    break  # try next strategy

            # 策略 2：Selenium 原生点击
            ok, lbl = self._click_submit_selenium(driver, allow_disabled=allow_disabled), "发布"
            if ok:
                return True, lbl, last_cands

            # 策略 3：坐标点击（备用）
            if self._click_submit_by_coords(driver):
                return True, "发布", last_cands

            # 策略 4：强制点击编辑器内所有「发布」类按钮（即便 disabled / pointer-events:none）
            if allow_disabled and attempt >= 8:
                try:
                    res = driver.execute_script(r"""
                        const editor = document.querySelector('[data-pai-editor="1"]');
                        const root = editor ? editor.closest(
                          '[role="dialog"], [class*="modal" i], [class*="drawer" i], [class*="popup" i], [class*="sheet" i], [class*="composer" i], [class*="short-editor"], [class*="editor" i], [data-pai-editor-root="1"], [class*="PublishBox" i], [class*="post-editor" i], [class*="draftEditor" i]'
                        ) || editor.parentElement || document.body : document.body;
                        const all = root.querySelectorAll('button, [role="button"], [type="submit"]');
                        const out = [];
                        for (const el of all) {
                          const txt = ((el.getAttribute('aria-label') || el.innerText || el.textContent || '') + '').replace(/\s+/g, '').trim();
                          if (!txt) continue;
                          if (/^(发文|发帖|发帖子|发动态|发布|发送|确认发布|立即发布|Post|Publish|Submit|Send|Post now|Share)$/i.test(txt)) {
                            try { el.removeAttribute('disabled'); el.style.removeProperty('pointer-events'); } catch(_) {}
                            try { el.click(); return { ok: true, label: txt }; } catch(_) {}
                            try { el.dispatchEvent(new MouseEvent('click',{bubbles:true,cancelable:true,view:window})); return { ok: true, label: txt }; } catch(_) {}
                            out.push(txt);
                          }
                        }
                        return { ok: false, label: out.join('|') };
                    """)
                    if isinstance(res, dict) and res.get("ok"):
                        logger.info("%s 强制点击编辑器内按钮「%s」成功", self.platform_name, res.get("label") or "发布")
                        return True, res.get("label") or "发布", last_cands
                except Exception as e:
                    logger.debug("强制点击编辑器内按钮失败 attempt=%s: %s", attempt, e)

            human_pause(0.8, 1.3)

        return False, "", last_cands

    def _submit_state(self, driver) -> dict:
        try:
            st = driver.execute_script(_SUBMIT_STATE_JS)
            return st if isinstance(st, dict) else {}
        except Exception:
            return {}

    def _pick_new_post_url(self, driver, urls_before: set) -> str:
        """只认当前页变成了帖子链接，不把信息流里新冒出来的别人的帖当成功。"""
        try:
            cur = (driver.current_url or "").strip().split("#")[0]
            cur_l = cur.lower()
            if any(m.lower() in cur_l for m in self.post_url_markers) and cur not in urls_before:
                return cur
        except Exception:
            pass
        return ""

    def _wait_submit_confirmed(
        self,
        driver,
        *,
        body: str,
        urls_before: set,
        timeout: float = 14.0,
    ) -> tuple:
        """点完发布后必须看到新帖链接 / 成功提示，否则算失败。"""
        had_body = len((body or "").strip()) >= 16
        logger.info("%s _wait_submit_confirmed 开始，had_body=%s", self.platform_name, had_body)
        # 一次性 dump：列出 BODY 全部按钮和 editor（调试用，打破 modal 限制）
        try:
            dump = driver.execute_script(r"""
const editor = document.querySelector('[data-pai-editor="1"]');
const inModal = editor ? !!editor.closest('[role="dialog"], [class*="PublishBox" i]') : false;
const allBtns = Array.from(document.body.querySelectorAll('button, [role="button"], [type="submit"], [data-bn-type="button"]'));
const visible = allBtns.map((el, i) => {
  try {
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) return null;
    const st = window.getComputedStyle(el);
    if (st.display === 'none') return null;
    return {
      i, text: (el.innerText || el.textContent || '').replace(/\s+/g,' ').trim().slice(0,30),
      cls: String(el.className||'').replace(/\s+/g,' ').trim().slice(0,60),
      role: el.getAttribute('role')||'',
      bntype: el.getAttribute('data-bn-type')||'',
      disabled: !!el.disabled,
      x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height)
    };
  } catch(_) { return null; }
}).filter(Boolean);
return {
  hasEditor: !!editor,
  editorInModal: inModal,
  editorText: editor ? (editor.textContent||'').slice(0,30) : '',
  buttonCount: visible.length,
  buttons: visible.slice(0, 50),
  modalContainer: editor ? (() => { const m = editor.closest('[role="dialog"],[class*="PublishBox" i],[class*="editor" i]'); return m ? m.tagName + '.' + String(m.className||'').slice(0,40) : null; })() : null
};
            """)
            logger.info("%s 弹框按钮 dump: %s", self.platform_name, dump)
        except Exception as e:
            logger.info("%s 弹框 dump 失败: %s", self.platform_name, e)
        from public.platforms.cdp_common import PublishAborted, raise_if_publish_aborted

        deadline = time.time() + max(6.0, timeout)
        last: dict = {}
        closed_since = None
        last_log = 0.0
        bitget_confirm_at = 0.0
        while time.time() < deadline:
            raise_if_publish_aborted()
            post_url = self._pick_new_post_url(driver, urls_before)
            if post_url:
                return True, post_url, "出现新帖链接"
            last = self._submit_state(driver)
            now = time.time()
            if now - last_log >= 2.5:
                last_log = now
                logger.info(
                    "%s 确认中 editor=%s len=%s modal=%s href=%s",
                    self.platform_name,
                    last.get("editorPresent"),
                    last.get("editorLen"),
                    last.get("modalOpen"),
                    str(last.get("href") or "")[:80],
                )
            toasts = " ".join(str(t) for t in (last.get("toasts") or []))
            toast_l = toasts.lower()
            if any(
                w in toasts
                for w in ("发布成功", "已发布", "发送成功", "发帖成功", "动态已发布")
            ) or any(
                w in toast_l
                for w in ("published successfully", "post successful", "posted successfully")
            ):
                logger.info("%s 检测到成功 toast: %s", self.platform_name, toasts[:80])
                # OKX：检测到成功 toast 后必须确认正文确实消失（防止假 toast）
                if self.platform_id == "okx" and had_body:
                    cur_state = self._submit_state(driver)
                    cur_len = int(cur_state.get("editorLen") or 0)
                    if cur_len >= 16:
                        logger.warning(
                            "%s 检测到成功 toast 但编辑器仍有 %s 字，内容未发出",
                            self.platform_name, cur_len,
                        )
                        return False, "", f"检测到成功 toast 但编辑器仍有内容（{cur_len} 字），疑似假成功"
                return True, last.get("href") or "", f"成功提示「{toasts[:40]}」"
            if any(
                w in toasts
                for w in ("发布失败", "发送失败", "未登录", "请先登录", "请登录")
            ):
                return False, "", toasts[:80] or "页面提示失败"

            href = str(last.get("href") or "").lower()
            if any(w in href for w in ("/login", "/signin", "/account/login")):
                return False, "", "跳到了登录页，帖子未发出"

            editor_on = bool(last.get("editorPresent"))
            modal_on = bool(last.get("modalOpen"))
            editor_len = int(last.get("editorLen") or 0)
            composing = editor_on or modal_on
            if self.platform_id == "bitget" and composing and now - bitget_confirm_at >= 1.8:
                if self._click_bitget_confirm_submit(driver):
                    bitget_confirm_at = now
                    human_pause(0.25, 0.45)
            if composing:
                closed_since = None
            elif self.platform_id != "okx":
                # OKX 编辑区关闭不能当成功（OKX 有时会静默失败）
                # binance_square/bitget：编辑区关闭+1.5s+无新帖链接 = 成功
                if closed_since is None:
                    closed_since = time.time()
                elif time.time() - closed_since >= 1.5:
                    post_url = self._pick_new_post_url(driver, urls_before)
                    if post_url:
                        return True, post_url, "出现新帖链接"
                    return True, last.get("href") or "", "编辑区已关闭"

            if had_body and editor_on and editor_len < 8 and not modal_on and self.platform_id != "okx":
                post_url = self._pick_new_post_url(driver, urls_before)
                if post_url:
                    return True, post_url, "出现新帖链接"
            if self.platform_id == "gate" and had_body and editor_on:
                body_len = len((body or "").strip())
                if body_len >= 16 and editor_len <= max(14, int(body_len * 0.25)):
                    return True, last.get("href") or "", "Gate 编辑区正文已清空"
            time.sleep(0.4)

        post_url = self._pick_new_post_url(driver, urls_before)
        if post_url:
            return True, post_url, "出现新帖链接"

        editor_on = bool(last.get("editorPresent"))
        modal_on = bool(last.get("modalOpen"))
        editor_len = int(last.get("editorLen") or 0)
        if had_body and editor_on and editor_len >= 16:
            return False, "", f"编辑区还在（{editor_len} 字），点击没有发出去"
        if self.platform_id == "gate" and had_body:
            body_len = len((body or "").strip())
            if editor_len <= max(14, int(body_len * 0.25)):
                return True, last.get("href") or "", "Gate 编辑区正文已清空"
        if editor_on or modal_on:
            return False, "", "编辑弹窗还开着，帖子未发出"
        if closed_since is not None and self.platform_id != "okx":
            return True, last.get("href") or "", "编辑区已关闭"
        return False, "", "点击后未出现新帖链接或成功提示"

    def _sync_bitget_form(self, driver) -> None:
        try:
            driver.execute_script(_SYNC_BITGET_FORM_JS)
        except Exception:
            pass
        human_pause(0.3, 0.6)

    def _wait_bitget_submit_ready(self, driver, timeout: float = 12.0) -> bool:
        deadline = time.time() + max(4.0, timeout)
        while time.time() < deadline:
            try:
                ready = driver.execute_script(
                    """
                    const scopes = [];
                    const editor = document.querySelector('[data-pai-editor="1"]');
                    if (editor) {
                      const m = editor.closest('[role="dialog"], [class*="modal" i], [class*="Modal"]');
                      if (m) scopes.push(m);
                    }
                    if (!scopes.length) scopes.push(document.body);
                    function norm(t){return (t||'').trim().replace(/\\s+/g,'');}
                    for (const scope of scopes) {
                      for (const el of scope.querySelectorAll('button, [role="button"], a, span, div')) {
                        const t = norm(el.innerText || el.textContent || '');
                        if (t !== '发布' || t.includes('文章')) continue;
                        const r = el.getBoundingClientRect();
                        if (r.width < 8 || r.height < 8) continue;
                        if (el.disabled || el.getAttribute('aria-disabled') === 'true') continue;
                        if (r.top < window.innerHeight * 0.35) continue;
                        return true;
                      }
                    }
                    return false;
                    """
                )
                if ready:
                    return True
            except Exception:
                pass
            self._sync_bitget_form(driver)
            human_pause(0.45, 0.75)
        return False

    def _click_gate_submit(self, driver) -> bool:
        """Gate /zh/post：只点发帖区 .editor-bar 内「发布」，不点左侧导航开弹窗。"""
        from selenium.webdriver.common.by import By

        for attempt in range(12):
            allow_disabled = attempt >= 6
            try:
                if driver.execute_script(_CLICK_GATE_SUBMIT_JS, allow_disabled):
                    logger.info("%s Gate 发布：editor-bar 内点击成功", self.platform_name)
                    return True
            except Exception as e:
                logger.debug("Gate JS 发布 attempt=%s: %s", attempt, e)

            xpaths = (
                "//*[contains(@class,'editor-container--page')]//*[contains(@class,'editor-bar')]//button[normalize-space(.)='发布']",
                "//*[contains(@class,'editor-container--page')]//button[normalize-space(.)='发布']",
                "//*[@data-pai-editor-root='1']//*[contains(@class,'editor-bar')]//button[normalize-space(.)='发布']",
            )
            candidates: List[tuple] = []
            for xp in xpaths:
                try:
                    nodes = driver.find_elements(By.XPATH, xp)
                except Exception:
                    continue
                for el in nodes:
                    try:
                        if not el.is_displayed():
                            continue
                        if not allow_disabled:
                            if (el.get_attribute("disabled") or "").lower() in ("true", "disabled"):
                                continue
                            if (el.get_attribute("aria-disabled") or "").lower() == "true":
                                continue
                        in_nav = driver.execute_script(
                            """
                            const el = arguments[0];
                            if (el.closest('aside, nav, [class*="sidebar" i], [class*="side-nav" i]')) return true;
                            const r = el.getBoundingClientRect();
                            return (r.left + r.width / 2) < window.innerWidth * 0.22 && r.top > 60;
                            """,
                            el,
                        )
                        if in_nav:
                            continue
                        top = driver.execute_script(
                            "return arguments[0].getBoundingClientRect().top", el
                        )
                        left = driver.execute_script(
                            "return arguments[0].getBoundingClientRect().left", el
                        )
                        score = 200 + (top or 0) / 10 + (left or 0) / 20
                        if el.find_elements(By.XPATH, "./ancestor::*[contains(@class,'editor-bar')]"):
                            score += 150
                        candidates.append((score, el))
                    except Exception:
                        continue

            candidates.sort(key=lambda x: -x[0])
            for _, el in candidates[:6]:
                try:
                    click_el = driver.execute_script(
                        "return arguments[0].closest('button,[role=\"button\"]') || arguments[0];",
                        el,
                    )
                    if click_el:
                        driver.execute_script(
                            "arguments[0].scrollIntoView({block:'center',inline:'center'});"
                            "arguments[0].click();",
                            click_el,
                        )
                        logger.info("%s Gate 发布：XPath 兜底点击成功", self.platform_name)
                        return True
                except Exception:
                    continue
            human_pause(0.6, 1.0)
        return False

    def _click_bitget_confirm_submit(self, driver) -> bool:
        try:
            if driver.execute_script(_CLICK_BITGET_CONFIRM_JS):
                logger.info("%s 已点击「确认发布」", self.platform_name)
                return True
        except Exception as e:
            logger.debug("Bitget 确认发布 click: %s", e)
        return False

    def _click_bitget_submit(self, driver) -> bool:
        from selenium.webdriver.common.by import By

        for attempt in range(14):
            allow_disabled = attempt >= 8
            try:
                if driver.execute_script(_CLICK_BITGET_SUBMIT_JS, allow_disabled):
                    return True
            except Exception as e:
                logger.debug("Bitget JS 发布 attempt=%s: %s", attempt, e)
            xpaths = (
                "//*[contains(@class,'modal') or contains(@class,'Modal') or @role='dialog']"
                "//*[self::button or @role='button' or contains(@class,'btn')]"
                "[normalize-space(.)='发布']",
                "//button[normalize-space(.)='发布']",
                "//*[@role='button' and normalize-space(.)='发布']",
                "//*[contains(@class,'btn') and normalize-space(.)='发布']",
                "//span[normalize-space(.)='发布']/ancestor::button[1]",
                "//span[normalize-space(.)='发布']/ancestor::*[@role='button'][1]",
                "//span[normalize-space(.)='发布']/ancestor::*[contains(@class,'btn')][1]",
            )
            candidates: List[tuple] = []
            for xp in xpaths:
                try:
                    nodes = driver.find_elements(By.XPATH, xp)
                except Exception:
                    continue
                for el in nodes:
                    try:
                        if not el.is_displayed():
                            continue
                        if not allow_disabled:
                            if (el.get_attribute("disabled") or "").lower() in ("true", "disabled"):
                                continue
                            if (el.get_attribute("aria-disabled") or "").lower() == "true":
                                continue
                        txt = driver.execute_script(
                            "return (arguments[0].innerText||arguments[0].textContent||'').replace(/\\s+/g,'').trim()",
                            el,
                        )
                        if txt != "发布" or "文章" in txt:
                            continue
                        top = driver.execute_script(
                            "return arguments[0].getBoundingClientRect().top",
                            el,
                        )
                        score = 100 + (top or 0) / 10
                        if top and top < driver.execute_script("return window.innerHeight * 0.22"):
                            score -= 200
                        candidates.append((score, el))
                    except Exception:
                        continue

            candidates.sort(key=lambda x: -x[0])
            for _, el in candidates[:8]:
                try:
                    click_el = driver.execute_script(
                        """
                        const el = arguments[0];
                        return el.closest('button,[role="button"],a,[class*="btn"]') || el;
                        """,
                        el,
                    )
                    if click_el:
                        driver.execute_script(
                            "arguments[0].scrollIntoView({block:'center',inline:'center'});"
                            "arguments[0].click();",
                            click_el,
                        )
                        return True
                except Exception:
                    try:
                        el.click()
                        return True
                    except Exception:
                        continue

            human_pause(0.6, 1.0)
        try:
            dbg = driver.execute_script(_DEBUG_BITGET_SUBMIT_JS)
            logger.warning("Bitget 未点到发布按钮，候选: %s", dbg)
        except Exception:
            pass
        return False

    def _click_submit_selenium(self, driver, *, allow_disabled: bool = False) -> bool:
        from selenium.webdriver.common.by import By

        labels = list(self.submit_labels)
        editor = None
        try:
            editors = driver.find_elements(By.CSS_SELECTOR, '[data-pai-editor="1"]')
            editor = editors[0] if editors else None
        except Exception:
            editor = None

        candidates: List[tuple] = []
        selectors = (
            'button, [role="button"], a, [class*="btn"], [class*="button"], '
            'span[class*="btn"], div[class*="submit"]'
        )
        try:
            nodes = driver.find_elements(By.CSS_SELECTOR, selectors)
        except Exception:
            return False

        for el in nodes:
            try:
                if not el.is_displayed():
                    continue
                if not allow_disabled:
                    if (el.get_attribute("disabled") or "").lower() in ("true", "disabled"):
                        continue
                    if (el.get_attribute("aria-disabled") or "").lower() == "true":
                        continue
                t = (el.text or el.get_attribute("aria-label") or el.get_attribute("title") or "").strip()
                compact = "".join(t.split())
                if not compact or len(compact) > 18:
                    continue
                if "文章" in compact:
                    continue
                if compact in {"发文", "发帖", "发帖子", "发动态"}:
                    continue
                if not any(lab.replace(" ", "") in compact or lab.lower() in t.lower() for lab in labels):
                    continue
                in_nav = driver.execute_script(
                    """
                    const el = arguments[0];
                    const ed = arguments[1];
                    const chrome = el.closest(
                      'header, nav, [class*="navbar" i], [class*="side-nav" i], [class*="sidenav" i]'
                    );
                    if (!chrome) return false;
                    const cluster = ed && ed.closest(
                      '[role="dialog"], [class*="modal"], [class*="drawer"], [class*="popup"], [class*="sheet"], [class*="composer"]'
                    );
                    if (cluster && cluster.contains(el)) return false;
                    return true;
                    """,
                    el,
                    editor,
                )
                if in_nav:
                    continue
                score = 40
                for i, lab in enumerate(labels):
                    if lab.replace(" ", "") in compact or lab.lower() == t.lower():
                        score = max(score, 100 - i)
                tag = (el.tag_name or "").lower()
                if tag == "button" or el.get_attribute("role") == "button":
                    score += 8
                if editor is not None:
                    near = driver.execute_script(
                        """
                        const ed = arguments[0], btn = arguments[1];
                        if (!ed) return 0;
                        const cluster = ed.closest(
                          '[role="dialog"], [class*="modal"], [class*="drawer"], [class*="popup"], [class*="editor"], [data-pai-editor-root="1"]'
                        );
                        if (cluster && cluster.contains(btn)) return 100;
                        const er = ed.getBoundingClientRect();
                        const r = btn.getBoundingClientRect();
                        const dist = Math.hypot(
                          (r.left + r.width/2) - (er.left + er.width/2),
                          (r.top + r.height/2) - (er.top + er.height/2)
                        );
                        return dist < 380 ? 55 : 0;
                        """,
                        editor,
                        el,
                    )
                    if not near:
                        continue
                    score += int(near or 0)
                candidates.append((score, el))
            except Exception:
                continue

        candidates.sort(key=lambda x: -x[0])
        for score, el in candidates[:6]:
            if score < 20:
                break
            try:
                driver.execute_script(
                    "arguments[0].scrollIntoView({block:'center', inline:'center'});"
                    "arguments[0].click();",
                    el,
                )
                return True
            except Exception:
                try:
                    el.click()
                    return True
                except Exception:
                    continue
        return False

    def _click_submit_by_coords(self, driver) -> bool:
        """备用：找到「发布」类按钮位置，用坐标点击（绕过遮挡/JS 问题）。"""
        try:
            hit = driver.execute_script("""
                const words = ['发布','发送','Post','Publish','Submit','立即发布','确认发布'];
                function vis(el) {
                  if (!el || !el.getBoundingClientRect) return null;
                  const r = el.getBoundingClientRect();
                  if (r.width < 8 || r.height < 8) return null;
                  const st = window.getComputedStyle(el);
                  if (st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) < 0.05) return null;
                  return r;
                }
                function ownText(el) {
                  return ((el.getAttribute('aria-label') || el.getAttribute('title') || el.innerText || el.textContent || '').replace(/\\s+/g,'').trim()).slice(0,12);
                }
                function clickable(el) {
                  return el.closest('button,[role="button"],[type="submit"],[class*="btn"],[class*="button"]') || el;
                }
                const editor = document.querySelector('[data-pai-editor="1"]');
                const cluster = editor && editor.closest('[role="dialog"],[class*="modal"],[class*="drawer"],[class*="popup"],[class*="sheet"],[class*="composer"]');
                const roots = cluster ? [cluster, document.body] : [document.body];
                let best = null, bestSc = 0;
                for (const root of roots) {
                  for (const el of root.querySelectorAll('button,[role="button"],[class*="btn"]')) {
                    const r = vis(el);
                    if (!r) continue;
                    if (el.disabled || el.getAttribute('aria-disabled') === 'true') continue;
                    const t = ownText(el);
                    const cls = String(el.className || '');
                    let sc = 0;
                    if (words.some(w => t.includes(w) && !['发文','发帖','发动态'].includes(t))) sc = 100;
                    else if (words.some(w => t.includes(w))) sc = 40;
                    else continue;
                    if (/primary|solid|bn-button|submit/i.test(cls)) sc += 20;
                    if (r.top < window.innerHeight * 0.45 && r.top > window.innerHeight * 0.05) sc += 30;
                    if (sc > bestSc) { bestSc = sc; best = el; }
                  }
                }
                if (!best || bestSc < 80) return null;
                const r = best.getBoundingClientRect();
                return { x: r.left + r.width/2, y: r.top + r.height/2 };
                """)
            if not hit:
                return False
            x, y = float(hit["x"]), float(hit["y"])
            from selenium.webdriver.common.action_chains import ActionChains

            ActionChains(driver).move_to_element_with_offset(
                driver.find_element("tag name", "body"), x, y
            ).click().perform()
            return True
        except Exception as e:
            logger.debug("坐标点击失败: %s", e)
            return False

    def _click_marked(self, driver, attr: str) -> bool:
        sel = f'[data-pai-{attr}="1"]'
        try:
            return bool(
                driver.execute_script(
                    """
                    const el = document.querySelector(arguments[0]);
                    if (!el) return false;
                    el.scrollIntoView({block:'center'});
                    el.click();
                    return true;
                    """,
                    sel,
                )
            )
        except Exception:
            return False

    def _fill_bitget_title(self, driver, title: str) -> bool:
        from selenium.webdriver.common.by import By

        if not title.strip():
            return False
        try:
            driver.execute_script(_FIND_BITGET_FIELDS_JS)
            found_title = driver.execute_script(_FIND_BITGET_TITLE_JS)
        except Exception:
            found_title = False
        if not found_title:
            return False
        try:
            field = driver.find_element(By.CSS_SELECTOR, '[data-pai-title="1"]')
        except Exception:
            return False
        try:
            field.click()
            type_text_human(driver, field, title, min_delay=0.03, max_delay=0.1, clear_first=True)
            return True
        except Exception:
            return False

    def _type_text(self, driver, text: str, *, clear_first: bool = True) -> None:
        from selenium.webdriver.common.by import By

        from public.platforms.cdp_common import type_text_gate

        text = sanitize_typed_text(text)
        if not text:
            return

        use_gate_writer = self.platform_id in ("gate", "bitget")

        for attempt in range(2):
            if not self._find_body_editor(driver):
                human_pause(0.2, 0.4)
                continue
            try:
                editor = driver.find_element(By.CSS_SELECTOR, '[data-pai-editor="1"]')
                if use_gate_writer:
                    type_text_gate(driver, editor, text)
                    return
            except Exception as exc:
                logger.warning("%s 正文写入第 %s 次失败: %s", self.platform_name, attempt + 1, exc)
                human_pause(0.25, 0.45)
                continue
            try:
                if clear_first and driver.execute_script(_SET_EDITOR_TEXT_JS, text):
                    return
            except Exception:
                pass
            try:
                editor = driver.find_element(By.CSS_SELECTOR, '[data-pai-editor="1"]')
                editor.click()
                type_text_human(
                    driver,
                    editor,
                    text,
                    clear_first=True,
                )
                return
            except Exception as exc:
                logger.warning("%s type_text_human 失败: %s", self.platform_name, exc)
                human_pause(0.2, 0.4)
        raise RuntimeError("无法写入正文编辑区")

    def _count_editor_media(self, driver, prefer: str = "image") -> int:
        try:
            n = driver.execute_script(_COUNT_EDITOR_MEDIA_JS, prefer)
            return int(n or 0)
        except Exception:
            return 0

    def _has_modal_editor(self, driver) -> bool:
        """检查弹框或入口编辑器内是否有 file input（防误传到无关页面）。"""
        try:
            return bool(driver.execute_script(r"""
                const host = (location.hostname || '').toLowerCase();
                // Bitget / Gate：图常走粘贴或页级 file input，不要求藏在弹层里
                if (host.includes('bitget.com') || host.includes('gate.com')) {
                    if (document.querySelector('[data-pai-editor="1"]')) return true;
                }
                // 币安弹框/入口 editor（.focus 区分弹框；无 .focus 时是广场上方入口编辑器）
                const binanceEd = document.querySelector('.short-editor-editor-wrapper [contenteditable="true"], .short-editor-editor-wrapper .ProseMirror, .short-editor-content [contenteditable="true"], .short-editor-content .ProseMirror, [data-pai-editor="1"]');
                if (binanceEd) {
                    // 找最近的 .short-editor-inner，看里面是否有 file input
                    const root = binanceEd.closest('.short-editor-inner') || binanceEd.parentElement;
                    if (root && root.querySelector('input[type="file"]')) return true;
                }
                // OKX 入口 editor
                const okxEd = document.querySelector('.composerEntry-vGyBD [contenteditable="true"], .composerEntry-vGyBD .ProseMirror');
                if (okxEd) {
                    const root = okxEd.closest('.composerEntry-vGyBD') || okxEd.parentElement;
                    if (root && root.querySelector('input[type="file"]')) return true;
                }
                // 通用 modal
                const ed = document.querySelector('[data-pai-editor="1"]');
                if (!ed) return false;
                const root = document.querySelector('[data-pai-editor-root="1"]')
                    || ed.closest('[role="dialog"], [class*="modal" i], [class*="drawer" i], [class*="PublishBox" i]');
                if (!root) return false;
                const inputs = root.querySelectorAll('input[type="file"]');
                return inputs.length > 0;
            """))
        except Exception:
            return False

    def _reload_gate_post_page(self, driver) -> None:
        """强制刷新发帖页，避免复用页签时带上上次未清掉的配图/草稿。"""
        from public.platforms.cdp_common import refresh_publish_tab

        url = (self.square_url or "https://www.gate.com/zh/post").split("#")[0].split("?")[0]
        logger.info("%s 刷新发帖页 %s（清除上次残留）", self.platform_name, url)
        refresh_publish_tab(driver, url)
        try:
            driver.execute_script(_DISMISS_COOKIE_JS)
        except Exception:
            pass

    def _clear_gate_staged_media(self, driver, *, prefer: str = "image") -> int:
        """点击 Gate/Bitget 编辑区配图预览上的关闭/删除（刷新失败时的兜底）。"""
        try:
            n = driver.execute_script(
                r"""
const prefer = arguments[0] || 'image';
const host = (location.hostname || '').toLowerCase();
const root = document.querySelector('.editor-container--page')
  || document.querySelector('[data-pai-editor-root="1"]')
  || document.querySelector('.editor-bar')?.closest('.editor-container')
  || document.body;
let removed = 0;
const isClose = (el) => {
  const t = (el.innerText || el.textContent || '').trim();
  const label = (el.getAttribute('aria-label') || el.getAttribute('title') || '').toLowerCase();
  if (['×', 'x', 'X', '✕', '关闭'].includes(t)) return true;
  if (/delete|remove|close|清除|删除|移除/.test(label)) return true;
  const cls = String(el.className || '').toLowerCase();
  return /close|delete|remove|clear/.test(cls);
};
for (let pass = 0; pass < 8; pass++) {
  let hit = false;
  for (const btn of root.querySelectorAll('button, [role="button"], span, i, svg')) {
    if (!isClose(btn)) continue;
    const box = btn.closest('[class*="image" i], [class*="media" i], [class*="upload" i], [class*="preview" i], [class*="attach" i], [class*="thumb" i]')
      || btn.parentElement;
    if (!box || !root.contains(box)) continue;
    try { btn.click(); removed++; hit = true; } catch (_) {}
  }
  if (!hit) break;
}
return removed;
""",
                prefer,
            )
            return int(n or 0)
        except Exception:
            return 0

    def _gate_file_inputs(self, driver, prefer: str = "image") -> list:
        """Gate 入口条里已经挂好隐藏 file input：accept=image/* / video/*。"""
        from selenium.webdriver.common.by import By

        sel = (
            '.editor-container--page input[type="file"][accept*="video"], '
            '.editor-bar input[type="file"][accept*="video"]'
            if prefer == "video"
            else '.editor-container--page input[type="file"][accept*="image"], '
            '.editor-bar input[type="file"][accept*="image"]'
        )
        try:
            return list(driver.find_elements(By.CSS_SELECTOR, sel) or [])[:1]
        except Exception:
            return []

    @staticmethod
    def _dedupe_media_paths(paths: List[str]) -> List[str]:
        seen: set[str] = set()
        out: List[str] = []
        for p in paths:
            raw = str(p or "").strip()
            if not raw:
                continue
            try:
                ap = str(Path(raw).expanduser().resolve())
            except Exception:
                ap = raw
            if ap in seen:
                continue
            seen.add(ap)
            out.append(ap)
        return out

    def _upload_media(self, driver, paths: List[str], prefer: str = "image") -> int:
        if not paths:
            return 0

        allow_loose = self.platform_id in ("bitget", "gate")
        if not self._has_modal_editor(driver) and not allow_loose:
            logger.warning(
                "%s 没有弹框内编辑器，跳过上传 %s 张媒体（防止误传静态页面）",
                self.platform_name, len(paths),
            )
            return 0

        batch_platform = self.platform_id in ("bitget", "gate")
        existing = self._count_editor_media(driver, prefer=prefer)
        compose_start_count = 0
        if batch_platform:
            if existing:
                cleared = self._clear_gate_staged_media(driver, prefer=prefer)
                human_pause(0.3, 0.6)
                existing = self._count_editor_media(driver, prefer=prefer)
                if existing:
                    logger.warning(
                        "%s 仍有 %s 张残留%s（已点关闭 %s 次），将仅上传本次 %s 张",
                        self.platform_name,
                        existing,
                        prefer,
                        cleared,
                        len(paths),
                    )
            compose_start_count = self._count_editor_media(driver, prefer=prefer)
            to_upload = self._dedupe_media_paths(paths)
            base_count = 0
        else:
            if existing:
                logger.info("%s 编辑区已有 %s 张%s，继续补传剩余", self.platform_name, existing, prefer)
            to_upload = self._dedupe_media_paths(
                paths[existing:] if existing > 0 else paths
            )
            base_count = existing
        uploaded = 0
        inputs = (
            self._gate_file_inputs(driver, prefer)
            if self.platform_id == "gate"
            else find_file_inputs(driver, prefer=prefer)
        )

        if batch_platform and prefer == "image" and to_upload:
            if not inputs:
                inputs = (
                    self._gate_file_inputs(driver, prefer)
                    if self.platform_id == "gate"
                    else find_file_inputs(driver, prefer=prefer)
                )
            if inputs:
                batch_n = len(to_upload)
                try:
                    inputs[0].send_keys("\n".join(to_upload))
                    deadline = time.time() + 16.0
                    want_total = compose_start_count + batch_n
                    while time.time() < deadline:
                        now = self._count_editor_media(driver, prefer=prefer)
                        if now >= want_total:
                            logger.info(
                                "%s 批量上传完成（+%s 张，不再逐张重复）",
                                self.platform_name,
                                batch_n,
                            )
                            return batch_n
                        time.sleep(0.35)
                    now = self._count_editor_media(driver, prefer=prefer)
                    added = max(0, now - compose_start_count)
                    if added >= batch_n:
                        logger.info(
                            "%s 批量上传已齐（计数 %s），跳过逐张",
                            self.platform_name,
                            added,
                        )
                        return batch_n
                    if added > 0:
                        logger.info(
                            "%s 批量部分成功 %s/%s，仅补传剩余",
                            self.platform_name,
                            added,
                            batch_n,
                        )
                        to_upload = to_upload[added:]
                    else:
                        logger.info("%s 批量未见预览，改走逐张", self.platform_name)
                except Exception as e:
                    logger.warning("%s file input 批量失败: %s", self.platform_name, e)

        file_only = batch_platform
        per_file_wait = 6.0 if self.platform_id == "bitget" else 3.5

        for ap in to_upload:
            before = self._count_editor_media(driver, prefer=prefer)
            sent = False
            tried_file_input = False
            try:
                if not inputs:
                    inputs = (
                        self._gate_file_inputs(driver, prefer)
                        if self.platform_id == "gate"
                        else find_file_inputs(driver, prefer=prefer)
                    )
                if not inputs:
                    try:
                        driver.execute_script(_CLICK_MEDIA_BUTTON_JS, prefer)
                        human_pause(0.4, 0.9)
                    except Exception:
                        pass
                    inputs = (
                        self._gate_file_inputs(driver, prefer)
                        if self.platform_id == "gate"
                        else find_file_inputs(driver, prefer=prefer)
                    )
                if inputs:
                    inputs[0].send_keys(ap)
                    tried_file_input = True
                    sent = True
                    wait_until = time.time() + per_file_wait
                    while time.time() < wait_until:
                        if self._count_editor_media(driver, prefer=prefer) > before:
                            break
                        time.sleep(0.3)
                    if self._count_editor_media(driver, prefer=prefer) <= before:
                        sent = False
            except Exception as e:
                logger.warning("file input 上传失败 %s: %s", ap, e)

            if not sent and prefer == "image" and not file_only and not tried_file_input:
                sent = self._paste_image_clipboard(driver, ap)
            elif not sent and prefer == "image" and file_only and tried_file_input:
                logger.warning(
                    "%s file input 已选文件但预览未增加，跳过粘贴以免重复: %s",
                    self.platform_name,
                    ap,
                )

            if not sent:
                logger.warning("%s 未能写入媒体 %s", self.platform_name, ap)
                continue

            uploaded += 1
            if batch_platform:
                want = compose_start_count + uploaded
            else:
                want = max(before + 1, base_count + uploaded)
            deadline = time.time() + (
                min(12.0, self.media_upload_wait) if prefer == "video" else 5.0
            )
            while time.time() < deadline:
                if self._count_editor_media(driver, prefer=prefer) >= want:
                    break
                time.sleep(0.35)
        if batch_platform:
            final = self._count_editor_media(driver, prefer=prefer)
            return max(0, final - compose_start_count)
        return base_count + uploaded

    def _paste_image_clipboard(self, driver, path: str) -> bool:
        if sys.platform != "darwin":
            return False
        from selenium.webdriver.common.action_chains import ActionChains
        from selenium.webdriver.common.keys import Keys

        ext = os.path.splitext(path)[1].lower()
        if ext == ".png":
            fmt = "«class PNGf»"
        elif ext in (".jpg", ".jpeg"):
            fmt = "JPEG picture"
        elif ext == ".gif":
            fmt = "GIF picture"
        elif ext == ".webp":
            fmt = "«class PNGf»"
        else:
            return False
        script = f'set the clipboard to (read (POSIX file "{path}") as {fmt})'
        try:
            subprocess.run(["osascript", "-e", script], check=True, capture_output=True)
        except Exception:
            if ext != ".webp":
                return False
            try:
                subprocess.run(
                    ["osascript", "-e", f'set the clipboard to (read (POSIX file "{path}") as JPEG picture)'],
                    check=True,
                    capture_output=True,
                )
            except Exception:
                return False
        if not self._find_body_editor(driver):
            return False
        from selenium.webdriver.common.by import By

        before = self._count_editor_media(driver, prefer="image")
        try:
            from public.platforms.cdp_common import publish_focus_guard

            focus_ctx = publish_focus_guard()
        except Exception:
            from contextlib import nullcontext

            focus_ctx = nullcontext()
        try:
            with focus_ctx:
                driver.execute_script(
                """
                const title = document.querySelector('[data-pai-title="1"]');
                if (title) { try { title.blur(); } catch (_) {} }
                const ed = document.querySelector('[data-pai-editor="1"]');
                if (!ed) return false;
                ed.scrollIntoView({block:'center'});
                ed.click();
                ed.focus();
                return true;
                """
                )
                editor = driver.find_element(By.CSS_SELECTOR, '[data-pai-editor="1"]')
                ActionChains(driver).move_to_element(editor).click().key_down(Keys.COMMAND).send_keys("v").key_up(Keys.COMMAND).perform()
            deadline = time.time() + 4.0
            while time.time() < deadline:
                if self._count_editor_media(driver, prefer="image") > before:
                    return True
                time.sleep(0.35)
            logger.warning("%s 粘贴图片后未见预览: %s", self.platform_name, path)
            return False
        except Exception:
            return False

    def _wait_media_settle(self, driver, timeout: float = 12.0) -> None:
        deadline = time.time() + min(28.0, max(6.0, timeout))
        idle_since = None
        while time.time() < deadline:
            busy = self._media_still_busy(driver)
            if not busy:
                if idle_since is None:
                    idle_since = time.time()
                elif time.time() - idle_since >= 1.6:
                    return
            else:
                idle_since = None
            time.sleep(0.4)
        logger.warning("%s 媒体仍可能在加载，继续尝试发布", self.platform_name)

    def _collect_post_urls(self, driver) -> set:
        markers_js = [m.lower() for m in self.post_url_markers]
        try:
            hrefs = driver.execute_script(
                """
                const markers = arguments[0];
                const out = new Set();
                for (const a of document.querySelectorAll('a[href]')) {
                  const h = (a.href || '').split('#')[0];
                  if (!h) continue;
                  const hl = h.toLowerCase();
                  if (markers.some(m => hl.includes(m))) out.add(h);
                }
                try {
                  const cur = (location.href || '').split('#')[0];
                  const cl = cur.toLowerCase();
                  if (markers.some(m => cl.includes(m))) out.add(cur);
                } catch (_) {}
                return Array.from(out);
                """,
                markers_js,
            )
            if isinstance(hrefs, list):
                return {str(h) for h in hrefs if h}
        except Exception:
            pass
        return set()
