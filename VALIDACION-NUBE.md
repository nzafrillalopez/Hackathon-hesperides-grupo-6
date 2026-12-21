# Mesa de Tipos · 20 de diciembre de 2026

**Validación en nube pendiente.** El [PR #3](https://github.com/nzafrillalopez/Hackathon-hesperides-grupo-6/pull/3) sigue en borrador contra main en f8369f2. Se recuperó santiago/postgresql-render con 0ca2976. El README local de integración permanece intacto. Los commits se mantienen locales hasta identificar el destino de los despliegues automáticos.

- [Producción archivada](https://mesa-de-tipos-equipo-6.vercel.app/api/health) respondió ok con vivo_habilitado=false. El [Preview histórico](https://mesa-de-tipos-equipo-6-txe723cqm-lichatuca13.vercel.app/) redirige con 302. La API de Vercel devolvió 403 al consultar equipos y despliegues.
- 0ca2976 separa X-Mesa-Demo-Token de Authorization. La prueba del proxy con ambas cabeceras pasó. Falta verificar la versión desplegada.
- 832abf9 corrige la espera del cierre tras final, admite CRLF fragmentados y limita el cliente a 215 s. Se probó con una conexión abierta simulada. El backend envía latidos cada 5 s y limita el flujo a 180 s. A2A tiene 180 s de espera pero comparte el plazo global con MCP y Gemini. Vercel tiene 210 s configurados. El arranque en frío puede consumir el margen. Se agregó registro de etapa, tiempo acumulado y estado del dictamen por run_id. Falta confirmar la causa remota con logs.
- Python 139 aprobadas y 51 subpruebas aprobadas. Se omitieron 3 de PostgreSQL y 3 de proveedores. Node 7 aprobadas. Reutilización probada con SQLite y modelo simulado. Cero llamadas reales a Gemini durante esta revisión.

## Ensayo pendiente

1. Recuperar acceso en [Vercel](https://vercel.com/dashboard), [Render](https://dashboard.render.com/) y [Neon](https://console.neon.tech/). Confirmar URLs y despliegue exclusivo de ensayo. Mantener secretos en Render. Verificar conexión TLS a Neon, auditor privado, /api/health y 401 sin token. Conservar los límites compartidos de 6 llamadas por hora y 12 diarias o los existentes si son menores.
2. Revisar cuotas, solicitudes y resultados previos antes de gastar. Si hay un resultado incierto, rastrear el run_id sin reenviar. Para una previsión nueva enviar una sola solicitud híbrida con clave de idempotencia única. Registrar evidencia MCP al corte, propuesta, dictamen A2A, final, llamadas y tokens. Confirmar que el dictamen favorable se guardó.
3. Reiniciar solo Render de ensayo. Comparar cuotas, capturas, clave y previsión en Neon. Verificar 409 para la clave persistida. Con presupuesto de llamadas nuevas en cero, cambiar solo la cartera y usar otra clave dentro de 24 h. Exigir el mismo run_id_auditado, impacto recalculado y cero llamadas nuevas. Restaurar límites originales. Verificar disponibilidad con la Mac apagada.
4. Registrar URLs y resultados sin secretos. Mantener producción archivada y el PR abierto hasta completar la validación y recibir aprobación.
