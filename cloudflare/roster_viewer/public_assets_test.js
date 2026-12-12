import worker from './worker.js';

function assert(value, message) {
  if (!value) throw new Error(message);
}
const context = { waitUntil() {} };
const request = (path, options = {}) => worker.fetch(new Request('https://viewer.fixture' + path, options), {}, context);

Deno.test('public HTML references actual content hashes; only exact versions are immutable', async () => {
  const seen = new Set();
  for (const path of ['/', '/view', '/support', '/?guest=1']) {
    const page = await request(path);
    assert(page.status === 200, path);
    assert(page.headers.get('Cache-Control').includes('no-store'), 'HTML must remain private and fresh');
    const html = await page.text();
    const resources = [...html.matchAll(/(?:src|href)="(\/(?:viewer\.(?:css|js)|theme-bootstrap\.js|support-feedback\.js)\?v=([a-f0-9]{64}))"/g)];
    assert(resources.length === 3, 'All stylesheet/script references need a digest: ' + path);
    for (const [, url, hash] of resources) {
      if (seen.has(url)) continue;
      seen.add(url);
      const asset = await request(url);
      assert(asset.status === 200, url);
      const bytes = await asset.arrayBuffer();
      const actual = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)), byte => byte.toString(16).padStart(2, '0')).join('');
      assert(actual === hash, 'Hash must cover the exact served bytes');
      assert(asset.headers.get('Cache-Control') === 'public, max-age=31536000, immutable', 'Versioned content is immutable');
      assert(asset.headers.get('ETag') === '"sha256-' + hash + '"', 'ETag must identify content');
      assert(!asset.headers.has('Set-Cookie'), 'Public assets must not create sessions');
      const head = await request(url, {method: 'HEAD'});
      assert(head.status === 200 && (await head.text()) === '', 'HEAD must have no body');
      assert(head.headers.get('ETag') === asset.headers.get('ETag'), 'HEAD metadata matches GET');
      const alias = await request(url.split('?')[0]);
      assert(alias.headers.get('Cache-Control').includes('no-store'), 'Unversioned aliases cannot be immutable');
      assert((await alias.arrayBuffer()).byteLength === bytes.byteLength, 'Existing aliases remain usable');
      for (const invalid of [url.replace(hash, '0'.repeat(64)), url + '&extra=1', url + '&v=' + hash]) {
        const stale = await request(invalid);
        assert(stale.status === 404 && stale.headers.get('Cache-Control').includes('no-store'), 'Unknown version must not cache current bytes under an old URL');
      }
      const post = await request(url, {method: 'POST'});
      assert(post.status === 405 && post.headers.get('Cache-Control').includes('no-store'), 'Assets reject mutation methods');
    }
  }
  assert(seen.size === 4, 'Only four bounded public text assets');
});

Deno.test('auth, encrypted share API and failures never inherit static asset caching', async () => {
  for (const [path, method] of [['/auth/status', 'GET'], ['/api/view', 'POST'], ['/auth/guest/start', 'POST'], ['/viewer.js?v=invalid', 'GET']]) {
    const result = await request(path, {method});
    assert(result.headers.get('Cache-Control').includes('no-store'), 'Sensitive response must not be cached: ' + path);
  }
});
