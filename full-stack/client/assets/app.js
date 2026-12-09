const $ = id => document.getElementById(id);
const fmt = (value, options) => new Intl.NumberFormat('es-AR', options).format(value);
const pct = value => fmt(value, {style: 'percent', maximumFractionDigits: 1});
const decimal = value => fmt(value, {maximumFractionDigits: 3});
const signed = value => fmt(value, {signDisplay: 'exceptZero', maximumFractionDigits: 2});
const money = (value, currency) => fmt(value, {style: 'currency', currency, currencyDisplay: 'code'});
const direction = {mantener: 'Mantener', subida: 'Subida', bajada: 'Bajada'};
const verdict = {aprobado: 'Aprobado', con_observaciones: 'Con observaciones', rechazado: 'Rechazado', no_auditado: 'Sin auditar', no_disponible: 'Auditor no disponible'};
const form = $('live-form');
let currentRun;
let reports;
let liveEnabled = false;

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function table(headers, rows) {
  const node = element('table');
  const heading = node.createTHead().insertRow();
  for (const label of headers) {
    const cell = element('th', label);
    cell.scope = 'col';
    heading.append(cell);
  }
  const body = node.createTBody();
  for (const row of rows) {
    const line = body.insertRow();
    for (const value of row) line.insertCell().textContent = value ?? '—';
  }
  return node;
}

function status(message, error = false) {
  $('status').textContent = message;
  $('status').classList.toggle('error', error);
}

function updateMode() {
  const live = $('mode').value === 'vivo';
  form.hidden = !live;
  for (const field of form.elements) field.disabled = !live || !liveEnabled || Boolean(currentRun);
  $('mode').disabled = Boolean(currentRun);
  $('stop').hidden = !currentRun;
  $('start').disabled = Boolean(currentRun) || (live && !liveEnabled);
  $('start').textContent = live ? 'Ejecutar previsión' : 'Reproducir caso';
  $('trace-title').textContent = live ? 'Eventos en directo' : 'Traza archivada';
  $('mode-note').textContent = live
    ? (liveEnabled ? 'Consulta nueva mediante MCP, modelo y auditor A2A.' : 'Modo en vivo deshabilitado en este servidor.')
    : 'Caso guardado del 9 dic 2026. Se reproducen eventos registrados a ritmo acelerado.';
}

function reset() {
  for (const id of ['metrics', 'impact', 'rationale', 'trace', 'market']) $(id).replaceChildren();
  for (const [id, message] of [
    ['distribution', 'Disponible al terminar la ejecución.'],
    ['sources', 'Disponible al recibir la evidencia.'],
    ['audit', 'Pendiente de dictamen.'],
  ]) $(id).replaceChildren(element('p', message));
  $('metrics').hidden = true;
  $('context').hidden = true;
  $('market-panel').hidden = true;
}

function renderMarket(data) {
  const target = $('market');
  const expectation = data.expectativa;
  $('market-panel').hidden = false;
  target.replaceChildren(element('p', `Corte ${data.as_of}`));
  if (data.aviso) target.append(element('p', data.aviso, 'sub'));
  if (!expectation) {
    target.append(element('p', 'Sin cotizaciones elegibles para este corte.'));
    return;
  }
  const source = element('a', 'Ver contrato en Polymarket');
  try {
    const url = new URL(expectation.url);
    if (url.protocol === 'https:' && url.hostname === 'polymarket.com') {
      source.href = url.href;
      source.target = '_blank';
      source.rel = 'noopener noreferrer';
    }
  } catch { /* El enlace es opcional. */ }
  target.append(source);
  if (data.estado === 'cache') target.append(element('p', 'Cotizaciones recuperadas de caché.', 'sub'));
  target.append(table(['Dirección', 'Probabilidad implícita'], Object.entries(data.probabilidad_por_direccion)
    .map(([key, probability]) => [direction[key], pct(probability)])));
  target.append(table(['Contrato', 'Precio', 'Probabilidad implícita', 'Observado en UTC'], expectation.escenarios
    .map(row => [row.contrato, decimal(row.precio), pct(row.probabilidad_implicita), row.observado_en])));
}

