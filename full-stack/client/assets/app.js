import { simularCartera } from './simulacion.mjs';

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
let baseSimulacion;
const simulacion = $('simulacion');
let liveEnabled = false;
let activeStage = -1;

const theme = $('theme-toggle');
const systemTheme = window.matchMedia('(prefers-color-scheme: dark)');

function applyTheme(preference) {
  document.documentElement.dataset.theme = preference;
  theme.setAttribute('aria-pressed', preference === 'dark');
}

let savedTheme;
try { savedTheme = localStorage.getItem('mesa-theme'); } catch { /* Almacenamiento opcional. */ }
applyTheme(savedTheme === 'dark' || savedTheme === 'light' ? savedTheme : (systemTheme.matches ? 'dark' : 'light'));
theme.addEventListener('click', () => {
  savedTheme = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  applyTheme(savedTheme);
  try { localStorage.setItem('mesa-theme', savedTheme); } catch { /* La elección sigue activa. */ }
});
systemTheme.addEventListener('change', event => {
  if (!savedTheme) applyTheme(event.matches ? 'dark' : 'light');
});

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
  $('medicion').hidden = true;
  activeStage = -1;
  updatePipeline();
}

const stageByEvent = {
  solicitud: 'evidencia', evidencia: 'analista', propuesta: 'analista', respaldo: 'analista',
  correccion: 'analista', calibracion: 'analista', sensibilidad: 'auditor',
  dictamen: 'resultado', resultado: 'resultado',
};

function updatePipeline(event, reutilizada = false) {
  const steps = [...$('pipeline').children];
  if (stageByEvent[event]) activeStage = steps.findIndex(step => step.dataset.stage === stageByEvent[event]);
  if (event === 'error' && activeStage < 0) activeStage = 0;
  steps.forEach((step, index) => {
    const current = index === activeStage;
    const finished = index < activeStage || (current && event === 'resultado');
    const state = finished ? 'completo' : current ? (event === 'error' ? 'error' : 'activo') : 'pendiente';
    step.dataset.state = state;
    const previo = reutilizada && ['analista', 'auditor'].includes(step.dataset.stage);
    step.lastElementChild.textContent = previo ? 'Reutilizado' : {
      completo: 'Completado', activo: 'En curso', error: 'Interrumpido', pendiente: 'Pendiente',
    }[state];
    if (state === 'activo') step.setAttribute('aria-current', 'step');
    else step.removeAttribute('aria-current');
  });
}

function renderMarket(records, request, warnings, references = []) {
  if (request.modo !== 'hibrido' && !records.length) return;
  const target = $('market');
  $('market-panel').hidden = false;
  target.replaceChildren(element('p', `Corte ${request.as_of}`));
  for (const warning of warnings) target.append(element('p', warning, 'sub'));
  if (!records.length) {
    target.append(element('p', 'Sin cotizaciones elegibles para este corte.'));
    return;
  }
  for (const address of new Set(records.map(record => record.url))) {
    try {
      const url = new URL(address);
      if (url.protocol !== 'https:' || url.hostname !== 'polymarket.com') continue;
      const source = element('a', 'Ver mercado en Polymarket');
      source.href = url.href;
      source.target = '_blank';
      source.rel = 'noopener noreferrer';
      const sourceLine = element('p');
      sourceLine.append(source);
      target.append(sourceLine);
    } catch {
      continue;
    }
  }
  target.append(table(['Evidencia', 'Probabilidad implícita', 'Hora de observación', 'Fuente', 'Citada'], records.map(record => [
    record.localizador || record.indicador,
    `${fmt(record.valor, {maximumFractionDigits: 4})} %`,
    record.fecha_publicacion,
    record.source_id,
    references.includes(record.source_id) ? 'Sí' : '—',
  ])));
}

