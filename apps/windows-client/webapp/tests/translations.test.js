import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { translate, translateNotice, getSavedLanguage, saveLanguage } from '../src/translations.js';
import { pt } from '../src/portuguese.js';

test('Portuguese covers every existing English interface key', () => {
  const source = readFileSync(new URL('../src/translations.js', import.meta.url), 'utf8');
  const english = source.split('const en = {')[1].split('const es = {')[0];
  const keys = [...english.matchAll(/^\s*("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')\s*:/gm)]
    .map(([_, literal]) => literal[0] === '"' ? JSON.parse(literal) : literal.slice(1, -1));
  assert.ok(keys.length > 180);
  assert.deepEqual(keys.filter((key) => !Object.hasOwn(pt, key)), []);
});

test('Portuguese and existing languages persist and unknown customer text stays intact', () => {
  let saved;
  globalThis.localStorage = { getItem: () => saved, setItem: (_key, value) => { saved = value; } };
  for (const language of ['en', 'es', 'pt']) {
    saveLanguage(language);
    assert.equal(getSavedLanguage(), language);
    assert.equal(translate(language, 'Customer original message 123'), 'Customer original message 123');
  }
  saved = 'invalid';
  assert.equal(getSavedLanguage(), 'es');
  delete globalThis.localStorage;
  assert.equal(getSavedLanguage(), 'es');
});

test('Portuguese notifications translate recognized prefixes without changing details', () => {
  assert.equal(translateNotice('pt', 'No se pudo enviar archivo: offline'), 'Não foi possível enviar o arquivo: offline');
  assert.equal(translate('en', 'Enviar'), 'Send');
  assert.equal(translate('es', 'Enviar'), 'Enviar');
  assert.equal(translate('pt', 'Enviar'), 'Enviar');
});
