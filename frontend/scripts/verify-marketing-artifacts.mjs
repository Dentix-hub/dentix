#!/usr/bin/env node
/**
 * verify-marketing-artifacts.mjs
 * Validates production build artifacts for Dentix marketing and discovery assets.
 * Uses real DOM/XML and robots parsing to prevent false passes.
 */
import { readFileSync, existsSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { gzipSync } from 'node:zlib';
import { JSDOM } from 'jsdom';
import {
  CURRENT_ACTIVE_INDEXABLE_ROUTES,
  APPLICATION_SHELL_ROUTES,
  PROTECTED_ROUTES,
  REDIRECT_ONLY_ROUTES,
  publicPageOptions,
} from './routeInventory.mjs';

export const ALLOWED_SITEMAP_URLS = new Set(CURRENT_ACTIVE_INDEXABLE_ROUTES);

export function hasNoindexDirective(value = '') {
  return String(value).toLowerCase().split(/[\s,:]+/).some(token => token === 'noindex' || token === 'none');
}

function indexingErrors(doc, context) {
  return Array.from(doc.querySelectorAll('meta[name]')).flatMap(meta => {
    const name = meta.getAttribute('name').toLowerCase();
    if (!/^(robots|googlebot(?:-[a-z]+)?|bingbot|oai-searchbot|gptbot)$/.test(name)) return [];
    const content = meta.getAttribute('content') || '';
    return hasNoindexDirective(content) ? [`Public page ${context} contains noindex/none in ${name} metadata`] : [];
  });
}

function normalizeVisibleText(value = '') {
  return String(value).replace(/\s+/g, ' ').trim();
}

/**
 * Structured-data integrity: schema must describe what is actually on the page
 * and must not carry unverifiable claims.
 */
export function structuredDataErrors(data, doc, context) {
  const errors = [];
  const graph = Array.isArray(data['@graph']) ? data['@graph'] : [data];
  const pageText = normalizeVisibleText(doc.body?.textContent || '');
  const byType = (type) => graph.filter((node) => node['@type'] === type);

  const org = byType('Organization')[0];
  if (!org) {
    errors.push(`JSON-LD on ${context} is missing an Organization node`);
  } else {
    if (org['@id'] !== 'https://www.dentixs.app/#organization') errors.push(`Organization @id mismatch on ${context}`);
    if (!org.description) errors.push(`Organization description missing on ${context}`);
    if (!org.contactPoint?.email) errors.push(`Organization contactPoint.email missing on ${context}`);
  }

  const serialized = JSON.stringify(data);
  for (const forbidden of ['aggregateRating', 'priceRange', 'legalName', '"offers"']) {
    if (serialized.includes(forbidden)) errors.push(`JSON-LD on ${context} contains unverified claim: ${forbidden}`);
  }

  for (const faq of byType('FAQPage')) {
    const items = faq.mainEntity || [];
    if (items.length < 3) errors.push(`FAQPage on ${context} must contain at least 3 questions`);
    for (const item of items) {
      const q = normalizeVisibleText(item.name);
      const a = normalizeVisibleText(item.acceptedAnswer?.text);
      if (!pageText.includes(q) || !pageText.includes(a)) {
        errors.push(`FAQPage on ${context} does not match visible page text: "${q.slice(0, 60)}"`);
      }
    }
  }

  for (const howTo of byType('HowTo')) {
    for (const step of howTo.step || []) {
      if (!pageText.includes(normalizeVisibleText(step.text))) {
        errors.push(`HowTo step on ${context} does not match visible page text: "${String(step.text).slice(0, 60)}"`);
      }
    }
  }

  for (const article of byType('Article')) {
    for (const field of ['author', 'publisher', 'datePublished', 'dateModified', 'speakable']) {
      if (!article[field]) errors.push(`Article on ${context} is missing ${field}`);
    }
    if (article.datePublished && article.dateModified && article.dateModified < article.datePublished) {
      errors.push(`Article on ${context} has dateModified earlier than datePublished`);
    }
  }
  if (byType('Article').length > 0 && !byType('BreadcrumbList').length) {
    errors.push(`Article page ${context} is missing BreadcrumbList`);
  }
  return errors;
}

export function validateLlmsTxt(text) {
  const errors = [];
  const body = String(text || '');
  if (/<!doctype|<html/i.test(body)) {
    errors.push('llms.txt must be plain Markdown text, not HTML (SPA fallback served?)');
    return errors;
  }
  const lines = body.split(/\r?\n/);
  if (!/^# \S/.test(lines[0] || '')) errors.push('llms.txt must start with an H1 site name');
  if (!lines.some((l) => l.startsWith('> '))) errors.push('llms.txt must include a blockquote summary');
  const links = [...body.matchAll(/^- \[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/gm)].map((m) => m[2]);
  if (links.length < 5) errors.push('llms.txt must list at least 5 links');
  for (const url of links) {
    if (!url.startsWith('https://www.dentixs.app/')) errors.push(`llms.txt link outside canonical origin: ${url}`);
    if (url.endsWith('/') && url !== 'https://www.dentixs.app/') errors.push(`llms.txt link has trailing slash: ${url}`);
  }
  const unknown = links.filter((url) => !CURRENT_ACTIVE_INDEXABLE_ROUTES.includes(url));
  for (const url of unknown) errors.push(`llms.txt links to a URL that is not an indexable public route: ${url}`);
  return errors;
}

export function validateMarketingHtml(html, distDir = null, options = {}) {
  const {
    lang = 'ar',
    dir = 'rtl',
    canonical = 'https://www.dentixs.app/ar',
    loginTexts = ['تسجيل الدخول'],
    targetLangSwitch = '/en',
    expectedAlternates = {
      ar: 'https://www.dentixs.app/ar',
      en: 'https://www.dentixs.app/en',
      'x-default': 'https://www.dentixs.app/ar',
    },
    allowedExternalScripts,
  } = options;
  const resolvedAllowedScripts = allowedExternalScripts ?? (
    canonical === 'https://www.dentixs.app/ar' || canonical === 'https://www.dentixs.app/en'
      ? ['/marketing/landing.js']
      : []
  );
  const errors = [];
  const dom = new JSDOM(html);
  const doc = dom.window.document;
  errors.push(...indexingErrors(doc, canonical));
  if (doc.querySelector('#root')) errors.push(`SPA application shell served for public page ${canonical}`);
  if (!doc.querySelector('title')?.textContent.trim()) errors.push(`Missing title in ${canonical}`);
  if (!doc.querySelector('meta[name="description"]')?.getAttribute('content')?.trim()) errors.push(`Missing meta description in ${canonical}`);
  if (doc.querySelectorAll('h1').length !== 1) errors.push(`Expected one H1 in ${canonical}`);

  // 1. Language & Direction
  const htmlEl = doc.documentElement;
  if (!htmlEl) {
    errors.push('Missing <html> root element');
    return errors;
  }
  if (htmlEl.getAttribute('lang') !== lang) {
    errors.push(`<html> attribute lang must be '${lang}', found: '${htmlEl.getAttribute('lang')}'`);
  }
  if (htmlEl.getAttribute('dir') !== dir) {
    errors.push(`<html> attribute dir must be '${dir}', found: '${htmlEl.getAttribute('dir')}'`);
  }

  // 2. Canonical URL
  const canonicalEl = doc.querySelector('link[rel="canonical"]');
  if (doc.querySelectorAll('link[rel="canonical"]').length !== 1 || !canonicalEl || canonicalEl.getAttribute('href') !== canonical) {
    errors.push(`Missing or invalid canonical link: expected '${canonical}', found: '${canonicalEl ? canonicalEl.getAttribute('href') : 'none'}'`);
  }

  // 3. Bidirectional hreflang reciprocity & validation
  const hreflangElements = Array.from(doc.querySelectorAll('link[rel="alternate"][hreflang]'));
  const foundAlternates = {};

  for (const el of hreflangElements) {
    const code = el.getAttribute('hreflang');
    const href = el.getAttribute('href') || '';

    // Validate language code
    if (!['ar', 'en', 'x-default'].includes(code)) {
      errors.push(`Invalid hreflang language code: '${code}'`);
    }

    if (foundAlternates[code]) errors.push(`Duplicate hreflang="${code}" in ${canonical}`);
    foundAlternates[code] = href;

    // Validate alternate href is HTTPS canonical domain
    if (!href.startsWith('https://www.dentixs.app/')) {
      errors.push(`hreflang="${code}" must use canonical domain 'https://www.dentixs.app/', found: '${href}'`);
    }

    // Verify alternate target file exists on disk if distDir provided
    if (distDir && href.startsWith('https://www.dentixs.app/')) {
      const pathname = new URL(href).pathname;
      const targetRel = pathname === '/' ? 'index.html' : pathname.replace(/^\//, '');
      const possibleFile1 = path.join(distDir, targetRel, 'index.html');
      const possibleFile2 = path.join(distDir, targetRel);
      const possibleFile3 = path.join(distDir, `${targetRel}.html`);

      const targetExists = existsSync(possibleFile1) || existsSync(possibleFile2) || existsSync(possibleFile3);
      if (!targetExists) {
        errors.push(`hreflang="${code}" alternate target not found on disk: '${href}'`);
      } else {
        // Target must not be noindexed
        const targetHtmlPath = existsSync(possibleFile1) ? possibleFile1 : (existsSync(possibleFile3) ? possibleFile3 : possibleFile2);
        try {
          const targetContent = readFileSync(targetHtmlPath, 'utf8');
          const targetDoc = new JSDOM(targetContent).window.document;
          errors.push(...indexingErrors(targetDoc, href));
          const targetCanonicals = targetDoc.querySelectorAll('link[rel="canonical"]');
          if (targetCanonicals.length !== 1 || targetCanonicals[0].getAttribute('href') !== href) {
            errors.push(`hreflang="${code}" alternate target canonical conflicts with '${href}'`);
          }
          const reciprocal = Array.from(targetDoc.querySelectorAll('link[rel="alternate"][hreflang]'))
            .some(link => link.getAttribute('hreflang') === lang && link.getAttribute('href') === canonical);
          if (!reciprocal) errors.push(`Missing reciprocal hreflang="${lang}" from '${href}' to '${canonical}'`);
        } catch (error) {
          errors.push(`Cannot read alternate target '${href}': ${error.message}`);
        }
      }
    }
  }

  // Verify all expected alternates exist and match
  for (const [expCode, expHref] of Object.entries(expectedAlternates)) {
    if (!foundAlternates[expCode]) {
      errors.push(`Missing required alternate hreflang="${expCode}": expected '${expHref}'`);
    } else if (foundAlternates[expCode] !== expHref) {
      errors.push(`Mismatched alternate hreflang="${expCode}": expected '${expHref}', found '${foundAlternates[expCode]}'`);
    }
  }

  // 4. Executable Script Guard (Scoped progressive enhancement only; zero inline scripts)
  const scripts = doc.querySelectorAll('script');
  for (const s of scripts) {
    const type = s.getAttribute('type');
    const src = s.getAttribute('src');
    if (src !== null) {
      if (type === 'application/ld+json' || !resolvedAllowedScripts.includes(src)) {
        errors.push(`External script tag found: ${src}`);
      } else {
        if (!s.hasAttribute('defer')) {
          errors.push(`Allowed marketing script must include 'defer': ${src}`);
        }
        if (s.textContent.trim() !== '') {
          errors.push(`Allowed external script must have empty body: ${src}`);
        }
        if (distDir) {
          const localScript = path.join(distDir, src.replace(/^\//, ''));
          if (!existsSync(localScript)) {
            errors.push(`Referenced marketing script not found on disk: ${src}`);
          }
        }
      }
      continue;
    }
    if (type !== 'application/ld+json') {
      errors.push(`Executable script found: ${s.outerHTML.slice(0, 80)}`);
      continue;
    }
    try {
      const parsed = JSON.parse(s.textContent);
      if (!parsed || typeof parsed !== 'object') {
        errors.push('JSON-LD content is not a valid JSON object');
      } else {
        errors.push(...structuredDataErrors(parsed, doc, canonical));
      }
    } catch (err) {
      errors.push(`Invalid JSON-LD syntax: ${err.message}`);
    }
  }

  // 5. Inline Event Handlers Guard
  const allElements = doc.querySelectorAll('*');
  for (const el of allElements) {
    for (const attr of el.attributes) {
      if (attr.name.toLowerCase().startsWith('on')) {
        errors.push(`Inline event handler attribute found on <${el.tagName.toLowerCase()}>: ${attr.name}="${attr.value}"`);
      }
    }
  }

  // 6. Manifest & SW Links
  if (doc.querySelector('link[rel="manifest"]')) {
    errors.push(`${lang}/index.html illegally contains PWA manifest link`);
  }

  // 7. Action Links: Login must point to /login (never bare / which redirects anonymous visitors to /ar)
  const links = doc.querySelectorAll('a');
  let loginCount = 0;
  let hasLangSwitch = false;
  for (const link of links) {
    const href = link.getAttribute('href') || '';
    const text = link.textContent.trim().toLowerCase();

    if (href.startsWith('javascript:')) {
      errors.push(`Executable javascript: pseudo-protocol found in link: ${href}`);
    }

    if (loginTexts.some((lt) => text.includes(lt.toLowerCase()))) {
      loginCount++;
      if (href !== '/login') {
        errors.push(`Login link must point to '/login', found '${href}'`);
      }
    }

    if (href === targetLangSwitch) {
      hasLangSwitch = true;
    }

    // Local static file check if distDir provided
    if (distDir && href.startsWith('/') && !href.startsWith('//')) {
      const pathname = new URL(href, canonical).pathname;
      const localFile = path.join(distDir, pathname.replace(/^\//, ''));
      const isAppEntry = APPLICATION_SHELL_ROUTES.includes(pathname);
      if (!isAppEntry && !existsSync(localFile) && !existsSync(`${localFile}/index.html`)) {
        errors.push(`Broken local link in ${canonical}: ${href}`);
      }
    }
  }

  if (loginCount < 2) {
    errors.push(`Expected at least 2 login links pointing to '/login', found ${loginCount} in ${canonical}`);
  }

  if (!hasLangSwitch) {
    errors.push(`Missing language switcher link pointing to '${targetLangSwitch}' in ${canonical}`);
  }

  // 8. Check <link> assets on disk (stylesheets, icons, touch icons)
  if (distDir) {
    const linkElements = doc.querySelectorAll('link');
    for (const linkEl of linkElements) {
      const rel = (linkEl.getAttribute('rel') || '').toLowerCase();
      const href = linkEl.getAttribute('href') || '';
      // Exclude canonical, dns-prefetch, preconnect, alternate
      if (['stylesheet', 'icon', 'apple-touch-icon', 'shortcut icon'].some((r) => rel.includes(r))) {
        if (href.startsWith('/') && !href.startsWith('//')) {
          const localFile = path.join(distDir, href.replace(/^\//, ''));
          if (!existsSync(localFile)) {
            errors.push(`Referenced <link rel="${rel}"> asset not found on disk: ${href}`);
          }
        }
      }
    }
  }

  // 9. Check <img> assets on disk
  if (distDir) {
    const images = doc.querySelectorAll('img');
    for (const img of images) {
      const src = img.getAttribute('src') || '';
      if (src.startsWith('/') && !src.startsWith('//')) {
        const localFile = path.join(distDir, src.replace(/^\//, ''));
        if (!existsSync(localFile)) {
          errors.push(`Image src not found on disk: ${src}`);
        }
      }
    }
  }

  return errors;
}

export function validateSitemapXml(xml, allowedUrls = ALLOWED_SITEMAP_URLS) {
  const errors = [];
  let doc;

  try {
    const dom = new JSDOM(xml, { contentType: 'text/xml' });
    doc = dom.window.document;
    const parserError = doc.querySelector('parsererror');
    if (parserError) {
      errors.push(`Invalid XML in sitemap.xml: ${parserError.textContent.trim()}`);
      return errors;
    }
  } catch (err) {
    errors.push(`XML parse error: ${err.message}`);
    return errors;
  }

  // Validate root element
  const root = doc.documentElement;
  if (!root || root.tagName.toLowerCase() !== 'urlset') {
    errors.push(`Invalid sitemap root element: expected '<urlset>', found '<${root ? root.tagName.toLowerCase() : 'null'}>'`);
    return errors;
  }

  // Validate xmlns namespace
  const xmlns = root.getAttribute('xmlns');
  if (xmlns !== 'http://www.sitemaps.org/schemas/sitemap/0.9') {
    errors.push(`Invalid sitemap xmlns namespace: expected 'http://www.sitemaps.org/schemas/sitemap/0.9', found '${xmlns}'`);
  }

  const locs = Array.from(doc.querySelectorAll('url > loc'));
  if (locs.length === 0) {
    errors.push('sitemap.xml contains no <url><loc> entries');
    return errors;
  }

  const extractedUrls = [];
  const seenUrls = new Set();

  for (const l of locs) {
    const url = l.textContent.trim();
    if (seenUrls.has(url)) {
      errors.push(`Duplicate URL found in sitemap.xml: ${url}`);
    }
    seenUrls.add(url);
    extractedUrls.push(url);

    // Reject non-HTTPS
    if (!url.startsWith('https://')) {
      errors.push(`HTTP or non-HTTPS URL in sitemap: ${url}`);
    }

    // Reject non-canonical domain
    if (!url.startsWith('https://www.dentixs.app/')) {
      errors.push(`Non-canonical domain in sitemap: ${url}`);
    }

    // Reject trailing slash variants of clean paths
    if (url.endsWith('/') && url !== 'https://www.dentixs.app/') {
      errors.push(`Trailing slash discrepancy in sitemap: ${url}`);
    }

    // Reject application-only or protected paths
    const pathname = new URL(url).pathname;
    if (APPLICATION_SHELL_ROUTES.includes(pathname)) {
      errors.push(`Application shell route illegally included in sitemap: ${url}`);
    }
    if (PROTECTED_ROUTES.some((pr) => pathname === pr || pathname.startsWith(`${pr}/`))) {
      errors.push(`Protected application route illegally included in sitemap: ${url}`);
    }
    if (REDIRECT_ONLY_ROUTES.includes(pathname)) {
      errors.push(`Redirect-only route illegally included in sitemap: ${url}`);
    }
  }

  // Check for disallowed/unexpected URLs
  for (const url of seenUrls) {
    if (!allowedUrls.has(url)) {
      errors.push(`Disallowed or unexpected URL in sitemap.xml: ${url}`);
    }
  }

  // Check for missing required URLs
  for (const expectedUrl of allowedUrls) {
    if (!seenUrls.has(expectedUrl)) {
      errors.push(`Required URL missing from sitemap.xml: ${expectedUrl}`);
    }
  }

  return errors;
}

export function validateRobotsTxt(robotsTxt) {
  const errors = [];
  const lines = robotsTxt.split(/\r?\n/).map((l) => l.trim()).filter((l) => l && !l.startsWith('#'));
  const groups = [];
  let current = { userAgents: [], disallows: [], allows: [], sitemaps: [] };

  for (const line of lines) {
    const idx = line.indexOf(':');
    if (idx === -1) continue;
    const key = line.slice(0, idx).trim().toLowerCase();
    const val = line.slice(idx + 1).trim();

    if (key === 'user-agent') {
      if (current.disallows.length > 0 || current.allows.length > 0) {
        groups.push(current);
        current = { userAgents: [], disallows: [], allows: [], sitemaps: [] };
      }
      current.userAgents.push(val);
    } else if (key === 'disallow') {
      current.disallows.push(val);
    } else if (key === 'allow') {
      current.allows.push(val);
    } else if (key === 'sitemap') {
      current.sitemaps.push(val);
    }
  }
  if (current.userAgents.length > 0 || current.disallows.length > 0 || current.sitemaps.length > 0) {
    groups.push(current);
  }

  const wildcard = groups.find((g) => g.userAgents.includes('*'));
  if (!wildcard) {
    errors.push('robots.txt missing User-agent: * section');
  } else {
    for (const g of groups) {
      if (g.disallows.some((p) => p === '/' || p === '/*')) {
        errors.push(`robots.txt blocks full site crawling with 'Disallow: /' for user-agent(s): ${g.userAgents.join(', ')}`);
      }
      if (g.disallows.some((p) => p === '/ar' || p.startsWith('/ar/'))) {
        errors.push(`robots.txt blocks marketing route /ar for user-agent(s): ${g.userAgents.join(', ')}`);
      }
      if (g.disallows.some((p) => p === '/en' || p.startsWith('/en/'))) {
        errors.push(`robots.txt blocks marketing route /en for user-agent(s): ${g.userAgents.join(', ')}`);
      }
      if (g.disallows.some((p) => p === '/marketing' || p.startsWith('/marketing/'))) {
        errors.push(`robots.txt blocks marketing assets for user-agent(s): ${g.userAgents.join(', ')}`);
      }
    }

    if (!wildcard.disallows.includes('/api/')) {
      errors.push("robots.txt User-agent: * must include 'Disallow: /api/'");
    }
  }

  const allSitemaps = groups.flatMap((g) => g.sitemaps);
  if (!allSitemaps.includes('https://www.dentixs.app/sitemap.xml')) {
    errors.push("robots.txt missing 'Sitemap: https://www.dentixs.app/sitemap.xml'");
  }

  return errors;
}

export function validateCssBudget(cssContent, maxGzipBytes = 25 * 1024, label = 'marketing.css') {
  const errors = [];
  const gzipped = gzipSync(Buffer.from(cssContent, 'utf8'));
  if (gzipped.length > maxGzipBytes) {
    errors.push(`${label} exceeds gzip budget: ${gzipped.length} bytes > ${maxGzipBytes} bytes`);
  }
  return { errors, gzipBytes: gzipped.length, rawBytes: cssContent.length };
}

export function validatePrecacheExclusions(swContent) {
  const errors = [];
  if (
    swContent.includes('ar/index.html') ||
    swContent.includes('"ar/index') ||
    swContent.includes('en/index.html') ||
    swContent.includes('"en/index') ||
    swContent.includes('marketing/marketing.css') ||
    swContent.includes('marketing/landing.css') ||
    swContent.includes('marketing/landing.js')
  ) {
    errors.push('sw.js precache manifest illegally contains marketing artifacts (ar/**, en/**, or marketing/**)');
  }
  return errors;
}

export function validateApplicationShellNoindex(indexHtmlContent) {
  const errors = [];
  const dom = new JSDOM(indexHtmlContent);
  const doc = dom.window.document;
  const robotsMeta = doc.querySelector('meta[name="robots"]');
  if (!robotsMeta) {
    errors.push('Application shell /index.html is missing <meta name="robots">');
  } else {
    const content = robotsMeta.getAttribute('content') || '';
    if (!hasNoindexDirective(content)) {
      errors.push(`Application shell /index.html must include 'noindex' in meta robots, found: '${content}'`);
    }
  }
  if (!doc.querySelector('#root')) errors.push('Application shell is missing React root');
  return errors;
}

export function runVerification(distDir = 'dist') {
  const resolvedDist = path.resolve(distDir);
  console.log(`[verify-marketing] Inspecting build output at: ${resolvedDist}`);

  if (!existsSync(resolvedDist)) {
    console.error(`[verify-marketing] Error: Dist directory does not exist: ${resolvedDist}`);
    process.exit(1);
  }

  const allErrors = [];

  // Required files
  const requiredFiles = [
    'index.html',
    ...CURRENT_ACTIVE_INDEXABLE_ROUTES.map(url => `${new URL(url).pathname.slice(1)}/index.html`),
    'marketing/marketing.css',
    'marketing/landing.css',
    'marketing/landing.js',
    'robots.txt',
    'sitemap.xml',
    'llms.txt',
    'sw.js',
  ];
  for (const rel of requiredFiles) {
    if (!existsSync(path.join(resolvedDist, rel))) {
      allErrors.push(`Missing required artifact: ${rel}`);
    }
  }

  if (allErrors.length > 0) {
    console.error('[verify-marketing] Missing files:\n' + allErrors.join('\n'));
    process.exit(1);
  }

  // 0. Validate Application Shell Noindex
  const appIndexHtml = readFileSync(path.join(resolvedDist, 'index.html'), 'utf8');
  allErrors.push(...validateApplicationShellNoindex(appIndexHtml));

  // Validate every indexable page; the inventory owns required files and identity.
  for (const canonical of CURRENT_ACTIVE_INDEXABLE_ROUTES) {
    const file = path.join(resolvedDist, new URL(canonical).pathname.slice(1), 'index.html');
    allErrors.push(...validateMarketingHtml(readFileSync(file, 'utf8'), resolvedDist, publicPageOptions(canonical)));
  }

  // 7. Validate Sitemap
  const sitemapXml = readFileSync(path.join(resolvedDist, 'sitemap.xml'), 'utf8');
  allErrors.push(...validateSitemapXml(sitemapXml));

  // 8. Validate Robots.txt
  const robotsTxt = readFileSync(path.join(resolvedDist, 'robots.txt'), 'utf8');
  allErrors.push(...validateRobotsTxt(robotsTxt));

  // 8b. Validate llms.txt (AI discovery file)
  const llmsTxt = readFileSync(path.join(resolvedDist, 'llms.txt'), 'utf8');
  allErrors.push(...validateLlmsTxt(llmsTxt));

  // 9. Validate CSS & Landing JS Budgets
  for (const cssRel of ['marketing/marketing.css', 'marketing/landing.css']) {
    const cssContent = readFileSync(path.join(resolvedDist, cssRel), 'utf8');
    const cssName = path.basename(cssRel);
    const cssResult = validateCssBudget(cssContent, 25 * 1024, cssName);
    allErrors.push(...cssResult.errors);
    console.log(`[verify-marketing] ${cssName} raw size: ${(cssResult.rawBytes / 1024).toFixed(2)} KiB, gzip: ${(cssResult.gzipBytes / 1024).toFixed(2)} KiB`);
  }
  const landingJsContent = readFileSync(path.join(resolvedDist, 'marketing/landing.js'), 'utf8');
  const landingJsResult = validateCssBudget(landingJsContent, 5 * 1024, 'landing.js');
  allErrors.push(...landingJsResult.errors);
  console.log(`[verify-marketing] landing.js raw size: ${(landingJsResult.rawBytes / 1024).toFixed(2)} KiB, gzip: ${(landingJsResult.gzipBytes / 1024).toFixed(2)} KiB`);

  // 10. Validate Precache
  const swContent = readFileSync(path.join(resolvedDist, 'sw.js'), 'utf8');
  allErrors.push(...validatePrecacheExclusions(swContent));

  if (allErrors.length > 0) {
    console.error('\n[verify-marketing] Validation FAILED with errors:');
    for (const err of allErrors) {
      console.error(`  - ${err}`);
    }
    process.exit(1);
  }

  console.log('[verify-marketing] All marketing artifact checks PASSED successfully (strict semantic parsing).');
}

// CLI entry point
const isCli = process.argv[1] && fileURLToPath(import.meta.url) === path.resolve(process.argv[1]);
if (isCli) {
  runVerification(process.argv[2] || 'dist');
}
