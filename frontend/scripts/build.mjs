#!/usr/bin/env node
/**
 * build.mjs
 * Build runner for Dentix frontend.
 * Executes Vite build forwarding all CLI arguments (such as --outDir, --emptyOutDir),
 * then automatically verifies marketing & discovery artifacts on the target output directory.
 */
import { spawnSync } from 'node:child_process';
import { existsSync, readdirSync, readFileSync, rmSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { runVerification } from './verify-marketing-artifacts.mjs';
import { generateAllLegalPages } from './generate-legal-pages.mjs';
import { generateAllContentPages } from './generate-content-pages.mjs';

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const frontendRoot = path.resolve(scriptDir, '..');
const isLocalEdition = process.env.VITE_DENTIX_EDITION === 'local';

// 0. Generate authoritative static legal & public content pages (SaaS only)
if (!isLocalEdition) {
  generateAllLegalPages();
  generateAllContentPages();
}

const args = process.argv.slice(2);
const isWindows = process.platform === 'win32';

// 1. Forward all CLI arguments to Vite build
const viteCmd = isWindows ? 'npx.cmd' : 'npx';
const viteResult = spawnSync(viteCmd, ['vite', 'build', ...args], {
  cwd: frontendRoot,
  stdio: 'inherit',
  shell: isWindows,
  env: process.env,
});

if (viteResult.status !== 0) {
  process.exit(viteResult.status ?? 1);
}

// 2. Identify target output directory
let outDir = 'dist';
for (let i = 0; i < args.length; i++) {
  if (args[i] === '--outDir' && args[i + 1]) {
    outDir = args[i + 1];
    break;
  } else if (args[i].startsWith('--outDir=')) {
    outDir = args[i].slice('--outDir='.length);
    break;
  }
}

const resolvedOutDir = path.isAbsolute(outDir)
  ? outDir
  : path.resolve(frontendRoot, outDir);

function walkFiles(dir) {
  const results = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const fullPath = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      results.push(...walkFiles(fullPath));
    } else if (entry.isFile()) {
      results.push(fullPath);
    }
  }
  return results;
}

function verifyLocalBuild(distDir) {
  for (const rel of ['ar', 'en', 'marketing', 'robots.txt', 'sitemap.xml']) {
    rmSync(path.join(distDir, rel), { recursive: true, force: true });
  }
  const indexHtmlPath = path.join(distDir, 'index.html');
  if (!existsSync(indexHtmlPath)) {
    console.error(`[local-build] Error: missing ${indexHtmlPath}`);
    process.exit(1);
  }
  const swPath = path.join(distDir, 'sw.js');
  if (existsSync(swPath)) {
    console.error(`[local-build] Error: sw.js must not exist in local build (${swPath})`);
    process.exit(1);
  }
  const forbiddenHosts = ['fonts.googleapis.com', 'fonts.gstatic.com'];
  const textExtensions = new Set(['.html', '.js', '.css', '.json', '.svg', '.txt']);
  for (const filePath of walkFiles(distDir)) {
    if (!textExtensions.has(path.extname(filePath).toLowerCase())) {
      continue;
    }
    const content = readFileSync(filePath, 'utf8');
    for (const host of forbiddenHosts) {
      if (content.includes(host)) {
        console.error(`[local-build] Error: forbidden external font host ${host} found in ${filePath}`);
        process.exit(1);
      }
    }
  }
  console.log(`[local-build] Local edition build verified cleanly at: ${distDir}`);
}

// 3. Verify output directory
if (isLocalEdition) {
  verifyLocalBuild(resolvedOutDir);
} else {
  runVerification(resolvedOutDir);
}
