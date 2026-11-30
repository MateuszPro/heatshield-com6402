'use strict';

// Execute the shipped Swagger transport, not a substitute for its interceptor.
// Node's standard test runner needs no npm installation or browser credentials.
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const test = require('node:test');

globalThis.self = globalThis;
const swaggerDirectory = path.join(__dirname, '..', 'backend', 'heatshield_api', 'swagger');
const vendorDirectory = path.join(swaggerDirectory, 'vendor', 'swagger-ui-dist-5.34.1');
const bundle = require(path.join(vendorDirectory, 'swagger-ui-bundle.js'));
const transport = bundle.plugins.SwaggerClient({ configs: {} }).fn.fetch;
const locationHref = 'http://127.0.0.1:5000/api/docs/';
const fictionalAuthorization = 'Bearer fictional-transport-test-value';
const operations = [
  { path: '/api/health', method: 'get', protected: false, query: [] },
  { path: '/api/requests', method: 'get', protected: true, query: ['status', 'search'] },
  { path: '/api/requests', method: 'post', protected: true, query: [] },
  { path: '/api/requests/{request_id}', method: 'get', protected: true, query: [] },
  { path: '/api/requests/{request_id}', method: 'patch', protected: true, query: [] },
  { path: '/api/requests/{request_id}', method: 'delete', protected: true, query: [] },
];

function config(interactive = true) {
  return { url: '/api/openapi.json', interactive, operations };
}

function interceptor(interactive = true, href = locationHref) {
  return require(path.join(swaggerDirectory, 'request_policy.js')).createInterceptor(config(interactive), href);
}

function response() {
  return new Response('{"ok":true}', {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  });
}

function headerValue(headers, name) {
  const entry = Object.entries(headers).find(([key]) => key.toLowerCase() === name.toLowerCase());
  return entry && entry[1];
}

test('vendored distribution matches every recorded digest and existing version pin', () => {
  const manifest = JSON.parse(fs.readFileSync(path.join(vendorDirectory, 'integrity.json'), 'utf8'));
  assert.equal(manifest.name, 'swagger-ui-dist');
  assert.equal(manifest.version, '5.34.1');
  assert.equal(manifest.license, 'Apache-2.0');
  assert.equal(manifest.source, 'https://registry.npmjs.org/swagger-ui-dist/5.34.1');
  assert.equal(manifest.package_integrity, 'sha512-VSr8fXfI93obYaQicLJbLUKGRxDojj/SfRJDDLCioGTUBj4BK/Nj4eE9jCeCAnJxVLi7iS+08PbiZLyrQKBkJQ==');
  for (const [filename, expected] of Object.entries(manifest.files)) {
    const content = fs.readFileSync(path.join(vendorDirectory, filename));
    assert.equal(content.length, expected.bytes, filename);
    assert.equal(crypto.createHash('sha256').update(content).digest('hex'), expected.sha256, filename);
    assert.equal('sha384-' + crypto.createHash('sha384').update(content).digest('base64'), expected.sri, filename);
  }
  assert.equal(manifest.files['swagger-ui-bundle.js'].sri, 'sha384-XFYN47VzPiDY6qPtxYKg0nqUeW/upo20xf1j2SUE7gT/i35FJB4cuS/71Iegzk8Z');
  assert.equal(manifest.files['swagger-ui.css'].sri, 'sha384-4c3vsE5f+trhFyHrFrLM1fFGUn531NIaC7dcqEWIJdoRQJ5CkJbSuSCwXLpaS1KF');
  const notice = manifest.files['swagger-ui-bundle.js.LICENSE.txt'];
  const normalisation = notice.normalisation;
  assert.equal(normalisation.trailing_whitespace.length, 4);
  assert.equal(normalisation.upstream_sha256, '37eb6e7e59aed57b2c1acf076574b818ea07b74265717e0bd67b59e0baf9abbb');
  const originalLines = fs.readFileSync(path.join(vendorDirectory, 'swagger-ui-bundle.js.LICENSE.txt'), 'utf8').split('\n');
  for (const change of normalisation.trailing_whitespace) {
    assert.match(change.removed, /^[ \t]+$/);
    assert.ok(Number.isInteger(change.line) && change.line >= 1 && change.line <= originalLines.length);
    const line = originalLines[change.line - 1];
    assert.doesNotMatch(line, /[ \t]+\r?$/);
    originalLines[change.line - 1] = line.endsWith('\r')
      ? line.slice(0, -1) + change.removed + '\r'
      : line + change.removed;
  }
  const originalNotice = Buffer.from(originalLines.join('\n'), 'utf8');
  assert.equal(originalNotice.length, normalisation.upstream_bytes);
  assert.equal(crypto.createHash('sha256').update(originalNotice).digest('hex'), normalisation.upstream_sha256);
  assert.equal('sha384-' + crypto.createHash('sha384').update(originalNotice).digest('base64'), normalisation.upstream_sri);
});

