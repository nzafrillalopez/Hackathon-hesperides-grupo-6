# Equipo 6 · Predicción de tipos

El producto ayuda a un gestor de tesorería o renta fija a evaluar un escenario de tipos antes de una reunión. El flujo de la demo empieza con la Fed. La interfaz muestra la previsión, las fuentes oficiales, el impacto aproximado de un shock de rendimiento sobre el valor de la cartera y las observaciones del auditor.

## Reparto propuesto

| Persona | Responsabilidad | Qué enseña en la defensa |
| --- | --- | --- |
| Néstor | Servidor MCP, ingesta y caché de macro y actas, verificación de cifras y cálculo de sensibilidad con duración modificada. Prueba el filtro por fecha, los errores de unidad o periodo y el signo del impacto. | Una llamada MCP con fuente y fecha de publicación, una cifra comprobada y el cálculo de sensibilidad. |
| Diego | Agente analista y agente auditor, intercambio A2A, manejo de fallos del proveedor e instrumentación. Mide por separado el tiempo del modelo y el de ida y vuelta del protocolo. | La propuesta enviada por A2A, el dictamen con una observación concreta y la comparación de reutilizar conexiones HTTP frente a abrirlas por solicitud. |
| Santiago | Interfaz, despliegue y evaluación histórica. Conecta la pantalla a los eventos del backend, muestra las fuentes y prepara una evaluación reproducible con casos congelados. | Un escenario desde la URL desplegada, la diferencia entre qué se preparó de antemano y qué se ejecuta en vivo, y la tabla de calidad antes y después. |

## Estructura propuesta

```text
full-stack/
├── client/                     Interfaz y visualización de eventos
├── server/
│   ├── apps/api/                Entrada HTTP y composición de dependencias
│   └── modules/
│       ├── data_plane/          Evidencia, caché y herramientas MCP
│       └── engine/              Predicción, auditoría y comunicación A2A
└── evals/                       Casos congelados y evaluación reproducible
```

Dentro de cada módulo, `application/` coordina los casos de uso, `domain/` contiene reglas y contratos, e `infrastructure/` conecta protocolos, proveedores y almacenamiento. Los puntos de entrada llaman a los casos de uso.

## Integración

1. Néstor entrega evidencia con `source_id`, indicador, periodo, unidad, valor, fecha de publicación y URL. El mismo `as_of` se aplica a datos macro y actas antes de responder, también cuando vienen de caché.
2. Diego devuelve dirección, cambio firmado en puntos básicos y referencias a la evidencia. El auditor recibe la propuesta por A2A y publica un dictamen de evidencia con sus observaciones. El backend emite eventos del flujo real con un identificador de ejecución común.
3. Santiago consume ese contrato para mostrar el resultado, distinguir los supuestos del usuario de los datos observados y presentar la traza de la consulta. Evalúa el LLM solo, el analista con MCP y el analista con MCP más auditor A2A con los mismos casos y modelo. Registra acierto de dirección y magnitud, cobertura de verificación, latencia y tokens.

Empezar con una consulta a la Fed de principio a fin. Acordar un ejemplo de solicitud, evidencia, propuesta, dictamen y evento para que los tres bloques se puedan desarrollar en paralelo.
