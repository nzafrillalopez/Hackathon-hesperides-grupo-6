# Mesa de Tipos · Universidad de las Hespérides · Equipo 6

Ayuda a un gestor de tesorería o renta fija a evaluar un escenario de tipos antes de una
reunión de banco central (la demo empieza con la Fed). El sistema:

1. Reúne **evidencia disponible al corte** (`as_of`) mediante un servidor MCP: comunicados y
   actas de la Fed, datos macro y, en modo híbrido, probabilidades implícitas de Polymarket.
2. Un **agente analista** propone una **distribución de probabilidad** sobre el cambio del
   tipo de referencia (−100 … +100 pb en pasos de 25) y calcula el impacto sobre la cartera.
3. Un **agente auditor** recibe la propuesta por **A2A**, verifica cada cifra contra su fuente
   y revisa el razonamiento, y publica un **dictamen**. Si rechaza, el analista corrige una vez.

Reparto y contrato de integración: [`full-stack/AGENTS.md`](full-stack/AGENTS.md).

```text
full-stack/server/
├── apps/
│   ├── data_mcp.py        Servidor MCP de evidencia (Néstor)
│   ├── analista.py        Analista por terminal; con --auditor, flujo completo
│   ├── auditor.py         Auditor como servidor A2A
│   └── medir_a2a.py       Medición: reutilizar conexión frente a abrir una por petición
├── modules/
│   ├── data_plane/        Evidencia, verificación de cifras, sensibilidad (Néstor)
│   └── engine/            Analista, auditor, A2A y proveedores de modelos (Diego)
│       ├── domain/            Contratos: prevision.py, dictamen.py, eventos.py
│       ├── application/       Casos de uso: analista.py, auditor.py, coordinador.py
│       └── infrastructure/    MCP, A2A, Gemini/Groq/Claude, cuota local
└── tests/
```

## Puesta en marcha

Python 3.12. Todo se ejecuta desde `full-stack/server`.

```powershell
cd full-stack/server
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt     # macOS/Linux: .venv/bin/python
Copy-Item .env.example .env                                  # macOS/Linux: cp .env.example .env
```

En PowerShell la ruta necesita `.\` delante: sin él, `.venv\Scripts\python` da el error
«El módulo '.venv' no pudo cargarse». Para activar el entorno y escribir solo `python`:
`.\.venv\Scripts\Activate.ps1` (si lo bloquea la política de ejecución, una vez:
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`).

Rellena `GEMINI_API_KEY` y `GROQ_API_KEY` en `.env` con las claves del equipo, que se piden
por **mensaje privado**. El `.env` está en `.gitignore`: **nunca subas una clave**, el repositorio
es público. Sin claves funcionan todos los tests y el auditor (sin revisión por modelo).

## Cómo funciona el motor

```text
                 MCP (stdio)                           A2A (JSON-RPC sobre HTTP)
 SolicitudPrevision ─► Analista ─► PropuestaProbabilistica ─► Auditor ─► Dictamen
                    │  obtener_evidencia                    │  obtener_evidencia (su propia sesión)
                    │  modelo (Gemini → Groq → Claude)       │  verificar_cifra por cada cifra citada
                    │  reglas + 1 corrección                 │  reglas de referencias y extremos
                    │  calcular_sensibilidad                 │  revisión del razonamiento (modelo)
                    └──────────── si «rechazado»: nueva propuesta con las observaciones graves
```

### Analista (`application/analista.py`)

- Pide la evidencia al MCP con el corte de la solicitud. Sin evidencia, no llama al modelo.
- El modelo **solo propone** escenarios, probabilidades, referencias, cifras citadas y
  razonamiento, con salida estructurada (esquema JSON estricto). Todo lo demás es código.
- Reglas (`domain/prevision.py`): probabilidades que suman 1, escenarios sin repetir, cada
  referencia en la evidencia, cada cifra citada de un registro numérico referenciado, y movimientos
  de más de 50 pb solo con **al menos dos fuentes** (un dato macro y un documento de la Fed).
- Si incumple una regla, se le devuelven los problemas y corrige **una vez** con el mismo
  proveedor. Después calcula el impacto de cada escenario con `calcular_sensibilidad`.