test('actual installed Swagger transport stops before fetch when an interceptor throws or rejects', async () => {
  let sends = 0;
  for (const reject of [() => { throw new Error('blocked test request'); }, async () => { throw new Error('blocked test request'); }]) {
    await assert.rejects(transport({
      url: 'http://127.0.0.1/api/requests',
      headers: { Authorization: fictionalAuthorization },
      requestInterceptor: reject,
      userFetch: async () => { sends++; return response(); },
    }), /blocked test request/);
  }
  assert.equal(sends, 0);
});

test('actual installed Swagger transport passes interceptor redirect and credential settings directly to fetch', async () => {
  let observed;
  await transport({
    url: 'http://127.0.0.1/api/requests',
    method: 'POST',
    headers: { Authorization: fictionalAuthorization },
    requestInterceptor: request => {
      request.credentials = 'omit';
      request.redirect = 'error';
      return request;
    },
    userFetch: async (url, request) => {
      observed = { url, method: request.method, credentials: request.credentials, redirect: request.redirect };
      return response();
    },
  });
  assert.deepEqual(observed, {
    url: 'http://127.0.0.1/api/requests', method: 'POST', credentials: 'omit', redirect: 'error',
  });
});

test('read-only policy allows only the static contract, stripping any credentials', () => {
  const apply = interceptor(false);
  const result = apply({ url: '/api/openapi.json', headers: { Authorization: fictionalAuthorization, Cookie: 'fictional=value' } });
  assert.equal(result.method, 'GET');
  assert.equal(result.credentials, 'omit');
  assert.equal(result.redirect, 'error');
  assert.equal(headerValue(result.headers, 'Authorization'), undefined);
  assert.equal(headerValue(result.headers, 'Cookie'), undefined);
  assert.equal(headerValue(result.headers, 'Accept'), 'application/json');
  assert.throws(() => apply({ url: '/api/health', method: 'GET', headers: {} }));
  assert.throws(() => apply({ url: '/api/requests', method: 'POST', headers: {} }));
});

test('interactive static-contract and public health requests never carry bearer or cookie headers', () => {
  for (const url of ['/api/openapi.json', '/api/health']) {
    const result = interceptor()({ url, method: 'GET', headers: { authorization: fictionalAuthorization, Cookie: 'fictional=value', 'X-Unrelated': 'remove' } });
    assert.equal(result.credentials, 'omit');
    assert.equal(result.redirect, 'error');
    assert.equal(headerValue(result.headers, 'Authorization'), undefined);
    assert.equal(headerValue(result.headers, 'Cookie'), undefined);
    assert.equal(headerValue(result.headers, 'X-Unrelated'), undefined);
  }
});

