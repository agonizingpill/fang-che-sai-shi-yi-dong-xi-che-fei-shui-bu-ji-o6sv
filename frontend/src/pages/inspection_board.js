import {request} from '../api.js';
import {el} from '../dom.js';
import {status, titleBlock} from '../widgets.js';
import {session} from '../store.js';

export const key = 'inspection_board';
export const title = '巡检派单';

function newKey() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  return 'claim-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10);
}

function storedKey(shift) {
  const storageKey = 'inspection-claim-key:' + shift;
  let value = localStorage.getItem(storageKey);
  if (!value) {
    value = newKey();
    localStorage.setItem(storageKey, value);
  }
  return value;
}

function clearStoredKey(shift) {
  localStorage.removeItem('inspection-claim-key:' + shift);
}

function fmt(value, digits = 3) {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—';
  return Number.isInteger(value) ? String(value) : value.toFixed(digits);
}

function table(columns, rows) {
  if (!rows?.length) return status('暂无记录。');
  return el('div', {class: 'scroll'}, el('table', {},
    el('thead', {}, el('tr', {}, columns.map(([key, label]) => el('th', {scope: 'col'}, label)))),
    el('tbody', {}, rows.map(row => el('tr', {}, columns.map(([key]) =>
      el('td', {}, key === 'ratio' ? fmt(row[key]) : (row[key] ?? '—'))))))));
}

function field(label, name, value, kind = 'text', step) {
  return el('label', {}, el('span', {}, label),
    el('input', {name, type: kind, step, value: value ?? '', required: ''}));
}

