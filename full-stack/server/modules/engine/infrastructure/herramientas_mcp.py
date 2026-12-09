"""Cliente MCP del analista contra el servidor de evidencia de data_plane."""

import sys
from pathlib import Path
from typing import Any, Self

from mcp.client import Client
from mcp.client.stdio import StdioServerParameters
from mcp.server.mcpserver import MCPServer
from pydantic import TypeAdapter, ValidationError

from modules.data_plane.domain.evidencia import ResultadoEvidencia
from modules.data_plane.domain.mercado import ResultadoMercado
from modules.data_plane.domain.sensibilidad import ResultadoSensibilidad
from modules.data_plane.domain.verificacion import AfirmacionCifra, ResultadoVerificacion

from ..application.analista import ErrorHerramienta
from ..application.auditor import Corte
from ..domain.prevision import Cartera

RAIZ_SERVIDOR = Path(__file__).parents[3]
_EVIDENCIA = TypeAdapter(ResultadoEvidencia)
_SENSIBILIDAD = TypeAdapter(ResultadoSensibilidad)
_VERIFICACION = TypeAdapter(ResultadoVerificacion)
_AFIRMACION = TypeAdapter(AfirmacionCifra)


def servidor_stdio() -> StdioServerParameters:
    """Lanza apps/data_mcp.py como subproceso, igual que lo haría cualquier cliente MCP."""
    return StdioServerParameters(
        command=sys.executable, args=["-m", "apps.data_mcp"], cwd=RAIZ_SERVIDOR
    )


class HerramientasMCP:
    """Una sesión MCP reutilizada para todas las llamadas de una ejecución.

    Se usa como contexto asíncrono: `async with HerramientasMCP() as herramientas`.
    Admite el servidor en proceso (pruebas) o por stdio (por defecto).
    """

    def __init__(self, servidor: MCPServer | StdioServerParameters | None = None) -> None:
        self._cliente = Client(servidor if servidor is not None else servidor_stdio())

    async def __aenter__(self) -> Self:
        await self._cliente.__aenter__()
        return self

    async def __aexit__(
        self, tipo: type[BaseException] | None, valor: BaseException | None, traza: Any
    ) -> bool:
        try:
            await self._cliente.__aexit__(tipo, valor, traza)
        except BaseExceptionGroup as grupo:
            # El cliente envuelve en grupos la excepción que ya salía del bloque `async with`.
            # Si no hay nada más, se deja salir la original para que se pueda capturar por tipo.
            if valor is None or _hojas(grupo) != [valor]:
                raise
        return False

    async def _llamar(self, herramienta: str, argumentos: dict[str, Any]) -> Any:
        resultado = await self._cliente.call_tool(herramienta, argumentos)
        if resultado.is_error or resultado.structured_content is None:
            texto = " ".join(getattr(bloque, "text", "") for bloque in resultado.content)
            raise ErrorHerramienta(f"{herramienta}: {texto or 'sin contenido estructurado'}")
        return resultado.structured_content

    async def obtener_evidencia(self, corte: Corte) -> ResultadoEvidencia:
        datos = await self._llamar("obtener_evidencia", _argumentos_corte(corte))
        return _EVIDENCIA.validate_python(datos)

    async def obtener_expectativa_mercado(self, corte: Corte) -> ResultadoMercado:
        datos = await self._llamar("obtener_expectativa_mercado", {
            "banco": corte.banco, "fecha_reunion": corte.fecha_reunion.isoformat(),
            "as_of": corte.as_of.isoformat(),
        })
        try:
            return ResultadoMercado.model_validate(datos)
        except ValidationError as error:
            raise ErrorHerramienta("El MCP devolvió una expectativa de mercado inválida.") from error

    async def verificar_cifra(
        self, corte: Corte, afirmacion: AfirmacionCifra
    ) -> ResultadoVerificacion:
        datos = await self._llamar("verificar_cifra", {
            **_argumentos_corte(corte),
            "afirmacion": _AFIRMACION.dump_python(afirmacion, mode="json"),
        })
        return _VERIFICACION.validate_python(datos)

    async def calcular_sensibilidad(
        self, cartera: Cartera, cambio_pb: int
    ) -> ResultadoSensibilidad:
        datos = await self._llamar("calcular_sensibilidad", {
            "valor_mercado": cartera.valor_mercado,
            "duracion_modificada": cartera.duracion_modificada,
            "shock_rendimiento_pb": cambio_pb,
        })
        return _SENSIBILIDAD.validate_python(datos)


def _hojas(grupo: BaseExceptionGroup) -> list[BaseException]:
    return [
        hoja
        for excepcion in grupo.exceptions
        for hoja in (
            _hojas(excepcion) if isinstance(excepcion, BaseExceptionGroup) else [excepcion]
        )
    ]


def _argumentos_corte(corte: Corte) -> dict[str, str]:
    return {
        "banco": corte.banco,
        "fecha_reunion": corte.fecha_reunion.isoformat(),
        "as_of": corte.as_of.isoformat(),
        "modo": corte.modo,
    }