- **Lectura** (`domain/lectura.py`): cada dato mensual en % llega al modelo con su
  `equivalente_anual_pct`, calculado por el código (0,3 % mensual → 3,7 % anual), y las
  instrucciones le piden comparar la inflación con el objetivo del 2 % usando ese valor.
- **Calibración**: las instrucciones recuerdan que la Fed casi nunca sorprende, que busque
  las señales sobre los próximos pasos y que no prolongue el último movimiento por inercia.
  Un `Calibrador` puede además mezclar la distribución con la inercia (repetir la decisión
  anterior) con `CALIBRACION_PESO_MODELO`; por defecto vale 1 (sin mezcla), porque en la
  evaluación histórica mezclar no mejoró de forma apreciable. El evento `calibracion`
  registra la distribución del modelo, la referencia y la final.

En modo `hibrido` el MCP aporta, todo con el corte de la solicitud: comunicado y acta
anteriores de la Fed, IPC subyacente (BLS o, si bloquea, ALFRED) y, de ALFRED en la versión
de la víspera, empleo no agrícola, tasa de paro, techo del rango objetivo y último cambio.

### Expectativa de mercado (Polymarket)

Al ejecutar el analista con `--modo hibrido`, la herramienta MCP `obtener_evidencia` incorpora las
probabilidades implícitas de Polymarket a la lista `evidencia`. El adaptador usa la
[serie FOMC](https://docs.polymarket.com/api-reference/series/get-series-by-id) para encontrar
el contrato de la reunión y el [histórico CLOB](https://docs.polymarket.com/api-reference/markets/get-batch-prices-history)
para recuperar cotizaciones anteriores o iguales al corte. Las consultas son públicas y de solo lectura.

Cada contrato llega como un registro `tipo: mercado` con `source_id`, `indicador`, `periodo`,
`unidad`, `valor`, `fecha_publicacion` y `url`. El valor es la probabilidad implícita normalizada en
porcentaje. El periodo identifica la reunión y la fecha de publicación recoge la hora de la
cotización. El analista usa estos registros junto con las actas y los datos macro para generar
una previsión. El auditor verifica las cifras citadas con `verificar_cifra` y la misma lectura del
corte. Si falla la API, se usa la última lectura elegible de caché o se informa en `avisos`.

```bash
python -m apps.analista --modo hibrido --reunion 2026-12-09 --as-of 2026-12-08T19:00:00+01:00 --valor 10000000 --duracion 6.5
```

`python -m apps.consultar_polymarket --reunion 2026-12-09 --as-of 2026-12-08T19:00:00+01:00`
llama al mismo MCP e imprime los registros de mercado para inspeccionar la entrada del modelo.

### Auditor (`application/auditor.py`, `infrastructure/a2a_auditor.py`)

| Comprobación | Cómo | Severidad máxima |
| --- | --- | --- |
| Cifras citadas | `verificar_cifra` del MCP: valor, unidad, periodo, base de comparación | grave |
| Referencias | existen en la evidencia del corte, que el auditor vuelve a pedir | grave |
| Escenarios extremos | dos fuentes distintas: dato macro y documento de la Fed | grave |
| Calibración | ≥ 95 % en un escenario, o más del 50 % en movimientos extremos | aviso |
| Razonamiento | un modelo revisa interpretación, coherencia y calibración | aviso |

Estado del dictamen: con algún **grave** queda `rechazado`; con algún **aviso**,
`con_observaciones`; si no, `aprobado`. Lo deduce el contrato, no el modelo. El revisor
**nunca puede rechazar**: un error suyo no bloquea una propuesta correcta. Si no hay modelo
disponible, el dictamen sale igual con una nota informativa.

Ejemplo real: con un razonamiento que leía el IPC subyacente de 0,3 % **mensual** como
«inflación muy baja», el revisor avisó de que anualizado ronda el 3,6–3,7 %. Esa lectura se
comprueba también sin modelo: si el razonamiento llama baja a una inflación cuyo
equivalente anual es de 2,5 % o más, el auditor añade un aviso de `interpretacion`.

El auditor publica su *agent card* en `/.well-known/agent-card.json` (habilidad
`auditar_propuesta`, entrada y salida JSON) y atiende JSON-RPC en `/a2a`. Si falla o no
responde, la propuesta se entrega con estado `no_auditado`.

### Modelos, respaldo y cuota (`infrastructure/proveedores.py`)

Cadena según las claves del `.env`:
**Gemini 3.5 Flash → Gemini 3.5 Flash-Lite → Groq (gpt-oss-120b) → Claude** (solo con
`ANTHROPIC_API_KEY`, que es de pago). El revisor del auditor usa la misma cadena.

- Solo se pasa al siguiente si el proveedor **no está disponible** (clave, cuota, 429/503,
  tiempo agotado, respuesta cortada). Una propuesta que incumple reglas se corrige, no se
  cambia de proveedor.
- Tiempos de espera: 25 s Gemini Flash y 15 s Flash-Lite. Una respuesta normal tarda 4–12 s.
- **Pausa**: un proveedor que acaba de fallar se salta durante 120 s (`PAUSA_PROVEEDOR_S`), y
  no se le vuelve a esperar en cada llamada. El último de la cadena nunca se salta.
- **Groq 429**: si pide esperar 20 s o menos (límite de tokens por minuto), espera y reintenta
  una vez; si la espera es mayor, falla enseguida e indica cuándo vuelve a estar disponible.
- **Cuota local** por clave compartida: 10 llamadas por hora y 40 al día en cada máquina
  (`GEMINI_MAX_LLAMADAS_*`, `GROQ_MAX_LLAMADAS_*`). Cuenta también las llamadas fallidas.
  Una previsión auditada gasta unas 2 llamadas: propuesta y revisión.

### Eventos e instrumentación (`domain/eventos.py`)

Cada ejecución emite eventos numerados con un `run_id` común: `solicitud`, `evidencia`,
`respaldo`, `correccion`, `propuesta`, `calibracion`, `sensibilidad`, `dictamen`,
`resultado` y `error`.
`propuesta` lleva el modelo, los tokens y el tiempo del modelo. `dictamen` separa la **ida y
vuelta por A2A** (`duracion_ms`), el **trabajo del auditor** (`auditor_ms`) y su diferencia, el
**coste del protocolo** (`protocolo_ms`). Hay un flujo completo de ejemplo en
`modules/engine/infrastructure/data/ejemplo_flujo_fed_2026-12-09.json`.

**Reutilizar la conexión con el auditor frente a abrir una por petición** (30 auditorías en
local, auditor sin modelo para aislar el protocolo, `apps/medir_a2a.py`):

| Modo | Mediana ida y vuelta | Coste del protocolo |
| --- | --- | --- |
| Reutilizar conexión y *agent card* | 23 ms | 9 ms |
| Abrir conexión y pedir la *agent card* cada vez | 264 ms | 252 ms |

## Pruebas por terminal

Todo desde `full-stack/server`. En PowerShell, `.\.venv\Scripts\python` (con `.\` delante, o activa el
entorno con `.\.venv\Scripts\Activate.ps1` y usa `python`); en macOS/Linux,
`.venv/bin/python`. Los pasos 1 y 6 no gastan cuota; el resto, unas 2 llamadas por ejecución.

**1. Tests automáticos** (unos 15 s, sin red ni modelos):

```powershell
.\.venv\Scripts\python -m pytest -q
```

Esperado: `99 passed, 3 skipped`. Los 3 saltados llaman a modelos reales.

**2. Tests con modelos reales** (analista con Groq y revisor con la lectura equivocada del IPC;
el de Claude se salta si no hay `ANTHROPIC_API_KEY`):

```powershell
$env:ANALISTA_EN_VIVO="1"; .\.venv\Scripts\python -m pytest -s -k "EnVivo" ; Remove-Item Env:ANALISTA_EN_VIVO
```

**3. Solo el analista**, sin auditor:

```powershell
.\.venv\Scripts\python -m apps.analista --reunion 2026-12-09 --as-of 2026-12-08T23:59:00-05:00 --valor 10000000 --duracion 6.5
```

Los eventos salen uno por línea (stderr) y la propuesta en JSON al final (stdout).

**4. Flujo completo por A2A**, con dos terminales:

```powershell
# Terminal A: el auditor
.\.venv\Scripts\python -m apps.auditor --puerto 8001

# Terminal B: el analista enviando la propuesta al auditor
.\.venv\Scripts\python -m apps.analista --reunion 2026-12-09 --as-of 2026-12-08T23:59:00-05:00 --valor 10000000 --duracion 6.5 --auditor http://127.0.0.1:8001
```

Esperado: eventos `solicitud → evidencia → propuesta → sensibilidad → dictamen → resultado`
y un JSON con `propuesta`, `dictamen`, `estado` y `rondas`. Se puede ver la *agent card* en
`http://127.0.0.1:8001/.well-known/agent-card.json`. La primera ejecución tarda unos 20 s más
por el arranque en frío de Python y del servidor MCP; el flujo en sí, unos 10–15 s.

**5. Casos de fallo**, en la terminal B:

| Caso | Cómo | Esperado |
| --- | --- | --- |
| Gemini no disponible | `$env:GEMINI_API_KEY="mala"` y repetir el paso 4. Luego `Remove-Item Env:GEMINI_API_KEY` | evento `respaldo` con los dos fallos de Gemini y la respuesta de Groq |
| Auditor caído | cerrar la terminal A y repetir el paso 4 | `dictamen` con `estado: no_disponible` y resultado `no_auditado` |
| Abrir conexión por petición | añadir `--abrir-por-peticion` al paso 4 | mismo resultado; `protocolo_ms` algo mayor |
| Rechazo y corrección | no se puede forzar con un modelo real | lo cubre `FlujoCompletoTests` en el paso 1 |

**6. Comparación de conexiones** (sin cuota: el auditor arranca sin claves):

```powershell
# Terminal A
$env:GEMINI_API_KEY=""; $env:GROQ_API_KEY=""; .\.venv\Scripts\python -m apps.auditor --puerto 8001
# Terminal B
.\.venv\Scripts\python -m apps.medir_a2a --auditor http://127.0.0.1:8001 --veces 30
```

**Cuota gastada en esta máquina:**

```powershell
.\.venv\Scripts\python -c "from modules.engine.infrastructure.cuota import Cuota, ruta_cuota; c = Cuota(ruta_cuota(), 10, 40); print({p: c.usadas(p) for p in ('gemini', 'groq')})"
```

Muestra `(última hora, último día)` por clave. Si se agota, el analista lo dice en el evento
`respaldo` y pasa al siguiente proveedor.

## Evaluación histórica

`apps/evaluar_historico.py` predice cada reunión de la Fed de un intervalo **sin ver su
resultado**: evidencia en modo híbrido con corte la víspera a las 23:59 de Nueva York, y
compara con lo que pasó (serie DFEDTARU de FRED). Referencias sin modelo: **persistencia**
(siempre mantener) e **inercia** (repetir la decisión anterior). Brier multiclase: menos es
mejor. Las previsiones con Polymarket en la evidencia se guardan en un informe con sufijo
`_con_polymarket` para conservar la evaluación base.

Groq (`gpt-oss-120b`, entrenado hasta mediados de 2024: no conoce estas decisiones),
15 reuniones de enero de 2025 a octubre de 2026 (11 sin cambio, 3 bajadas, 1 subida):

| | Acierto de dirección | P(resultado real) | Brier |
| --- | --- | --- | --- |
| Analista antes de las mejoras | 67 % | 0,42 | 0,535 |
| **Analista con las mejoras** | **80 %** | **0,53** | **0,398** |
| Persistencia | 73 % | 0,73 | 0,533 |
| Inercia | 73 % | 0,63 | 0,369 |

Las mejoras: documentos de la Fed que se perdían por la URL «fomcpressconf» y por el
comunicado del marco de política de agosto de 2025; empleo, paro, nivel del tipo y último
cambio de ALFRED; equivalente anual calculado por el código; pautas de calibración. Sigue
fallando sobre todo en los giros: la bajada de septiembre de 2025, la subida de septiembre de
2026 y la pausa de octubre de 2026, cuando el acta anticipaba otra subida.

```powershell
.\.venv\Scripts\python -m apps.evaluar_historico --proveedor groq --max-llamadas 60
```

Tarda unos 10 minutos: deja 30 s entre reuniones por el límite de tokens por minuto de
Groq. `--reanudar` repite solo las que fallaron. El informe, con el detalle de cada reunión y
la comparación de pesos del calibrador, queda en `full-stack/evals/resultados/`.

## Demo web

Desde `full-stack/server`, inicia la interfaz y la API con:

```bash
python -m uvicorn apps.api:app_desde_entorno --factory --host 127.0.0.1 --port 8000
```

Abre http://127.0.0.1:8000. La reproducción y la evaluación usan archivos del repositorio y
funcionan sin claves. Para ejecutar en vivo, define `WEB_LIVE_TOKEN` y al menos una clave de
modelo en `server/.env`, levanta `python -m apps.auditor --puerto 8001` en otra terminal e
introduce el token de demo en la interfaz. El modo de evidencia **local** usa la copia del
9 de diciembre de 2026. **Híbrida** consulta fuentes oficiales externas e incorpora las
probabilidades de Polymarket disponibles al corte. La web presenta estos registros en el evento
`evidencia` de SSE y distingue las cifras que cita la propuesta. El auditor contrasta las cifras
citadas en el mismo corte. La reproducción archivada conserva los datos del caso guardado.

Con Docker Compose, copia `server/.env.example` a `server/.env` si falta y ejecuta
`docker compose up --build` desde `full-stack`. Compose mantiene A2A en la red privada y
expone la API solo en loopback. Para acceso remoto, pon la API detrás de un proxy HTTPS,
desactiva buffering y compresión de SSE y configura el timeout del proxy por encima de
180 segundos. Conserva un único worker web para el límite de una previsión simultánea.
Inyecta las claves y el token desde el entorno del despliegue.

- `GET /api/archivo` reproduce el caso guardado como SSE.
- `POST /api/previsiones` ejecuta el coordinador y entrega SSE. Requiere un token Bearer.
- `GET /api/evaluacion` devuelve los informes anterior y posterior a las mejoras.
- `GET /api/health` indica si la aplicación responde y si se configuró el modo en vivo.

### Despliegue permanente

En Vercel, importa el repositorio con **Root Directory** `full-stack` y Fluid Compute activado.
La configuración versionada sirve `client/` y empaqueta únicamente los informes y el caso
archivado necesarios para sus rutas de lectura. El archivo, su SSE y el dashboard funcionan
sin un backend de previsión y sin variables privadas en Vercel.
Genera primero un Preview desde `santiago/frontend-integracion`. La URL permanente se
asigna en el proyecto de Vercel cuando el equipo aprueba la publicación.
Mientras se habilita ese proyecto, la [demo pública provisional](https://clutter-unmanaged-grandkid.ngrok-free.dev/)
sirve únicamente el archivo y la evaluación.

Para habilitar el modo en vivo, despliega Docker Compose en una VM permanente. Configura
`GEMINI_API_KEY` y `WEB_LIVE_TOKEN` únicamente en el entorno privado del servidor. Deja
`GROQ_API_KEY` y `ANTHROPIC_API_KEY` vacías. Genera un token distinto al de la demo local.
Compose mantiene el auditor en su red interna y comparte el volumen `cuota` entre los dos
procesos. El volumen conserva tanto el presupuesto SQLite de Gemini como la caché de
Polymarket que fija la evidencia por corte. Mantén una réplica web y conserva el volumen
entre despliegues. Los límites `GEMINI_MAX_LLAMADAS_HORA` y `GEMINI_MAX_LLAMADAS_DIA`
son globales para el analista y el auditor. Por defecto son 10 y 40 llamadas.

Expón por HTTPS la API del puerto 8000 mediante un proxy en la VM. Por ejemplo, con
Caddy y un dominio que apunte a esa VM:

```caddyfile
api.tu-dominio.example {
    reverse_proxy 127.0.0.1:8000
}
```

Define `MESA_BACKEND_URL=https://api.tu-dominio.example` en Vercel y vuelve a desplegar.
La función reenvía el Bearer introducido por el usuario al backend HTTPS sin guardarlo.
El backend valida el token y reserva cuota en el volumen antes de llamar a Gemini.
Si Vercel no tiene configurado el origen o este no responde, la reproducción y el dashboard
siguen disponibles. El auditor A2A permanece en la red interna de Compose.

Para verificar la publicación, abre la URL Vercel desde otra red con la computadora de
desarrollo apagada. Comprueba el archivo y los 15 casos históricos, el rechazo de un POST
sin token y, si se habilitó el backend, una previsión híbrida autorizada hasta el dictamen.
Vercel debe responder desde su dominio. El backend permanente debe operar desde la VM.

Ejecuta `python -m pytest -q` desde `full-stack/server` y
`node --test full-stack/tests/vercel.test.mjs` desde la raíz. Las pruebas cubren el envío
de `DatoMercado` en `evidencia`, el descarte de observaciones posteriores al corte,
la verificación A2A de una cita de mercado, la continuidad sin Polymarket y el archivo
Vercel sin backend.

En la validación real del caso del 9 de diciembre de 2026, Gemini propuso 15 % de mantener
y 85 % de subir 25 pb. El impacto esperado fue −138.125 USD para la cartera de
10 millones USD y duración modificada de 6,5. MCP entregó nueve registros, cinco de
Polymarket. Las cotizaciones se observaron a las 17:59:13–14 UTC, antes del corte de
las 18:00 UTC. A2A aprobó en una ronda y verificó tres de tres cifras. La disponibilidad
de fuentes depende de sus API. Si Polymarket no responde y falta una captura elegible,
la web informa la ausencia y el motor continúa cuando dispone de evidencia oficial.

## Pendiente

- Modo «solo LLM», sin evidencia MCP, como línea base de la evaluación.
- Expectativas de mercado (letras a 3 meses y bono a 2 años) como evidencia.
- Reintentos en las descargas de ALFRED: un 502 puntual dejó una reunión sin cuatro datos.

## Fase 2 · Previsiones reutilizables y simulaciones

### Decisiones de arquitectura

| Problema | Solución elegida | Efecto |
| --- | --- | --- |
| Cambiar la exposición de cartera sin rehacer el pronóstico | El simulador del navegador parte de la previsión o de choques y probabilidades editados. Sigue la sensibilidad original por duración modificada y calcula `Σ pᵢ ΔVᵢ`. | El cálculo es local e inmediato, sin solicitudes ni gasto de modelo. Las probabilidades del analista, las de Polymarket y los supuestos de simulación permanecen visibles como distribuciones distintas. |
| Volver a ejecutar con la misma evidencia | La API consulta MCP al corte solicitado y calcula una huella con los registros, la reunión, el modo, la configuración de Gemini y calibración y la revisión del motor y del auditor. Solo reutiliza dictámenes favorables durante 24 horas. | Una coincidencia evita toda nueva llamada LLM o A2A y recalcula sensibilidad con la función Python original. La interfaz identifica el dictamen histórico. Un cambio de corte, evidencia, configuración o revisión invalida la coincidencia. Usa `WEB_REVISION_MODELO` para invalidar resultados si cambias un alias remoto o la versión de un auditor desplegado aparte. |
| Evitar trabajo que no cambia un dictamen | El analista reutiliza el resultado MCP de la misma consulta durante una corrección. El auditor mantiene sus comprobaciones MCP independientes y omite la revisión LLM cuando una comprobación grave ya determina el rechazo. | Se preservan verificación de cifras, reglas y recuperación. Se mantienen dos intentos locales de propuesta por ronda, un máximo de dos rondas A2A y el plazo web de 180 segundos. |
| Medir sin revelar prompts ni claves | Se registra una llamada al reservar cuota en cada invocación de proveedor. Se devuelven rol, latencias, reintentos y tokens conocidos por SSE. El coste solo se estima si se conoce el uso de todas las llamadas y hay tarifa para todos sus modelos. | Usa `WEB_TARIFAS_LLM_JSON` como mapa de versión reportada a `[USD_entrada_por_millón, USD_salida_por_millón]`. Los cargos reales, tokens sin respuesta de uso y reintentos HTTP internos no se infieren. |
| Evitar concurrencia y reenvíos facturados | Bearer validado en la API, una previsión a la vez por proceso, SQLite compartido y `Idempotency-Key` declarada por el navegador. El registro guarda solo la huella durante una hora. | Los reenvíos con la misma clave reciben 409 una vez libre el cupo; una ejecución concurrente recibe 429. Reiniciar conserva el presupuesto y las huellas cuando se conserva el disco. El límite de Gemini es global para analista y auditor. |

**Reutilizamos** el coordinador, el analista, MCP, el adaptador Polymarket y sus filtros de
corte, los contratos y transporte A2A, las fórmulas Python y los informes históricos originales.
**Modificamos** la composición web, la instrumentación de la reserva de cuota, el dictamen
compatible hacia atrás y la decisión de invocar la revisión opcional del auditor.
**Incorporamos** el simulador, el almacén de previsiones auditadas, la protección contra reenvíos,
el resumen de consumo y la entrada Docker de una sola instancia para Render.

### Comparación y robustez

Desde `full-stack/server`, ejecuta `python -m apps.medir_harness`. El ensayo reutiliza las
distribuciones de las mismas 15 reuniones históricas y fuerza el mismo rechazo determinista
inicial en los dos recorridos. Con propuestas y decisiones finales idénticas, las lecturas
del analista pasan de 30 a 15 y las revisiones de 30 a 15. Las llamadas programadas de modelo
pasan de 60 a 45 en ese escenario de corrección. Es una reproducción guionada, sin tokens ni
red. Sus tiempos locales no estiman la latencia de Gemini ni el ahorro de un backtest real.

La suite agrega regresiones para la reutilización al cambiar la cartera, la invalidación al
cambiar el corte, el doble envío y la reapertura de SQLite. Las pruebas originales cubren
indisponibilidad o cuota del proveedor, evidencia insuficiente, suma de probabilidades,
rechazo por A2A, cotizaciones fuera de corte y concurrencia. El dashboard conserva la
metodología y las métricas de los informes versionados.

### Despliegue en Render Free con Neon PostgreSQL

Render aloja el backend Docker y su auditor A2A en loopback. Los subprocesos MCP
heredan la conexión a Neon. PostgreSQL conserva la caché de fuentes y capturas
Polymarket, las cuotas de Gemini, las claves de idempotencia y las previsiones
auditadas. La reserva de cuota bloquea la tabla durante la transacción de
conteo e inserción. Las claves únicas resuelven duplicados concurrentes.
El corte temporal de las capturas y la huella de reutilización siguen aplicándose.

1. Crea una base dedicada en Neon Free. Usa su URI de conexión en la variable
   privada `DATABASE_URL` de Render. El backend valida el certificado y el nombre
   del servidor mediante TLS. Las tablas se inicializan automáticamente.
2. Configura el servicio Docker Free con raíz `full-stack`, Dockerfile
   `./Dockerfile`, comando `python -m apps.render_web`, `PORT=8000` y health check
   `/api/health`. Configura `GEMINI_API_KEY` y `WEB_LIVE_TOKEN` como secretos en
   Render. Define `GEMINI_MAX_LLAMADAS_HORA` y `GEMINI_MAX_LLAMADAS_DIA` según
   el presupuesto de la demo. El analista y el auditor comparten esos límites.
3. Comprueba que la API devuelve 401 sin token, y que una solicitud válida por SSE
   llega al dictamen del auditor. Reinicia Render y verifica que persisten una
   clave de idempotencia ya usada y una previsión auditada reutilizable. Comprueba
   también que el reinicio conserva las llamadas contabilizadas en la cuota.
4. En Vercel configura `MESA_BACKEND_URL` con la URL HTTPS base de Render y crea
   un nuevo despliegue. Prueba primero un Preview. Verifica también el simulador,
   la evaluación y la reproducción archivada desde el dominio de producción.
   Si necesitas volver a la demo archivada, restaura el despliegue anterior o
   retira la variable de producción y vuelve a desplegar.

Sin `DATABASE_URL`, el desarrollo sigue usando SQLite. El supervisor de Render
requiere un disco persistente si se intenta habilitar el modo en vivo con SQLite.
Con PostgreSQL, un error de conexión impide arrancar el modo en vivo y las
operaciones en curso conservan el control de cuota. Los historiales SQLite
locales siguen en sus archivos originales. Una base Neon nueva empieza vacía.

Render Free suspende el servicio inactivo y el primer acceso puede tardar en
arrancar. Vigila el consumo y el almacenamiento en ambos planes gratuitos.
[Render Free](https://render.com/docs/free) · [Conexión a Neon](https://neon.com/docs/connect/connect-from-any-app) · [Variables en Vercel](https://vercel.com/docs/environment-variables)

Para ejecutar las pruebas PostgreSQL, configura `TEST_DATABASE_URL` mediante el
entorno privado y ejecuta `python -m pytest -q tests/test_persistencia_postgresql.py`
desde `full-stack/server`. Usa una base de pruebas con permiso para crear esquemas.
La suite crea y elimina un esquema aislado.

El supervisor espera la tarjeta A2A en `127.0.0.1:8001` durante hasta 60
segundos antes de abrir el puerto público. La comunicación por loopback evita
el proxy de entorno. Si el auditor termina, el supervisor informa el código
de salida. Revisa el primer error del subproceso en los logs de ese despliegue.
Si el plazo vence, el mensaje incluye el último estado de la sonda.

Si Render termina con `ErrorPostgreSQL`, busca en el log la fase, la categoría,
el SQLSTATE y las versiones de psycopg y libpq. El mensaje omite la URI y la
respuesta original del controlador. Para aislar un fallo inicial, copia en Render
el valor de **Connect** de Neon con **Connection pooling** desactivado, sin
`DATABASE_URL=` ni comillas. Conserva `channel_binding=require` si Neon lo incluye.
La aplicación exige `verify-full` y la imagen apunta al almacén CA del sistema.
Si falla la inicialización de tablas con SQLSTATE 42501, verifica que el rol
seleccionado tenga permiso de creación en el esquema de la base dedicada.

### Estado del ensayo y reanudación

- [Producción archivada](https://mesa-de-tipos-equipo-6.vercel.app/) permanece en
  `d413174`, sin modo en vivo. El [Preview de Fase 2](https://mesa-de-tipos-equipo-6-txe723cqm-lichatuca13.vercel.app/)
  requiere acceso Vercel y un token de demo. Solo ese Preview conecta al backend temporal.
- La prueba en Chrome externo usó Gemini real, nueve registros MCP incluidos cinco de
  Polymarket al corte y un dictamen A2A aprobado con tres cifras verificadas. El consumo
  registrado fue de dos llamadas, 5.929 tokens de entrada y 1.709 de salida. Al duplicar
  la cartera se reutilizó el mismo dictamen con cero llamadas. El simulador tampoco
  hizo solicitudes. El backend rechazó la concurrencia con 429 y el reenvío con 409.
- El ensayo temporal usa seis llamadas de Gemini por hora y doce al día. Analista,
  auditor, caché y protección de reenvío conservan el estado en SQLite. Las credenciales
  se configuran solo en el backend. No copies el `.env` al proyecto Vercel.
  Un proceso nuevo abrió la misma base con el presupuesto de llamadas nuevas en cero
  y calculó un impacto de −414.375 USD para 30 millones USD. La cuota conservó sus dos
  llamadas y el reenvío se rechazó con 409. El acceso de automatización temporal a
  Vercel se revocó tras el ensayo.
- Para continuar, valida Python con `python -m pytest -q` desde `full-stack/server`,
  Node con `node --test full-stack/tests/*.test.mjs` desde la raíz y ejecuta luego el
  benchmark guionado. Falta elegir un alojamiento permanente con almacenamiento aprobado,
  medir la RAM del contenedor y ensayar su arranque y recuperación con la computadora
  de desarrollo apagada. Mantén el despliegue en Preview hasta aprobar esos pasos.

### Prueba manual del Preview

1. Abre el [Preview de Fase 2](https://mesa-de-tipos-equipo-6-txe723cqm-lichatuca13.vercel.app/)
   en Chrome con una cuenta de Vercel autorizada para el proyecto. El backend temporal
   debe estar activo.
2. Selecciona **Ejecución en vivo** y **Híbrida**. Para repetir el ensayo, conserva la
   reunión del 9 de diciembre de 2026 y el corte `2026-12-08T19:00:00+01:00`.
   Introduce únicamente `WEB_LIVE_TOKEN` en **Token de demo**. Si compartes pantalla,
   pausa la transmisión antes de consultar tu archivo privado o pegar el token.
3. Pulsa **Ejecutar previsión**. Comprueba la evidencia MCP, la hora de las cotizaciones
   de Polymarket, la sensibilidad, el dictamen y **Consumo del motor**.
4. En **Simulación de escenarios alternativos**, pulsa **Copiar previsión**, cambia el valor,
   la duración o los escenarios y pulsa **Recalcular**. Los porcentajes deben sumar 100.
   Para probar la caché del servidor, vuelve al formulario de previsión y cambia solo la
   cartera. Si siguen coincidiendo evidencia, corte y modelo y la entrada está vigente,
   el resultado mostrará el dictamen original y cero llamadas nuevas.

### Estado de la validación PostgreSQL

En PostgreSQL 17 local se verificaron las reservas concurrentes de cuota y de
idempotencia, la lectura desde un proceso nuevo, las capturas limitadas al corte
y la reutilización de una previsión auditada. Verifica estos mismos controles
en Render y Neon antes de publicar el modo en vivo en el dominio público.
