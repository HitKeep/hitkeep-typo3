// Run through ego-browser nodejs. Only serve HTML exported by the synthetic TYPO3 fixture.
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFile, writeFile} from 'node:fs/promises';
import {createServer} from 'node:http';
import {join} from 'node:path';

export async function checkPages({page, directory, trackerPath}) {
  const tracker = await readFile(trackerPath);
  const notes = await readFile(join(directory, 'qualification.md'), 'utf8');
  const archiveSha256 = notes.match(/Archive SHA-256 `([a-f0-9]{64})`/)[1];
  const pages = ['enabled', 'cached', 'staff', 'private', 'disabled', 'removed'];
  const html = new Map(await Promise.all(pages.map(async name => [`/${name}.html`, await readFile(join(directory, name + '.html'))])));
  const views = [];
  const server = createServer(async (request, response) => {
    if (request.method === 'GET' && html.has(request.url)) {
      response.writeHead(200, {'Content-Type': 'text/html'}).end(html.get(request.url));
    } else if (request.method === 'POST' && request.url === '/prefix/ingest') {
      let body = '';
      for await (const chunk of request) body += chunk;
      views.push(JSON.parse(body).path);
      response.writeHead(204).end();
    } else response.writeHead(404).end();
  });
  await new Promise(resolve => server.listen(0, '::1', resolve));
  const base = 'http://[::1]:' + server.address().port;
  const report = {archiveSha256, trackerSha256: createHash('sha256').update(tracker).digest('hex'), pageviews: {}};
  await page.cdp('Network.enable');
  await page.cdp('Network.setBlockedURLs', {urls: ['https://analytics.invalid/*ingest*']});
  await page.cdp('Fetch.enable', {patterns: [{urlPattern: 'https://analytics.invalid/prefix/hk.js'}]});
  try {
    for (const name of [...pages, 'dnt', 'optout']) {
      const path = '/' + (pages.includes(name) ? name : 'enabled') + '.html';
      const active = name === 'enabled' || name === 'cached';
      const expectedScript = active || name === 'dnt' || name === 'optout';
      const init = await page.cdp('Page.addScriptToEvaluateOnNewDocument', {source: `
        Object.defineProperty(navigator, 'doNotTrack', {value: '${name === 'dnt' ? '1' : '0'}'});
        localStorage.setItem('hk_ignore', '${name === 'optout'}');
        window.fixturePosts = [];
        navigator.sendBeacon = (url, body) => {
          if (new URL(url).pathname === '/prefix/ingest')
            window.fixturePosts.push(fetch('/prefix/ingest', {method: 'POST', body}));
          return true;
        };
      `});
      try {
        views.length = 0;
        await page.goto(base + path, {waitUntil: 'domcontentloaded'});
        assert.equal(await page.evaluate(() => document.querySelectorAll('script[src$="/hk.js"]').length), Number(expectedScript), name);
        if (expectedScript) {
          const paused = (await page.events()).find(event => event.method === 'Fetch.requestPaused');
          assert.ok(paused, name);
          await page.cdp('Fetch.fulfillRequest', {
            requestId: paused.params.requestId, responseCode: 200, body: tracker.toString('base64'),
            responseHeaders: [{name: 'Content-Type', value: 'application/javascript'}],
          });
          await page.waitForFunction(() => window.hk?._bootstrapped, undefined, {timeout: 5000});
        }
        await page.evaluate(async () => {
          window.dispatchEvent(new PageTransitionEvent('pagehide'));
          await Promise.all(window.fixturePosts);
        });
        assert.deepEqual(views, active ? [path] : [], name);
        report.pageviews[name] = views.length;
      } finally {
        await page.cdp('Page.removeScriptToEvaluateOnNewDocument', {identifier: init.identifier});
      }
    }
    await writeFile(join(directory, 'browser.json'), JSON.stringify(report, null, 2) + '\n');
    return report;
  } finally {
    server.close();
    await page.cdp('Fetch.disable');
    await page.cdp('Network.setBlockedURLs', {urls: []});
  }
}
