import assert from 'node:assert/strict';
import { test } from 'node:test';
import mesa from '../api/mesa.mjs';

const call = (path, init) => mesa.fetch(new Request('https://mesa.example' + path, init));

test('el archivo y la evaluación funcionan sin backend', async t => {
  t.mock.method(globalThis, 'fetch', () => assert.fail('el modo archivo llamó al backend'));
  const archive = await call('/api/mesa?recurso=archivo');
  assert.match(archive.headers.get('content-type'), /^text\/event-stream/);
  const stream = await archive.text();
  assert.equal((stream.match(/^event: traza$/gm) ?? []).length, 6);
  const frames = stream.trim().split('\n\n').map(frame => JSON.parse(frame.split('\ndata: ')[1]));
  const evidence = frames.find(frame => frame.tipo === 'evidencia').datos.registros;
  assert.equal(evidence.length, 4);
  assert.ok(evidence.every(row => Date.parse(row.fecha_publicacion) <= Date.parse(frames[0].solicitud.as_of)));
  assert.equal(frames.at(-1).propuesta.impacto_esperado.impacto_monetario, 66625);

  const evaluation = await (await call('/api/evaluacion')).json();
  assert.equal(evaluation.antes.reuniones.length, 15);
  assert.equal(evaluation.despues.reuniones.length, 15);
});

test('la previsión se cierra sin origen configurado', async t => {
  const previous = process.env.MESA_BACKEND_URL;
  delete process.env.MESA_BACKEND_URL;
  t.after(() => { if (previous !== undefined) process.env.MESA_BACKEND_URL = previous; });
  assert.equal((await (await call('/api/health')).json()).vivo_habilitado, false);
  assert.equal((await call('/api/previsiones', {method: 'POST'})).status, 503);
  assert.equal((await call('/api/previsiones')).status, 405);
  assert.equal((await call('/api/mesa?recurso=arbitrario')).status, 404);
});

test('reenvía solo al backend HTTPS y conserva el stream', async t => {
  const previous = process.env.MESA_BACKEND_URL;
  process.env.MESA_BACKEND_URL = 'https://api.example/fase2/';
  t.after(() => {
    if (previous === undefined) delete process.env.MESA_BACKEND_URL;
    else process.env.MESA_BACKEND_URL = previous;
  });

  const upstream = t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(url.href, 'https://api.example/fase2/api/previsiones');
    assert.equal(options.headers.authorization, 'Bearer token-ficticio');
    assert.equal(options.headers['x-mesa-demo-token'], undefined);
    assert.equal(options.headers['idempotency-key'], 'identificador-de-prueba');
    assert.equal(options.redirect, 'error');
    assert.deepEqual(JSON.parse(options.body.toString()), {modo: 'hibrido'});
    return new Response('event: final\ndata: {}\n\n', {headers: {'Content-Type': 'text/event-stream'}});
  });

  assert.equal((await call('/api/previsiones', {method: 'POST'})).status, 401);
  const headers = {Authorization: 'Bearer token-ficticio', 'Idempotency-Key': 'identificador-de-prueba'};
  assert.equal((await call('/api/previsiones', {method: 'POST', headers, body: 'x'.repeat(4097)})).status, 413);
  const casos = [
    headers,
    {'X-Mesa-Demo-Token': 'token-ficticio', 'Idempotency-Key': headers['Idempotency-Key']},
    {...headers, Authorization: 'Bearer credencial-de-entrada', 'X-Mesa-Demo-Token': 'token-ficticio'},
  ];
  for (const cabeceras of casos) {
    const result = await call('/api/previsiones', {method: 'POST', headers: cabeceras, body: '{"modo":"hibrido"}'});
    assert.equal(result.headers.get('content-type'), 'text/event-stream');
    assert.match(await result.text(), /^event: final/);
  }

  process.env.MESA_BACKEND_URL = 'http://api.example';
  assert.equal((await call('/api/previsiones', {method: 'POST', headers})).status, 502);
  assert.equal(upstream.mock.callCount(), 3);
});
