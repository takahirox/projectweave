const {execFileSync} = require('node:child_process');
const {copyFileSync, mkdtempSync, rmSync} = require('node:fs');
const {tmpdir} = require('node:os');
const {join, resolve} = require('node:path');
const {pathToFileURL} = require('node:url');
const {test, expect} = require('@playwright/test');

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
