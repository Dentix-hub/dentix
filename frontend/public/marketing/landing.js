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
    const cards = document.querySelectorAll('.story-stage, .channels-banner, .closing-card');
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

  function initHeroChapters() {
    if (reducedMotion) return;
    const reel = document.querySelector('.hero-reel');
    if (!reel || typeof reel.getAnimations !== 'function') return;

    const chapters = reel.querySelectorAll('.reel-chapter[data-chapter]');
    for (const chapter of chapters) {
      chapter.addEventListener('click', () => {
        const idx = Number(chapter.getAttribute('data-chapter'));
        if (!Number.isFinite(idx)) return;
        const targetMs = idx * 4000 + 800;
        for (const anim of reel.getAnimations({ subtree: true })) {
          anim.currentTime = targetMs;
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
    const story = document.querySelector('[data-story]');
    const desktopMql = window.matchMedia('(min-width: 961px)');

    let activeStep = 0;
    let jumpLockUntil = 0;
    const steps = story ? story.querySelectorAll('.story-step[data-step]') : [];
    const frames = story ? story.querySelectorAll('.story-frame[data-frame]') : [];
    const dots = story ? story.querySelectorAll('.story-dot[data-story-jump]') : [];

    function setStoryStep(nextIndex) {
      activeStep = clamp(nextIndex, 0, Math.max(0, steps.length - 1));
      if (!story) return;
      story.dataset.activeStep = String(activeStep);
      story.style.setProperty('--story-p', ((activeStep + 1) / steps.length).toFixed(2));
      for (let i = 0; i < steps.length; i++) {
        steps[i].classList.toggle('is-active', i === activeStep);
      }
      for (let i = 0; i < frames.length; i++) {
        frames[i].classList.toggle('is-active', i === activeStep);
        frames[i].classList.toggle('is-past', i < activeStep);
      }
      for (let i = 0; i < dots.length; i++) {
        const current = i === activeStep;
        dots[i].classList.toggle('is-active', current);
        dots[i].setAttribute('aria-pressed', current ? 'true' : 'false');
      }
    }

    if (!reducedMotion) {
      if (hero) hero.classList.add('is-scroll-enhanced');
      if (compareStage) compareStage.classList.add('is-scroll-enhanced');
      if (studioSection) studioSection.classList.add('is-scroll-enhanced');
      if (showcaseFrame) showcaseFrame.classList.add('is-scroll-enhanced');
      if (closingCard) closingCard.classList.add('is-scroll-enhanced');
    }

    function syncStoryMode() {
      if (!story) return;
      const isDesktop = desktopMql.matches;
      const enhanced = isDesktop && !reducedMotion;
      const deck = !isDesktop && !reducedMotion;
      story.classList.toggle('is-enhanced', enhanced);
      story.classList.toggle('is-deck', deck);
      if (enhanced) {
        setStoryStep(activeStep);
        for (const step of steps) step.style.removeProperty('--card-depth');
      }
    }

    if (story && steps.length) {
      syncStoryMode();
      for (let i = 0; i < dots.length; i++) {
        dots[i].addEventListener('click', () => {
          const target = Number(dots[i].getAttribute('data-story-jump'));
          if (!Number.isFinite(target)) return;
          jumpLockUntil = performance.now() + 650;
          setStoryStep(target);
          steps[target]?.scrollIntoView({ behavior: 'smooth', block: 'center' });
        });
      }
      for (let i = 0; i < steps.length; i++) {
        steps[i].addEventListener('click', (e) => {
          if (!story.classList.contains('is-enhanced')) return;
          if (e.target.closest('a')) return;
          jumpLockUntil = performance.now() + 650;
          setStoryStep(i);
          steps[i].scrollIntoView({ behavior: 'smooth', block: 'center' });
        });
      }
    }

    let raf = 0;

    function updateScroll() {
      raf = 0;
      const vh = window.innerHeight || 900;
      document.body.classList.toggle('is-scrolled', window.scrollY > 340);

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

      if (story && steps.length) {
        if (story.classList.contains('is-enhanced')) {
          if (performance.now() >= jumpLockUntil) {
            let next = 0;
            for (let i = 0; i < steps.length; i++) {
              if (steps[i].getBoundingClientRect().top <= vh * 0.58) next = i;
            }
            if (next !== activeStep) setStoryStep(next);
          }
          const sRect = story.getBoundingClientRect();
          const span = Math.max(1, sRect.height - vh * 0.5);
          const rawP = clamp(-sRect.top / span, 0, 1);
          const tiltX = clamp((0.5 - rawP) * 7, -4, 4);
          const tiltY = clamp((isRtl ? -1 : 1) * (0.5 - rawP) * 4, -3, 3);
          story.style.setProperty('--story-tilt', `${tiltX.toFixed(2)}deg`);
          story.style.setProperty('--story-tilt-y', `${tiltY.toFixed(2)}deg`);
        } else if (story.classList.contains('is-deck')) {
          for (let i = 0; i < steps.length - 1; i++) {
            const nextTop = steps[i + 1].getBoundingClientRect().top;
            const stickyTop = 70 + i * 14;
            const depth = clamp((vh * 0.88 - nextTop) / Math.max(120, vh * 0.88 - (stickyTop + 28)), 0, 1);
            steps[i].style.setProperty('--card-depth', depth.toFixed(3));
          }
          steps[steps.length - 1].style.setProperty('--card-depth', '0');
        }
      }
    }

    function scheduleUpdate() {
      if (!raf) raf = window.requestAnimationFrame(updateScroll);
    }

    if (typeof desktopMql.addEventListener === 'function') {
      desktopMql.addEventListener('change', () => {
        syncStoryMode();
        scheduleUpdate();
      });
    }

    window.addEventListener('scroll', scheduleUpdate, { passive: true });
    window.addEventListener('resize', scheduleUpdate, { passive: true });
    updateScroll();
  }

  initCompareSlider();
  initSlidingTabs();
  initSpotlight();
  initHeroDepth();
  initHeroChapters();
  initScrollChoreography();
})();