for (const [method, url] of [
  ['GET', '/api/requests?status=open&search=Fictional%20Resident'],
  ['POST', '/api/requests'],
  ['GET', '/api/requests/42'],
  ['PATCH', '/api/requests/42'],
  ['DELETE', '/api/requests/42'],
]) {
  test(`interactive policy permits documented ${method} ${url.split('?')[0]} with in-memory bearer credentials`, async () => {
    let sends = 0;
    await transport({
      url, method,
      headers: { Authorization: fictionalAuthorization, 'Content-Type': 'application/json', Cookie: 'fictional=value', 'X-Injected': 'remove' },
      body: method === 'POST' || method === 'PATCH' ? '{}' : undefined,
      requestInterceptor: interceptor(),
      userFetch: async (target, request) => {
        sends++;
        assert.equal(new URL(target, locationHref).origin, new URL(locationHref).origin);
        assert.equal(request.method.toUpperCase(), method);
        assert.equal(headerValue(request.headers, 'Authorization'), fictionalAuthorization);
        assert.equal(headerValue(request.headers, 'Cookie'), undefined);
        assert.equal(headerValue(request.headers, 'X-Injected'), undefined);
        assert.equal(request.credentials, 'omit');
        assert.equal(request.redirect, 'error');
        return response();
      },
    });
    assert.equal(sends, 1);
  });
}

for (const [label, url, method = 'GET'] of [
  ['foreign origin', 'https://example.invalid/api/requests'],
  ['different local port', 'http://127.0.0.1:5001/api/requests'],
  ['protocol-relative foreign origin', '//example.invalid/api/requests'],
  ['embedded URL credentials', 'http://user:fictional@127.0.0.1:5000/api/requests'],
  ['URL fragment', '/api/requests#fragment'],
  ['backslash target', '/api\\requests'],
  ['non-HTTP target', 'javascript:alert(1)'],
  ['malformed URL', 'http://[not-an-ip]/api/requests'],
  ['unrelated local asset', '/api/docs/assets/swagger-ui-bundle.js'],
  ['undocumented path', '/api/unknown'],
  ['undocumented method', '/api/requests', 'PUT'],
  ['read operation wrong method', '/api/health', 'POST'],
  ['static contract write', '/api/openapi.json', 'POST'],
  ['static contract configuration query', '/api/openapi.json?url=https://example.invalid/spec'],
  ['undocumented operation query', '/api/requests?url=https://example.invalid/spec'],
  ['non-numeric path identifier', '/api/requests/not-a-number'],
  ['extra path segments', '/api/requests/42/unrelated'],
  ['encoded separator', '/api/requests%2f42'],
  ['double-encoded separator', '/api/requests%252f42'],
  ['dot-segment unlisted target', '/api/requests/../unrelated'],
  ['encoded dot-segment unlisted target', '/api/requests/%2e%2e/unrelated'],
  ['encoded configuration query', '/api/requests?%75rl=https://example.invalid/spec'],
  ['encoded authority delimiter', 'http://127.0.0.1:5000%40evil.example/api/requests'],
  ['implicit HEAD method', '/api/requests', 'HEAD'],
  ['implicit OPTIONS method', '/api/requests', 'OPTIONS'],
]) {
  test(`interactive policy rejects ${label} before actual Swagger transport can fetch`, async () => {
    let sends = 0;
    const apply = interceptor();
    await assert.rejects(transport({
      url, method,
      headers: { Authorization: fictionalAuthorization },
      requestInterceptor: apply,
      userFetch: async () => { sends++; return response(); },
    }));
    assert.equal(sends, 0);
  });
}

test('protected calls without an entered JWT remain unauthenticated', () => {
  const request = interceptor()({ url: '/api/requests', method: 'GET', headers: {} });
  assert.equal(headerValue(request.headers, 'Authorization'), undefined);
});

test('same-origin absolute API targets preserve the local origin', () => {
  const request = interceptor()({ url: 'http://127.0.0.1:5000/api/requests/7', method: 'GET', headers: {} });
  assert.equal(new URL(request.url, locationHref).origin, 'http://127.0.0.1:5000');
});