function renderEvidence(records, references) {
  const target = $('sources');
  target.replaceChildren();
  for (const record of records) {
    const item = element('article', undefined, 'source');
    const title = record.indicador ?? record.titulo ?? record.source_id;
    const link = element('a', title);
    try {
      const url = new URL(record.url);
      if (url.protocol === 'https:' || url.protocol === 'http:') {
        link.href = url.href;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
      }
    } catch { /* El registro sigue visible si la fuente carece de URL válida. */ }
    const publication = record.fecha_publicacion ?? record.disponible_desde ?? 'sin fecha registrada';
    item.append(link, element('p', [
      record.periodo, typeof record.valor === 'number' ? `${decimal(record.valor)} ${record.unidad}` : null,
      record.base_comparacion, publication, references?.includes(record.source_id) ? 'Citada por el analista' : null,
    ].filter(Boolean).join(' · '), 'sub'));
    if (record.fragmento) {
      const details = element('details');
      details.append(element('summary', 'Fragmento de la fuente'), element('p', record.fragmento));
      item.append(details);
    }
    target.append(item);
  }
  if (!records.length) target.append(element('p', 'Sin registros de evidencia disponibles.'));
}

function renderAudit(state, audit) {
  const target = $('audit');
  target.replaceChildren(element('p', verdict[state] ?? state, `pill ${state === 'aprobado' ? '' : 'alert'}`));
  if (!audit) return;
  if (audit.verificaciones) {
    const checks = audit.verificaciones;
    target.append(element('p', `${checks.filter(check => check.estado === 'verificada').length} de ${checks.length} cifras verificadas`));
    if (checks.length) {
      const details = element('details');
      details.append(element('summary', 'Verificación por fuente'));
      for (const check of checks) details.append(element('p', `${check.estado} · ${check.source_id}`));
      target.append(details);
    }
  }
  for (const observation of audit.observaciones ?? []) {
    target.append(element('p', `${observation.severidad} · ${observation.mensaje}`));
    if (observation.source_id) target.append(element('small', observation.source_id));
  }
}

function renderResult(result, request, evidence) {
  const proposal = result.propuesta;
  const currency = request.cartera.moneda;
  const expected = proposal.impacto_esperado;
  const metrics = $('metrics');
  for (const [label, value] of [
    ['Dirección más probable', direction[proposal.direccion]],
    ['Cambio esperado', `${signed(proposal.cambio_esperado_pb)} pb`],
    ['Impacto esperado', expected ? money(expected.impacto_monetario, currency) : '—'],
  ]) {
    const card = element('div', undefined, 'card');
    card.append(element('small', label), element('strong', value, 'metric'));
    metrics.append(card);
  }
  metrics.hidden = false;
  const scenarios = new Map(proposal.escenarios.map(scenario => [scenario.cambio_pb, scenario]));
  const chart = $('distribution');
  chart.replaceChildren();
  for (let change = -100; change <= 100; change += 25) {
    const probability = scenarios.get(change)?.probabilidad ?? 0;
    const bar = element('meter');
    bar.max = 1;
    bar.value = probability;
    bar.setAttribute('aria-label', `${signed(change)} puntos básicos`);
    const row = element('div', undefined, 'bar-row');
    row.append(element('span', `${signed(change)} pb`), bar, element('span', pct(probability)));
    chart.append(row);
  }
  const rows = [...scenarios.values()].sort((a, b) => a.cambio_pb - b.cambio_pb).map(scenario => [
    `${signed(scenario.cambio_pb)} pb`, pct(scenario.probabilidad),
    scenario.sensibilidad ? `${signed(scenario.sensibilidad.impacto_pct)} %` : '—',
    scenario.sensibilidad ? money(scenario.sensibilidad.impacto_monetario, currency) : '—',
  ]);
  $('impact').replaceChildren(table(['Escenario', 'Probabilidad', 'Δ valor', 'Impacto'], rows));
  $('rationale').textContent = proposal.razonamiento;
  renderEvidence(evidence, proposal.referencias);
  renderAudit(result.estado, result.dictamen);
}

