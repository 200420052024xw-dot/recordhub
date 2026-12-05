/* 格式化与转义：纯函数，不碰 DOM。 */

const WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
const CLOCK = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23'
});

export function esc(value) {
  return String(value == null ? '' : value).replace(/[&<>"]/g, (char) => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;'
  }[char]));
}

export function has(object, key) {
  return Object.prototype.hasOwnProperty.call(object, key);
}

/* 只取日期部分：服务端给的日期是「YYYY-MM-DD」或带时区的时间戳。 */
export function ymd(iso) {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso || ''));
  return match ? [Number(match[1]), Number(match[2]), Number(match[3])] : null;
}

export function md(iso) {
  const parts = ymd(iso);
  return parts ? parts[1] + '月' + parts[2] + '日' : '';
}

export function wd(iso) {
  const parts = ymd(iso);
  if (!parts) return '';
  return WEEKDAYS[new Date(Date.UTC(parts[0], parts[1] - 1, parts[2])).getUTCDay()];
}

/* 时间戳一律按上海时区显示，不跟浏览器本地时区走。 */
export function hhmm(iso) {
  if (!iso) return '';
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? '' : CLOCK.format(date);
}

/* 文本域行数按内容估算：没有脚本时也撑得开。 */
export function linesOf(text, cols) {
  return String(text || '').split('\n').reduce(
    (total, line) => total + Math.max(1, Math.ceil(line.length / cols)),
    0
  );
}

/* 元素 id 里不能有冒号等字符，统一换成连字符。 */
export function slug(value) {
  return String(value == null ? '' : value).replace(/[^A-Za-z0-9_-]/g, '-');
}
