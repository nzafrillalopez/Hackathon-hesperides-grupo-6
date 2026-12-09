"""Pronosticador del analista con la API de Claude y salida estructurada."""

from collections.abc import Sequence

import anthropic

from modules.data_plane.domain.evidencia import ResultadoEvidencia

from ..application.analista import ProveedorNoDisponible, RespuestaModelo
from ..domain.prevision import BorradorPropuesta, SolicitudPrevision
from .instrucciones import SISTEMA, mensaje

MODELO = "claude-opus-5-5"
# Si un clasificador de seguridad rechaza la petición, la API la repite con otro modelo.
# No cubre caídas ni límites de uso: para eso está la cadena de proveedores.
BETA_RESPALDO = "server-side-fallback-2026-07-01"
_SIN_CREDENCIALES = "Could not resolve authentication method"


class PronosticadorClaude:
    def __init__(
        self,
        cliente: anthropic.AsyncAnthropic | None = None,
        modelo: str = MODELO,
        esfuerzo: str = "high",
        max_tokens: int = 16000,
        espera_s: float = 120.0,
        reintentos: int = 1,
    ) -> None:
        # El SDK ya reintenta los errores transitorios; aquí solo se acota la espera, porque
        # cada segundo perdido aquí retrasa el paso al siguiente proveedor.
        self.cliente = cliente or anthropic.AsyncAnthropic(
            timeout=espera_s, max_retries=reintentos
        )
        self.modelo = modelo
        self.esfuerzo = esfuerzo
        self.max_tokens = max_tokens

    @property
    def nombre(self) -> str:
        return f"{self.modelo} (esfuerzo {self.esfuerzo})"

    async def proponer(
        self,
        solicitud: SolicitudPrevision,
        evidencia: ResultadoEvidencia,
        correcciones: Sequence[str],
    ) -> RespuestaModelo:
        try:
            respuesta = await self.cliente.beta.messages.parse(
                model=self.modelo,
                max_tokens=self.max_tokens,
                system=SISTEMA,
                messages=[{
                    "role": "user", "content": mensaje(solicitud, evidencia, correcciones)
                }],
                output_format=BorradorPropuesta,
                output_config={"effort": self.esfuerzo},
                betas=[BETA_RESPALDO],
                fallbacks="default",
            )
        except anthropic.AuthenticationError as error:
            raise ProveedorNoDisponible("Credenciales de Claude no válidas.") from error
        except anthropic.RateLimitError as error:
            raise ProveedorNoDisponible("Límite de uso de Claude agotado.") from error
        except anthropic.APIStatusError as error:
            raise ProveedorNoDisponible(
                f"Claude devolvió HTTP {error.status_code}: {error.message}"
            ) from error
        except anthropic.APIConnectionError as error:
            raise ProveedorNoDisponible("No se pudo conectar con Claude.") from error
        except TypeError as error:
            # El SDK lo lanza antes de enviar nada si no encuentra ninguna credencial.
            if _SIN_CREDENCIALES not in str(error):
                raise
            raise ProveedorNoDisponible("No hay credenciales de Claude configuradas.") from error

        if respuesta.stop_reason == "refusal":
            raise ProveedorNoDisponible("Claude rechazó la petición.")
        if respuesta.stop_reason == "max_tokens":
            raise ProveedorNoDisponible("La respuesta de Claude se cortó por longitud.")
        if respuesta.parsed_output is None:
            raise ProveedorNoDisponible("Claude no devolvió una propuesta estructurada.")
        return RespuestaModelo(
            borrador=respuesta.parsed_output,
            modelo=respuesta.model,
            tokens_entrada=respuesta.usage.input_tokens,
            tokens_salida=respuesta.usage.output_tokens,
        )

    async def cerrar(self) -> None:
        await self.cliente.close()
