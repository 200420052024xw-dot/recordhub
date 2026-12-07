/* 纯函数渲染：输入状态，输出 HTML 字符串，不碰 DOM。 */

import { icon } from './icons.js';
import { esc, has, hhmm, linesOf, md, slug, wd } from './format.js';

export const LABELS = {
  review: '评价日志',
  fill: '填写日志',
  stage: '评价阶段小结',
  monthly: '评价月度报告'
};
export const FIELDS = [
  ['progress', '工作进展'],
  ['difficulties', '工作困难'],
  ['reflection', '心得反思'],
  ['other', '其他']
];

/* 元素 id 里不能有冒号：条目编号形如 {log_id}:{evaluator_id}。 */
export function fieldId(prefix, itemId, index) {
  return prefix + '-' + slug(itemId) + (index === undefined ? '' : '-' + index);
}

/* ── 小零件 ── */

function ta(st, id, value, cols, extra, minRows) {
  const current = has(st.edits, id) ? st.edits[id] : value;
  return '<textarea id="' + id + '" data-model="' + id + '" rows="' +
    Math.max(minRows || 3, linesOf(current, cols)) + '"' + (extra || '') + '>' + esc(current) + '</textarea>';
}

/* 输入：标签在上，圆角输入块在下；head 是标签行右侧的按钮。 */
function field(id, label, inner, cls, head) {
  return '<div class="rh-field' + (cls ? ' ' + cls : '') + '"><div class="rh-field-head"><label for="' + id + '">' +
    esc(label) + '</label>' + (head || '') + '</div><div class="rh-input">' + inner + '</div></div>';
}

/* 审核里的小框：提交前可改，右上角是「恢复AI评价」，把这一框还原成 AI 写的原文；
   提交后锁定，没有按钮，要改就点底部的「修改」。窗口外只读。 */
function box(st, id, label, text, o) {
  const editable = !o.locked && !o.closed;
  const head = editable && o.ai != null
    ? '<button type="button" class="rh-btn rh-box-btn" data-action="restore" data-field="' + id +
      '" data-ai="' + esc(o.ai) + '">恢复AI评价</button>'
    : '';
  return field(
    id,
    label,
    ta(st, id, text, o.cols, o.closed ? ' disabled' : (editable ? '' : ' readonly'), o.minRows),
    o.cls,
    head
  );
}

function metaRow(left, right) {
  return '<p class="rh-meta rh-meta-row"><span>' + left + '</span>' + (right ? '<span>' + right + '</span>' : '') + '</p>';
}

function action(html, error) {
  return '<div class="rh-action">' +
    (error ? '<p class="rh-error-text" role="alert">' + icon('alert') + esc(error) + '</p>' : '') +
    html + '</div>';
}

/* 圆形徽标：完成是绿底白勾，截止与无待办是灰底。 */
function badge(name, cls) {
  return '<span class="rh-badge' + (cls ? ' ' + cls : '') + '" aria-hidden="true">' + icon(name) + '</span>';
}

function emptyBlock(name, cls, title, text) {
  return '<div class="rh-empty">' + badge(name, 'rh-badge-lg' + (cls ? ' ' + cls : '')) +
    '<h2 class="rh-h2">' + title + '</h2>' + (text ? '<p>' + text + '</p>' : '') + '</div>';
}

function errorState() {
  return '<div class="rh-error" role="alert"><p class="rh-error-text">' + icon('alert') +
    '加载失败</p><button type="button" class="rh-btn rh-btn-primary" data-action="retry">重试</button></div>';
}

function skeleton() {
  return '<div class="rh-skeleton" role="status" aria-label="加载中"><span></span><span></span><span></span></div>';
}

function frame(inner, enter) {
  return '<div class="rh rh-phone rh-screen"><main class="rh-content' + (enter ? ' is-enter' : '') + '">' +
    inner + '</main></div>';
}

/* ── 状态派生 ── */

export function sectionsOf(st) {
  return st.data ? st.data.sections : [];
}

export function activeOf(st) {
  const sections = sectionsOf(st);
  for (const section of sections) if (section.id === st.section) return section.id;
  return sections.length ? sections[0].id : 'review';
}

