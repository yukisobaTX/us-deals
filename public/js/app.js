'use strict';
// お得ノート:deals.json を読み、カテゴリ・種類・店で絞り込んで表示する。
// 見出しは外部の RSS 由来なので、innerHTML は使わず textContent で入れる。
(() => {
  const CATS = [
    { id: 'free', label: '🎁 無料でもらえる' },
    { id: 'family', label: '👨‍👩‍👧 家族のお出かけ' },
    { id: 'local', label: '📍 CS' },
    { id: 'event', label: '🛍 大型セール' },
    { id: 'collab', label: '🧸 ポケモン・サンリオ' },
    { id: 'gift', label: '💳 ギフトカード' },   // ギフトカードをお得に買う(本人指定 11/1:特にスーパー)
    // HS・すべて・スーパー・ネット通販のタブは削除(2026-10-28 本人指定:見ない)
    { id: 'home', label: '雑貨・ホームセンター' },
    { id: 'food', label: 'レストラン・カフェ' },
    { id: 'other', label: 'その他' }
  ];
  const TYPES = [
    { id: 'free', label: '無料・BOGO' }, { id: 'bogo', label: 'BOGO' }, { id: 'coupon', label: 'クーポン' },
    { id: 'gc', label: 'ギフトカード' }, { id: 'p50', label: '50%以上' }, { id: 'today', label: '期限が近い' }
  ];
  const DAY = 86400000;
  // カレッジステーション(在住地)を優先し、ヒューストンは別タブと各一覧の後半に分ける(本人指定 10/27)
  const SPECIAL = ['all', 'free', 'event', 'collab', 'gift', 'local', 'family', 'houston'];
  const isHou = (x) => x.region === 'Houston';
  // 地名の略記(本人指定 10/27):カレッジステーション=CS、ヒューストン=HS
  const abbr = (t) => typeof t === 'string' ? t.replace(/カレッジステーション/g, 'CS').replace(/ヒューストン/g, 'HS') : t;
  const past = (x) => x.date && daysLeft(x.date) < 0;
  const EVLAB = { 'black-friday': 'ブラックフライデー', 'cyber-monday': 'サイバーマンデー', 'prime-day': 'プライムデー',
    'amazon-spring': 'Amazon 春セール', 'target-circle': 'Target Circle Week', 'walmart-event': 'Walmart セール',
    'holiday-sale': '祝日セール', 'tax-free': '免税週末' };
  let calendar = [];
  let collabChecked = '';   // コラボ予定を最後に調べた日
  let collabs = [];   // コラボ予定(collabs.json)
  const state = { cat: 'free', types: new Set(), store: '', sort: 'date', q: '' };
  let items = [];
  let links = { groups: [] };

  const $ = (id) => document.getElementById(id);
  const el = (tag, props = {}, kids = []) => {
    const n = document.createElement(tag);
    Object.assign(n, props);
    for (const k of [].concat(kids)) if (k != null) n.append(k);
    return n;
  };
  const ctToday = () => new Date().toLocaleDateString('en-CA', { timeZone: 'America/Chicago' });
  // 期限:見出しから読めたもの、なければ掲載日 + 7 日を目安
  const expOf = (x) => x.expires || new Date(Date.parse(x.posted) + 7 * DAY).toISOString().slice(0, 10);
  const daysLeft = (d) => Math.round((Date.parse(d + 'T12:00:00') - Date.parse(ctToday() + 'T12:00:00')) / DAY);
  const md = (d) => `${+d.slice(5, 7)}/${+d.slice(8, 10)}`;

  function match(x) {
    if (x.dup) return false;   // 別の情報源の同じ話題は1件にまとめる
    if (isHou(x)) return false;   // HS は表示しない(2026-10-28)
    if (x.expires && daysLeft(x.expires) < 0) return false;   // 期限切れは次の収集を待たずに隠す(10/27)
    if (state.cat === 'free' && (!x.freebie || (x.freebie.when && daysLeft(x.freebie.when) < 0))) return false;
    if (state.cat === 'event' && !x.event) return false;
    if (state.cat === 'collab' && (!x.collab || past(x))) return false;   // キャラコラボ(本人指定 10/27)
    if (state.cat === 'gift' && !x.gift) return false;
    if (state.cat === 'local' && x.region !== 'College Station') return false;
    if (state.cat === 'family' && (!x.family || isHou(x) || past(x))) return false;
    if (state.cat === 'houston' && (!isHou(x) || (x.family && past(x)))) return false;
    if (!SPECIAL.includes(state.cat) && !x.cats.includes(state.cat)) return false;
    for (const t of state.types) {
      if (t === 'p50' && !((x.pct || 0) >= 50)) return false;
      if (t === 'today' && !(x.expires && daysLeft(x.expires) <= 2)) return false;
      if (!['p50', 'today'].includes(t) && !x.types.includes(t)) return false;
    }
    if (state.store && !x.stores.includes(state.store)) return false;
    if (state.q && !(x.title + ' ' + (x.ja || '') + ' ' + Object.values(x.sum || {}).join(' ') + ' ' + x.stores.join(' ')).toLowerCase().includes(state.q)) return false;
    return true;
  }

  // ヒューストンの記事は後半へ(ヒューストンタブでは家族のお出かけを先に)。sort は安定なので日付順などは保たれる
  function sorted(list) {
    const s = sortBy(list);
    if (state.cat === 'gift') return s.sort((a, b) => (b.gift.grocery ? 1 : 0) - (a.gift.grocery ? 1 : 0));   // スーパーを先に
    if (state.cat === 'houston') return s.sort((a, b) => (b.family ? 1 : 0) - (a.family ? 1 : 0));
    return s.sort((a, b) => (isHou(a) ? 1 : 0) - (isHou(b) ? 1 : 0));
  }

  function sortBy(list) {
    const s = list.slice();
    if (state.sort === 'date') {
      // 日付順:配布日・期限の近い順(日付が読めないものは後ろに、新しい掲載順)
      return s.sort((a, b) => (a.date || '9999').localeCompare(b.date || '9999') || b.posted.localeCompare(a.posted));
    }
    if (state.sort === 'pct') s.sort((a, b) => (b.pct || 0) - (a.pct || 0) || b.posted.localeCompare(a.posted));
    else if (state.sort === 'exp') s.sort((a, b) => expOf(a).localeCompare(expOf(b)));
    else s.sort((a, b) => b.posted.localeCompare(a.posted));
    return s;
  }

  // 「店舗名:もらえるもの:日時:条件」(要約がなければ英語の見出し)
  function sumLine(x, href) {
    const a = (t) => el('a', { href, target: '_blank', rel: 'noopener noreferrer', textContent: t });
    const sm = x.sum && Object.fromEntries(Object.entries(x.sum).map(([k, v]) => [k, abbr(v)]));
    if (!sm || !sm.item) return el('div', { className: 'sumline' }, a(abbr(x.ja || x.title)));
    let when = sm.when || '—';
    if (x.date && daysLeft(x.date) === 0 && !when.startsWith('〜')) when = '今日' + (when.includes(' ') ? ' ' + when.split(' ').slice(1).join(' ') : '');
    const store = sm.store || x.stores.filter((n) => n !== 'レストラン全般').slice(0, 2).join('・') || '—';
    return el('div', { className: 'sumline' }, [
      el('b', { textContent: store }), '：', a(sm.item), '：',
      el('span', { className: when.startsWith('今日') ? 'today' : '', textContent: when }), '：',
      el('span', { textContent: sm.cond || '—' })
    ]);
  }

  function card(x) {
    const sub = el('div', { className: 'sub' });
    if (Date.now() - Date.parse(x.firstSeen) < DAY) sub.append(el('span', { className: 'new', textContent: 'NEW' }));
    if (x.family) sub.append(el('span', { className: 'tag free', textContent: '👨‍👩‍👧 家族向け' + (x.localDate ? ' ' + md(x.localDate) : '') }));
    for (const k of (x.outing || [])) sub.append(el('span', { className: 'tag', textContent: ({ '公園・屋外': '🌳', '動物': '🦒', 'エンタメ': '🎪', 'スポーツ': '⚽', '子供向け': '🧒' }[k] || '') + k }));
    if (x.region) sub.append(el('span', { className: 'tag', textContent: '📍 ' + ({ 'College Station': 'CS', Houston: 'HS' }[x.region] || x.region) }));
    if (x.collab) sub.append(el('span', { className: 'tag collab', textContent: (x.collab.kind === 'food' ? '🍔 ' : '🎁 ') + x.collab.chars.join('・') + 'コラボ' }));
    if (x.gift) sub.append(el('span', { className: 'tag gift', textContent: x.gift.grocery ? '💳 🛒スーパーのギフトカード' : '💳 ギフトカード' }));
    if (x.event) sub.append(el('span', { className: 'tag ev', textContent: '🛍 ' + (EVLAB[x.event] || '大型セール') }));
    if (x.freebie) {
      const w = x.freebie.when ? (daysLeft(x.freebie.when) === 0 ? '今日' : md(x.freebie.when)) : '';
      sub.append(el('span', { className: 'tag free', textContent: (x.freebie.kind === 'store' ? '🏬 店頭' : '🎟 クーポン') + (w ? ' ' + w : '') }));
      if (x.freebie.bogo) sub.append(el('span', { className: 'tag free', textContent: '1つ買うと1つ無料' }));
    }
    sub.append(el('span', { className: 'store', textContent: x.stores.join('・') || '—' }));
    for (const t of x.types) {
      const lab = { bogo: 'BOGO', coupon: 'クーポン', gc: 'ギフトカード' }[t];
      if (t === 'bogo' && x.freebie && x.freebie.bogo) continue;
      if (lab) sub.append(el('span', { className: 'tag', textContent: lab }));
    }
    if (x.pct) sub.append(el('span', { className: 'tag pct', textContent: `${x.pct}%OFF` }));
    if (x.expires && !(x.freebie && x.freebie.kind === 'store') && !(x.sum && x.sum.when)) {
      const left = daysLeft(x.expires);
      sub.append(el('span', {
        className: 'tag exp' + (left <= 2 ? ' soon' : ''),
        textContent: left < 0 ? '期限切れ?' : left === 0 ? '今日まで' : `〜${md(x.expires)}`
      }));
    }
    sub.append(el('span', { textContent: `${md(new Date(Date.parse(x.posted)).toLocaleDateString('en-CA', { timeZone: 'America/Chicago' }))} 掲載・${x.source}` }));
    const href = /^https:\/\//.test(x.link) ? x.link : '#';
    const body = el('div', { className: 'body' }, [
      sumLine(x, href),
      (x.sum || x.ja) ? el('div', { className: 'orig', textContent: x.title }) : null, sub
    ]);
    // サムネ:配信元の画像を直接表示(保存はしない)。読めなければ枠ごと消す
    let thumb = null;
    if (x.thumb && /^https:\/\//.test(x.thumb)) {
      const img = el('img', { src: x.thumb, alt: '', loading: 'lazy', decoding: 'async', referrerPolicy: 'no-referrer' });
      img.onerror = () => { if (thumb.parentNode) thumb.parentNode.classList.remove('has-thumb'); thumb.remove(); };
      thumb = el('a', { className: 'thumb', href, target: '_blank', rel: 'noopener noreferrer', tabIndex: -1 }, img);
    }
    return el('li', { className: 'card' + (x.freebie ? ' hot' : '') + (thumb ? ' has-thumb' : '') }, [thumb, body]);
  }

  function renderTabs() {
    const tabs = $('tabs');
    tabs.replaceChildren(...CATS.map((c) => {
      const n = c.id === 'all' ? items.length : c.id === 'free' ? items.filter((x) => x.freebie).length : c.id === 'event' ? items.filter((x) => x.event).length
        : c.id === 'collab' ? items.filter((x) => x.collab && !x.dup && !past(x)).length
        : c.id === 'gift' ? items.filter((x) => x.gift && !x.dup && !(x.expires && daysLeft(x.expires) < 0)).length
        : c.id === 'local' ? items.filter((x) => x.region === 'College Station' && !x.dup).length
        : c.id === 'family' ? items.filter((x) => x.family && !isHou(x) && !x.dup && !past(x)).length
        : c.id === 'houston' ? items.filter((x) => isHou(x) && !x.dup && !(x.family && past(x))).length
        : items.filter((x) => x.cats.includes(c.id)).length;
      if (c.id === 'other' && !n) return null;
      const b = el('button', { type: 'button' }, [c.label, el('span', { className: 'n', textContent: n })]);
      b.setAttribute('aria-pressed', String(state.cat === c.id));
      b.onclick = () => { state.cat = c.id; state.store = ''; save(); render(); };
      return b;
    }).filter(Boolean));
  }

  function renderTypes() {
    $('types').replaceChildren(...TYPES.map((t) => {
      const b = el('button', { type: 'button', textContent: t.label });
      b.setAttribute('aria-pressed', String(state.types.has(t.id)));
      b.onclick = () => { state.types.has(t.id) ? state.types.delete(t.id) : state.types.add(t.id); render(); };
      return b;
    }));
  }

  function renderStores() {
    const pool = items.filter((x) => state.cat === 'all' || (state.cat === 'free' ? x.freebie : state.cat === 'event' ? x.event : state.cat === 'collab' ? x.collab : state.cat === 'gift' ? x.gift : state.cat === 'local' ? x.region === 'College Station' : state.cat === 'family' ? x.family && !isHou(x) : state.cat === 'houston' ? isHou(x) : x.cats.includes(state.cat)));
    const cnt = new Map();
    for (const x of pool) for (const s of x.stores) cnt.set(s, (cnt.get(s) || 0) + 1);
    const sel = $('store');
    sel.replaceChildren(el('option', { value: '', textContent: 'すべての店' }),
      ...[...cnt].sort((a, b) => b[1] - a[1]).map(([s, n]) => el('option', { value: s, textContent: `${s}(${n})` })));
    sel.value = state.store;
  }

  function renderLinks() {
    const groups = links.groups.filter((g) => state.cat === 'houston' ? g.cat === 'houston'
      : g.cat === state.cat || (SPECIAL.includes(state.cat) && g.cat !== 'houston'));
    const label = Object.fromEntries(CATS.map((c) => [c.id, c.label]));
    $('linkbody').replaceChildren(...groups.flatMap((g) => [
      el('h3', { textContent: label[g.cat] || g.cat }),
      el('ul', {}, g.links.map((l) => el('li', {}, el('a', { href: l.url, target: '_blank', rel: 'noopener noreferrer', textContent: l.name }))))
    ]));
  }

  function renderCalendar() {
    const box = document.getElementById('cal');
    if (state.cat === 'collab') { renderCollabPlan(box); return; }
    if (state.cat === 'gift') { renderGiftGuide(box); return; }
    if (state.cat !== 'event' || !calendar.length) { box.hidden = true; return; }
    box.hidden = false;
    const upcoming = calendar.filter((e) => !e.date || daysLeft(e.date) >= 0);
    box.replaceChildren(el('h2', { textContent: '大型セールの予定' }), el('ul', {}, upcoming.map((e) => {
      const left = e.date ? daysLeft(e.date) : null;
      const head = e.date ? `${md(e.date)}(${left === 0 ? '今日' : 'あと' + left + '日'})` : '例年';
      const li = el('li', {}, [el('b', { textContent: head + ' ' }), el('span', { textContent: e.name }),
        el('div', { className: 'note', textContent: e.note || '' })]);
      if (e.url && /^https:\/\//.test(e.url)) li.append(el('a', { href: e.url, target: '_blank', rel: 'noopener noreferrer', textContent: '公式' }));
      return li;
    })));
  }

  // 🧸 コラボ予定:開始日・終了日・公式かどうか・出典(本人指定 10/27)
  function renderCollabPlan(box) {
    const rows = collabs.filter((e) => daysLeft(e.end || e.start) >= 0);
    const checked = collabChecked ? el('p', { className: 'note', textContent: `${md(collabChecked)} 確認。毎週日曜に更新` }) : null;
    if (!rows.length && !checked) { box.hidden = true; return; }
    box.hidden = false;
    if (!rows.length) {
      box.replaceChildren(el('h2', { textContent: 'コラボ予定(ポケモン・サンリオ)' }), el('p', { textContent: '今後8週間に米国で始まる予定は、確認できていません。' }), checked);
      return;
    }
    box.replaceChildren(el('h2', { textContent: 'コラボ予定(ポケモン・サンリオ)' }), el('ul', {}, rows.map((e) => {
      const s = daysLeft(e.start);
      const head = s > 0 ? `${md(e.start)}〜${e.end ? md(e.end) : ''}(あと${s}日)` : `開催中${e.end ? '・〜' + md(e.end) : ''}`;
      const li = el('li', {}, [el('b', { textContent: head + ' ' }),
        el('span', { textContent: `${e.kind === 'food' ? '🍔' : '🎁'}【${(e.chars || []).join('・')}】${e.store}:${e.title}` }),
        e.status && !['公式', '開催中'].includes(e.status) ? el('span', { className: 'tag exp soon', textContent: '未公式' }) : null,
        el('div', { className: 'note', textContent: e.note || '' })]);
      for (const s2 of (e.sources || [])) {
        if (/^https:\/\//.test(s2.url)) li.append(el('a', { href: s2.url, target: '_blank', rel: 'noopener noreferrer', textContent: s2.name + ' ' }));
      }
      return li;
    })));
  }

  // 💳 ギフトカード:スーパーで定期的にある「お得に買う」型(2026-11 時点の調査。実施日は記事と店頭で確認)
  const GIFT_GUIDE = [
    { store: 'H-E-B', text: '対象のギフトカード(Home Depot・Lowe\'s・Starbucks・Cinemark など)を $50〜$150 買うと、H-E-B ギフトカード $10〜$25 がもらえる(店頭のみ・期間限定)。$100 で $20 引きの回もある。' },
    { store: 'Kroger', text: '他社ギフトカードの購入で燃料ポイント 4倍(週末〜2週間ほど)。100 ポイント = Kroger のガソリン 1 ガロン 10¢ 引き。Visa/Mastercard の購入手数料が無料になる回もある。' },
    { store: 'Costco', text: '会員向けに、レストラン・映画・旅行などのギフトカードを額面より安く常時販売(例:$100 分を $80 前後)。' }
  ];
  const GIFT_LINKS = [
    { name: 'Kroger ギフトカードの特典', url: 'https://giftcards.kroger.com/Promotions' },
    { name: 'Kroger の店舗・ガソリン(CS)', url: 'https://www.kroger.com/stores/fuel/tx/college-station' },
    { name: 'Doctor of Credit(Kroger の記事)', url: 'https://www.doctorofcredit.com/tag/kroger' }
  ];
  function renderGiftGuide(box) {
    box.hidden = false;
    box.replaceChildren(el('h2', { textContent: 'ギフトカードをお得に買う(スーパーの定番)' }),
      el('ul', {}, GIFT_GUIDE.map((g) => el('li', {}, [el('b', { textContent: g.store + ' ' }), el('span', { textContent: g.text })]))),
      el('div', { className: 'note' }, GIFT_LINKS.flatMap((l, i) => [i ? '・' : '',
        el('a', { href: l.url, target: '_blank', rel: 'noopener noreferrer', textContent: l.name })])));
  }

  function render() {
    renderCalendar();
    renderTabs(); renderTypes(); renderStores(); renderLinks();
    const list = sorted(items.filter(match));
    $('count').textContent = `${list.length} 件`;
    const rows = [];
    let houHead = state.cat === 'houston';   // ヒューストンタブでは見出し不要
    for (const x of list) {
      if (!houHead && isHou(x)) { rows.push(el('li', { className: 'divider', textContent: '🏙 HS' })); houHead = true; }
      rows.push(card(x));
    }
    $('list').replaceChildren(...(rows.length ? rows : [el('li', { className: 'empty', textContent: '該当する情報はありません。' })]));
  }

  function save() { try { localStorage.setItem('deals.cat', state.cat); } catch (e) { /* 保存できなくても動く */ } }

  async function load() {
    try { state.cat = localStorage.getItem('deals.cat') || 'free'; if (!CATS.some((c) => c.id === state.cat)) state.cat = 'free'; } catch (e) { /* noop */ }
    const v = '?v=' + Date.now();
    const [d, l] = await Promise.all([
      fetch('data/deals.json' + v).then((r) => r.json()),
      fetch('data/links.json' + v).then((r) => r.json()).catch(() => ({ groups: [] })),
      fetch('data/events.json' + v).then((r) => r.json()).catch(() => ({ events: [] })),
      fetch('data/collabs.json' + v).then((r) => r.json()).catch(() => ({ collabs: [] }))
    ]).then((r) => { calendar = (r[2].events || []); collabs = (r[3].collabs || []); collabChecked = r[3].checked || ''; return r; });
    items = d.items || [];
    links = l;
    const up = new Date(Date.parse(d.updated)).toLocaleString('ja-JP', { timeZone: 'America/Chicago', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' });
    $('meta').textContent = `テキサス生活のお得情報・${items.length} 件・更新 ${up}(CT)` + (d.errors && d.errors.length ? ' ⚠️ 一部取得失敗' : '');
    render();
  }

  $('store').onchange = (e) => { state.store = e.target.value; render(); };
  $('sort').onchange = (e) => { state.sort = e.target.value; render(); };
  $('q').oninput = (e) => { state.q = e.target.value.trim().toLowerCase(); render(); };
  load().catch(() => { $('meta').textContent = 'データを読み込めませんでした。'; });
})();