const traceLabels = {
  solicitud: 'Solicitud recibida', evidencia: 'Evidencia MCP', mercado: 'Expectativa de Polymarket', respaldo: 'Proveedor de respaldo',
  correccion: 'Corrección del analista', propuesta: 'Propuesta del modelo', calibracion: 'Calibración',
  sensibilidad: 'Sensibilidad de cartera', dictamen: 'Auditoría A2A', resultado: 'Resultado', error: 'Error',
};

function renderTrace(event) {
  const data = event.datos;
  const node = element('li');
  node.append(element('strong', traceLabels[event.tipo] ?? event.tipo));
  const tokens = Number.isFinite(data.tokens_entrada) && Number.isFinite(data.tokens_salida)
    ? `${decimal(data.tokens_entrada + data.tokens_salida)} tokens` : null;
  const detail = [
    event.instante, event.duracion_ms != null ? `${decimal(event.duracion_ms)} ms` : null,
    data.modelo, tokens, verdict[data.estado],
    data.protocolo_ms != null ? `${decimal(data.protocolo_ms)} ms de protocolo` : null,
    data.mensaje,
  ].filter(Boolean);
  node.append(element('small', detail.join(' · ')));
  $('trace').append(node);
}

async function readStream(response, receive) {
  if (!response.ok) throw new Error((await response.json().catch(() => ({}))).error ?? `HTTP ${response.status}`);
  if (!response.headers.get('content-type')?.startsWith('text/event-stream')) throw new Error('Respuesta SSE inválida.');
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = '';
  try {
    while (true) {
      const {done, value} = await reader.read();
      if (done) break;
      buffer += value;
      let end;
      while ((end = buffer.indexOf('\n\n')) !== -1) {
        const lines = buffer.slice(0, end).split('\n');
        buffer = buffer.slice(end + 2);
        const name = lines.find(line => line.startsWith('event: '))?.slice(7);
        if (name) receive(name, JSON.parse(lines.filter(line => line.startsWith('data: ')).map(line => line.slice(6)).join('\n')));
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

form.addEventListener('submit', async event => {
  event.preventDefault();
  if (currentRun) return;
  const live = $('mode').value === 'vivo';
  if (live && !liveEnabled) return;
  const fields = new FormData(form);
  const controller = new AbortController();
  currentRun = controller;
  reset();
  updateMode();
  status(live ? 'Ejecución en vivo en curso…' : 'Reproduciendo la ejecución archivada…');
  let request;
  let evidence = [];
  let finished = false;
  try {
    const options = {signal: controller.signal};
    if (live) {
      options.method = 'POST';
      options.headers = {'Content-Type': 'application/json', Authorization: `Bearer ${fields.get('token')}`};
      options.body = JSON.stringify({
        fecha_reunion: fields.get('fecha_reunion'), as_of: fields.get('as_of'), modo: fields.get('modo'),
        cartera: {valor_mercado: Number(fields.get('valor')), duracion_modificada: Number(fields.get('duracion'))},
      });
    }
    const response = await fetch(live ? '/api/previsiones' : '/api/archivo', options);
    await readStream(response, (name, payload) => {
      if (name === 'inicio') {
        request = payload.solicitud;
        $('context').textContent = [
          live ? 'En vivo' : 'Archivada', request.run_id, `Reunión ${request.fecha_reunion}`, `Corte ${request.as_of}`,
          `Cartera supuesta ${money(request.cartera.valor_mercado, request.cartera.moneda)}`,
          `Duración modificada ${decimal(request.cartera.duracion_modificada)}`,
        ].join(' · ');
        $('context').hidden = false;
      }
      if (name === 'traza') {
        renderTrace(payload);
        if (payload.tipo === 'evidencia') {
          evidence = payload.datos.registros ?? [];
          renderEvidence(evidence);
        }
        if (payload.tipo === 'mercado') renderMarket(payload.datos);
        if (payload.tipo === 'dictamen') renderAudit(payload.datos.estado, payload.datos);
        if (payload.tipo === 'error') throw new Error(payload.datos.mensaje);
      }
      if (name === 'final') {
        renderResult(payload, request, evidence);
        finished = true;
      }
    });
    if (!finished) throw new Error('La conexión terminó antes del resultado.');
    status(live ? 'Ejecución en vivo completada.' : 'Reproducción archivada completada.');
  } catch (error) {
    status(controller.signal.aborted ? 'Ejecución detenida.' : error.message, !controller.signal.aborted);
  } finally {
    currentRun = undefined;
    updateMode();
  }
});

function renderEvaluation() {
  const {antes, despues} = reports;
  $('eval-context').textContent = `${despues.proveedor} · intervalo ${despues.intervalo.join(' a ')} · decisión real a partir de DFEDTARU`;
  const series = [
    ['Analista antes', antes.resumen.analista], ['Analista después', despues.resumen.analista],
    ['Persistencia', despues.resumen.persistencia], ['Inercia', despues.resumen.inercia],
  ];
  $('eval-summary').replaceChildren(table(
    ['Método', 'Casos', 'Acierto dirección', 'P(resultado real)', 'Brier', 'Error esperado (pb)'],
    series.map(([label, row]) => [label, row.n, pct(row.acierto_direccion), pct(row.prob_real_media),
      decimal(row.brier_medio), decimal(row.error_esperado_medio_pb)]),
  ));
  const rows = reports[$('version').value].reuniones.map(row => [
    row.reunion, signed(row.real_pb), row.cambio_esperado_pb == null ? '—' : signed(row.cambio_esperado_pb),
    row.analista ? (row.analista.acierto_direccion ? 'Sí' : 'No') : '—',
    row.analista ? pct(row.analista.prob_real) : '—', row.analista ? decimal(row.analista.brier) : '—',
    verdict[row.dictamen] ?? row.dictamen, row.segundos == null ? '—' : decimal(row.segundos), row.tokens,
  ]);
  $('eval-meetings').replaceChildren(table(
    ['Reunión', 'Real (pb)', 'Esperado (pb)', 'Dirección correcta', 'P(real)', 'Brier', 'Dictamen', 'Segundos', 'Tokens'], rows,
  ));
}

function selectTab(evaluation) {
  $('forecast').hidden = evaluation;
  $('evaluation').hidden = !evaluation;
  $('forecast-tab').setAttribute('aria-pressed', !evaluation);
  $('eval-tab').setAttribute('aria-pressed', evaluation);
}
$('forecast-tab').addEventListener('click', () => selectTab(false));
$('eval-tab').addEventListener('click', async () => {
  selectTab(true);
  if (reports) return;
  $('eval-context').textContent = 'Cargando los informes históricos…';
  try {
    const response = await fetch('/api/evaluacion');
    if (!response.ok) throw new Error();
    reports = await response.json();
    renderEvaluation();
  } catch {
    $('eval-context').textContent = 'No se pudieron cargar los informes históricos.';
  }
});
$('version').addEventListener('change', () => { if (reports) renderEvaluation(); });
$('stop').addEventListener('click', () => currentRun?.abort());
$('mode').addEventListener('change', () => {
  reset();
  updateMode();
  status('Selecciona ejecutar o reproducir para comenzar.');
});
fetch('/api/health').then(response => response.json()).then(body => {
  liveEnabled = body.vivo_habilitado === true;
  updateMode();
}).catch(() => updateMode());
updateMode();