function itemsOf(st, kind) {
  const part = st.data ? st.data[kind] : null;
  return part ? part.items : [];
}

function windowOf(st, kind) {
  const part = st.data ? st.data[kind] : null;
  return part ? part.window : null;
}

function windowClosed(window) {
  return !window || window.state !== 'open';
}

/* 列表右上角的时间：未开放、开放中、已截止。 */
function windowNote(window) {
  if (!window) return '';
  if (window.state === 'before') return '<span class="num">' + hhmm(window.opens_at) + '</span> 开放';
  if (window.state === 'closed') return '已截止';
  return '<span class="num">' + hhmm(window.deadline_at) + '</span> 截止';
}

/* 详情页底部的只读提示。 */
function windowStatus(window) {
  return window && window.state === 'before'
    ? '<span class="num">' + hhmm(window.opens_at) + '</span> 开放'
    : '已截止';
}

/* ── 顶栏：一个区块时是标题，多个区块时是页签 ── */

export function topBar(st, active) {
  const person = st.data.person;
  const sections = sectionsOf(st);
  const user = '<button type="button" class="rh-user" data-action="user" aria-haspopup="menu" aria-expanded="' +
    (st.menu ? 'true' : 'false') + '">' + esc(person.name) + icon('down', 'rh-icon-sm') + '</button>';
  const menu = st.menu
    ? '<div class="rh-menu" role="menu" aria-label="账号" popover="auto"><div class="rh-menu-head">' +
      esc(person.name) + ' · ' + esc(person.department) + ' · ' + esc(person.role) +
      '</div><button type="button" role="menuitem" data-action="logout">退出登录</button></div>'
    : '';
  const current = sections.find((section) => section.id === active) || { id: 'review', label: LABELS.review };
  const seg = sections.length > 1
    ? '<nav class="rh-seg" aria-label="页面">' + sections.map((section) =>
      '<button type="button" class="rh-seg-btn' + (section.id === active ? ' is-active' : '') +
      '" data-action="tab" data-id="' + section.id + '"' +
      (section.id === active ? ' aria-current="page"' : '') + '>' + section.label +
      (section.count ? ' <span class="rh-count">' + section.count + '</span>' : '') + '</button>'
    ).join('') + '</nav>'
    : '';
  return '<header class="rh-top"><div class="rh-top-row"><h1 class="rh-title">' + current.label + '</h1>' +
    user + menu + '</div>' + seg + '</header>';
}

/* ── 登录 ── */

function loginForm(st) {
  const err = st.loginError;
  const bad = err ? ' is-invalid' : '';
  const described = err ? ' aria-describedby="rh-login-error"' : '';
  return '<h1 class="rh-login-title">RecordHub</h1>' +
    field('rh-name', '姓名', '<input id="rh-name" data-model="login.name" name="name" autocomplete="name" value="' +
      esc(st.loginName) + '"' + (err ? ' aria-invalid="true"' : '') + described + '>', bad) +
    field('rh-code', '手机号后四位', '<input id="rh-code" data-model="login.code" name="code" inputmode="numeric" pattern="[0-9]{4}" maxlength="4" autocomplete="off" value="' +
      esc(st.loginCode) + '"' + (err ? ' aria-invalid="true"' : '') + described + '>', bad) +
    (err ? '<p class="rh-error-text" id="rh-login-error" role="alert">' + icon('alert') + esc(err) + '</p>' : '') +
    '<button class="rh-btn rh-btn-primary rh-btn-block" type="submit"' + (st.pending ? ' disabled' : '') + '>' +
    (st.pending ? '登录中…' : '登录') + '</button>';
}

/* ── 填写日志 ── */

export function fillDepartmentIds(st) {
  const departments = st.data.fill.departments || [];
  if (departments.length === 1 || st.fillTarget === 'all') return departments.map((item) => item.id);
  return departments.filter((item) => item.id === st.fillTarget).map((item) => item.id);
}

function fillSubmission(st) {
  const fill = st.data.fill;
  if (!fill.departments) return fill.submission;
  const items = fillDepartmentIds(st).map((id) => fill.submissions[id]);
  const first = items[0];
  return first && items.every((item) => item && FIELDS.every(([key]) => item[key] === first[key])) ? first : null;
}