function renderEvidence(records, references) {
  const target = $('sources');
  target.replaceChildren();
  const official = records.filter(record => record.tipo !== 'mercado');
  for (const record of official) {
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
  if (!official.length) target.append(element('p', 'Sin registros de evidencia oficial disponibles.'));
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

function renderResult(result, request, evidence, marketWarnings) {
  const proposal = result.propuesta;
  const currency = request.cartera.moneda;
  const expected = proposal.impacto_esperado;
  const metrics = $('metrics');
  const impactClass = expected?.impacto_monetario < 0 ? 'negative' : expected?.impacto_monetario > 0 ? 'positive' : '';
  for (const [label, value, style = ''] of [
    ['Dirección más probable', direction[proposal.direccion]],
    ['Cambio esperado', `${signed(proposal.cambio_esperado_pb)} pb`],
    ['Impacto esperado', expected ? money(expected.impacto_monetario, currency) : '—', impactClass],
  ]) {
    const card = element('div', undefined, 'indicator');
    card.append(element('small', label), element('strong', value, `metric ${style}`));
    metrics.append(card);
  }
  metrics.hidden = false;
  const scenarios = new Map(proposal.escenarios.map(scenario => [scenario.cambio_pb, scenario]));
  const chart = $('distribution');
  chart.replaceChildren();
  for (let change = -100; change <= 100; change += 25) {
    const probability = scenarios.get(change)?.probabilidad ?? 0;
    chart.append(chartRow(`${signed(change)} pb`, probability, 1, pct(probability)));
  }
  const rows = [...scenarios.values()].sort((a, b) => a.cambio_pb - b.cambio_pb).map(scenario => [
    `${signed(scenario.cambio_pb)} pb`, pct(scenario.probabilidad),
    scenario.sensibilidad ? `${signed(scenario.sensibilidad.impacto_pct)} %` : '—',
    scenario.sensibilidad ? money(scenario.sensibilidad.impacto_monetario, currency) : '—',
  ]);
  $('impact').replaceChildren(table(['Escenario', 'Probabilidad', 'Δ valor', 'Impacto'], rows));
  baseSimulacion = {cartera: request.cartera, escenarios: proposal.escenarios};
  $('copy-scenarios').disabled = false;
  if (!simulacion.elements.escenarios.value.trim()) copiarEscenarios();
  $('rationale').textContent = proposal.razonamiento;
  renderEvidence(evidence, proposal.referencias);
  renderMarket(evidence.filter(record => record.tipo === 'mercado'), request, marketWarnings, proposal.referencias);
  renderAudit(result.estado, result.dictamen);
  if (result.run_id_auditado) {
    $('audit').append(element('p', `Dictamen reutilizado de ${result.run_id_auditado}. Solo se recalculó la cartera.`, 'sub'));
  }
}

const traceLabels = {
  solicitud: 'Solicitud recibida', evidencia: 'Evidencia MCP', respaldo: 'Proveedor de respaldo',
  correccion: 'Corrección del analista', propuesta: 'Propuesta del modelo', calibracion: 'Calibración',
  sensibilidad: 'Sensibilidad de cartera', dictamen: 'Auditoría A2A', resultado: 'Resultado', error: 'Error',
};

function renderTrace(event) {
  updatePipeline(event.tipo);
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

function chartRow(label, value, max, formatted) {
  const bar = element('meter');
  bar.max = max;
  bar.value = value;
  bar.setAttribute('aria-label', label);
  const row = element('div', undefined, 'bar-row');
  row.append(element('span', label), bar, element('span', formatted));
  return row;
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
  let marketWarnings = [];
  let finished = false;
  try {
    const options = {signal: controller.signal};
    if (live) {
      options.method = 'POST';
      options.headers = {'Content-Type': 'application/json', Authorization: `Bearer ${fields.get('token')}`, 'Idempotency-Key': crypto.randomUUID()};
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
          marketWarnings = payload.datos.avisos_mercado ?? [];
          renderEvidence(evidence);
          renderMarket(evidence.filter(record => record.tipo === 'mercado'), request, marketWarnings);
        }
        if (payload.tipo === 'dictamen') renderAudit(payload.datos.estado, payload.datos);
        if (payload.tipo === 'error') {
          renderMedicion(payload.datos.medicion);
          throw new Error(payload.datos.mensaje);
        }
      }
      if (name === 'final') {
        renderResult(payload, request, evidence, marketWarnings);
        renderMedicion(payload.medicion);
        updatePipeline('resultado', Boolean(payload.run_id_auditado));
        finished = true;
      }
    });
    if (!finished) throw new Error('La conexión terminó antes del resultado.');
    status(live ? 'Ejecución en vivo completada.' : 'Reproducción archivada completada.');
  } catch (error) {
    updatePipeline('error');
    status(controller.signal.aborted ? 'Ejecución detenida.' : error.message, !controller.signal.aborted);
  } finally {
    currentRun = undefined;
    updateMode();
  }
});