test('actual Swagger policy and native fetch refuse redirects before contacting an unrelated destination', async () => {
  const seen = [];
  const server = http.createServer((request, reply) => {
    seen.push({ path: request.url, hasAuthorization: Boolean(request.headers.authorization) });
    if (request.url === '/api/requests') {
      reply.writeHead(302, { Location: '/unrelated' });
    } else {
      reply.writeHead(200, { 'Content-Type': 'application/json' });
    }
    reply.end('{}');
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  try {
    const origin = `http://127.0.0.1:${server.address().port}`;
    const apply = interceptor(true, `${origin}/api/docs/`);
    await assert.rejects(transport({
      url: `${origin}/api/requests`, method: 'GET',
      headers: { Authorization: fictionalAuthorization },
      requestInterceptor: apply,
    }));
    assert.deepEqual(seen, [{ path: '/api/requests', hasAuthorization: true }]);
  } finally {
    await new Promise(resolve => server.close(resolve));
  }
});

test('URL normalisation still applies public-operation credential stripping', async () => {
  let observed;
  await transport({
    url: '/api/requests/../health', method: 'GET',
    headers: { Authorization: fictionalAuthorization },
    requestInterceptor: interceptor(),
    userFetch: async (url, request) => {
      observed = { url, hasAuthorization: Boolean(headerValue(request.headers, 'Authorization')) };
      return response();
    },
  });
  assert.deepEqual(observed, { url: 'http://127.0.0.1:5000/api/health', hasAuthorization: false });
});

// Build the execution allowlist from the checked-in contract.
const specification = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'docs', 'openapi.json'), 'utf8'));
const documentedOperations = [];
for (const [route, item] of Object.entries(specification.paths)) {
  for (const method of ['get', 'post', 'patch', 'delete']) {
    if (!item[method]) continue;
    const operation = item[method];
    const parameters = [...(item.parameters || []), ...(operation.parameters || [])].map(parameter =>
      parameter.$ref ? specification.components.parameters[parameter.$ref.split('/').pop()] : parameter);
    documentedOperations.push({ path: route, method,
      protected: Boolean((operation.security || specification.security).length),
      query: parameters.filter(parameter => parameter.in === 'query').map(parameter => parameter.name) });
  }
}
for (const [method, route, body = ['GET', 'DELETE'].includes(method) ? undefined : '{}'] of [
  ['POST', '/api/centres/location/lookup'],
  ['POST', '/api/centres'], ['PATCH', '/api/centres/7'],
  ['POST', '/api/centres/7/reopen'], ['DELETE', '/api/centres/7'],
  ['GET', '/api/centres?archived=true'],
  ['GET', '/api/requests/7/emergency-flags'], ['POST', '/api/emergency-flags/3/close'],
  ['GET', '/api/requests/7/location'], ['PATCH', '/api/requests/7/location'],
  ['GET', '/api/audit?action=booking.created&page=1'], ['GET', '/api/audit/7'],
  ['GET', '/api/bookings?status=active&centre_id=2'],
  ['PATCH', '/api/requests/7', '{"priority":"high","expected_request_updated_at":"2026-11-30T13:00:00+01:00"}'],
  ['DELETE', '/api/requests/7?expected_request_updated_at=2026-11-30T13%3A00%3A00%2B01%3A00'],
]) {
  test(`real Swagger transport permits documented operation ${method} ${route}`, async () => {
    const apply = require(path.join(swaggerDirectory, 'request_policy.js')).createInterceptor(
      { url: '/api/openapi.json', interactive: true, operations: documentedOperations }, locationHref);
    let sends = 0;
    await transport({ url: route, method,
      headers: { Authorization: fictionalAuthorization, Cookie: 'fictional=value', 'Content-Type': 'application/json' },
      body, requestInterceptor: apply,
      userFetch: async (target, request) => {
        sends++;
        assert.equal(new URL(target, locationHref).origin, new URL(locationHref).origin);
        assert.equal(new URL(target, locationHref).search, new URL(route, locationHref).search);
        assert.equal(request.method, method);
        assert.equal(request.body, body);
        assert.equal(headerValue(request.headers, 'Authorization'), fictionalAuthorization);
        assert.equal(headerValue(request.headers, 'Cookie'), undefined);
        assert.equal(request.credentials, 'omit');
        assert.equal(request.redirect, 'error');
        return response();
      },
    });
    assert.equal(sends, 1);
    assert.throws(() => apply({ url: 'https://example.invalid' + route, method, headers: {} }));
    assert.throws(() => apply({ url: route.split('?')[0] + '?configUrl=https://example.invalid', method, headers: {} }));
  });
}