function fillDepartmentField(st) {
  const fill = st.data.fill;
  if (!fill.departments || fill.departments.length < 2) return '';
  const choices = [...fill.departments.map(({ id, name }) => ({
    id, name: name + (fill.submissions[id] ? '（已提交）' : '')
  })), { id: 'all', name: '同时提交到全部可选部门' }];
  const options = choices.map(({ id, name }) =>
    '<option value="' + esc(id) + '"' + (id === st.fillTarget ? ' selected' : '') + '>' + esc(name) + '</option>'
  ).join('');
  return field('f-department', '提交部门', '<select id="f-department"' + (st.pending ? ' disabled' : '') + '>' +
    '<option value="" disabled' + (st.fillTarget ? '' : ' selected') + '>请选择部门</option>' + options + '</select>' +
    icon('down', 'rh-icon-sm'), 'rh-field-department');
}

export function fillValue(st, key) {
  const id = 'f-' + key;
  if (has(st.edits, id)) return st.edits[id];
  const submission = fillSubmission(st);
  return submission ? submission[key] : '';
}

export function viewFill(st, mode) {
  const desk = mode === 'desk';
  const fill = st.data.fill;
  const window = fill.window;
  const closed = window.state === 'closed';
  const submission = fillSubmission(st);
  const canSelect = !fill.departments || fillDepartmentIds(st).length > 0;
  const locked = !!submission && !st.fillEditing;
  const any = FIELDS.some(([key]) => fillValue(st, key).trim() !== '');
  let foot;
  if (closed) {
    foot = '<p class="rh-status">' + (submission
      ? badge('check') + '已提交 <time class="num">' + hhmm(submission.submitted_at) + '</time>'
      : badge('lock', 'rh-badge-lock') + '今日已截止，<span class="num">' + hhmm(window.next_open_at) + '</span> 开放') + '</p>';
  } else if (locked) {
    foot = '<div class="rh-status-row"><p class="rh-status" role="status">' + badge('check') +
      '已提交 <time class="num">' + hhmm(submission.submitted_at) + '</time></p>' +
      '<button type="button" class="rh-btn rh-btn-secondary rh-btn-sm" data-action="edit">修改</button></div>';
  } else if (st.pending) {
    foot = '<button class="rh-btn rh-btn-primary rh-btn-block" type="submit" disabled>提交中…</button>';
  } else {
    foot = '<button class="rh-btn rh-btn-primary rh-btn-block" type="submit" data-action-button' +
      (any && canSelect ? '' : ' disabled') + '>提交</button>';
  }
  const dis = closed || !canSelect || st.pending ? ' disabled' : (locked ? ' readonly' : '');
  const cols = desk ? 34 : 19;
  return (desk ? '<h1 class="rh-h1 rh-page-title">填写日志</h1>' : '') +
    metaRow('<span class="num">' + md(st.data.date) + '</span> ' + wd(st.data.date), '') +
    '<form class="rh-form" data-form="fill" novalidate>' +
    fillDepartmentField(st) +
    FIELDS.map(([key, label]) =>
      field('f-' + key, label, ta(st, 'f-' + key, submission ? submission[key] : '', cols, dis, 3))
    ).join('') +
    action(foot, st.actionError) + '</form>';
}

/* ── 评价日志 ── */

function excerpt(item) {
  for (const [key] of FIELDS) if (item.log[key]) return item.log[key];
  return '';
}

function logRow(item, current) {
  const done = !!item.submitted;
  return '<li' + (current ? ' class="is-current"' : '') + '><button type="button" class="rh-row' +
    (done ? ' is-done' : '') + '" data-action="open" data-section="review" data-id="' + esc(item.id) + '"' +
    (current ? ' aria-current="true"' : '') + '>' +
    '<span class="rh-row-main"><span class="rh-name">' + esc(item.person) +
    '<span class="rh-dept">' + esc(item.department) + '</span></span>' +
    '<span class="rh-excerpt" title="' + esc(excerpt(item)) + '">' + esc(excerpt(item)) + '</span></span>' +
    (done ? badge('check', 'rh-badge-sm') : icon('right', 'rh-chevron')) + '</button></li>';
}

