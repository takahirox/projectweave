const {execFileSync} = require('node:child_process');
const {copyFileSync, mkdirSync, mkdtempSync, rmSync, writeFileSync} = require('node:fs');
const {tmpdir} = require('node:os');
const {join, resolve} = require('node:path');
const {pathToFileURL} = require('node:url');
const {test, expect} = require('@playwright/test');

function exportGallery(bundle, portable, title) {
  execFileSync('python3', ['-c', `
from pathlib import Path
import sys
from projectweave.report_html import compile_report, render_gallery

bundle, portable, title = sys.argv[1:]
report = compile_report(Path(bundle), title)
item = {"project": title, "status": "generated", "generated_at": "2026-12-03T00:00:00+00:00"}
Path(portable).write_text(render_gallery([(item, report)]), encoding="utf-8")
`, bundle, portable, title], {cwd: resolve(__dirname, '../..')});
}

test('an exported gallery shows two independent outcome reports offline', async ({page, viewport}) => {
  const temp = mkdtempSync(join(tmpdir(), 'projectweave-report-'));
  try {
    const repo = resolve(__dirname, '../..');
    const workspace = join(temp, 'workspace');
    const demo = join(repo, 'examples/reports/demo.py');
    const python = (args, cwd) => execFileSync('python3', args, {
      cwd, env: {...process.env, PYTHONPATH: repo}, encoding: 'utf8',
    });
    python([demo, 'setup', workspace], repo);
    const report = () => python(['-m', 'projectweave', 'report', '--output', 'reports'], workspace);
    report();
    python([demo, 'advance', workspace], repo);
    const {gallery} = JSON.parse(report());
    const portable = join(temp, 'gallery.html');
    copyFileSync(gallery, portable);

    const network = [];
    page.on('request', request => {
      if (/^https?:/.test(request.url())) network.push(request.url());
    });
    await page.goto(pathToFileURL(portable).href);
    const panels = page.locator('main article');
    await expect(panels.locator('h2')).toHaveText(['graph-check', 'trail-map']);
    await expect(panels.locator('.status')).toHaveText(['Reused', 'New']);
    await expect(panels.locator('time')).toHaveCount(2);
    await expect(page.locator('iframe[sandbox=""]')).toHaveCount(2);
    const cli = page.frameLocator('iframe[title="graph-check report"]');
    const map = page.frameLocator('iframe[title="trail-map report"]');
    await expect(cli.locator('pre')).toContainText('"status": "valid"');
    await expect(map.locator('figcaption')).toHaveCount(2);
    await expect.poll(() => map.locator('img').evaluateAll(images =>
      images.filter(image => image.complete && image.naturalWidth > 0).length)).toBe(2);

    const grid = await page.locator('main').evaluate(element => ({
      columns: getComputedStyle(element).gridTemplateColumns.split(' ').length,
      overflow: document.documentElement.scrollWidth > window.innerWidth,
    }));
    expect(grid).toEqual({columns: viewport.width >= 1280 ? 4 : 1, overflow: false});
    const [first, second] = await panels.evaluateAll(elements =>
      elements.map(element => ({x: element.offsetLeft, y: element.offsetTop})));
    if (viewport.width >= 1280) {
      expect(second.y).toBe(first.y);
      expect(second.x).toBeGreaterThan(first.x);
    } else {
      expect(second.x).toBe(first.x);
      expect(second.y).toBeGreaterThan(first.y);
    }
    for (const frame of [cli, map]) {
      const dimensions = await frame.locator('html').evaluate(element => ({
        horizontalOverflow: element.scrollWidth - window.innerWidth,
        verticalOverflow: element.scrollHeight - window.innerHeight,
      }));
      expect(dimensions.horizontalOverflow).toBeLessThanOrEqual(0);
      expect(dimensions.verticalOverflow).toBeLessThanOrEqual(0);
    }
    expect(await page.locator('iframe').first().evaluate(frame => frame.contentDocument === null)).toBe(true);
    expect(network).toEqual([]);
  } finally {
    rmSync(temp, {recursive: true, force: true});
  }
});

