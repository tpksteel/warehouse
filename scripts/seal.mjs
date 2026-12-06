#!/usr/bin/env node
// Шифрование для каталога, закрытого паролем. Вызывается из collect.py.
//
//   node scripts/seal.mjs encrypt <откуда> <куда>
//   node scripts/seal.mjs decrypt <откуда> <куда>
//
// Вместо пути можно указать «-»: тогда данные читаются со входа или пишутся на выход.
// Ключ (32 байта, 64 шестнадцатеричных знака) передаётся в переменной CATALOG_KEY,
// а не в командной строке: командную строку видно в списке процессов.
//
// Шифр: AES-256-GCM. Формат файла: nonce (12 байт) + шифртекст + метка (16 байт).
// Тот же формат читает страница: docs/common.js, функция openSealed.
//
// Код возврата 2: ключ не подходит или файл повреждён.

import { createCipheriv, createDecipheriv, randomBytes } from 'node:crypto';
import { readFileSync, writeFileSync } from 'node:fs';

const NONCE = 12;
const TAG = 16;

const [mode, source, target] = process.argv.slice(2);
const key = Buffer.from(process.env.CATALOG_KEY || '', 'hex');
if (!['encrypt', 'decrypt'].includes(mode) || !source || !target || key.length !== 32) {
  console.error('Запуск: CATALOG_KEY=<64 hex> node seal.mjs encrypt|decrypt <откуда> <куда>');
  process.exit(64);
}

const input = readFileSync(source === '-' ? 0 : source);
let output;

if (mode === 'encrypt') {
  const nonce = randomBytes(NONCE);
  const cipher = createCipheriv('aes-256-gcm', key, nonce, { authTagLength: TAG });
  output = Buffer.concat([nonce, cipher.update(input), cipher.final(), cipher.getAuthTag()]);
} else {
  if (input.length < NONCE + TAG) process.exit(2);
  const decipher = createDecipheriv('aes-256-gcm', key, input.subarray(0, NONCE), { authTagLength: TAG });
  decipher.setAuthTag(input.subarray(input.length - TAG));
  try {
    output = Buffer.concat([decipher.update(input.subarray(NONCE, input.length - TAG)), decipher.final()]);
  } catch {
    process.exit(2);
  }
}

if (target === '-') process.stdout.write(output);
else writeFileSync(target, output);