function reviewMeta(review) {
  const pending = review.items.filter((item) => !item.submitted).length;
  const day = review.items[0].date;
  const left = '<span class="num">' + md(day) + '</span> ' + wd(day) + ' · ' +
    (pending
      ? '<span class="num">' + pending + '</span> 篇待审'
      : '<span class="num">' + review.items.length + '</span> 篇已审');
  return metaRow(left, windowNote(review.window));
}

/* 审完、截止之后列表都留着：已审的点开就能回看；窗口外只读。 */
export function viewReviewList(st, desk) {
  const title = desk ? '<h1 class="rh-h1 rh-page-title">' + LABELS.review + '</h1>' : '';
  const review = st.data.review;
  if (!review || !review.items.length) {
    return title + emptyBlock('inbox', 'rh-badge-quiet', '今天没有待审的日志');
  }
  return title + reviewMeta(review) + '<ul class="rh-list">' +
    review.items.map((item) => logRow(item, item.id === st.detail)).join('') + '</ul>';
}

/* 框里现在显示什么：正在编辑的优先，其次是已提交的内容，最后是 AI 原文。 */
export function reviewValue(st, item, field) {
  const id = fieldId(field === 'positive' ? 'e-positive' : 'e-improvement', item.id);
  if (has(st.edits, id)) return st.edits[id];
  if (item.submitted) return item.submitted[field];
  return item.ai ? item.ai[field] : '';
}

/* 评语是否被改过：和 AI 写的不一样就算改过，主按钮从「确认」变成「保存修改」。
   AI 没写出来的条目必然算改过，提交时按「修改」上报。 */
export function reviewDirty(st, item) {
  if (!item.ai) return true;
  return reviewValue(st, item, 'positive').trim() !== item.ai.positive.trim() ||
    reviewValue(st, item, 'improvement').trim() !== item.ai.improvement.trim();
}

function isLastPending(st, id) {
  const pending = itemsOf(st, 'review').filter((item) => !item.submitted);
  return pending.length === 1 && pending[0].id === id;
}

/* 按钮文字即状态：没改是「确认」，改了是「保存修改」，AI 没写就是「提交评语」。 */
export function actionLabel(st, item) {
  const verb = !item.ai ? '提交评语' : (reviewDirty(st, item) ? '保存修改' : '确认');
  return isLastPending(st, item.id) ? verb : verb + '并下一条';
}

export function viewReviewDetail(st, item, mode) {
  const desk = mode === 'desk';
  const window = windowOf(st, 'review');
  const closed = windowClosed(window);
  const done = !!item.submitted;
  const editing = done && !!st.editing[item.id];
  const locked = done && !editing;
  const cols = desk ? 34 : 19;
  const minRows = desk ? 2 : 3;
  let foot;
  if (locked) {
    foot = '<div class="rh-status-row"><p class="rh-status" role="status">' + badge('check') +
      '已确认 <time class="num">' + hhmm(item.submitted.at) + '</time></p>' +
      (closed ? '' : '<button type="button" class="rh-btn rh-btn-secondary rh-btn-sm" data-action="edit" data-id="' +
        esc(item.id) + '">修改</button>') + '</div>';
  } else if (closed) {
    foot = '<p class="rh-status">' + badge('lock', 'rh-badge-lock') + windowStatus(window) + '</p>';
  } else if (st.pending) {
    foot = '<button class="rh-btn rh-btn-primary rh-btn-block" type="submit" disabled>提交中…</button>';
  } else if (editing) {
    foot = '<button class="rh-btn rh-btn-primary rh-btn-block" type="submit" data-action-button' +
      (item.ai ? '' : ' disabled') + '>重新提交</button>';
  } else {
    foot = '<button class="rh-btn rh-btn-primary rh-btn-block" type="submit" data-action-button' +
      (item.ai ? '' : ' disabled') + '>' + actionLabel(st, item) + '</button>';
  }
  const log = FIELDS.map(([key, label]) => item.log[key]
    ? '<div class="rh-log-part"><h2 class="rh-label">' + label + '</h2><p>' + esc(item.log[key]) + '</p></div>'
    : '').join('');
  const options = { cols, minRows, locked, closed };
  return '<article class="rh-doc">' +
    '<header class="rh-doc-head"><h1 class="rh-h1">' + esc(item.person) + '</h1><p class="rh-meta">' +
    esc(item.department) + ' · <span class="num">' + md(item.date) + '</span></p></header>' +
    '<section class="rh-card rh-log" aria-label="日志">' + log + '</section>' +
    '<form class="rh-eval" data-form="review" data-id="' + esc(item.id) + '" novalidate>' +
    '<h2 class="rh-label">' + (item.ai ? 'AI 评语' : '评语 <span class="rh-meta">· AI 未生成</span>') + '</h2>' +
    box(st, fieldId('e-positive', item.id), '肯定之处', reviewValue(st, item, 'positive'),
      { ...options, ai: item.ai ? item.ai.positive : null }) +
    box(st, fieldId('e-improvement', item.id), '改进之处', reviewValue(st, item, 'improvement'),
      { ...options, ai: item.ai ? item.ai.improvement : null }) +
    action(foot, st.actionError) + '</form></article>';
}

