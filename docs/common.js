// Общее для каталога (index.html) и карточки программы (product.html).

const DL_SVG = `<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v13"/><polyline points="5 14 12 21 19 14"/><line x1="3" y1="21" x2="21" y2="21"/></svg>`;

// Названия и описания приходят из репозиториев: в разметку они попадают только через esc().
function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function formatSize(bytes) {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} КБ`;
  return `${(bytes / (1024 * 1024)).toFixed(1).replace('.', ',')} МБ`;
}

function formatDate(isoDate) {
  const [y, m, d] = (isoDate || '').split('-');
  return d ? `${d}.${m}.${y}` : '';
}

// Открытый каталог лежит в catalog.json целиком. У закрытого паролем там только
// сведения для получения ключа (sealed), а сам каталог зашифрован в catalog.enc.
async function loadCatalog() {
  const response = await fetch('./catalog.json', { cache: 'no-cache' });
  if (!response.ok) throw new Error(`catalog.json: ${response.status}`);
  const data = await response.json();
  if (!data.sealed) return data;
  vault = data.sealed;
  const text = await unlock(await fetchBytes('./catalog.enc', 'no-cache'));
  addSignOut();
  return JSON.parse(text);
}

// Файл для кнопки «скачать»: под выбранную версию Tekla, иначе первый файл релиза.
function pickAsset(version, tekla) {
  const assets = version?.assets || [];
  return (tekla && assets.find(a => a.tekla === tekla)) || assets[0] || null;
}

// Подсказка у кнопок скачивания. Нужна, только когда файлы лежат в закрытых репозиториях.
function downloadHint(catalog) {
  if (catalog.access !== 'members') return '';
  return `Файлы хранятся в закрытых репозиториях. Если GitHub показывает «404», <a href="https://github.com/login" target="_blank" rel="noopener">войдите в GitHub</a> под аккаунтом, который состоит в организации ${esc(catalog.org)}.`;
}

// Атрибуты ссылки на файл. Зашифрованный файл скачивает и расшифровывает сама страница.
function downloadAttrs(asset) {
  if (asset.file) return `href="#" data-sealed-file="${esc(asset.file)}" data-name="${esc(asset.name)}"`;
  return `href="${esc(asset.url)}"`;
}

// Картинка программы: адрес файла или, в закрытом каталоге, зашифрованный файл { file, type }.
function imageTag(image, className, lazy = true) {
  if (!image) return '';
  if (typeof image === 'string') return `<img class="${className}" src="${esc(image)}" alt=""${lazy ? ' loading="lazy"' : ''}>`;
  const ready = sealedImages.get(image.file);
  if (typeof ready === 'string') return `<img class="${className}" src="${ready}" alt="">`;
  return `<img class="${className}" data-sealed-image="${esc(image.file)}" data-type="${esc(image.type)}" alt="">`;
}

/* ── Каталог, закрытый паролем ──
   Сборщик шифрует каталог, картинки и файлы программ (AES-256-GCM, scripts/seal.mjs).
   Ключ получается из пароля (PBKDF2). Без пароля на странице нет ничего, кроме формы входа. */

const KEY_STORE = 'tpksteelCatalogKey';
let vault = null;       // соль и число итераций из catalog.json; null, если каталог открытый
let vaultKey = null;    // ключ AES-GCM, появляется после входа
const sealedImages = new Map();   // файл картинки → адрес расшифрованной копии (или обещание адреса)

const fromBase64 = text => Uint8Array.from(atob(text), c => c.charCodeAt(0));
const toBase64 = bytes => btoa(String.fromCharCode(...bytes));

async function fetchBytes(path, cache = 'default') {
  const response = await fetch(path, { cache });
  if (!response.ok) throw new Error(`${path}: ${response.status}`);
  return new Uint8Array(await response.arrayBuffer());
}

// Формат зашифрованного файла: nonce (12 байт) + шифртекст + метка.
function decrypt(key, data) {
  return crypto.subtle.decrypt({ name: 'AES-GCM', iv: data.subarray(0, 12) }, key, data.subarray(12));
}

async function openSealed(path) {
  return decrypt(vaultKey, await fetchBytes(path));
}

async function keyBytesFromPassword(password) {
  const material = await crypto.subtle.importKey('raw', new TextEncoder().encode(password.normalize('NFC').trim()), 'PBKDF2', false, ['deriveBits']);
  const bits = await crypto.subtle.deriveBits(
    { name: 'PBKDF2', hash: 'SHA-256', salt: fromBase64(vault.salt), iterations: vault.iterations }, material, 256);
  return new Uint8Array(bits);
}

// Ключ, сохранённый при прошлом входе. После смены пароля соль другая, и он не подходит.
function savedKeyBytes() {
  for (const store of [sessionStorage, localStorage]) {
    try {
      const saved = JSON.parse(store.getItem(KEY_STORE));
      if (saved?.salt === vault.salt) return fromBase64(saved.key);
    } catch {}
  }
  return null;
}

function forgetKey() {
  for (const store of [sessionStorage, localStorage]) {
    try { store.removeItem(KEY_STORE); } catch {}
  }
}

// Расшифровывает каталог этим ключом. null, если ключ не подходит.
async function tryKey(keyBytes, sealedCatalog) {
  const key = await crypto.subtle.importKey('raw', keyBytes, 'AES-GCM', false, ['decrypt']);
  try {
    const text = new TextDecoder().decode(await decrypt(key, sealedCatalog));
    vaultKey = key;
    return text;
  } catch {
    return null;
  }
}

// Возвращает текст каталога: сразу, если ключ сохранён, иначе после верного пароля.
async function unlock(sealedCatalog) {
  if (!window.crypto?.subtle) throw new Error('Браузер не умеет расшифровывать: страницу нужно открывать по https.');
  const saved = savedKeyBytes();
  if (saved) {
    const text = await tryKey(saved, sealedCatalog);
    if (text !== null) return text;
  }
  forgetKey();   // сохранённого ключа нет или он от прежнего пароля

  const screen = document.createElement('div');
  screen.className = 'lock-screen';
  screen.innerHTML = `
    <form class="lock-box">
      <div class="lock-head"><img src="tpk-logo.png" alt="TPK Warehouse"></div>
      <div class="lock-body">
        <div class="lock-title">Каталог закрыт паролем</div>
        <input class="lock-input" type="password" placeholder="Пароль" autocomplete="current-password" required>
        <label class="lock-remember"><input type="checkbox" checked> Запомнить на этом компьютере</label>
        <button class="lock-submit" type="submit">Войти</button>
        <div class="lock-error" role="alert"></div>
      </div>
    </form>`;
  document.body.append(screen);
  const form = screen.querySelector('form');
  const input = screen.querySelector('.lock-input');
  const button = screen.querySelector('.lock-submit');
  const error = screen.querySelector('.lock-error');
  input.focus();

  return new Promise(resolve => {
    form.addEventListener('submit', async event => {
      event.preventDefault();
      button.disabled = true;
      button.textContent = 'Проверяю…';
      error.textContent = '';
      let keyBytes, text = null, problem = 'Неверный пароль';
      try {
        keyBytes = await keyBytesFromPassword(input.value);
        text = await tryKey(keyBytes, sealedCatalog);
      } catch {
        problem = 'Не удалось проверить пароль. Обновите страницу и попробуйте ещё раз.';
      }
      if (text === null) {
        button.disabled = false;
        button.textContent = 'Войти';
        error.textContent = problem;
        input.select();
        return;
      }
      const store = screen.querySelector('.lock-remember input').checked ? localStorage : sessionStorage;
      try { store.setItem(KEY_STORE, JSON.stringify({ salt: vault.salt, key: toBase64(keyBytes) })); } catch {}
      screen.remove();
      resolve(text);
    });
  });
}

// Кнопка «Выйти» в шапке: забывает ключ на этом компьютере.
function addSignOut() {
  const link = document.createElement('a');
  link.className = 'sign-out';
  link.href = '#';
  link.textContent = 'Выйти';
  link.addEventListener('click', event => {
    event.preventDefault();
    forgetKey();
    location.reload();
  });
  document.querySelector('header').append(link);
}

// Подставляет расшифрованные картинки в только что нарисованную разметку.
function showSealedImages(root) {
  for (const img of root.querySelectorAll('img[data-sealed-image]')) {
    const file = img.dataset.sealedImage;
    if (!sealedImages.has(file)) {
      sealedImages.set(file, openSealed(file).then(bytes => {
        const url = URL.createObjectURL(new Blob([bytes], { type: img.dataset.type }));
        sealedImages.set(file, url);
        return url;
      }));
    }
    Promise.resolve(sealedImages.get(file)).then(url => { img.src = url; }, () => {});
  }
}

// Зашифрованный файл: скачать, расшифровать и отдать браузеру под настоящим именем.
document.addEventListener('click', async event => {
  const link = event.target.closest('a[data-sealed-file]');
  if (!link) return;
  event.preventDefault();
  if (link.classList.contains('busy')) return;
  link.classList.add('busy');
  try {
    const bytes = await openSealed(link.dataset.sealedFile);
    const url = URL.createObjectURL(new Blob([bytes], { type: 'application/octet-stream' }));
    const save = Object.assign(document.createElement('a'), { href: url, download: link.dataset.name });
    document.body.append(save);
    save.click();
    save.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  } catch {
    alert('Не удалось скачать файл. Обновите страницу и попробуйте ещё раз.');
  } finally {
    link.classList.remove('busy');
  }
});
