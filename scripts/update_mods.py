import json
import os
import re
import subprocess
import tempfile
import urllib.parse
import urllib.request
from collections import OrderedDict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCES_PATH = ROOT / "scripts" / "sources.json"
CATALOG_PATH = ROOT / "catalog.json"
REPO = os.environ.get("GITHUB_REPOSITORY", "j7701404-ops/ghost-wot-modpack")
TOKEN = os.environ.get("GITHUB_TOKEN", "")
USER_AGENT = "Ghost-WoT-Modpack-Updater/2.1"

_github_releases_cache: dict[str, list[dict]] = {}


def http_get_json(url: str, mode: str = "default"):
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if mode == "github":
        headers["Accept"] = "application/vnd.github+json"
        if TOKEN:
            headers["Authorization"] = f"Bearer {TOKEN}"
    elif mode == "wgmods":
        headers["X-Requested-With"] = "XMLHttpRequest"
        headers["Referer"] = "https://wgmods.net/"

    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def download_file(url: str, dest: Path, referer: str = "") -> None:
    headers = {"User-Agent": USER_AGENT}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=90) as resp, open(dest, "wb") as f:
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            f.write(chunk)


def sanitize_filename(name: str) -> str:
    clean = urllib.parse.unquote(name).strip()
    clean = re.sub(r"[^A-Za-z0-9._-]+", "_", clean)
    return clean.strip("._") or "mod.wotmod"


def ensure_release_exists(tag: str) -> None:
    check = subprocess.run(
        ["gh", "release", "view", tag, "--repo", REPO],
        capture_output=True,
        text=True,
    )
    if check.returncode != 0:
        subprocess.run(
            [
                "gh",
                "release",
                "create",
                tag,
                "--repo",
                REPO,
                "--title",
                f"Ghost ModPack ({tag})",
                "--notes",
                "Автоматически обновляемое хранилище модов для Ghost ModPack.",
            ],
            check=True,
        )


def upload_asset(tag: str, file_path: Path) -> None:
    subprocess.run(
        ["gh", "release", "upload", tag, str(file_path), "--repo", REPO, "--clobber"],
        check=True,
    )


def get_github_releases(repo: str) -> list[dict]:
    if repo not in _github_releases_cache:
        data = http_get_json(
            f"https://api.github.com/repos/{repo}/releases?per_page=100",
            mode="github",
        )
        _github_releases_cache[repo] = data if isinstance(data, list) else []
    return _github_releases_cache[repo]


def fetch_github_asset(
    repo: str, pattern: str, repo_path: str = ""
) -> tuple[str, str, int] | None:
    regex = re.compile(pattern, re.IGNORECASE)

    # 1. Ищем по всем последним релизам (поддерживает монорепозитории и pre-release)
    for rel in get_github_releases(repo):
        if rel.get("draft"):
            continue
        for asset in rel.get("assets", []):
            name = asset.get("name", "")
            if regex.search(name):
                return name, asset["browser_download_url"], int(asset.get("size", 0))

    # 2. Резерв: если автор хранит архив прямо в папке репозитория
    if repo_path:
        clean_path = repo_path.strip("/")
        items = http_get_json(
            f"https://api.github.com/repos/{repo}/contents/{clean_path}",
            mode="github",
        )
        if isinstance(items, list):
            for entry in items:
                name = entry.get("name", "")
                dl = entry.get("download_url") or ""
                if dl and regex.search(name):
                    return name, dl, int(entry.get("size", 0))

    return None


def resolve_wgmods_id(query: str) -> int:
    q = urllib.parse.quote(query)
    data = http_get_json(f"https://wgmods.net/api/mods/?search={q}", mode="wgmods")
    results = data.get("results") if isinstance(data, dict) else []
    if results and isinstance(results[0], dict) and results[0].get("id"):
        return int(results[0]["id"])
    return 0


def fetch_wgmods_asset(wgmods_id: int) -> tuple[str, str, int] | None:
    data = http_get_json(f"https://wgmods.net/api/mods/{wgmods_id}/", mode="wgmods")
    if not isinstance(data, dict):
        return None

    versions = data.get("versions") or []
    latest = versions[0] if versions else data.get("latest_version")
    if not isinstance(latest, dict):
        return None

    dl_url = latest.get("download_url") or latest.get("file") or ""
    if not dl_url:
        return None
    dl_url = urllib.parse.urljoin("https://wgmods.net/", dl_url)

    parsed_path = urllib.parse.urlparse(dl_url).path
    filename = Path(parsed_path).name or f"wgmod_{wgmods_id}.wotmod"
    size_bytes = int(latest.get("file_size") or latest.get("size") or 0)
    return filename, dl_url, size_bytes