/* ── 评价阶段小结 / 月度报告：一份文档，看了直接改 ── */

function reportRow(kind, item, current) {
  const done = !!item.submitted;
  const text = item.sections.length ? item.sections[0].text : '';
  return '<li' + (current ? ' class="is-current"' : '') + '><button type="button" class="rh-row' +
    (done ? ' is-done' : '') + '" data-action="open" data-section="' + kind + '" data-id="' + esc(item.id) + '"' +
    (current ? ' aria-current="true"' : '') + '>' +
    '<span class="rh-row-main"><span class="rh-name">' + esc(item.name) +
    '<span class="rh-dept"><span class="num">' + md(item.date) + '</span></span></span>' +
    '<span class="rh-excerpt" title="' + esc(text) + '">' + esc(text) + '</span></span>' +
    (done ? badge('check', 'rh-badge-sm') : icon('right', 'rh-chevron')) + '</button></li>';
}

export function viewReportList(st, kind, desk) {
  const title = desk ? '<h1 class="rh-h1 rh-page-title">' + LABELS[kind] + '</h1>' : '';
  const items = itemsOf(st, kind);
  if (!items.length) {
    return title + emptyBlock('inbox', 'rh-badge-quiet', '今天没有待审的内容');
  }
  const pending = items.filter((item) => !item.submitted).length;
  const day = items[0].date;
  const left = '<span class="num">' + md(day) + '</span> ' + wd(day) + ' · ' +
    (pending
      ? '<span class="num">' + pending + '</span> 份待审'
      : '<span class="num">' + items.length + '</span> 份已审');
  return title + metaRow(left, windowNote(windowOf(st, kind))) + '<ul class="rh-list">' +
    items.map((item) => reportRow(kind, item, item.id === st.detail)).join('') + '</ul>';
}

export function reportValue(st, item, index) {
  const id = fieldId('r', item.id, index);
  if (has(st.edits, id)) return st.edits[id];
  if (item.submitted) {
    const section = item.sections[index];
    const found = item.submitted.sections.find((one) => one.label === section.label);
    if (found) return found.text;
  }
  return item.sections[index].text;
}

/* 报告是否被改过：和草稿不一样就算改过，主按钮从「确认」变成「保存修改」。 */
export function reportDirty(st, item) {
  return item.sections.some((section, index) =>
    reportValue(st, item, index).trim() !== section.text.trim());
}

