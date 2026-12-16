import { readFile } from 'node:fs/promises';
import { setTimeout as wait } from 'node:timers/promises';

const limits = 4096;
const marketEvaluation = 'historico_groq_2025-01-01_2026-11-30';
const root = new URL('../', import.meta.url);
const json = async path => JSON.parse(await readFile(new URL(path, root), 'utf8'));
const error = (status, message) => Response.json({error: message}, {status, headers: {'Cache-Control': 'no-store'}});

function packet(name, payload) {
  return `event: ${name}\ndata: ${JSON.stringify(payload)}\n\n`;
}

async function archived() {
  const archive = await json('server/modules/engine/infrastructure/data/ejemplo_flujo_fed_2026-12-09.json');
  const copy = await json('server/modules/data_plane/infrastructure/data/fed_2026-12-09.json');
  const cutoff = Date.parse(archive.solicitud.as_of);
  const references = new Set(archive.propuesta.referencias);
  const records = copy.evidencias.filter(record => references.has(record.source_id)
    && Date.parse(record.fecha_publicacion) <= cutoff).map(record => record.tipo === 'cifra'
      ? {...record, tipo: 'macro'}
      : {...record, titulo: record.tipo === 'acta' ? 'Acta del FOMC' : 'Comunicado del FOMC'});
  const encoder = new TextEncoder();
  const cancel = new AbortController();
  const stream = new ReadableStream({
    async start(controller) {
      const emit = (name, data) => controller.enqueue(encoder.encode(packet(name, data)));
      try {
        emit('inicio', {modo: 'archivo', solicitud: archive.solicitud});
        let previous;
        for (const event of archive.eventos) {
          const time = Date.parse(event.instante);
          if (previous !== undefined) await wait(Math.min(650, Math.max(0, time - previous)), undefined, {signal: cancel.signal});
          previous = time;
          const datos = event.tipo === 'evidencia' ? {...event.datos, registros: records} : event.datos;
          emit('traza', {...event, datos});
        }
        const summary = archive.eventos.find(event => event.tipo === 'resultado').datos;
        emit('final', {...summary, propuesta: archive.propuesta, dictamen: archive.dictamen});
        controller.close();
      } catch (reason) {
        if (!cancel.signal.aborted) controller.error(reason);
      }
    },
    cancel() { cancel.abort(); },
  });
  return new Response(stream, {headers: {
    'Content-Type': 'text/event-stream; charset=utf-8', 'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no',
  }});
}

async function evaluation() {
  const [antes, despues] = await Promise.all([
    json(`evals/resultados/${marketEvaluation}_antes_mejoras.json`),
    json(`evals/resultados/${marketEvaluation}.json`),
  ]);
  return Response.json({antes, despues}, {headers: {'Cache-Control': 'public, max-age=300'}});
}

function backendUrl() {
  const value = process.env.MESA_BACKEND_URL;
  if (!value) return null;
  const url = new URL(value);
  if (url.protocol !== 'https:' || url.username || url.password || !/^\/(?:[A-Za-z0-9_-]+\/)*$/.test(url.pathname) || url.search || url.hash) {
    throw new Error('MESA_BACKEND_URL debe ser una URL base HTTPS.');
  }
  return url;
}

async function relay(request, route) {
  const backend = backendUrl();
  if (!backend) {
    if (route === 'health') return Response.json({estado: 'ok', vivo_habilitado: false}, {headers: {'Cache-Control': 'no-store'}});
    return error(503, 'Modo en vivo deshabilitado.');
  }

  const headers = {};
  let body;
  if (request.method === 'POST') {
    const demoToken = request.headers.get('x-mesa-demo-token');
    const authorization = demoToken ? `Bearer ${demoToken}` : request.headers.get('authorization');
    if (!authorization) return error(401, 'Token de demo incorrecto o ausente.');
    headers.authorization = authorization;
    const idempotency = request.headers.get('idempotency-key');
    if (idempotency) headers['idempotency-key'] = idempotency;
    headers['content-type'] = 'application/json';
    const declared = Number(request.headers.get('content-length'));
    if (declared > limits) return error(413, 'Solicitud demasiado grande.');
    const reader = request.body?.getReader();
    const chunks = [];
    let bytes = 0;
    if (reader) {
      while (true) {
        const {done, value} = await reader.read();
        if (done) break;
        bytes += value.byteLength;
        if (bytes > limits) {
          await reader.cancel();
          return error(413, 'Solicitud demasiado grande.');
        }
        chunks.push(value);
      }
    }
    body = Buffer.concat(chunks);
  }

  const response = await fetch(new URL(`api/${route}`, backend), {
    method: request.method, headers, body, redirect: 'error', signal: request.signal,
  });
  return new Response(response.body, {status: response.status, headers: {
    'Content-Type': response.headers.get('content-type') ?? 'application/json',
    'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no',
  }});
}

export default {
  async fetch(request) {
    const url = new URL(request.url);
    const route = url.pathname === '/api/mesa' ? url.searchParams.get('recurso') : url.pathname.replace(/^\/api\//, '');
    if (!['archivo', 'evaluacion', 'health', 'previsiones'].includes(route)) return error(404, 'Ruta desconocida.');
    if (request.method !== (route === 'previsiones' ? 'POST' : 'GET')) return error(405, 'Método no permitido.');
    try {
      if (route === 'archivo') return await archived();
      if (route === 'evaluacion') return await evaluation();
      return await relay(request, route);
    } catch {
      if (route === 'health') {
        return Response.json({estado: 'degradado', vivo_habilitado: false}, {headers: {'Cache-Control': 'no-store'}});
      }
      return error(502, 'El servicio no respondió.');
    }
  },
};
