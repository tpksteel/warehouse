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

Запуск: python3 scripts/collect.py
Доступ к GitHub идёт через программу gh. В облаке она берёт токен из
переменной GH_TOKEN, на компьютере использует вход, сделанный `gh auth login`.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
CONFIG = json.loads((ROOT / "catalog.config.json").read_text(encoding="utf-8"))
ORG = CONFIG["org"]
DOCS = ROOT / "docs"
IMAGES = DOCS / "images"
CATALOG = DOCS / "catalog.json"

IMAGE_RE = re.compile(r"(preview|screenshot)[^/]*\.(png|jpe?g|webp|gif)$", re.IGNORECASE)
IMAGE_MAX_BYTES = 2 * 1024 * 1024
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
        sys.exit(f"Ошибка GitHub при запросе {path}:\n{error}")
    return result.stdout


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
            "assets": [{
                "name": asset["name"],
                "size": asset["size"],
                "url": asset["browser_download_url"],
                "tekla": tekla_from_filename(asset["name"], number),
                "downloads": asset.get("download_count", 0),
            } for asset in release["assets"]],
        })
    versions.sort(key=lambda v: v["date"], reverse=True)
    return versions


# ── Картинка и автор ────────────────────────────────────────────────────────

def git_blob_sha(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def collect_image(full_name, repo_name, branch):
    """Копирует картинку программы в docs/images: приватный репозиторий снаружи не виден."""
    tree = gh_json(f"repos/{full_name}/git/trees/{quote(branch, safe='')}?recursive=1") or {}
    candidates = [
        item for item in tree.get("tree", [])
        if item["type"] == "blob" and IMAGE_RE.search(item["path"]) and item.get("size", 0) <= IMAGE_MAX_BYTES
    ]
    if not candidates:
        return None
    best = min(candidates, key=lambda item: (item["path"].count("/"), item["path"]))
    target = IMAGES / f"{repo_name}{Path(best['path']).suffix.lower()}"
    if not (target.exists() and git_blob_sha(target.read_bytes()) == best["sha"]):
        data = gh(f"repos/{full_name}/contents/{quote(best['path'])}?ref={quote(branch, safe='')}", raw=True)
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

def collect_product(repo):
    full_name, name, branch = repo["full_name"], repo["name"], repo["default_branch"]
    versions = collect_versions(full_name)
    if not versions:
        return None
    readme_bytes = gh(f"repos/{full_name}/readme", raw=True)
    readme = readme_bytes.decode("utf-8", "replace") if readme_bytes else ""
    author, author_url = collect_author(full_name, readme)
    instructions = None
    if readme and CONFIG.get("publish_readme"):
        instructions = readme_instructions(readme, repo["html_url"], branch)
    return {
        "id": name,
        "name": readme_title(readme) or name,
        "description": (repo.get("description") or "").strip(),
        "author": author,
        "authorUrl": author_url,
        "repo": repo["html_url"],
        "image": collect_image(full_name, name, branch),
        "tekla": tekla_versions(repo, versions),
        "downloads": sum(a["downloads"] for v in versions for a in v["assets"]),
        "instructions": instructions,
        "versions": versions,
    }


def main():
    if os.environ.get("GITHUB_ACTIONS") and not os.environ.get("GH_TOKEN"):
        sys.exit("Сборщику не выдан доступ к репозиториям организации: не настроено приложение GitHub "
                 "(APP_CLIENT_ID и APP_PRIVATE_KEY). См. README.")

    IMAGES.mkdir(parents=True, exist_ok=True)
    exclude = set(CONFIG.get("exclude") or [])
    repos = [r for r in gh_list(f"orgs/{ORG}/repos?type=all") if not r.get("archived") and r["name"] not in exclude]
    if not repos:
        sys.exit(f"GitHub не вернул ни одного репозитория организации {ORG}. Проверьте, что приложение GitHub установлено на все репозитории. Каталог не изменён.")

    products = []
    for repo in sorted(repos, key=lambda r: r["name"]):
        product = collect_product(repo)
        if product:
            products.append(product)
            print(f"  {repo['name']}: {product['name']}, версий: {len(product['versions'])}")
        else:
            print(f"  {repo['name']}: релизов нет, пропущен")
    products.sort(key=lambda p: (p["versions"][0]["date"], p["id"]), reverse=True)

    previous = json.loads(CATALOG.read_text(encoding="utf-8")) if CATALOG.exists() else {}
    if previous.get("products") and not products and "--allow-empty" not in sys.argv:
        sys.exit("Ни у одной программы не нашлось релизов, хотя раньше они были. Каталог не изменён.")

    now = datetime.now(timezone.utc)
    fresh = False
    if previous.get("updatedAt"):
        fresh = now - datetime.strptime(previous["updatedAt"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) < HEARTBEAT
    if previous.get("products") == products and previous.get("org") == ORG and fresh:
        print("Изменений нет.")
        return

    keep = {Path(p["image"]).name for p in products if p["image"]}
    for image in IMAGES.iterdir():
        if image.is_file() and image.name not in keep and not image.name.startswith("."):
            image.unlink()

    catalog = {"updatedAt": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "org": ORG, "products": products}
    CATALOG.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Каталог обновлён: программ {len(products)}.")


if __name__ == "__main__":
    main()