export function viewReportDetail(st, kind, item, mode) {
  const desk = mode === 'desk';
  const window = windowOf(st, kind);
  const closed = windowClosed(window);
  const done = !!item.submitted;
  const editing = done && !!st.editing[item.id];
  const locked = done && !editing;
  const cols = desk ? 34 : 19;
  let foot;
  if (locked) {
    foot = '<div class="rh-status-row"><p class="rh-status" role="status">' + badge('check') +
      '已确认 <time class="num">' + hhmm(item.submitted.at) + '</time></p>' +
      (closed ? '' : '<button type="button" class="rh-btn rh-btn-secondary rh-btn-sm" data-action="edit" data-id="' +
        esc(item.id) + '">修改</button>') + '</div>';
  } else if (closed) {
    foot = '<p class="rh-status">' + badge('lock', 'rh-badge-lock') + windowStatus(window) + '</p>';
  } else if (st.pending) {
    foot = '<button class="rh-btn rh-btn-primary rh-btn-block" type="submit" disabled>提交中…</button>';
  } else if (editing) {
    foot = '<button class="rh-btn rh-btn-primary rh-btn-block" type="submit" data-action-button>重新提交</button>';
  } else {
    foot = '<button class="rh-btn rh-btn-primary rh-btn-block" type="submit" data-action-button>' +
      (reportDirty(st, item) ? '保存修改' : '确认') + '</button>';
  }
  const sections = item.sections.map((section, index) =>
    box(st, fieldId('r', item.id, index), section.label, reportValue(st, item, index), {
      cols,
      minRows: 3,
      locked,
      closed,
      cls: 'rh-field-doc',
      ai: section.text
    })
  ).join('');
  return '<header class="rh-doc-head"><h2 class="rh-h2">' + esc(item.name) + '</h2></header>' +
    metaRow('<span class="num">' + md(item.date) + '</span> ' + wd(item.date), windowNote(window)) +
    '<form class="rh-form" data-form="report" data-kind="' + kind + '" data-id="' + esc(item.id) + '" novalidate>' +
    sections + action(foot, st.actionError) + '</form>';
}

/* ── 整屏：手机 ── */

function backHeader(label, itemId, position, total) {
  return '<header class="rh-top"><div class="rh-top-row"><button type="button" class="rh-back" data-action="back" data-id="' +
    esc(itemId) + '">' + icon('left', 'rh-icon-sm') + label + '</button>' +
    (total > 1 ? '<span class="rh-pos num">' + position + ' / ' + total + '</span>' : '') +
    '</div></header>';
}

export function phone(st) {
  if (st.status === 'login') {
    return frame('<div class="rh-login-page"><form class="rh-login rh-login-card" data-form="login" novalidate>' +
      loginForm(st) + '</form></div>');
  }
  /* 第一次加载就失败：还没有人员信息可画顶栏，只给重试。 */
  if (st.status === 'failed' && !st.data) {
    return frame('<div class="rh-pad rh-pad-top">' + errorState() + '</div>');
  }
  if (st.status === 'boot' || !st.data) return frame(skeleton());
  const active = activeOf(st);
  if (st.status === 'loading') return frame(topBar(st, active) + skeleton());
  if (st.status === 'failed') {
    return frame(topBar(st, active) + '<div class="rh-pad rh-pad-top">' + errorState() + '</div>');
  }
  if (active === 'review' && st.detail) {
    const items = itemsOf(st, 'review');
    const item = items.find((one) => one.id === st.detail);
    if (item) {
      return frame(
        backHeader(LABELS.review, item.id, items.indexOf(item) + 1, items.length) +
        '<div class="rh-pad">' + viewReviewDetail(st, item, 'phone') + '</div>',
        true
      );
    }
  }
  if (active === 'stage' || active === 'monthly') {
    const items = itemsOf(st, active);
    if (items.length > 1) {
      const item = items.find((one) => one.id === st.detail);
      if (item) {
        return frame(
          backHeader(LABELS[active], item.id, items.indexOf(item) + 1, items.length) +
          '<div class="rh-pad">' + viewReportDetail(st, active, item, 'phone') + '</div>',
          true
        );
      }
      return frame(topBar(st, active) + '<div class="rh-pad">' + viewReportList(st, active, false) + '</div>');
    }
    if (items.length === 1) {
      return frame(topBar(st, active) + '<div class="rh-pad">' + viewReportDetail(st, active, items[0], 'phone') + '</div>');
    }
  }
  const body = active === 'fill' && st.data.fill
    ? '<div class="rh-pad">' + viewFill(st, 'phone') + '</div>'
    : active === 'review'
      ? '<div>' + viewReviewList(st, false) + '</div>'
      : '<div class="rh-pad">' + viewReportList(st, active, false) + '</div>';
  return frame(topBar(st, active) + body);
}

/* ── 整屏：桌面（侧栏 + 主区，审核为左右两栏）── */