def main() -> None:
    if not SOURCES_PATH.exists():
        raise FileNotFoundError(f"Не найден файл {SOURCES_PATH}")

    config = json.loads(SOURCES_PATH.read_text(encoding="utf-8"))
    tag = config.get("release_tag", "latest-mods")
    mods_list = config.get("mods", [])

    old_meta = {}
    if CATALOG_PATH.exists():
        try:
            old_catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
            for cat in old_catalog:
                for m in cat.get("mods", []):
                    old_meta[m.get("id")] = m
        except Exception:
            pass

    ensure_release_exists(tag)
    own_release = http_get_json(
        f"https://api.github.com/repos/{REPO}/releases/tags/{tag}",
        mode="github",
    )
    own_assets = {a["name"]: a for a in own_release.get("assets", [])}

    categories: OrderedDict[str, list[dict]] = OrderedDict()
    ok_count = 0
    failed_ids: list[str] = []

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)

        for item in mods_list:
            mod_id = item["id"]
            source = item.get("source", "")
            prev = old_meta.get(mod_id, {})

            filename = prev.get("filename", "")
            url = prev.get("url", "")
            size_mb = prev.get("sizeMb", 0.1)

            fetched = None
            try:
                if source == "github":
                    repo = item.get("repo", "")
                    pattern = item.get("asset_pattern", r"\.(wotmod|zip)$")
                    repo_path = item.get("repo_path", "")
                    if repo:
                        fetched = fetch_github_asset(repo, pattern, repo_path)
                elif source == "wgmods":
                    wg_id = int(item.get("wgmods_id") or 0)
                    if wg_id == 0 and item.get("wgmods_query"):
                        wg_id = resolve_wgmods_id(item["wgmods_query"])
                    if wg_id > 0:
                        fetched = fetch_wgmods_asset(wg_id)
            except Exception as exc:
                print(f"[WARN] {mod_id}: ошибка проверки ({exc})")

            if fetched:
                raw_name, dl_url, remote_size = fetched
                safe_name = sanitize_filename(raw_name)
                existing = own_assets.get(safe_name)
                need_upload = (existing is None) or (
                    remote_size > 0 and existing.get("size") != remote_size
                )

                try:
                    if need_upload:
                        local_file = tmp_dir / safe_name
                        print(f"[UPDATE] {mod_id} -> {safe_name}")
                        referer = "https://wgmods.net/" if source == "wgmods" else ""
                        download_file(dl_url, local_file, referer=referer)
                        actual_size = local_file.stat().st_size
                        upload_asset(tag, local_file)
                        own_assets[safe_name] = {"name": safe_name, "size": actual_size}
                        remote_size = actual_size
                    else:
                        remote_size = int(existing.get("size", remote_size))

                    filename = safe_name
                    encoded_name = urllib.parse.quote(safe_name)
                    url = f"https://github.com/{REPO}/releases/download/{tag}/{encoded_name}"
                    size_mb = max(round(remote_size / (1024 * 1024), 1), 0.1)
                    ok_count += 1
                except Exception as exc:
                    print(f"[ERROR] {mod_id}: не удалось скачать/загрузить ({exc})")
                    failed_ids.append(mod_id)
            elif filename and filename in own_assets:
                a = own_assets[filename]
                encoded_name = urllib.parse.quote(filename)
                url = f"https://github.com/{REPO}/releases/download/{tag}/{encoded_name}"
                size_mb = max(round(a.get("size", 0) / (1024 * 1024), 1), 0.1)
                ok_count += 1
            else:
                failed_ids.append(mod_id)

            cat_name = item.get("category", "Прочее")
            categories.setdefault(cat_name, []).append(
                {
                    "id": mod_id,
                    "name": item["name"],
                    "filename": filename,
                    "url": url,
                    "sizeMb": size_mb,
                    "author": item.get("author", "Ghost ModPack"),
                    "desc": item.get("desc") or prev.get("desc", ""),
                    "img": item.get("img") or prev.get("img", ""),
                    "checked": bool(item.get("checked", False)),
                }
            )

    new_catalog = [
        {"name": cat_name, "type": "checkbox", "mods": mods}
        for cat_name, mods in categories.items()
    ]

    CATALOG_PATH.write_text(
        json.dumps(new_catalog, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"[DONE] catalog.json собран: успешно {ok_count}/{len(mods_list)}.")
    if failed_ids:
        print("[NEEDS ATTENTION] Не удалось получить автоматически: " + ", ".join(failed_ids))


if __name__ == "__main__":
    main()
