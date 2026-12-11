function numero(texto) {
  const limpio = texto.trim();
  if (!/^[+-]?(?:\d+(?:[.,]\d+)?|[.,]\d+)$/.test(limpio)) {
    throw new Error('Usa números y separa el choque y la probabilidad con dos puntos.');
  }
  return Number(limpio.replace(',', '.'));
}

export function simularCartera(valor, duracion, texto) {
  if (!Number.isFinite(valor) || valor < 0 || !Number.isFinite(duracion)) {
    throw new Error('Introduce un valor de cartera no negativo y una duración finita.');
  }
  const filas = texto.trim().split(/\r?\n/).filter(linea => linea.trim());
  if (!filas.length || filas.length > 30) throw new Error('Introduce entre uno y treinta escenarios.');
  const cambios = new Set();
  const escenarios = filas.map(linea => {
    const columnas = linea.split(':');
    if (columnas.length !== 2) throw new Error('Usa el formato choque en pb: probabilidad en %.');
    const [cambio, probabilidad] = columnas.map(numero);
    if (!Number.isFinite(cambio) || cambios.has(cambio) || !(probabilidad >= 0 && probabilidad <= 100)) {
      throw new Error('Usa choques distintos y probabilidades entre 0 y 100 %.');
    }
    cambios.add(cambio);
    const variacion = -duracion * (cambio / 10_000);
    const impacto = variacion * valor;
    if (!Number.isFinite(variacion * 100) || !Number.isFinite(impacto)) {
      throw new Error('El impacto está fuera del rango numérico.');
    }
    return {cambio, probabilidad, impacto, variacion};
  });
  const total = escenarios.reduce((suma, fila) => suma + fila.probabilidad, 0);
  if (Math.abs(total - 100) > 1e-6) throw new Error('Las probabilidades deben sumar 100 %.');
  const esperado = escenarios.reduce((suma, fila) => suma + fila.impacto * (fila.probabilidad / 100), 0);
  if (!Number.isFinite(esperado)) throw new Error('El impacto esperado está fuera del rango numérico.');
  return {escenarios, esperado};
}
