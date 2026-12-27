#!/usr/bin/env python3
"""Собирает каталог программ организации из релизов GitHub.

В каталог попадает каждый репозиторий организации, у которого есть
опубликованный релиз с файлом. Отдельного файла-описания в репозитории
программы не нужно: всё берётся из того, что уже есть на GitHub.

  название     первый заголовок README, иначе имя репозитория
  описание     описание репозитория (поле About)
  автор        раздел README «Кто отвечает», иначе главный автор коммитов
  версии       релизы: номер, дата, список изменений, файлы
  картинка     файл с «preview» или «screenshot» в имени (png, jpg, webp, gif)
  версия Tekla тема репозитория tekla-2021, год в имени файла или в описании

Кто может скачать файлы, задаёт настройка access:

  members   ссылки ведут на закрытые релизы: скачивают только участники организации
  public    файлы копируются в релизы этого (открытого) репозитория: скачивает любой
  password  каталог, картинки и файлы шифруются паролем из CATALOG_PASSWORD
            и лежат в docs; страница расшифровывает их после ввода пароля

Запуск: python3 scripts/collect.py
Проверка без изменений: python3 scripts/collect.py --dry-run
Доступ к GitHub идёт через программу gh. В облаке она берёт токен из
переменной GH_TOKEN, на компьютере использует вход, сделанный `gh auth login`.
Проверка на копии страницы: переменные CATALOG_CONFIG (файл настроек) и CATALOG_DOCS
(папка страницы) и ключ --local, с которым релизы на GitHub не меняются.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
CONFIG = json.loads(Path(os.environ.get("CATALOG_CONFIG") or ROOT / "catalog.config.json").read_text(encoding="utf-8"))
ORG = CONFIG["org"]
DOCS = Path(os.environ.get("CATALOG_DOCS") or ROOT / "docs")
IMAGES = DOCS / "images"
FILES = DOCS / "files"                 # зашифрованные файлы программ (access: password)
CATALOG = DOCS / "catalog.json"        # каталог; при access: password в нём только соль и число итераций
SEALED_CATALOG = DOCS / "catalog.enc"  # зашифрованный каталог (access: password)
CATALOG_REPO = f"{ORG}/{CONFIG.get('catalog_repo', 'warehouse')}"
ACCESS = CONFIG.get("access", "members")
if ACCESS not in ("members", "public", "password"):
    sys.exit(f"catalog.config.json: access может быть members, public или password, а указано «{ACCESS}».")
PUBLIC = ACCESS == "public"
SEALED = ACCESS == "password"
DRY_RUN = "--dry-run" in sys.argv
LOCAL = "--local" in sys.argv   # пишет папку страницы, но не трогает релизы на GitHub

# Журнал сборки открытого репозитория виден всем. Когда каталог закрыт паролем, имён программ
# и файлов в журнале быть не должно: в облаке вместо них пишется обезличенный текст.
HIDE_NAMES = SEALED and bool(os.environ.get("GITHUB_ACTIONS"))
HIDDEN = ("Подробности скрыты: каталог закрыт паролем, а журнал сборки виден всем. "
          "Чтобы увидеть ошибку целиком, запустите сборщик на своём компьютере (см. README).")


def named(text, hidden):
    """Текст для журнала: с именами или, если их надо скрыть, обезличенный."""
    return hidden if HIDE_NAMES else text


def http_status(error):
    match = re.search(r"HTTP \d{3}", error)
    return match.group(0) if match else "без кода ответа"

IMAGE_RE = re.compile(r"(preview|screenshot)[^/]*\.(png|jpe?g|webp|gif)$", re.IGNORECASE)
IMAGE_MAX_BYTES = 2 * 1024 * 1024
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}
HEARTBEAT = timedelta(days=7)   # раз в неделю каталог переписывается, даже если ничего не менялось


# ── GitHub ──────────────────────────────────────────────────────────────────

def gh(path, raw=False):
    """Ответ GitHub API в виде байтов. None, если такого адреса нет (404)."""
    cmd = ["gh", "api", path]
    if raw:
        cmd += ["-H", "Accept: application/vnd.github.raw"]
    result = subprocess.run(cmd, capture_output=True)
    if result.returncode != 0:
        error = result.stderr.decode("utf-8", "replace").strip()
        if "HTTP 404" in error:
            return None
        sys.exit(named(f"Ошибка GitHub при запросе {path}:\n{error}",
                       f"Ошибка GitHub при чтении репозиториев ({http_status(error)}). {HIDDEN}"))
    return result.stdout


def gh_download(path, target):
    """Сохраняет файл релиза на диск, не загружая его целиком в память."""
    with open(target, "wb") as out:
        result = subprocess.run(["gh", "api", path, "-H", "Accept: application/octet-stream"],
                                stdout=out, stderr=subprocess.PIPE)
    if result.returncode != 0:
        error = result.stderr.decode("utf-8", "replace").strip()
        sys.exit(named(f"Не удалось скачать {path}:\n{error}",
                       f"Не удалось скачать файл программы ({http_status(error)}). {HIDDEN}"))


def gh_write(*args):
    """Команда gh с правом записи в репозиторий каталога. В облаке это токен самой сборки
    (MIRROR_TOKEN): токен приложения умеет только читать."""
    if DRY_RUN or LOCAL:
        return
    env = dict(os.environ)
    if env.get("MIRROR_TOKEN"):
        env["GH_TOKEN"] = env["MIRROR_TOKEN"]
    result = subprocess.run(["gh", *args], capture_output=True, env=env)
    if result.returncode != 0:
        error = result.stderr.decode("utf-8", "replace").strip()
        sys.exit(named(f"Ошибка GitHub: gh {' '.join(args[:3])}\n{error}",
                       f"Ошибка GitHub: gh {' '.join(args[:2])} ({http_status(error)}). {HIDDEN}"))


def gh_json(path):
    body = gh(path)
    return json.loads(body) if body and body.strip() else None


def gh_list(path):
    items, page = [], 1
    joiner = "&" if "?" in path else "?"
    while True:
        batch = gh_json(f"{path}{joiner}per_page=100&page={page}") or []
        items += batch
        if len(batch) < 100:
            return items
        page += 1


# ── Разбор README ───────────────────────────────────────────────────────────

def split_sections(markdown):
    """[(заголовок второго уровня или None для вступления, текст), ...]"""
    sections, title, lines = [], None, []
    for line in markdown.replace("\r\n", "\n").split("\n"):
        match = re.match(r"^##\s+(.+?)\s*$", line)
        if match:
            sections.append((title, "\n".join(lines).strip()))
            title, lines = match.group(1), []
        else:
            lines.append(line)
    sections.append((title, "\n".join(lines).strip()))
    return sections


def is_placeholder(text):
    return not text or text.startswith("<")


def readme_title(markdown):
    match = re.search(r"^#\s+(.+?)\s*$", markdown, re.MULTILINE)
    title = match.group(1).strip() if match else ""
    return None if is_placeholder(title) else title


def readme_owner(markdown):
    for title, text in split_sections(markdown):
        if title and title.lower().startswith("кто отвечает"):
            first = next((l.strip() for l in text.split("\n") if l.strip()), "")
            return None if is_placeholder(first) else first
    return None


def readme_instructions(markdown, repo_url, branch):
    """README без заголовка и служебных разделов, со ссылками на файлы репозитория."""
    skip = [s.lower() for s in CONFIG.get("readme_skip_sections", [])]
    parts = []
    for title, text in split_sections(markdown):
        if title is None:
            text = re.sub(r"^#\s+.+$", "", text, count=1, flags=re.MULTILINE).strip()
            if text:
                parts.append(text)
        elif not any(title.lower().startswith(s) for s in skip):
            parts.append(f"## {title}\n\n{text}")
    result = "\n\n".join(parts).strip()
    blob = f"{repo_url}/blob/{branch}/"
    relative = r"(?!https?://|#|mailto:)([^)\s]+)"
    # Картинки из приватного репозитория на странице не откроются: остаётся ссылка.
    result = re.sub(r"!\[([^\]]*)\]\(" + relative + r"\)", lambda m: f"[{m.group(1) or m.group(2)}]({blob}{m.group(2)})", result)
    result = re.sub(r"(?<!!)\]\(" + relative + r"\)", lambda m: f"]({blob}{m.group(1)})", result)
    return result or None


# ── Релизы ──────────────────────────────────────────────────────────────────

def clean_notes(body):
    """Убирает из автоматических заметок GitHub служебные строки, оставляет список изменений."""
    if not body:
        return None
    kept, skipping = [], False
    for line in body.replace("\r\n", "\n").split("\n"):
        stripped = line.strip()
        if stripped.startswith("## "):
            skipping = stripped.lower().startswith("## new contributors")
            if skipping or stripped.lower() == "## what's changed":
                continue
        if skipping or stripped.startswith("**Full Changelog**"):
            continue
        kept.append(re.sub(r"\s+by @[\w-]+(\[bot\])? in https://github\.com/\S+$", "", line))
    return "\n".join(kept).strip() or None


def tekla_from_filename(name, version):
    stem = name.replace(version, "") if version else name
    stem = re.sub(r"\d{4}\.\d{2}\.\d{2}(\.\d+)?", "", stem)
    match = re.search(r"(?<!\d)(20[12]\d)(?!\d)", stem)
    return match.group(1) if match else None


# Темы репозитория, которыми автор сам задаёт тип продукта.
PRODUCT_TYPES = ("type-plugin", "type-tekla-app", "type-macro", "type-app")


def product_type(repo):
    """Тип из темы репозитория. None: темы нет, тип определяет страница по файлам релиза."""
    topics = repo.get("topics") or []
    return next((t for t in PRODUCT_TYPES if t in topics), None)


def tekla_versions(repo, versions):
    found = set()
    for topic in repo.get("topics") or []:
        match = re.fullmatch(r"tekla-?(20[12]\d)", topic)
        if match:
            found.add(match.group(1))
    for version in versions:
        found.update(a["tekla"] for a in version["assets"] if a["tekla"])
    if not found:
        match = re.search(r"Tekla(?:\s+Structures)?\s+(20[12]\d)(?:\s*[–—-]\s*(20[12]\d))?", repo.get("description") or "")
        if match:
            first, last = int(match.group(1)), int(match.group(2) or match.group(1))
            found.update(str(year) for year in range(first, last + 1))
    return sorted(found)


def collect_versions(full_name):
    versions = []
    for release in gh_list(f"repos/{full_name}/releases"):
        if release.get("draft") or release.get("prerelease") or not release.get("assets"):
            continue
        number = re.sub(r"^v", "", release["tag_name"])
        versions.append({
            "version": number,
            "date": (release.get("published_at") or "")[:10],
            "notes": clean_notes(release.get("body")),
            "url": release["html_url"],
            "_tag": release["tag_name"],
            "assets": [{
                "_id": asset["id"],
                "name": asset["name"],
                "size": asset["size"],
                "url": asset["browser_download_url"],
                "tekla": tekla_from_filename(asset["name"], number),
                "downloads": asset.get("download_count", 0),
            } for asset in release["assets"]],
        })
    versions.sort(key=lambda v: v["date"], reverse=True)
    return versions


# ── Открытые копии файлов ───────────────────────────────────────────────────

# Метка в описании релиза-копии: по ней сборщик отличает свои релизы от любых других.
COPY_MARK = "<!-- копия для каталога: {} -->"
COPY_MARK_RE = re.compile(r"<!-- копия для каталога: \S+ -->")


def safe_name(name):
    """Имя файла, которое GitHub сохранит в релизе без изменений."""
    return re.sub(r"[^A-Za-z0-9._-]", ".", name)


def load_copies():
    """Копии, уже лежащие в релизах репозитория каталога: {тег: {имя файла: файл}}."""
    return {
        release["tag_name"]: {asset["name"]: asset for asset in release["assets"]}
        for release in gh_list(f"repos/{CATALOG_REPO}/releases")
        if COPY_MARK_RE.search(release.get("body") or "")
    }


def publish_version(full_name, repo_name, title, version, copies, wanted):
    """Кладёт файлы версии в релиз репозитория каталога и переводит ссылки на эти копии."""
    tag = f"{repo_name}-{version['_tag']}"
    wanted.add(tag)
    existing = copies.get(tag)
    with tempfile.TemporaryDirectory() as tmp:
        to_upload = []
        for asset in version["assets"]:
            name = safe_name(asset["name"])
            copy = (existing or {}).get(name)
            if copy and copy["size"] == asset["size"]:
                asset["downloads"] += copy.get("download_count", 0)
            else:
                target = Path(tmp) / name
                if not DRY_RUN:
                    gh_download(f"repos/{full_name}/releases/assets/{asset['_id']}", target)
                    if target.stat().st_size != asset["size"]:
                        sys.exit(f"Файл {asset['name']} из {full_name} скачался не полностью. Каталог не изменён.")
                to_upload.append(str(target))
            asset["name"] = name
            asset["url"] = f"https://github.com/{CATALOG_REPO}/releases/download/{quote(tag)}/{quote(name)}"

        if to_upload:
            print(f"    открытая копия {tag}: {', '.join(Path(p).name for p in to_upload)}")
            if DRY_RUN:
                pass
            elif existing is None:
                notes = f"{version['notes'] or ''}\n\n{COPY_MARK.format(f'{full_name}@' + version['_tag'])}".strip()
                gh_write("release", "create", tag, *to_upload, "--repo", CATALOG_REPO,
                         "--title", f"{title} {version['version']}", "--notes", notes)
            else:
                gh_write("release", "upload", tag, *to_upload, "--repo", CATALOG_REPO, "--clobber")

    # Файл убрали из исходного релиза: убираем и копию.
    for stale in sorted(set(existing or {}) - {a["name"] for a in version["assets"]}):
        print(f"    удаляю лишний файл копии {tag}: {stale}")
        if not DRY_RUN:
            gh_write("release", "delete-asset", tag, stale, "--repo", CATALOG_REPO, "--yes")


def remove_stale_copies(copies, wanted):
    """Удаляет копии релизов, которых больше нет в каталоге: программа исключена,
    релиз удалён или открытое скачивание выключено."""
    for tag in sorted(set(copies) - wanted):
        print(named(f"  удаляю открытую копию {tag}", "  удаляю открытую копию"))
        if not DRY_RUN:
            gh_write("release", "delete", tag, "--repo", CATALOG_REPO, "--yes", "--cleanup-tag")


def without_private(value):
    """Каталог без служебных полей (их имена начинаются с подчёркивания)."""
    if isinstance(value, dict):
        return {k: without_private(v) for k, v in value.items() if not k.startswith("_")}
    if isinstance(value, list):
        return [without_private(v) for v in value]
    return value


# ── Каталог, закрытый паролем ───────────────────────────────────────────────

KDF_ITERATIONS = 600_000   # PBKDF2-HMAC-SHA256: столько же считает страница при входе
PASSWORD_MIN = 12          # зашифрованные данные лежат в открытом репозитории, короткий пароль подбирается
SEAL_OVERHEAD = 28         # nonce и метка, которые шифр добавляет к файлу
# GitHub не принимает в репозиторий файлы больше 100 МБ. Файлы больше порога остаются по ссылке для участников.
SEALED_MAX_BYTES = min(int(CONFIG.get("sealed_file_max_mb", 50)), 95) * 1024 * 1024
SEAL_SCRIPT = ROOT / "scripts" / "seal.mjs"


def run_seal(key, mode, source, target, data=None):
    """Шифрует или расшифровывает через scripts/seal.mjs (AES-256-GCM). Возвращает процесс."""
    return subprocess.run(["node", str(SEAL_SCRIPT), mode, str(source), str(target)], input=data,
                          capture_output=True, env={**os.environ, "CATALOG_KEY": key.hex()})


def seal(key, target, source="-", data=None):
    """Шифрует файл source (или байты data) в файл target."""
    result = run_seal(key, "encrypt", source, target, data)
    if result.returncode != 0:
        sys.exit(f"Не удалось зашифровать {target.name}:\n{result.stderr.decode('utf-8', 'replace').strip()}")


def unseal(key, source):
    """Расшифрованное содержимое файла. None, если ключ не подходит."""
    result = run_seal(key, "decrypt", source, "-")
    if result.returncode == 2:
        return None
    if result.returncode != 0:
        sys.exit(f"Не удалось расшифровать {source.name}:\n{result.stderr.decode('utf-8', 'replace').strip()}")
    return result.stdout


def opaque_name(key, *parts):
    """Имя зашифрованного файла. По нему не видно, что внутри, и оно одно и то же от запуска
    к запуску: уже зашифрованный файл не шифруется заново. При смене пароля имена меняются."""
    naming_key = hmac.new(key, b"tpk-catalog/names", hashlib.sha256).digest()
    return hmac.new(naming_key, "\n".join(parts).encode("utf-8"), hashlib.sha256).hexdigest()[:32] + ".bin"


def open_vault(vault):
    """(ключ, соль, прошлый каталог). vault: соль и число итераций из catalog.json, если каталог
    уже закрыт. Новый ключ и пустой каталог, если пароль сменили или каталог до сих пор был
    открытым: тогда всё шифруется заново."""
    password = unicodedata.normalize("NFC", os.environ.get("CATALOG_PASSWORD", "")).strip()
    if not password:
        sys.exit("Каталог закрыт паролем (access: password), но пароль сборщику не задан: "
                 "нет секрета CATALOG_PASSWORD. См. README. Каталог не изменён.")
    if len(password) < PASSWORD_MIN:
        sys.exit(f"Пароль каталога короче {PASSWORD_MIN} знаков: такой подбирается перебором. "
                 "Задайте пароль длиннее. Каталог не изменён.")
    if not shutil.which("node"):
        sys.exit("Для шифрования каталога нужна программа node (Node.js), а она не найдена. Каталог не изменён.")
    if vault and SEALED_CATALOG.exists():
        if vault.get("iterations") == KDF_ITERATIONS:
            salt = base64.b64decode(vault["salt"])
            key = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, KDF_ITERATIONS, 32)
            previous = unseal(key, SEALED_CATALOG)
            if previous is not None:
                return key, salt, json.loads(previous)
        print("  пароль сменился: каталог и файлы шифруются заново")
    salt = os.urandom(16)
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, KDF_ITERATIONS, 32), salt, {}


def seal_version(full_name, version, key, wanted):
    """Кладёт зашифрованные файлы версии в docs/files и переводит ссылки на них."""
    for asset in version["assets"]:
        asset["downloads"] = 0   # страница отдаёт файлы сама: скачивания никто не считает
        if asset["size"] > SEALED_MAX_BYTES:
            asset["membersOnly"] = True   # слишком большой для репозитория: остаётся ссылка для участников
            continue
        name = opaque_name(key, "file", full_name, version["_tag"], asset["name"], str(asset["size"]), str(asset["_id"]))
        target = FILES / name
        wanted.add(name)
        if not (target.exists() and target.stat().st_size == asset["size"] + SEAL_OVERHEAD):
            print(named(f"    шифрую {asset['name']}", f"    шифрую файл, {asset['size'] // 1024} КБ"))
            if not DRY_RUN:
                with tempfile.TemporaryDirectory() as tmp:
                    plain = Path(tmp) / "file"
                    gh_download(f"repos/{full_name}/releases/assets/{asset['_id']}", plain)
                    if plain.stat().st_size != asset["size"]:
                        sys.exit(named(f"Файл {asset['name']} из {full_name} скачался не полностью. Каталог не изменён.",
                                       "Файл программы скачался не полностью. Каталог не изменён."))
                    FILES.mkdir(parents=True, exist_ok=True)
                    seal(key, target, plain)
        asset["file"] = f"files/{name}"
        del asset["url"]


def remove_extra(folder, keep):
    """Удаляет из папки страницы файлы, которые каталогу больше не нужны."""
    if folder.is_dir():
        for item in folder.iterdir():
            if item.is_file() and item.name not in keep and not item.name.startswith("."):
                item.unlink()


# ── Картинка и автор ────────────────────────────────────────────────────────

def git_blob_sha(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def collect_image(full_name, repo_name, branch, key):
    """Копирует картинку программы в docs/images: приватный репозиторий снаружи не виден.
    В закрытом каталоге картинка шифруется, а её имя ничего не говорит о программе."""
    tree = gh_json(f"repos/{full_name}/git/trees/{quote(branch, safe='')}?recursive=1") or {}
    candidates = [
        item for item in tree.get("tree", [])
        if item["type"] == "blob" and IMAGE_RE.search(item["path"]) and item.get("size", 0) <= IMAGE_MAX_BYTES
    ]
    if not candidates:
        return None
    best = min(candidates, key=lambda item: (item["path"].count("/"), item["path"]))
    suffix = Path(best["path"]).suffix.lower()
    source = f"repos/{full_name}/contents/{quote(best['path'])}?ref={quote(branch, safe='')}"
    if SEALED:
        target = IMAGES / opaque_name(key, "image", full_name, best["sha"])
        if not target.exists() and not DRY_RUN:
            data = gh(source, raw=True)
            if data is None:
                return None
            seal(key, target, data=data)
        return {"file": f"images/{target.name}", "type": IMAGE_TYPES[suffix]}
    target = IMAGES / f"{repo_name}{suffix}"
    if not (target.exists() and git_blob_sha(target.read_bytes()) == best["sha"]):
        data = gh(source, raw=True)
        if data is None:
            return None
        target.write_bytes(data)
    return f"images/{target.name}"


_people = {}

def person_name(login):
    if login not in _people:
        configured = (CONFIG.get("people") or {}).get(login)
        _people[login] = configured or (gh_json(f"users/{login}") or {}).get("name") or login
    return _people[login]


def collect_author(full_name, readme):
    owner = readme_owner(readme) if readme else None
    if owner:
        return owner, None
    for contributor in gh_json(f"repos/{full_name}/contributors?per_page=10") or []:
        if contributor.get("type") == "User":
            return person_name(contributor["login"]), contributor["html_url"]
    return None, None


# ── Сборка каталога ─────────────────────────────────────────────────────────

def collect_product(repo, copies, wanted, key, sealed_files):
    full_name, name, branch = repo["full_name"], repo["name"], repo["default_branch"]
    versions = collect_versions(full_name)
    if not versions:
        return None
    readme_bytes = gh(f"repos/{full_name}/readme", raw=True)
    readme = readme_bytes.decode("utf-8", "replace") if readme_bytes else ""
    title = readme_title(readme) or name
    for version in versions:
        if PUBLIC:
            publish_version(full_name, name, title, version, copies, wanted)
        elif SEALED:
            seal_version(full_name, version, key, sealed_files)
    author, author_url = collect_author(full_name, readme)
    instructions = None
    if readme and CONFIG.get("publish_readme"):
        instructions = readme_instructions(readme, repo["html_url"], branch)
    return {
        "id": name,
        "name": title,
        "description": (repo.get("description") or "").strip(),
        "author": author,
        "authorUrl": author_url,
        "repo": repo["html_url"],
        "image": collect_image(full_name, name, branch, key),
        "tekla": tekla_versions(repo, versions),
        "type": product_type(repo),
        "downloads": sum(a["downloads"] for v in versions for a in v["assets"]),
        "instructions": instructions,
        "versions": versions,
    }


def slack_webhook():
    """Адрес входящего вебхука Slack для формы «Сообщить о проблеме» (секрет SLACK_WEBHOOK_URL).
    Адрес секретный: по нему любой может писать в канал. Поэтому он попадает только в
    зашифрованный каталог (access: password), и его видят лишь те, кто знает пароль."""
    url = os.environ.get("SLACK_WEBHOOK_URL", "").strip()
    if not url:
        return None
    if not url.startswith("https://hooks.slack.com/"):
        print("  SLACK_WEBHOOK_URL не похож на адрес вебхука Slack (https://hooks.slack.com/...): форма отключена")
        return None
    if not SEALED:
        print("  SLACK_WEBHOOK_URL задан, но каталог не закрыт паролем: адрес Slack на страницу не выводится")
        return None
    return url


def slack_upload():
    """Токен бота Slack (секрет SLACK_BOT_TOKEN, право files:write) и канал (SLACK_CHANNEL_ID):
    с ними форма «Сообщить о проблеме» прикладывает картинки. Как и вебхук, токен попадает
    только в зашифрованный каталог."""
    token = os.environ.get("SLACK_BOT_TOKEN", "").strip()
    channel = os.environ.get("SLACK_CHANNEL_ID", "").strip()
    if not token and not channel:
        return None
    if not token.startswith("xoxb-") or not channel:
        print("  Для картинок нужны оба секрета: SLACK_BOT_TOKEN (xoxb-...) и SLACK_CHANNEL_ID. Картинки отключены")
        return None
    if not SEALED:
        print("  SLACK_BOT_TOKEN задан, но каталог не закрыт паролем: токен на страницу не выводится")
        return None
    return {"token": token, "channel": channel}


def main():
    if os.environ.get("GITHUB_ACTIONS") and not os.environ.get("GH_TOKEN"):
        sys.exit("Сборщику не выдан доступ к репозиториям организации: не настроено приложение GitHub "
                 "(APP_CLIENT_ID и APP_PRIVATE_KEY). См. README.")

    IMAGES.mkdir(parents=True, exist_ok=True)
    exclude = set(CONFIG.get("exclude") or [])
    repos = [r for r in gh_list(f"orgs/{ORG}/repos?type=all") if not r.get("archived") and r["name"] not in exclude]
    if not repos:
        sys.exit(f"GitHub не вернул ни одного репозитория организации {ORG}. Проверьте, что приложение GitHub установлено на все репозитории. Каталог не изменён.")

    stored = json.loads(CATALOG.read_text(encoding="utf-8")) if CATALOG.exists() else {}
    if SEALED:
        key, salt, previous = open_vault(stored.get("sealed"))
    else:
        key, salt = None, None
        previous = {} if "sealed" in stored else stored   # закрытый каталог открываем: пишем заново

    copies, wanted, sealed_files = load_copies(), set(), set()
    products = []
    for repo in sorted(repos, key=lambda r: r["name"]):
        product = collect_product(repo, copies, wanted, key, sealed_files)
        if product:
            products.append(product)
            print(named(f"  {repo['name']}: {product['name']}, версий: {len(product['versions'])}",
                        f"  программа {len(products)}, версий: {len(product['versions'])}"))
        elif not HIDE_NAMES:
            print(f"  {repo['name']}: релизов нет, пропущен")
    products.sort(key=lambda p: (p["versions"][0]["date"], p["id"]), reverse=True)
    products = without_private(products)

    if previous.get("products") and not products and "--allow-empty" not in sys.argv:
        sys.exit("Ни у одной программы не нашлось релизов, хотя раньше они были. Каталог не изменён.")

    remove_stale_copies(copies, wanted)
    if DRY_RUN:
        print("Проверка: на GitHub и в каталоге ничего не изменено.")
        return

    now = datetime.now(timezone.utc)
    fresh = False
    if previous.get("updatedAt"):
        fresh = now - datetime.strptime(previous["updatedAt"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) < HEARTBEAT
    body = {"org": ORG, "access": ACCESS, "products": products}
    report = slack_webhook()
    if report:
        body["slack"] = report
        upload = slack_upload()
        if upload:
            body["slackUpload"] = upload
    if {k: v for k, v in previous.items() if k != "updatedAt"} == body and fresh:
        print("Изменений нет.")
        return

    images = (p["image"] for p in products if p["image"])
    remove_extra(IMAGES, {Path(image["file"] if SEALED else image).name for image in images})
    remove_extra(FILES, sealed_files)

    catalog = {"updatedAt": now.strftime("%Y-%m-%dT%H:%M:%SZ"), **body}
    text = json.dumps(catalog, ensure_ascii=False, indent=2) + "\n"
    if SEALED:
        # Сам каталог зашифрован. В catalog.json остаётся только то, из чего страница получает ключ по паролю.
        seal(key, SEALED_CATALOG, data=text.encode("utf-8"))
        vault = {"kdf": "PBKDF2-HMAC-SHA256", "iterations": KDF_ITERATIONS, "salt": base64.b64encode(salt).decode("ascii")}
        CATALOG.write_text(json.dumps({"access": ACCESS, "sealed": vault}, indent=2) + "\n", encoding="utf-8")
    else:
        CATALOG.write_text(text, encoding="utf-8")
        SEALED_CATALOG.unlink(missing_ok=True)
    print(f"Каталог обновлён: программ {len(products)}.")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        if not HIDE_NAMES:
            raise
        # Обычный отчёт об ошибке показал бы имена программ и репозиториев.
        sys.exit(f"Сборщик остановился с ошибкой {type(error).__name__}. {HIDDEN}")
