/* 交互：事件委托 + 全量重绘，焦点和滚动位置在这里恢复。 */

import { createStore } from './store.js';
import {
  FIELDS,
  actionLabel,
  desk,
  fieldId,
  fillDepartmentIds,
  fillValue,
  phone,
  reportDirty,
  reportValue,
  reviewDirty,
  reviewValue
} from './views.js';

const stage = document.getElementById('stage');
const live = document.getElementById('live');
const wide = window.matchMedia('(min-width: 1024px)');
const store = createStore();
const state = store.state;

function say(text) {
  live.textContent = '';
  window.setTimeout(() => { live.textContent = text; }, 30);
}

function grow(textarea) {
  textarea.style.height = 'auto';
  textarea.style.height = textarea.scrollHeight + 'px';
}

function focusEl(el) {
  if (!el) return;
  el.setAttribute('tabindex', '-1');
  el.focus({ preventScroll: true });
}

function focusSel(selector) {
  focusEl(stage.querySelector(selector));
}

function focusField(selector) {
  const el = stage.querySelector(selector);
  if (el) el.focus({ preventScroll: true });
}

function focusFirstEditable() {
  const el = stage.querySelector('textarea:not([disabled]):not([readonly])');
  if (el) el.focus({ preventScroll: true });
}

/* 菜单用浏览器原生 popover 提到最上层；不支持的浏览器就按普通浮层显示。 */
function openMenu() {
  const menu = stage.querySelector('.rh-menu[popover]');
  if (!menu || typeof menu.showPopover !== 'function' || menu.matches(':popover-open')) return;
  const user = stage.querySelector('.rh-user');
  const screen = stage.querySelector('.rh-screen');
  if (!user || !screen) return;
  const userRect = user.getBoundingClientRect();
  const screenRect = screen.getBoundingClientRect();
  menu.style.top = (userRect.bottom - 8) + 'px';
  menu.style.right = (document.documentElement.clientWidth - screenRect.right + 24) + 'px';
  try {
    menu.showPopover();
  } catch (error) {
    /* 忽略：按普通浮层显示即可 */
  }
}

function render() {
  stage.innerHTML = wide.matches ? desk(state) : phone(state);
  stage.querySelectorAll('textarea[data-model]').forEach(grow);
  openMenu();
}

/* 原地还原一个小框时页面高度不变，渲染后把滚动位置放回去，免得跳回页首。 */
function keepScroll(fn) {
  const before = ['.rh-content', '.rh-main'].map((selector) => {
    const el = stage.querySelector(selector);
    return el ? el.scrollTop : 0;
  });
  fn();
  ['.rh-content', '.rh-main'].forEach((selector, index) => {
    const el = stage.querySelector(selector);
    if (el) el.scrollTop = before[index];
  });
}

function collect(target) {
  const key = target.getAttribute('data-model');
  const value = target.value;
  if (key === 'login.name') state.loginName = value;
  else if (key === 'login.code') state.loginCode = value;
  else state.edits[key] = value;
}

function findItem(kind, id) {
  const part = state.data ? state.data[kind] : null;
  return part && part.items ? part.items.find((item) => item.id === id) : null;
}

/* 边输边更新按钮：能不能点，写的是「确认」还是「保存修改」。 */
function refresh(form) {
  const button = form.querySelector('[data-action-button]');
  if (!button) return;
  const kind = form.getAttribute('data-form');
  if (kind === 'fill') {
    button.disabled = !FIELDS.some(([key]) => fillValue(state, key).trim() !== '');
    return;
  }
  if (kind === 'review') {
    const item = findItem('review', form.getAttribute('data-id'));
    if (!item) return;
    const positive = reviewValue(state, item, 'positive').trim();
    const improvement = reviewValue(state, item, 'improvement').trim();
    if (state.editing[item.id]) {
      /* 提交后点了「修改」：按钮固定是「重新提交」；AI 没写评语的，两个框都要填。 */
      button.textContent = '重新提交';
      button.disabled = !item.ai && (positive === '' || improvement === '');
      return;
    }
    if (!item.ai) button.disabled = positive === '' || improvement === '';
    button.textContent = actionLabel(state, item);
    return;
  }
  if (kind === 'report') {
    const item = findItem(form.getAttribute('data-kind'), form.getAttribute('data-id'));
    if (!item) return;
    button.textContent = state.editing[item.id]
      ? '重新提交'
      : (reportDirty(state, item) ? '保存修改' : '确认');
  }
}

function reviewPayload(kind, item) {
  if (kind === 'review') {
    if (!reviewDirty(state, item)) return { item_id: item.id, decision: 'accept' };
    return {
      item_id: item.id,
      decision: 'edit',
      positive: reviewValue(state, item, 'positive'),
      improvement: reviewValue(state, item, 'improvement')
    };
  }
  if (!reportDirty(state, item)) return { item_id: item.id, decision: 'accept' };
  return {
    item_id: item.id,
    decision: 'edit',
    sections: item.sections.map((section, index) => ({
      label: section.label,
      text: reportValue(state, item, index)
    }))
  };
}