test('a linked stylesheet shows its local background image in the standalone gallery', async ({page}) => {
  const temp = mkdtempSync(join(tmpdir(), 'projectweave-report-css-'));
  try {
    const bundle = join(temp, 'bundle');
    const styles = join(bundle, 'styles');
    mkdirSync(styles, {recursive: true});
    writeFileSync(join(bundle, 'index.html'),
      '<link rel="stylesheet" href="styles/report.css"><div class="art" role="img" aria-label="Artwork"></div>');
    writeFileSync(join(styles, 'report.css'),
      '.art { width: 80px; height: 60px; background-image: url(art.svg) }');
    writeFileSync(join(styles, 'art.svg'),
      '<svg xmlns="http://www.w3.org/2000/svg" width="80" height="60"><rect width="80" height="60" fill="green"/></svg>');
    const portable = join(temp, 'gallery.html');
    exportGallery(bundle, portable, 'CSS artwork');
    rmSync(bundle, {recursive: true});

    await page.goto(pathToFileURL(portable).href);
    const artwork = page.frameLocator('iframe').getByRole('img', {name: 'Artwork'});
    await expect(artwork).toBeVisible();
    await expect(artwork).toHaveCSS('background-image', /^url\("data:image\/svg\+xml;base64,/);
    const size = await artwork.evaluate(async element => {
      const background = getComputedStyle(element).backgroundImage;
      const image = new Image();
      image.src = background.slice(5, -2);
      await image.decode();
      return [image.naturalWidth, image.naturalHeight];
    });
    expect(size).toEqual([80, 60]);
  } finally {
    rmSync(temp, {recursive: true, force: true});
  }
});

test('a linked stylesheet resolves nested local imports in the offline gallery', async ({page, context}) => {
  const temp = mkdtempSync(join(tmpdir(), 'projectweave-report-imports-'));
  try {
    const bundle = join(temp, 'bundle');
    const theme = join(bundle, 'styles', 'theme');
    mkdirSync(theme, {recursive: true});
    writeFileSync(join(bundle, 'index.html'), `
      <link rel="stylesheet" href="styles/report.css">
      <div class="art">Artwork</div>
    `);
    writeFileSync(join(bundle, 'styles', 'report.css'), `
      @import "theme/artwork.css" layer(artwork) supports(display: grid) screen;
      .art { width: 80px }
    `);
    writeFileSync(join(theme, 'artwork.css'), `
      @import /* local palette */ url(../palette.css);
      div.art { width: 120px; background-image: url(art.svg) }
    `);
    writeFileSync(join(bundle, 'styles', 'palette.css'), `
      @import "report.css";
      @import "https://example.invalid/remote.css";
      .art { color: rgb(1, 2, 3) }
    `);
    writeFileSync(join(theme, 'art.svg'),
      '<svg xmlns="http://www.w3.org/2000/svg" width="80" height="60"><rect width="80" height="60" fill="green"/></svg>');
    const portable = join(temp, 'gallery.html');
    exportGallery(bundle, portable, 'Imported styles');
    rmSync(bundle, {recursive: true});

    const remote = page.waitForEvent('requestfailed', request => request.url() === 'https://example.invalid/remote.css');
    await context.setOffline(true);
    await page.goto(pathToFileURL(portable).href);
    const artwork = page.frameLocator('iframe').locator('.art');
    await expect(artwork).toHaveCSS('color', 'rgb(1, 2, 3)');
    await expect(artwork).toHaveCSS('width', '80px');
    await expect(artwork).toHaveCSS('background-image', /^url\("data:image\/svg\+xml;base64,/);
    await page.emulateMedia({media: 'print'});
    await expect(artwork).toHaveCSS('background-image', 'none');
    expect((await remote).failure()).toEqual({errorText: 'csp'});
  } finally {
    rmSync(temp, {recursive: true, force: true});
  }
});

test('supported HTML image data URLs decode in the offline gallery', async ({page, context}) => {
  const temp = mkdtempSync(join(tmpdir(), 'projectweave-report-data-'));
  try {
    const bundle = join(temp, 'bundle');
    mkdirSync(bundle);
    const gif = 'R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7';
    const svg = encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="12" height="8"/>');
    writeFileSync(join(bundle, 'index.html'), `
      <img src="data:image/gif;base64,${gif}" alt="Inline GIF">
      <img src="data:image/svg+xml;charset=utf-8,${svg}" alt="Inline SVG">
      <img src="data:text/html,%3Cp%3EPage%3C%2Fp%3E" alt="Unsupported data">
    `);
    const portable = join(temp, 'gallery.html');
    exportGallery(bundle, portable, 'Inline images');
    rmSync(bundle, {recursive: true});

    await context.setOffline(true);
    await page.goto(pathToFileURL(portable).href);
    const report = page.frameLocator('iframe');
    await expect(report.locator('img')).toHaveCount(2);
    const dimensions = await report.locator('img').evaluateAll(images => Promise.all(images.map(async image => {
      await image.decode();
      return [image.naturalWidth, image.naturalHeight];
    })));
    expect(dimensions).toEqual([[1, 1], [12, 8]]);
  } finally {
    rmSync(temp, {recursive: true, force: true});
  }
});

test('SVG fragments select distinct HTML and CSS views in the offline gallery', async ({page, context}) => {
  const temp = mkdtempSync(join(tmpdir(), 'projectweave-report-svg-'));
  try {
    const bundle = join(temp, 'bundle');
    mkdirSync(bundle);
    writeFileSync(join(bundle, 'index.html'), `
      <style>
        .art { width: 80px; height: 60px }
        .before { background-image: url(diagram.svg#before) }
        .after { background-image: url("diagram.svg#%61fter") }
      </style>
      <img src="diagram.svg#before" alt="Before">
      <img src="diagram.svg#after" alt="After">
      <div class="art before" role="img" aria-label="Before background"></div>
      <div class="art after" role="img" aria-label="After background"></div>
    `);
    writeFileSync(join(bundle, 'diagram.svg'), `
      <svg xmlns="http://www.w3.org/2000/svg" width="80" height="60" viewBox="0 0 160 60">
        <view id="before" viewBox="0 0 80 60"/>
        <view id="after" viewBox="80 0 80 60"/>
        <rect width="80" height="60" fill="red"/>
        <rect x="80" width="80" height="60" fill="blue"/>
      </svg>
    `);
    const portable = join(temp, 'gallery.html');
    exportGallery(bundle, portable, 'SVG views');
    rmSync(bundle, {recursive: true});

    await context.setOffline(true);
    await page.goto(pathToFileURL(portable).href);
    const artwork = page.frameLocator('iframe').getByRole('img');
    await expect(artwork).toHaveCount(4);
    const colors = await artwork.evaluateAll(elements => Promise.all(elements.map(async element => {
      let image = element;
      if (element.tagName !== 'IMG') {
        const background = getComputedStyle(element).backgroundImage;
        image = new Image();
        image.src = background.slice(5, -2);
      }
      await image.decode();
      const canvas = document.createElement('canvas');
      const pixels = canvas.getContext('2d');
      pixels.drawImage(image, 0, 0);
      return Array.from(pixels.getImageData(40, 30, 1, 1).data);
    })));
    const red = [255, 0, 0, 255];
    const blue = [0, 0, 255, 255];
    expect(colors).toEqual([red, blue, red, blue]);
  } finally {
    rmSync(temp, {recursive: true, force: true});
  }
});

test('the standalone gallery honors media on inline and linked stylesheets', async ({page}) => {
  const temp = mkdtempSync(join(tmpdir(), 'projectweave-report-media-'));
  try {
    const bundle = join(temp, 'bundle');
    mkdirSync(bundle);
    writeFileSync(join(bundle, 'index.html'), `
      <style media="print">h1 { display: none }</style>
      <link rel="stylesheet" href="print.css" media="print">
      <h1>Report heading</h1>
      <p>Report evidence</p>
    `);
    writeFileSync(join(bundle, 'print.css'), 'p { display: none }');
    const portable = join(temp, 'gallery.html');
    exportGallery(bundle, portable, 'Media styles');
    rmSync(bundle, {recursive: true});

    await page.goto(pathToFileURL(portable).href);
    const report = page.frameLocator('iframe');
    const heading = report.locator('h1');
    const evidence = report.locator('p');
    await expect(heading).toBeVisible();
    await expect(evidence).toBeVisible();

    await page.emulateMedia({media: 'print'});
    await expect(heading).toHaveCSS('display', 'none');
    await expect(evidence).toHaveCSS('display', 'none');
  } finally {
    rmSync(temp, {recursive: true, force: true});
  }
});