function splitReview(st) {
  const review = st.data.review;
  const current = review.items.find((item) => item.id === st.detail) ||
    review.items.find((item) => !item.submitted) || review.items[0];
  return '<div class="rh-main-inner"><h1 class="rh-h1 rh-page-title">' + LABELS.review + '</h1>' +
    reviewMeta(review) +
    '<div class="rh-split"><section class="rh-card rh-split-list" aria-label="待审列表"><ul class="rh-list">' +
    review.items.map((item) => logRow(item, item.id === current.id)).join('') + '</ul></section>' +
    '<section class="rh-split-detail" aria-label="日志与评语">' +
    viewReviewDetail(st, current, 'desk') + '</section></div></div>';
}

function deskReport(st, kind) {
  const items = itemsOf(st, kind);
  const title = '<h1 class="rh-h1 rh-page-title">' + LABELS[kind] + '</h1>';
  if (items.length === 1) return title + viewReportDetail(st, kind, items[0], 'desk');
  if (items.length > 1) {
    const item = items.find((one) => one.id === st.detail);
    if (item) {
      return title + '<p class="rh-meta"><button type="button" class="rh-back" data-action="back" data-id="' +
        esc(item.id) + '">' + icon('left', 'rh-icon-sm') + '返回列表</button></p>' +
        viewReportDetail(st, kind, item, 'desk');
    }
    return viewReportList(st, kind, true);
  }
  return title + emptyBlock('inbox', 'rh-badge-quiet', '今天没有待审的内容');
}

export function desk(st) {
  if (st.status === 'login') {
    return '<div class="rh rh-desk rh-screen"><main class="rh-desk-login">' +
      '<form class="rh-login rh-login-panel" data-form="login" novalidate>' + loginForm(st) + '</form></main></div>';
  }
  /* 第一次加载就失败：还没有人员信息可画侧栏，只给重试。 */
  if (st.status === 'failed' && !st.data) {
    return '<div class="rh rh-desk rh-screen"><main class="rh-main"><div class="rh-main-inner">' +
      '<div class="rh-card rh-pad-card">' + errorState() + '</div></div></main></div>';
  }
  if (st.status === 'boot' || !st.data) {
    return '<div class="rh rh-desk rh-screen"><main class="rh-main"><div class="rh-main-inner">' +
      skeleton() + '</div></main></div>';
  }
  const active = activeOf(st);
  const sections = sectionsOf(st);
  const title = '<h1 class="rh-h1 rh-page-title">' +
    (sections.find((section) => section.id === active) || { label: LABELS.review }).label + '</h1>';
  let main;
  if (st.status === 'loading') {
    main = '<div class="rh-main-inner">' + title + skeleton() + '</div>';
  } else if (st.status === 'failed') {
    main = '<div class="rh-main-inner">' + title + '<div class="rh-card rh-pad-card">' + errorState() + '</div></div>';
  } else if (active === 'review' && itemsOf(st, 'review').length) {
    main = splitReview(st);
  } else if (active === 'review') {
    main = '<div class="rh-main-inner">' + viewReviewList(st, true) + '</div>';
  } else if (active === 'fill' && st.data.fill) {
    main = '<div class="rh-main-inner">' + viewFill(st, 'desk') + '</div>';
  } else {
    main = '<div class="rh-main-inner">' + deskReport(st, active) + '</div>';
  }
  const nav = sections.map((section) =>
    '<button type="button"' + (section.id === active ? ' class="is-active" aria-current="page"' : '') +
    ' data-action="tab" data-id="' + section.id + '"><span>' + section.label + '</span>' +
    (section.count ? '<span class="rh-count">' + section.count + '</span>' : '') + '</button>'
  ).join('');
  const person = st.data.person;
  return '<div class="rh rh-desk rh-screen"><aside class="rh-side"><div class="rh-brand">RecordHub</div>' +
    '<nav class="rh-nav" aria-label="页面">' + nav + '</nav>' +
    '<div class="rh-side-foot"><strong>' + esc(person.name) + '</strong><span>' + esc(person.department) +
    ' · ' + esc(person.role) + '</span>' +
    '<button type="button" class="rh-link" data-action="logout">退出登录</button></div></aside>' +
    '<main class="rh-main">' + main + '</main></div>';
}
