import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readStream } from '../client/assets/stream.mjs';

test('final libera la interfaz aunque el servidor mantenga la conexión abierta', {timeout: 1500}, async () => {
  const body = new ReadableStream({
    start(controller) {
      for (const fragment of [': latido\n\nevent: traza\ndata: {}\n\n', 'event: final\r', '\ndata: {"ok":true}\r\n\r', '\n']) {
        controller.enqueue(new TextEncoder().encode(fragment));
      }
    },
  });
  const events = [];
  await readStream(new Response(body, {headers: {'Content-Type': 'text/event-stream'}}),
    (...event) => events.push(event));
  assert.deepEqual(events, [['traza', {}], ['final', {ok: true}]]);
});

test('el rechazo de la autenticación no inicia la lectura SSE', async () => {
  await assert.rejects(readStream(new Response('', {status: 401}), assert.fail), /401/);
});
