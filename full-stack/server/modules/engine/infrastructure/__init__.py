"""Adaptadores del motor: MCP, A2A y proveedores de modelos."""

import os

# El trazado heredado de a2a-sdk está obsoleto y avisa al importarse. No lo usamos, así
# que se desactiva antes de que cualquier módulo de este paquete importe el SDK. Si
# alguien define la variable a mano, se respeta.
os.environ.setdefault("OTEL_INSTRUMENTATION_A2A_SDK_ENABLED", "false")
