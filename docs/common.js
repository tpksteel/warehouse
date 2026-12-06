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

async function loadCatalog() {
  const response = await fetch('./catalog.json', { cache: 'no-cache' });
  if (!response.ok) throw new Error(`catalog.json: ${response.status}`);
  return response.json();
}

// Файл для кнопки «скачать»: под выбранную версию Tekla, иначе первый файл релиза.
function pickAsset(version, tekla) {
  const assets = version?.assets || [];
  return (tekla && assets.find(a => a.tekla === tekla)) || assets[0] || null;
}

// Подсказка у кнопок скачивания. При открытом скачивании она не нужна.
function downloadHint(catalog) {
  if (catalog.publicDownloads) return '';
  return `Файлы хранятся в закрытых репозиториях. Если GitHub показывает «404», <a href="https://github.com/login" target="_blank" rel="noopener">войдите в GitHub</a> под аккаунтом, который состоит в организации ${esc(catalog.org)}.`;
}
