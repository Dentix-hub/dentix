(() => {
  'use strict';

  const docEl = document.documentElement;
  docEl.classList.add('has-js');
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
        stage.style.setProperty('--compare-p', '1');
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
      stage.style.setProperty('--compare-p', '1');
      try {
        stage.setPointerCapture(e.pointerId);
      } catch {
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
      } catch {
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
    const cards = document.querySelectorAll('.channels-banner, .closing-card');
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

  // Each screenshot uses its own physical coordinates, including the Arabic UI.
  function initScreenTour() {
    const tour = document.getElementById('tour');
    if (!tour) return;
    const tabs = tour.querySelectorAll('[data-screen]');
    const back = tour.querySelector('.tour-back');
    const title = tour.querySelector('strong');
    const note = tour.querySelector('p');
    const intro = [title.textContent, note.textContent];
    let frame;
    let selected;

    function focusPoint(point) {
      selected = point;
      frame.classList.toggle('zoomed', Boolean(point));
      back.hidden = !point;
      title.textContent = point ? point.getAttribute('aria-label') : intro[0];
      note.textContent = point ? point.dataset.note : intro[1];
      frame.querySelectorAll('.tour-point').forEach((pin) => {
        pin.setAttribute('aria-pressed', String(pin === point));
      });
      // Keep the selected detail centred unless doing so would expose an edge.
      const image = frame.querySelector('img');
      const offset = n => clamp(50 - 3 * n, -200, 0);
      image.style.transform = point
        ? `translate(${offset(point.dataset.x)}%, ${offset(point.dataset.y)}%) scale(3)`
        : '';
    }

    function selectScreen(active) {
      tabs.forEach((tab) => {
        const panel = document.getElementById(tab.getAttribute('aria-controls'));
        panel.hidden = tab !== active;
        tab.setAttribute('aria-pressed', String(tab === active));
        if (!panel.hidden) frame = panel;
      });
      focusPoint(null);
    }

    tour.querySelectorAll('.tour-point').forEach((pin) => {
      pin.style.left = pin.dataset.x + '%';
      pin.style.top = pin.dataset.y + '%';
      pin.addEventListener('click', () => focusPoint(selected === pin ? null : pin));
    });
    tabs.forEach((tab) => tab.addEventListener('click', () => selectScreen(tab)));
    function restore() {
      const last = selected;
      focusPoint(null);
      if (last) last.focus({ preventScroll: true });
    }
    back.addEventListener('click', restore);
    tour.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && selected) restore();
    });
    selectScreen(tabs[0]);
    document.querySelector('.hero-reel-wrap').hidden = true;
    document.getElementById('explore-screens').href = '#tour';
    tour.hidden = false;
  }

  function initWorkflowJumps() {
    const links = document.querySelectorAll('a[data-jump-view]');
    if (!links.length) return;

    for (const link of links) {
      link.addEventListener('click', (e) => {
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
        const viewId = link.getAttribute('data-jump-view');
        const radio = viewId ? document.getElementById(`view-${viewId}`) : null;
        const target = document.getElementById('features');
        if (radio) {
          radio.checked = true;
          radio.dispatchEvent(new Event('change', { bubbles: true }));
        }
        if (target) {
          e.preventDefault();
          target.scrollIntoView({ behavior: reducedMotion ? 'auto' : 'smooth', block: 'start' });
        }
      });
    }
  }

  function initScrollChoreography() {
    const hero = document.querySelector('.hero-section');
    const compareStage = document.querySelector('.compare-stage');
    const studioSection = document.querySelector('.section-studio');
    const showcaseFrame = document.querySelector('.showcase-frame');
    const closingCard = document.querySelector('.closing-card');
    const footer = document.querySelector('.site-footer');
    if (footer && 'IntersectionObserver' in window) {
      new IntersectionObserver((entries) => {
        document.body.classList.toggle('is-footer-visible', entries[0].isIntersecting);
      }, { rootMargin: '0px 0px -96px 0px' }).observe(footer);
    }
    const dock = document.querySelector('[data-chapter-dock]');
    const dockLinks = dock ? dock.querySelectorAll('.chapter-link[data-chapter-target]') : [];
    const chapters = [];
    for (const link of dockLinks) {
      const id = link.getAttribute('data-chapter-target');
      const sec = id ? document.getElementById(id) : null;
      if (sec) chapters.push({ id, sec, link });
    }
    let activeChapter = '';

    if (!reducedMotion) {
      if (hero) hero.classList.add('is-scroll-enhanced');
      if (compareStage) compareStage.classList.add('is-scroll-enhanced');
      if (studioSection) studioSection.classList.add('is-scroll-enhanced');
      if (showcaseFrame) showcaseFrame.classList.add('is-scroll-enhanced');
      if (closingCard) closingCard.classList.add('is-scroll-enhanced');
    }

    function syncChapterDock(vh) {
      if (!chapters.length) return;
      let current = chapters[0].id;
      const nearBottom = window.scrollY + vh >= docEl.scrollHeight - 40;
      if (nearBottom) {
        current = chapters[chapters.length - 1].id;
      } else {
        for (const item of chapters) {
          if (item.sec.getBoundingClientRect().top <= vh * 0.42) current = item.id;
        }
      }
      if (current === activeChapter) return;
      activeChapter = current;
      for (const item of chapters) {
        const on = item.id === current;
        item.link.classList.toggle('is-active', on);
        if (on) {
          item.link.setAttribute('aria-current', 'location');
          if (dock && dock.scrollWidth > dock.clientWidth + 4) {
            const dRect = dock.getBoundingClientRect();
            const lRect = item.link.getBoundingClientRect();
            const delta = (lRect.left + lRect.width / 2) - (dRect.left + dRect.width / 2);
            dock.scrollBy({ left: delta, behavior: reducedMotion ? 'auto' : 'smooth' });
          }
        } else {
          item.link.removeAttribute('aria-current');
        }
      }
    }

    let raf = 0;

    function updateScroll() {
      raf = 0;
      const vh = window.innerHeight || 900;
      document.body.classList.toggle('is-scrolled', window.scrollY > 340);
      const pastHero = hero ? hero.getBoundingClientRect().bottom <= 68 : window.scrollY > 520;
      document.body.classList.toggle('is-past-hero', pastHero);
      syncChapterDock(vh);

      if (reducedMotion) return;

      if (hero) {
        const heroP = clamp(window.scrollY / 320, 0, 1);
        hero.style.setProperty('--hero-p', heroP.toFixed(3));
      }

      if (compareStage) {
        const forceFlat =
          compareStage.classList.contains('is-dragging') ||
          compareStage.classList.contains('has-interacted');
        const cTop = compareStage.getBoundingClientRect().top;
        const cP = forceFlat ? 1 : clamp((vh * 1.02 - cTop) / (vh * 0.46), 0, 1);
        compareStage.style.setProperty('--compare-p', cP.toFixed(3));
      }

      if (studioSection) {
        const stTop = studioSection.getBoundingClientRect().top;
        const curP = clamp((vh * 0.98 - stTop) / (vh * 0.43), 0, 1);
        studioSection.style.setProperty('--curtain-p', curP.toFixed(3));
      }

      if (showcaseFrame) {
        const sTop = showcaseFrame.getBoundingClientRect().top;
        const sP = clamp((vh * 0.98 - sTop) / (vh * 0.34), 0, 1);
        showcaseFrame.style.setProperty('--studio-p', sP.toFixed(3));
      }

      if (closingCard) {
        const lTop = closingCard.getBoundingClientRect().top;
        const lP = clamp((vh * 0.98 - lTop) / (vh * 0.34), 0, 1);
        closingCard.style.setProperty('--closing-p', lP.toFixed(3));
      }
    }

    function scheduleUpdate() {
      if (!raf) raf = window.requestAnimationFrame(updateScroll);
    }

    window.addEventListener('scroll', scheduleUpdate, { passive: true });
    window.addEventListener('resize', scheduleUpdate, { passive: true });
    updateScroll();
  }

  document.querySelectorAll('.nav-drawer a').forEach((link) => {
    link.addEventListener('click', () => { link.closest('details').open = false; });
  });
  function initPlanPicker() {
    const picker = document.querySelector('.plan-picker');
    if (!picker) return;
    const cards = [...document.querySelectorAll('.pricing-card')];
    const seats = picker.querySelector('#team-size');
    const usage = picker.querySelector('#ai-usage');
    function matchPlan() {
      const plan = cards.find(({ dataset: d }) =>
        Number(d.maxUsers) >= seats.value && Number(d.aiDailyLimit) >= usage.value);
      picker.querySelector('output').textContent = plan
        ? plan.querySelector('.pricing-name').textContent + ' · ' + plan.querySelector('.pricing-amount').textContent
        : '';
      picker.querySelector('a').hidden = Boolean(plan);
      picker.querySelector('span').hidden = !plan;
      cards.forEach((card) => card.classList.toggle('is-match', card === plan));
    }
    picker.addEventListener('change', matchPlan);
    matchPlan();
    picker.hidden = false;
  }

  initPlanPicker();
  initScreenTour();
  initCompareSlider();
  initSlidingTabs();
  initSpotlight();
  initWorkflowJumps();
  initScrollChoreography();
})();
