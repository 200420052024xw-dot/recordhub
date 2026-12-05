/* 状态与动作：所有网络请求都在这里，渲染层只读状态。 */

import { api, messageOf } from './api.js';

export function createStore() {
  const state = {
    status: 'boot', // boot | login | loading | ready | failed
    data: null, // GET /api/v1/web/today 的返回
    section: null, // 当前区块：review | fill | stage | monthly
    detail: null, // 打开的条目编号
    edits: {}, // 正在编辑的文本，按元素 id 索引
    editing: {}, // 已提交后再次编辑的条目
    fillEditing: false,
    fillTarget: '',
    fillDrafts: {},
    menu: false,
    loginName: '',
    loginCode: '',
    loginError: '',
    pending: false, // 有请求在飞
    actionError: '' // 提交失败的原因
  };

  function toLogin() {
    state.status = 'login';
    state.data = null;
    state.section = null;
    state.detail = null;
    state.edits = {};
    state.editing = {};
    state.fillEditing = false;
    state.fillTarget = '';
    state.fillDrafts = {};
    state.menu = false;
    state.pending = false;
    state.actionError = '';
  }

  /* 数据刷新后，当前区块和打开的条目可能已经不存在。 */
  function normalize() {
    if (state.section && !state.data.sections.some((one) => one.id === state.section)) {
      state.section = null;
    }
    if (!state.detail) return;
    const part = state.section ? state.data[state.section] : null;
    const items = part && part.items ? part.items : [];
    if (!items.some((item) => item.id === state.detail)) state.detail = null;
  }

  async function load({ silent = false } = {}) {
    if (!silent) state.status = state.data ? 'loading' : 'boot';
    try {
      state.data = await api.today();
      state.status = 'ready';
      state.actionError = '';
      normalize();
      return true;
    } catch (error) {
      if (error.status === 401) {
        toLogin();
        return false;
      }
      state.status = 'failed';
      return false;
    }
  }

  async function signIn(name, code) {
    const wantedName = (name || '').trim();
    const wantedCode = (code || '').trim();
    state.pending = true;
    state.loginError = '';
    if (!wantedName || !wantedCode) {
      state.pending = false;
      state.loginError = '请填写姓名和手机号后四位';
      return false;
    }
    if (!/^\d{4}$/.test(wantedCode)) {
      state.pending = false;
      state.loginError = '手机号后四位应为 4 位数字';
      return false;
    }
    try {
      await api.signIn(wantedName, wantedCode);
      state.pending = false;
      state.loginName = '';
      state.loginCode = '';
      await load();
      return true;
    } catch (error) {
      state.pending = false;
      state.loginError = error.status === 401 ? '姓名或手机号后四位不正确' : messageOf(error);
      return false;
    }
  }

  async function signOut() {
    try {
      await api.signOut();
    } catch (error) {
      /* 就算通知后端失败，本机也要退出 */
    }
    toLogin();
  }

  async function submitLog(fields) {
    state.pending = true;
    state.actionError = '';
    try {
      await api.submitLog(fields);
      state.pending = false;
      state.fillEditing = false;
      delete state.fillDrafts[state.fillTarget];
      for (const id of fields.department_ids || []) delete state.fillDrafts[id];
      for (const key of Object.keys(state.edits)) {
        if (key.indexOf('f-') === 0) delete state.edits[key];
      }
      await load({ silent: true });
      return { ok: true };
    } catch (error) {
      state.pending = false;
      if (error.status === 401) {
        toLogin();
        return { ok: false };
      }
      state.actionError = messageOf(error);
      if (error.code === 'CLOSED') await load({ silent: true });
      return { ok: false };
    }
  }

  function selectDepartment(target) {
    const edits = Object.fromEntries(Object.entries(state.edits).filter(([key]) => key.startsWith('f-')));
    state.fillDrafts[state.fillTarget] = { edits, editing: state.fillEditing };
    for (const key of Object.keys(edits)) delete state.edits[key];
    state.fillTarget = target;
    const draft = state.fillDrafts[target];
    state.fillEditing = !!draft?.editing;
    Object.assign(state.edits, draft?.edits);
    state.actionError = '';
  }

  /* context: { kind, itemId, again, fieldIds } —— again 表示这次是修改后重新提交。 */
  async function submitReview(payload, context) {
    state.pending = true;
    state.actionError = '';
    try {
      await api.submitReview(payload);
      state.pending = false;
      for (const id of context.fieldIds) delete state.edits[id];
      delete state.editing[context.itemId];
      const loaded = await load({ silent: true });
      if (!loaded) return { ok: false };
      /* 第一次确认：还有下一条就跳过去，审完了就回到列表；重新提交：留在这一条。 */
      if (context.kind === 'review' && !context.again) {
        const items = state.data.review ? state.data.review.items : [];
        const next = items.find((item) => !item.submitted);
        state.detail = next ? next.id : null;
      }
      return { ok: true };
    } catch (error) {
      state.pending = false;
      if (error.status === 401) {
        toLogin();
        return { ok: false };
      }
      state.actionError = messageOf(error);
      if (error.code === 'CLOSED') await load({ silent: true });
      return { ok: false };
    }
  }

  return { state, load, signIn, signOut, submitLog, submitReview, selectDepartment };
}
