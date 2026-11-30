/* TROPOS v3.2.10 Slides 交互脚本：全屏适配、键盘翻页、缩略总览、提词器抽屉 */
(function () {
  const slides = Array.from(document.querySelectorAll('.slide'));
  const hudNum = document.getElementById('hudNum');
  const notesDrawer = document.getElementById('notesDrawer');
  const notesTitle = document.getElementById('notesTitle');
  const notesBody = document.getElementById('notesBody');
  const ov = document.getElementById('overviewOverlay');
  let cur = 0;

  function fitActive() {
    if (!document.body.classList.contains('present-mode')) {
      slides.forEach((s) => (s.style.transform = ''));
      return;
    }
    const scale = Math.min(window.innerWidth / 1920, window.innerHeight / 1080);
    const active = slides[cur];
    if (active) active.style.transform = `scale(${scale})`;
  }

  function show(idx) {
    cur = Math.max(0, Math.min(slides.length - 1, idx));
    slides.forEach((s, i) => s.classList.toggle('active-slide', i === cur));
    if (hudNum) {
      const code = slides[cur].dataset.code || String(cur + 1);
      hudNum.textContent = `${code} (${cur + 1}/${slides.length})`;
    }
    if (notesTitle && notesBody) {
      notesTitle.textContent = `${slides[cur].dataset.code || ''} · ${slides[cur].dataset.title || ''}`;
      notesBody.textContent = slides[cur].dataset.notes || '本页无额外提词。';
    }
    fitActive();
  }

  window.troposGo = show;

  document.getElementById('btnPresent')?.addEventListener('click', () => {
    document.body.classList.toggle('present-mode');
    show(cur);
  });
  document.getElementById('btnPrev')?.addEventListener('click', () => show(cur - 1));
  document.getElementById('btnNext')?.addEventListener('click', () => show(cur + 1));
  document.getElementById('btnNotes')?.addEventListener('click', () => notesDrawer?.classList.toggle('open'));
  document.getElementById('btnGrid')?.addEventListener('click', () => ov?.classList.toggle('open'));

  // Build overview cards
  if (ov) {
    ov.innerHTML = slides.map((s, i) => `
      <div class="ov-card" data-idx="${i}">
        <div class="ov-num">${s.dataset.code || i + 1}</div>
        <div class="ov-title">${s.dataset.title || ''}</div>
      </div>
    `).join('');
    ov.addEventListener('click', (e) => {
      const card = e.target.closest('.ov-card');
      if (card) {
        ov.classList.remove('open');
        if (!document.body.classList.contains('present-mode')) document.body.classList.add('present-mode');
        show(Number(card.dataset.idx));
      } else if (e.target === ov) {
        ov.classList.remove('open');
      }
    });
  }

  // Click appendix top pills
  document.addEventListener('click', (e) => {
    const pill = e.target.closest('[data-jump]');
    if (!pill) return;
    const targetCode = pill.dataset.jump;
    const idx = slides.findIndex((s) => s.dataset.code === targetCode);
    if (idx >= 0) {
      if (document.body.classList.contains('present-mode')) show(idx);
      else slides[idx].scrollIntoView({ behavior: 'smooth' });
    }
  });

  window.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowRight' || e.key === 'PageDown' || (e.key === ' ' && document.body.classList.contains('present-mode'))) {
      e.preventDefault(); show(cur + 1);
    } else if (e.key === 'ArrowLeft' || e.key === 'PageUp') {
      e.preventDefault(); show(cur - 1);
    } else if (e.key.toLowerCase() === 'n') {
      notesDrawer?.classList.toggle('open');
    } else if (e.key.toLowerCase() === 'g') {
      ov?.classList.toggle('open');
    } else if (e.key.toLowerCase() === 'f') {
      document.body.classList.toggle('present-mode');
      show(cur);
    } else if (e.key === 'Escape') {
      ov?.classList.remove('open');
      notesDrawer?.classList.remove('open');
    }
  });

  window.addEventListener('resize', fitActive);
  show(0);
})();
