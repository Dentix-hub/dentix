(() => {
  'use strict';

  const docEl = document.documentElement;
  const isRtl = docEl.dir === 'rtl';
  const isAr = (docEl.lang || '').toLowerCase().startsWith('ar');
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const finePointer = window.matchMedia('(hover: hover) and (pointer: fine)').matches;

  function clamp(value, min, max) {
    return Math.min(max, Math.max(min, value));
  }

  function initCompareSlider() {
    const stage = document.querySelector('[data-compare-slider]');
    if (!stage) return;

    const handle = stage.querySelector('.compare-handle[role="slider"]');
    if (!handle) return;

    let split = 50;
    let dragging = false;
    let pendingRaf = 0;
    let queuedPct = 50;

    function setSplit(pct, interacted) {
      split = clamp(pct, 10, 90);
      const rounded = Math.round(split);
      stage.style.setProperty('--split', `${split.toFixed(2)}%`);
      handle.setAttribute('aria-valuenow', String(rounded));
      handle.setAttribute(
        'aria-valuetext',
        isAr ? `عرض ${rounded}% قبل Dentix` : `${rounded}% Before Dentix`
      );
      if (interacted && !stage.classList.contains('has-interacted')) {
        stage.classList.add('has-interacted');
      }
    }

    function pctFromClientX(clientX) {
      const rect = stage.getBoundingClientRect();
      if (rect.width <= 0) return split;
      const offset = isRtl ? rect.right - clientX : clientX - rect.left;
      return (offset / rect.width) * 100;
    }

    function flushDrag() {
      pendingRaf = 0;
      setSplit(queuedPct, true);
    }

    stage.addEventListener('pointerdown', (e) => {
      if (e.pointerType === 'mouse' && e.button !== 0) return;
      dragging = true;
      stage.classList.add('is-dragging');
      try {
        stage.setPointerCapture(e.pointerId);
      } catch (_) {
        /* ignore synthetic events without active pointer */
      }
      if (e.target !== handle) handle.focus({ preventScroll: true });
      setSplit(pctFromClientX(e.clientX), true);
    });

    stage.addEventListener('pointermove', (e) => {
      if (!dragging) return;
      queuedPct = pctFromClientX(e.clientX);
      if (!pendingRaf) pendingRaf = window.requestAnimationFrame(flushDrag);
    });

    function stopDrag(e) {
      if (!dragging) return;
      dragging = false;
      stage.classList.remove('is-dragging');
      if (pendingRaf) {
        window.cancelAnimationFrame(pendingRaf);
        pendingRaf = 0;
        setSplit(queuedPct, true);
      }
      try {
        if (stage.hasPointerCapture(e.pointerId)) {
          stage.releasePointerCapture(e.pointerId);
        }
      } catch (_) {
        /* ignore */
      }
    }

    stage.addEventListener('pointerup', stopDrag);
    stage.addEventListener('pointercancel', stopDrag);

    handle.addEventListener('keydown', (e) => {
      const step = e.shiftKey ? 15 : 5;
      let next = null;
      if (e.key === 'ArrowLeft') {
        next = isRtl ? split + step : split - step;
      } else if (e.key === 'ArrowRight') {
        next = isRtl ? split - step : split + step;
      } else if (e.key === 'Home') {
        next = 10;
      } else if (e.key === 'End') {
        next = 90;
      }
      if (next === null) return;
      e.preventDefault();
      setSplit(next, true);
    });

    stage.classList.add('is-enhanced');
    setSplit(50, false);
  }

  function initSlidingTabs() {
    const workspace = document.getElementById('product-tour');
    if (!workspace) return;

    const bar = workspace.querySelector('.tab-bar');
    const indicator = bar && bar.querySelector('.tab-indicator');
    const radios = workspace.querySelectorAll('input[name="workspace"]');
    if (!bar || !indicator || !radios.length) return;

    let lastSwitch = 0;
    let rapidTimer = 0;

    function positionIndicator() {
      let activeRadio = null;
      for (const radio of radios) {
        if (radio.checked) {
          activeRadio = radio;
          break;
        }
      }
      if (!activeRadio) return;

      const label = bar.querySelector(`label[for="${activeRadio.id}"]`);
      if (!label) return;

      const barRect = bar.getBoundingClientRect();
      const labelRect = label.getBoundingClientRect();
      const x = labelRect.left - barRect.left - bar.clientLeft;
      const y = labelRect.top - barRect.top - bar.clientTop;

      bar.style.setProperty('--pill-x', `${x.toFixed(1)}px`);
      bar.style.setProperty('--pill-y', `${y.toFixed(1)}px`);
      bar.style.setProperty('--pill-w', `${labelRect.width.toFixed(1)}px`);
      bar.style.setProperty('--pill-h', `${labelRect.height.toFixed(1)}px`);
    }

    positionIndicator();
    window.requestAnimationFrame(() => {
      positionIndicator();
      bar.classList.add('has-sliding-pill');
    });

    for (const radio of radios) {
      radio.addEventListener('change', () => {
        const now = performance.now();
        if (lastSwitch && now - lastSwitch < 180) {
          workspace.classList.add('is-rapid');
          window.clearTimeout(rapidTimer);
          rapidTimer = window.setTimeout(() => {
            workspace.classList.remove('is-rapid');
          }, 200);
        }
        lastSwitch = now;
        positionIndicator();
      });
    }

    if (typeof ResizeObserver === 'function') {
      const observer = new ResizeObserver(() => positionIndicator());
      observer.observe(bar);
    } else {
      window.addEventListener('resize', positionIndicator, { passive: true });
    }

    if (document.fonts && document.fonts.ready) {
      document.fonts.ready.then(() => positionIndicator()).catch(() => {});
    }
  }

  function initSpotlight() {
    if (!finePointer || reducedMotion) return;
    const cards = document.querySelectorAll('.bento-card, .ops-item, .channel-card, .compare-card');
    for (const card of cards) {
      card.classList.add('has-spotlight');
      let raf = 0;
      let lastX = 0;
      let lastY = 0;

      card.addEventListener('pointermove', (e) => {
        lastX = e.clientX;
        lastY = e.clientY;
        if (raf) return;
        raf = window.requestAnimationFrame(() => {
          raf = 0;
          const rect = card.getBoundingClientRect();
          card.style.setProperty('--spot-x', `${(lastX - rect.left).toFixed(1)}px`);
          card.style.setProperty('--spot-y', `${(lastY - rect.top).toFixed(1)}px`);
        });
      });
    }
  }

  function initHeroDepth() {
    if (!finePointer || reducedMotion) return;
    const hero = document.querySelector('.hero-section');
    const wrap = hero && hero.querySelector('.hero-reel-wrap');
    if (!hero || !wrap) return;

    let raf = 0;
    let clientX = 0;
    let clientY = 0;

    function updateTilt() {
      raf = 0;
      if (window.innerWidth <= 960) {
        wrap.style.setProperty('--tilt-x', '0deg');
        wrap.style.setProperty('--tilt-y', '0deg');
        return;
      }
      const rect = hero.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return;
      const nx = clamp(((clientX - rect.left) / rect.width) * 2 - 1, -1, 1);
      const ny = clamp(((clientY - rect.top) / rect.height) * 2 - 1, -1, 1);
      wrap.style.setProperty('--tilt-x', `${(-ny * 1.4).toFixed(2)}deg`);
      wrap.style.setProperty('--tilt-y', `${(nx * 1.8).toFixed(2)}deg`);
    }

    hero.addEventListener('pointermove', (e) => {
      if (e.pointerType !== 'mouse') return;
      clientX = e.clientX;
      clientY = e.clientY;
      if (!raf) raf = window.requestAnimationFrame(updateTilt);
    });

    hero.addEventListener('pointerleave', () => {
      if (raf) {
        window.cancelAnimationFrame(raf);
        raf = 0;
      }
      wrap.style.setProperty('--tilt-x', '0deg');
      wrap.style.setProperty('--tilt-y', '0deg');
    });
  }

  initCompareSlider();
  initSlidingTabs();
  initSpotlight();
  initHeroDepth();
})();
