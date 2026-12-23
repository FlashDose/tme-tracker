// Loaded in <head>, so that the language is set before the page is drawn.
(function () {
  'use strict';
  const root = document.documentElement;
  const asked = new URLSearchParams(location.search).get('lang');
  let lang = asked;
  if (lang !== 'zh' && lang !== 'en') {
    try { lang = localStorage.getItem('lang'); } catch (e) { /* storage can be blocked */ }
  }
  const zh = () => root.dataset.lang === 'zh';

  function setLang(value) {
    root.dataset.lang = value === 'zh' ? 'zh' : 'en';
    root.lang = zh() ? 'zh-CN' : 'en';
    document.querySelectorAll('[data-lang-button]').forEach(b => { b.textContent = zh() ? 'English' : '中文'; b.lang = zh() ? 'en' : 'zh-CN'; });
    document.querySelectorAll('[data-hint-zh]').forEach(x => {
      const text = zh() ? x.dataset.hintZh : x.dataset.hintEn;
      x.placeholder = text;
      x.setAttribute('aria-label', text);
    });
  }
  setLang(lang);

  function el(tag, className, text) {
    const x = document.createElement(tag);
    if (className) x.className = className;
    if (text) x.textContent = text;
    return x;
  }
  function both(en, cn) {  // shown according to the chosen language
    const x = document.createDocumentFragment();
    x.append(el('span', 'en', en), el('span', 'zh', cn));
    return x;
  }
  function press(buttons, chosen) {
    buttons.forEach(b => b.setAttribute('aria-pressed', String(b === chosen)));
  }

  function home() {
    const buttons = [...document.querySelectorAll('[data-section]')];
    const none = document.getElementById('none');
    buttons.forEach(b => b.addEventListener('click', () => {
      press(buttons, b);
      let shown = 0;
      document.querySelectorAll('.paper').forEach(p => {
        p.hidden = Boolean(b.dataset.section) && !p.dataset.s.split(' ').includes(b.dataset.section);
        shown += !p.hidden;
      });
      document.querySelectorAll('.day').forEach(d => { d.hidden = !d.querySelector('.paper:not([hidden])'); });
      if (none) none.hidden = shown > 0;
    }));
  }

  // The page of all papers is drawn from list.json, 50 rows at a time.
  function all(list) {
    const PAGE = 50;
    const search = document.getElementById('q'), count = document.getElementById('count'), more = document.getElementById('more');
    const sections = [...document.querySelectorAll('[data-section]')], states = [...document.querySelectorAll('[data-state]')];
    const names = JSON.parse(list.dataset.names);
    let papers = [], found = [], drawn = 0, section = '', state = '';

    function row(p) {
      const x = el('article', 'paper');
      const meta = el('p', 'meta');
      p.s.forEach(s => { const m = el('span', 'sec ' + s); m.append(both(...names.sections[s])); meta.append(m, ' · '); });
      meta.append([p.j, p.a, p.d].filter(Boolean).join(' · '));
      const h = el('h3'), a = el('a');
      a.href = p.u;
      if (p.z) a.append(both(p.t, p.z)); else a.textContent = p.t;
      h.append(a);
      const badges = el('p', 'badges');
      const badge = (key, bad) => { const b = el('span', bad ? 'badge bad' : 'badge'); b.append(both(...names.badges[key])); badges.append(b); };
      if (p.f.includes('retracted')) badge('retracted', true);
      const b = el('span', 'badge');
      b.append(both(...names.states[p.k]), p.n === undefined ? '' : ` ${p.n}/8`);
      badges.append(b);
      if (p.f.includes('preprint')) badge('preprint');
      x.append(meta, h, badges);
      if (p.r) x.append(el('p', 'soft', p.r));
      return x;
    }
    function draw() {
      found.slice(drawn, drawn + PAGE).forEach(p => list.append(row(p)));
      drawn = Math.min(drawn + PAGE, found.length);
      more.hidden = drawn >= found.length;
      count.replaceChildren(both(`${found.length} papers, ${drawn} shown`, `共 ${found.length} 篇，已显示 ${drawn} 篇`));
    }
    function filter() {
      const words = search.value.toLowerCase().split(/\s+/).filter(Boolean);
      found = papers.filter(p => (!section || p.s.includes(section)) && (!state || p.k === state) &&
        words.every(w => p.text.includes(w)));
      list.replaceChildren();
      drawn = 0;
      draw();
    }
    sections.forEach(b => b.addEventListener('click', () => { section = b.dataset.section; press(sections, b); filter(); }));
    states.forEach(b => b.addEventListener('click', () => { state = b.dataset.state; press(states, b); filter(); }));
    search.addEventListener('input', filter);
    more.addEventListener('click', () => { const first = drawn; draw(); const next = list.children[first]; if (next) next.querySelector('a').focus(); });
    search.value = new URLSearchParams(location.search).get('q') || '';
    fetch(list.dataset.src).then(r => { if (!r.ok) throw new Error(r.status); return r.json(); }).then(data => {
      papers = data;
      papers.forEach(p => { p.text = [p.t, p.z, p.j, p.a].join(' ').toLowerCase(); });
      filter();
    }).catch(() => count.replaceChildren(both('The list could not be loaded. Please reload the page.', '列表没有加载成功，请刷新页面。')));
  }

  document.addEventListener('DOMContentLoaded', () => {
    setLang(root.dataset.lang);
    document.querySelectorAll('[data-lang-button]').forEach(b => b.addEventListener('click', () => {
      const next = zh() ? 'en' : 'zh';
      try { localStorage.setItem('lang', next); } catch (e) { /* the choice lasts for this page only */ }
      setLang(next);
    }));
    const updated = document.querySelector('[data-updated]');
    const days = updated ? Math.floor((Date.now() - Date.parse(updated.dataset.updated)) / 864e5) : 0;
    if (days >= 2) {
      const note = el('p', 'notice');
      note.append(both(`This site has not been updated for ${days} days.`, `本站已有 ${days} 天没有更新。`));
      document.querySelector('main .wrap').prepend(note);
    }
    const list = document.getElementById('list');
    if (list) all(list); else home();
  });
})();