export async function render(root, role) {
  const user = session();
  const canWrite = ['operator', 'reviewer'].includes(role || user?.role);
  let shift = 'current';
  let board = null;

  const notice = status('');
  const summary = el('div', {class: 'records grid'});
  const rankingPanel = el('section', {class: 'panel'}, el('h2', {}, '工位排位'), status('加载中…'));
  const ticketPanel = el('section', {class: 'panel'}, el('h2', {}, '谁领了巡检单'), status('加载中…'));

  const shiftInput = el('input', {name: 'shift', value: shift, 'aria-label': '班次编号'});
  const reloadButton = el('button', {type: 'button', class: 'quiet'}, '查询工作台');
  const shiftBar = el('form', {class: 'inline-form'},
    el('label', {}, el('span', {}, '班次'), shiftInput), reloadButton);

  function renderSummary() {
    summary.replaceChildren();
    if (!board) return;
    const cards = [
      ['本班名额', board.quota],
      ['已派', board.used],
      ['剩余', board.remaining],
      ['在排工位', board.queue?.length ?? 0],
    ];
    summary.append(...cards.map(([label, value]) =>
      el('article', {class: 'record metric'}, el('h3', {}, String(value)), el('p', {}, label))));
  }

  function renderRanking() {
    const rows = board?.queue ?? [];
    rankingPanel.replaceChildren(el('h2', {}, '工位排位（比值从高到低，每工位取最高）'),
      table([
        ['rank', '排位'], ['bay', '工位'], ['reading', '最高桶样'],
        ['ratio', '距离/阈值'], ['distance', '稳健距离'], ['cutoff', '本工位阈值'],
      ], rows));
  }

  function renderTickets() {
    const rows = board?.tickets ?? [];
    ticketPanel.replaceChildren(el('h2', {}, '谁领了巡检单'),
      table([
        ['code', '巡检单号'], ['bay', '工位'], ['rank_no', '出单排位'],
        ['ratio', '比值'], ['claimed_by', '领单人'], ['created_at', '派单时间'],
      ], rows));
  }

  async function refresh() {
    shift = shiftInput.value.trim() || 'current';
    notice.className = 'status';
    try {
      board = await request('/inspection_board?shift=' + encodeURIComponent(shift));
      renderSummary();
      renderRanking();
      renderTickets();
    } catch (error) {
      notice.textContent = error.message;
      notice.classList.add('error');
      rankingPanel.replaceChildren(status(error.message, 'error'));
      ticketPanel.replaceChildren();
    }
  }

  shiftBar.addEventListener('submit', event => {
    event.preventDefault();
    refresh();
  });
  reloadButton.addEventListener('click', refresh);

  const actions = el('section', {class: 'actions'});
  if (canWrite) {
    const quotaShift = el('input', {name: 'shift', value: shift});
    shiftInput.addEventListener('input', () => { quotaShift.value = shiftInput.value; });
    const quotaInput = field('本班名额', 'quota', '3', 'number', '1');
    const quotaMessage = status('');
    const quotaForm = el('form', {class: 'action'},
      el('h3', {}, '设置名额'), el('p', {}, '名额按班次持久化；已派数量不能被下调覆盖。'),
      el('div', {class: 'fields'},
        el('label', {}, el('span', {}, '班次'), quotaShift), quotaInput),
      el('button', {type: 'submit'}, '保存名额'), quotaMessage);
    quotaForm.addEventListener('submit', async event => {
      event.preventDefault();
      const target = event.currentTarget;
      const message = target.querySelector('.status');
      const data = Object.fromEntries(new FormData(target));
      data.quota = Number(data.quota);
      data.shift = data.shift || shiftInput.value.trim() || shift;
      try {
        await request('/inspection_shifts', data);
        message.textContent = '名额已保存';
        message.className = 'status ok';
        shiftInput.value = data.shift;
        await refresh();
      } catch (error) {
        message.textContent = error.message;
        message.className = 'status error';
      }
    });

    const scoreShift = el('input', {name: 'shift', value: shift});
    shiftInput.addEventListener('input', () => { scoreShift.value = shiftInput.value; });
    const scoreBay = field('工位', 'bay', 'BAY-X');
    const scoreDistance = field('平方稳健距离', 'distance', '20', 'number', 'any');
    const scoreCutoff = field('留出阈值', 'cutoff', '10', 'number', 'any');
    const scoreForm = el('form', {class: 'action'},
      el('h3', {}, '登记出分并入队'),
      el('p', {}, '正常计算完成后会自动入队；此表单用于补录或演示。距离大于阈值才过线。'),
      el('div', {class: 'fields'},
        el('label', {}, el('span', {}, '班次'), scoreShift),
        scoreBay, scoreDistance, scoreCutoff),
      el('button', {type: 'submit'}, '出分排队'), status(''));
    scoreForm.addEventListener('submit', async event => {
      event.preventDefault();
      const target = event.currentTarget;
      const message = target.querySelector('.status');
      const data = Object.fromEntries(new FormData(target));
      data.distance = Number(data.distance);
      data.cutoff = Number(data.cutoff);
      try {
        const result = await request('/inspection/scores', data);
        message.textContent = result.queued === false ? '未过线，暂不排队' : '已按比值排入工位队列';
        message.className = 'status ok';
        await refresh();
      } catch (error) {
        message.textContent = error.message;
        message.className = 'status error';
      }
    });

    const claimMessage = status('同一凭据重试不会重复扣名额。');
    const claimButton = el('button', {type: 'button'}, '领取队首巡检单');
    claimButton.addEventListener('click', async () => {
      claimButton.disabled = true;
      notice.className = 'status';
      const activeShift = shiftInput.value.trim() || 'current';
      shift = activeShift;
      const claim_key = storedKey(activeShift);
      try {
        const ticket = await request('/inspection_orders/claim-next', {
          shift: activeShift, claim_key,
        });
        clearStoredKey(activeShift);
        notice.textContent = `已派 ${ticket.code}：${ticket.bay}（比值 ${fmt(ticket.ratio)}），领单人 ${ticket.claimed_by}`;
        notice.classList.add('ok');
        await refresh();
      } catch (error) {
        notice.textContent = error.message + '。若网络已掉线，可再次点击，原凭据会返回已派单据。';
        notice.classList.add('error');
      } finally {
        claimButton.disabled = false;
      }
    });
    const claimForm = el('form', {class: 'action', onsubmit: event => event.preventDefault()},
      el('h3', {}, '按队首领单'),
      el('p', {}, '并发领单由数据库行锁和班次锁串行化；只剩一个名额时仅成功一单。'),
      claimButton, claimMessage);

    actions.append(quotaForm, scoreForm, claimForm);
  }

  root.replaceChildren(
    titleBlock('巡检派单工作台', '巡检排位、名额与领单',
      '按工位本班桶样的稳健距离/留出阈值排序；每工位只保留最高比值，晚出的高分自动插队，领单后该工位本班不再入排。'),
    el('div', {class: 'work split'},
      el('section', {class: 'ledger', 'aria-label': '巡检工作台'},
        shiftBar, notice, summary, rankingPanel, ticketPanel),
      actions),
  );
  await refresh();
}
