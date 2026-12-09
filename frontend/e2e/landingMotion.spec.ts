import { test, expect } from '@playwright/test';

const VIEWS = ['chart', 'appointments', 'patients', 'dashboard', 'finance'] as const;

for (const language of ['ar', 'en']) {
  test(`hero slideshow cycles real screens and supports accessible pause/resume (${language})`, async ({ page }) => {
    await page.goto(`/${language}/index.html`);
    const reel = page.locator('.hero-reel');
    await expect(reel).toBeVisible();

    for (const [milliseconds, activeIndex] of [[2000, 1], [6000, 2], [10000, 3], [14000, 4]] as const) {
      await reel.evaluate((el, ms) => {
        for (const anim of el.getAnimations({ subtree: true })) {
          anim.pause();
          anim.currentTime = ms;
        }
      }, milliseconds);
      await expect(page.locator(`.reel-slide-${activeIndex}`)).toHaveCSS('opacity', '1');
      for (let higher = activeIndex + 1; higher <= 4; higher++) {
        await expect(page.locator(`.reel-slide-${higher}`)).toHaveCSS('opacity', '0');
      }
    }

    await page.reload();
    const pauseToggle = page.locator('.reel-toggle');
    await expect(pauseToggle).toBeVisible();
    await pauseToggle.click();
    await expect(page.locator('#reel-pause')).toBeChecked();
    for (const idx of [2, 3, 4]) {
      await expect(page.locator(`.reel-slide-${idx}`)).toHaveCSS('animation-play-state', 'paused');
    }
    await page.locator('#reel-pause').press('Space');
    await page.mouse.move(0, 0);
    await expect(page.locator('#reel-pause')).not.toBeChecked();
    await expect(page.locator('.reel-slide-2')).toHaveCSS('animation-play-state', 'running');
  });

  test(`workspace selection by keyboard opens the correct full-size view (${language})`, async ({ page, javaScriptEnabled }) => {
    const scripts: string[] = [];
    page.on('request', request => {
      if (request.resourceType() === 'script') scripts.push(new URL(request.url()).pathname);
    });
    await page.goto(`/${language}/index.html`);
    const forward = language === 'ar' ? 'ArrowLeft' : 'ArrowRight';
    await page.locator('#view-chart').focus();
    for (const [index, view] of VIEWS.entries()) {
      if (index > 0) await page.keyboard.press(forward);
      await expect(page.locator(`#view-${view}`)).toBeChecked();
      await expect(page.locator('.screen:visible')).toHaveCount(1);
      const preview = page.locator(`#screen-${view} .inspection`);
      await expect(preview).toBeVisible();
      await expect(preview).toHaveAttribute('aria-label', /.+/);
      await preview.press('Enter');
      const viewer = page.locator(`#zoom-${view}`);
      await expect(viewer).toBeVisible();
      await expect(viewer.locator('img')).toHaveAttribute('src', `/marketing/screens/${view}-${language}.webp`);
      await viewer.getByRole('checkbox').check();
      await expect(viewer.locator('img')).toHaveCSS('width', '1440px');
      await page.keyboard.press('Escape');
      await expect(viewer).toBeHidden();
      await page.locator(`#view-${view}`).focus();
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth)).toBe(false);
    expect(scripts).toEqual(javaScriptEnabled ? ['/marketing/landing.js'] : []);
  });

  test(`before/after comparison slider supports drag, keyboard arrows, and static fallback (${language})`, async ({ page, javaScriptEnabled }) => {
    await page.goto(`/${language}/index.html`);
    const stage = page.locator('[data-compare-slider]');
    const handle = stage.locator('.compare-handle[role="slider"]');
    await stage.scrollIntoViewIfNeeded();
    await expect(stage).toBeVisible();
    await expect(handle).toBeVisible();
    await expect(handle).toHaveAttribute('aria-valuenow', '50');
    await expect(stage.locator('.compare-layer-after')).toBeVisible();
    await expect(stage.locator('.compare-layer-before')).toBeVisible();

    if (javaScriptEnabled) {
      await expect(stage).toHaveClass(/is-enhanced/);
      await handle.focus();
      await page.keyboard.press('ArrowLeft');
      const expectedAfterLeft = language === 'ar' ? '55' : '45';
      await expect(handle).toHaveAttribute('aria-valuenow', expectedAfterLeft);
      await page.keyboard.press('ArrowRight');
      await expect(handle).toHaveAttribute('aria-valuenow', '50');

      const box = await stage.boundingBox();
      expect(box).not.toBeNull();
      const startX = box!.x + box!.width * 0.5;
      const targetX = language === 'ar' ? box!.x + box!.width * 0.25 : box!.x + box!.width * 0.75;
      const midY = box!.y + box!.height * 0.5;
      await page.mouse.move(startX, midY);
      await page.mouse.down();
      await page.mouse.move(targetX, midY);
      await page.mouse.up();

      const updatedVal = Number(await handle.getAttribute('aria-valuenow'));
      expect(updatedVal).toBeGreaterThanOrEqual(70);
      expect(updatedVal).toBeLessThanOrEqual(80);
      await expect(stage).toHaveClass(/has-interacted/);
    } else {
      await expect(stage.locator('.compare-hint')).toHaveCSS('opacity', '0');
    }

    expect(await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth)).toBe(false);
  });

  test(`product tour sliding pill tracks active tab with JS and falls back cleanly without JS (${language})`, async ({ page, javaScriptEnabled }) => {
    await page.goto(`/${language}/index.html`);
    const bar = page.locator('#product-tour .tab-bar');
    await bar.scrollIntoViewIfNeeded();

    if (javaScriptEnabled) {
      await expect(bar).toHaveClass(/has-sliding-pill/);
      await page.locator('label[for="view-finance"]').click();
      await expect(page.locator('#view-finance')).toBeChecked();
      await expect(page.locator('#screen-finance')).toBeVisible();

      await page.waitForTimeout(320);
      const aligned = await page.evaluate(() => {
        const indicator = document.querySelector('#product-tour .tab-indicator')!.getBoundingClientRect();
        const activeLabel = document.querySelector('#product-tour label[for="view-finance"]')!.getBoundingClientRect();
        return Math.abs(indicator.left - activeLabel.left) <= 2
          && Math.abs(indicator.top - activeLabel.top) <= 2
          && Math.abs(indicator.width - activeLabel.width) <= 2;
      });
      expect(aligned).toBe(true);
    } else {
      await page.locator('label[for="view-finance"]').click();
      await expect(page.locator('#view-finance')).toBeChecked();
      await expect(page.locator('#screen-finance')).toBeVisible();
    }
  });

  test(`reduced motion keeps every manually selected screen readable (${language})`, async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.goto(`/${language}/index.html`);
    await expect(page.locator('.screen-chart')).toBeVisible();
    await expect(page.locator('.hero-title')).toHaveCSS('opacity', '1');
    await expect(page.locator('.reel-toggle')).toBeHidden();
    for (const view of VIEWS) {
      await page.locator(`label[for="view-${view}"]`).click();
      await expect(page.locator(`#screen-${view}`)).toBeVisible();
      expect(await page.locator('main').evaluate(main => main.getAnimations({ subtree: true }).length)).toBe(0);
    }
  });

  test(`hairline workflow jumps to screens and frosted chapter dock tracks active section (${language})`, async ({ page, javaScriptEnabled }) => {
    await page.goto(`/${language}/index.html`);

    await expect(page.locator('.compare-chrome')).toHaveCount(0);
    const workflow = page.locator('#how-it-works .workflow-grid');
    await expect(workflow).toBeVisible();
    await expect(workflow.locator('.workflow-col')).toHaveCount(3);
    await expect(workflow.locator('img')).toHaveCount(0);

    const financeJump = workflow.locator('a[data-jump-view="finance"]');
    await financeJump.scrollIntoViewIfNeeded();
    await financeJump.click();
    if (javaScriptEnabled) {
      await expect(page.locator('#view-finance')).toBeChecked();
      await expect(page.locator('#screen-finance')).toBeVisible();
    } else {
      await expect(page.locator('#features')).toBeVisible();
    }

    const dock = page.locator('[data-chapter-dock]');
    if (javaScriptEnabled) {
      await page.evaluate(() => window.scrollTo(0, 620));
      await expect(page.locator('body')).toHaveClass(/is-scrolled/);
      await expect(dock).toBeVisible();

      for (const id of ['compare', 'how-it-works', 'features', 'faq']) {
        await page.evaluate((targetId) => {
          const el = document.getElementById(targetId)!;
          const top = el.getBoundingClientRect().top + window.scrollY;
          window.scrollTo(0, Math.max(0, top - 120));
        }, id);
        const link = dock.locator(`.chapter-link[data-chapter-target="${id}"]`);
        await expect(link).toHaveClass(/is-active/);
        await expect(link).toHaveAttribute('aria-current', 'location');
      }

      const compareChip = dock.locator('.chapter-link[data-chapter-target="compare"]');
      await compareChip.scrollIntoViewIfNeeded();
      await compareChip.click();
      await expect(page.locator('#compare')).toBeVisible();
      await expect(compareChip).toHaveClass(/is-active/);

      const faqChip = dock.locator('.chapter-link[data-chapter-target="faq"]');
      await faqChip.scrollIntoViewIfNeeded();
      await faqChip.click();
      await expect(page.locator('#faq')).toBeVisible();
      await expect(faqChip).toHaveClass(/is-active/);
    } else {
      await expect(dock).toBeHidden();
    }

    expect(await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth)).toBe(false);
  });

  test(`scroll choreography updates header CTA & hero depth and respects reduced motion (${language})`, async ({ page, javaScriptEnabled }) => {
    await page.goto(`/${language}/index.html`);
    if (javaScriptEnabled) {
      await page.evaluate(() => window.scrollTo(0, 620));
      await expect(page.locator('body')).toHaveClass(/is-scrolled/);
      await expect.poll(async () => {
        const val = await page.locator('.hero-section').evaluate(el => getComputedStyle(el).getPropertyValue('--hero-p').trim());
        return Number(val);
      }).toBe(1);

      await page.locator('#product-tour').scrollIntoViewIfNeeded();
      await expect.poll(async () => {
        const val = await page.locator('.section-studio').evaluate(el => getComputedStyle(el).getPropertyValue('--curtain-p').trim());
        return Number(val);
      }).toBe(1);
    }

    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.goto(`/${language}/index.html`);
    expect(await page.locator('main').evaluate(main => main.getAnimations({ subtree: true }).length)).toBe(0);
  });
}