function copiarEscenarios() {
  const {cartera, escenarios} = baseSimulacion;
  simulacion.elements.valor.value = cartera.valor_mercado;
  simulacion.elements.duracion.value = cartera.duracion_modificada;
  simulacion.elements.escenarios.value = escenarios.map(
    fila => `${fila.cambio_pb}: ${Number((100 * fila.probabilidad).toFixed(10))}`,
  ).join('\n');
  mostrarSimulacion();
}

function mostrarSimulacion() {
  const estado = $('simulacion-estado');
  const target = $('simulacion-tabla');
  target.replaceChildren();
  try {
    const valores = simulacion.elements;
    const {escenarios, esperado} = simularCartera(valores.valor.valueAsNumber, valores.duracion.valueAsNumber, valores.escenarios.value);
    estado.textContent = `Impacto esperado simulado ${money(esperado, 'USD')}`;
    estado.classList.remove('negative');
    target.append(table(['Choque', 'Probabilidad supuesta', 'Variación', 'Impacto simulado'], escenarios.map(
      fila => [`${signed(fila.cambio)} pb`, pct(fila.probabilidad / 100), pct(fila.variacion), money(fila.impacto, 'USD')],
    )));
  } catch (error) {
    estado.textContent = error.message;
    estado.classList.add('negative');
  }
}

simulacion.addEventListener('submit', event => {
  event.preventDefault();
  mostrarSimulacion();
});
$('copy-scenarios').addEventListener('click', copiarEscenarios);

function renderMedicion(datos) {
  if (!datos) return;
  const coste = datos.coste_estimado_usd;
  const target = $('medicion');
  target.hidden = false;
  target.replaceChildren(element('h3', 'Consumo del motor'), table(['Medición', 'Valor'], [
    ['Llamadas del analista', datos.llamadas_analista],
    ['Llamadas del auditor', datos.llamadas_auditor],
    ['Reintentos del modelo', datos.reintentos],
    ['Tokens de entrada registrados', datos.tokens_entrada],
    ['Tokens de salida registrados', datos.tokens_salida],
    ['Llamadas sin datos de tokens', datos.llamadas_sin_tokens],
    ['Tiempo de modelos', `${decimal(datos.duracion_modelos_ms)} ms`],
    ['Tiempo total', `${decimal(datos.duracion_total_ms)} ms`],
    ['Lecturas de evidencia reutilizadas', datos.evidencia_reutilizada],
    ['Coste estimado', coste == null ? 'Sin estimación' : fmt(coste, {
      style: 'currency', currency: 'USD', maximumFractionDigits: 6, minimumFractionDigits: 2,
    })],
  ]));
}

function renderEvaluation() {
  const {antes, despues} = reports;
  $('eval-context').textContent = `${despues.proveedor} · intervalo ${despues.intervalo.join(' a ')} · decisión real a partir de DFEDTARU`;
  const series = [
    ['Analista antes', antes.resumen.analista], ['Analista después', despues.resumen.analista],
    ['Persistencia', despues.resumen.persistencia], ['Inercia', despues.resumen.inercia],
  ];
  const visualizations = [
    ['Acierto de dirección', 'acierto_direccion', 1, pct],
    ['Brier multiclase', 'brier_medio', Math.max(1, ...series.map(([, row]) => row.brier_medio)), decimal],
  ];
  $('eval-charts').replaceChildren(...visualizations.map(([title, key, max, format]) => {
    const plot = element('section', undefined, 'comparison');
    plot.setAttribute('aria-label', title);
    plot.append(element('h3', title));
    for (const [label, row] of series) plot.append(chartRow(label, row[key], max, format(row[key])));
    return plot;
  }));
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
