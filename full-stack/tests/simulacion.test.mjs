import assert from 'node:assert/strict';
import { test } from 'node:test';
import { simularCartera } from '../client/assets/simulacion.mjs';

test('recalcula con supuestos alternativos', () => {
  const escenarios = '-25: 0\n0: 60\n-50: 20\n25: 20';
  const inicial = simularCartera(1e7, 6.5, escenarios);
  assert.equal(inicial.esperado, 32500);
  assert.equal(inicial.escenarios[2].impacto, 325000);
  assert.equal(simularCartera(2e7, 6.5, escenarios).esperado, 65000);
  assert.equal(simularCartera(1e7, 0, escenarios).esperado, 0);
});

test('permite choques alternativos y rechaza distribuciones inválidas', () => {
  const alternativa = simularCartera(1e7, 6.5, '-77,5: 100');
  assert.ok(Math.abs(alternativa.esperado - 503750) < .001);
  assert.throws(() => simularCartera(1e7, 6.5, '0: 70'), /100/);
  assert.throws(() => simularCartera(1e7, 6.5, '0: 50\n0: 50'), /distintos/);
  assert.throws(() => simularCartera(1e7, 6.5, '0: 110'), /probabilidades/);
});
