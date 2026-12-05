/* 与后端通信：同源 cookie，失败统一抛成带 code 和 status 的 Error。 */

const MESSAGES = {
  invalid_credentials: '姓名或手机号后四位不正确',
  unauthorized: '登录已失效，请重新登录',
  EMPTY_CONTENT: '请至少填写一项',
  DEPARTMENT_REQUIRED: '请选择提交部门',
  DEPARTMENT_UNKNOWN: '所选部门不可提交，请刷新后重试',
  EMPTY_EDITED: '评语不能为空',
  CLOSED: '已过截止时间',
  NOT_YOURS: '无权提交这份内容',
  ROLE_NOT_SUPPORTED: '当前角色不能提交日志',
  ITEM_NOT_FOUND: '这份内容已变更，请刷新后重试',
  NO_PERSON: '人员不在名册中',
  PERSON_ID_UNKNOWN: '人员不在名册中'
};

export function messageOf(error) {
  if (!error) return '';
  if (error.code === 'network') return '网络异常，请重试';
  return MESSAGES[error.code] || '提交失败，请重试';
}

async function request(path, options = {}) {
  let response;
  try {
    response = await fetch(path, {
      method: options.method || 'GET',
      credentials: 'same-origin',
      headers: options.body ? { 'Content-Type': 'application/json' } : undefined,
      body: options.body
    });
  } catch (cause) {
    const error = new Error('network');
    error.code = 'network';
    error.status = 0;
    throw error;
  }
  if (!response.ok) {
    let code = 'http_' + response.status;
    try {
      const payload = await response.json();
      const detail = payload && payload.error;
      code = (detail && (detail.message || detail.code)) || code;
    } catch (cause) {
      /* 没有 JSON 体就退回状态码 */
    }
    const error = new Error(code);
    error.code = code;
    error.status = response.status;
    throw error;
  }
  return response.status === 204 ? null : response.json();
}

export const api = {
  signIn: (name, code) => request('/api/v1/web/session', {
    method: 'POST',
    body: JSON.stringify({ name, code })
  }),
  signOut: () => request('/api/v1/web/session', { method: 'DELETE' }),
  today: () => request('/api/v1/web/today'),
  submitLog: (fields) => request('/api/v1/web/work-logs', {
    method: 'POST',
    body: JSON.stringify(fields)
  }),
  submitReview: (payload) => request('/api/v1/web/reviews', {
    method: 'POST',
    body: JSON.stringify(payload)
  })
};