function reviewFieldIds(kind, item) {
  if (kind === 'review') {
    return [fieldId('e-positive', item.id), fieldId('e-improvement', item.id)];
  }
  return item.sections.map((_, index) => fieldId('r', item.id, index));
}

function onClick(event) {
  const el = event.target.closest('[data-action]');
  if (!el) {
    if (state.menu && !event.target.closest('.rh-menu')) {
      state.menu = false;
      render();
    }
    return;
  }
  const action = el.getAttribute('data-action');
  const id = el.getAttribute('data-id');
  if (action === 'tab') {
    state.section = id;
    state.detail = null;
    state.menu = false;
    state.actionError = '';
    render();
    focusSel(wide.matches ? '.rh-nav .is-active' : '.rh-seg-btn.is-active');
  } else if (action === 'open') {
    state.section = el.getAttribute('data-section') || 'review';
    state.detail = id;
    state.menu = false;
    state.actionError = '';
    render();
    focusSel('.rh-doc-head h1, .rh-doc-head h2');
  } else if (action === 'back') {
    state.detail = null;
    state.actionError = '';
    render();
    focusEl(stage.querySelector('[data-action="open"][data-id="' + id + '"]'));
  } else if (action === 'edit') {
    /* 填写页的「修改」没有 data-id；审核与报告的「修改」带 id，点了之后小框解锁、按钮变「重新提交」。 */
    if (!id) {
      state.fillEditing = true;
      render();
      focusField('#f-progress');
    } else {
      state.editing[id] = true;
      render();
      focusFirstEditable();
    }
  } else if (action === 'restore') {
    /* 把这一框还原成 AI 写的原文。 */
    const field = el.getAttribute('data-field');
    state.edits[field] = el.getAttribute('data-ai') || '';
    say('已恢复 AI 评价');
    keepScroll(render);
    focusSel('.rh-box-btn[data-field="' + field + '"]');
  } else if (action === 'retry') {
    store.load().then(render);
  } else if (action === 'user') {
    state.menu = !state.menu;
    render();
    focusSel(state.menu ? '.rh-menu [data-action="logout"]' : '.rh-user');
  } else if (action === 'logout') {
    store.signOut().then(render);
  }
}

function onInput(event) {
  const target = event.target;
  if (!target.hasAttribute('data-model')) return;
  collect(target);
  if (target.tagName === 'TEXTAREA') grow(target);
  refresh(target.form);
}

async function onSubmit(event) {
  const form = event.target;
  event.preventDefault();
  if (state.pending) return;
  form.querySelectorAll('[data-model]').forEach(collect);
  const kind = form.getAttribute('data-form');
  if (kind === 'login') {
    state.pending = true;
    render();
    const ok = await store.signIn(state.loginName, state.loginCode);
    render();
    focusSel(ok ? '.rh-title, .rh-nav .is-active' : '#rh-name');
    return;
  }
  if (kind === 'fill') {
    const fields = {};
    if (state.data.fill.departments) {
      fields.department_ids = fillDepartmentIds(state);
      if (!fields.department_ids.length) return;
    }
    for (const [key] of FIELDS) fields[key] = fillValue(state, key);
    state.pending = true;
    render();
    const result = await store.submitLog(fields);
    render();
    if (result.ok) {
      say('已提交');
      focusSel('.rh-action .rh-btn');
    }
    return;
  }
  const itemKind = kind === 'review' ? 'review' : form.getAttribute('data-kind');
  const item = findItem(itemKind, form.getAttribute('data-id'));
  if (!item) return;
  const again = !!item.submitted;
  const context = {
    kind: itemKind,
    itemId: item.id,
    again,
    fieldIds: reviewFieldIds(itemKind, item)
  };
  const payload = reviewPayload(itemKind, item);
  state.pending = true;
  render();
  const result = await store.submitReview(payload, context);
  render();
  if (!result.ok) return;
  say(again ? '已重新提交' : '已确认');
  if (itemKind === 'review' && !again) {
    if (state.detail) focusSel('.rh-doc-head h1');
    else if (wide.matches) focusSel('.rh-nav .is-active');
    else focusEl(stage.querySelector('[data-action="open"][data-id="' + item.id + '"]'));
  } else {
    focusSel('.rh-action .rh-btn');
  }
}

stage.addEventListener('click', onClick);
stage.addEventListener('input', onInput);
stage.addEventListener('change', (event) => {
  if (event.target.id !== 'f-department' || state.pending) return;
  store.selectDepartment(event.target.value);
  keepScroll(render);
  focusField('#f-department');
});
stage.addEventListener('submit', onSubmit);

/* 点菜单外面时浏览器会收起 popover，这里把状态同步回来。 */
stage.addEventListener('toggle', (event) => {
  if (event.newState === 'closed' && state.menu) {
    state.menu = false;
    render();
  }
}, true);

document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && state.menu) {
    state.menu = false;
    render();
    focusSel('.rh-user');
  }
});

wide.addEventListener('change', render);

render();
store.load().then(render);
