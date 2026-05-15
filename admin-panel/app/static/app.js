// Nexus Admin — минимальный vanilla JS.
// Никаких фреймворков, никаких external CDN — CSP не пропустит.

(function () {
  'use strict';

  // ── Тема: сохраняется в localStorage ───────────────────────────
  const KEY = 'nexus_admin_theme';
  function applyTheme(t) {
    if (t === 'dark' || t === 'light') {
      document.documentElement.dataset.theme = t;
    } else {
      delete document.documentElement.dataset.theme;
    }
  }
  applyTheme(localStorage.getItem(KEY));

  document.addEventListener('click', function (e) {
    const btn = e.target.closest('[data-theme-toggle]');
    if (!btn) return;
    const cur = document.documentElement.dataset.theme;
    const next = cur === 'dark' ? 'light' : 'dark';
    localStorage.setItem(KEY, next);
    applyTheme(next);
  });

  document.addEventListener('click', function (e) {
    const btn = e.target.closest('[data-password-toggle]');
    if (!btn) return;
    const field = btn.closest('.password-field');
    const input = field && field.querySelector('input[type="password"], input[type="text"]');
    if (!input) return;
    const show = input.type === 'password';
    input.type = show ? 'text' : 'password';
    btn.textContent = show ? 'Скрыть' : 'Показать';
  });

  document.addEventListener('click', function (e) {
    const btn = e.target.closest('[data-copy-target]');
    if (!btn) return;
    const id = btn.getAttribute('data-copy-target');
    const source = document.querySelector('[data-copy-source="' + id + '"]');
    if (!source) return;
    const text = source.textContent.trim();
    navigator.clipboard.writeText(text).then(function () {
      const old = btn.textContent;
      btn.textContent = 'Скопировано';
      setTimeout(function () { btn.textContent = old; }, 1400);
    }).catch(function () {
      const range = document.createRange();
      range.selectNodeContents(source);
      const sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
    });
  });

  // ── Поиск с debounce ───────────────────────────────────────────
  document.querySelectorAll('form[data-debounce-submit]').forEach(function (form) {
    const input = form.querySelector('input[type="search"]');
    if (!input) return;
    let t = null;
    input.addEventListener('input', function () {
      if (t) clearTimeout(t);
      t = setTimeout(function () { form.submit(); }, 400);
    });
  });

  // ── Подтверждение мутирующих форм ──────────────────────────────
  // Заменяем нативный confirm() на нашу подсказку, потому что
  // некоторые расширения брауазера блокируют window.confirm.
  document.addEventListener('submit', function (e) {
    const form = e.target;
    const msg = form.dataset.confirm;
    if (!msg) return;
    if (!window.confirm(msg)) {
      e.preventDefault();
      e.stopImmediatePropagation();
    }
  }, true);
})();
