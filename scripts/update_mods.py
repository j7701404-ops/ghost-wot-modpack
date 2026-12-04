import json
import os
import re
import subprocess
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCES_FILE = ROOT / "scripts" / "sources.json"
CATALOG_FILE = ROOT / "catalog.json"
TMP_DIR = ROOT / "tmp_downloads"
REPO = os.environ["GITHUB_REPOSITORY"]


def fetch_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "GhostModpackUpdater/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def download_file(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "GhostModpackUpdater/1.0"})
    with urllib.request.urlopen(req, timeout=90) as resp, open(dest, "wb") as f:
        f.write(resp.read())


def resolve_github(mod: dict) -> tuple[str, str] | None:
    data = fetch_json(f"https://api.github.com/repos/{mod['repo']}/releases/latest")
    pattern = re.compile(mod["asset_pattern"], re.IGNORECASE)
    for asset in data.get("assets", []):
        if pattern.search(asset["name"]):
            return asset["name"], asset["browser_download_url"]
    return None


def resolve_wgmods(mod: dict) -> tuple[str, str] | None:
    mod_id = int(mod.get("wgmods_id") or 0)
    if mod_id <= 0:
        return None
    data = fetch_json(f"https://wgmods.net/api/mods/{mod_id}/")
    versions = data.get("versions", [])
    if not versions:
        return None
    latest = versions[0]
    url = latest.get("download_url")
    if not url:
        return None
    clean_name = url.split("?")[0].split("/")[-1] or f"{mod['id']}.wotmod"
    return clean_name, url


def ensure_release(tag: str) -> None:
    res = subprocess.run(["gh", "release", "view", tag], capture_output=True)
    if res.returncode != 0:
        subprocess.run(
            [
                "gh",
                "release",
                "create",
                tag,
                "--title",
                f"GHOST MODPACK {tag}",
                "--notes",
                "Automated mod release",
            ],
            check=True,
        )


def upload_to_release(tag: str, filepath: Path) -> str:
    subprocess.run(["gh", "release", "upload", tag, str(filepath), "--clobber"], check=True)
    return f"https://github.com/{REPO}/releases/download/{tag}/{filepath.name}"


def upsert_catalog(catalog: list, mod: dict, filename: str, url: str, size_mb: float) -> None:
    cat_name = mod.get("category", "Разное")
    cat = next((c for c in catalog if c["name"] == cat_name), None)
    if not cat:
        cat = {"name": cat_name, "type": "checkbox", "mods": []}
        catalog.append(cat)

    existing = next((m for m in cat["mods"] if m["id"] == mod["id"]), None)
    if existing:
        existing["name"] = mod["name"]
        existing["filename"] = filename
        existing["url"] = url
        existing["sizeMb"] = round(size_mb, 2)
        existing["author"] = mod.get("author", existing.get("author", "Unknown"))
    else:
        cat["mods"].append(
            {
                "id": mod["id"],
                "name": mod["name"],
                "filename": filename,
                "url": url,
                "sizeMb": round(size_mb, 2),
                "author": mod.get("author", "Unknown"),
                "desc": mod.get("desc", f"{mod['name']} — {mod.get('author', '')}"),
                "img": mod.get(
                    "img",
                    f"https://placehold.co/600x340/0a101e/00f0ff?text={urllib.parse.quote(mod['id'])}",
                ),
                "checked": bool(mod.get("checked", False)),
            }
        )


def main() -> None:
    TMP_DIR.mkdir(exist_ok=True)
    sources = json.loads(SOURCES_FILE.read_text(encoding="utf-8"))
    tag = sources["release_tag"]
    catalog = json.loads(CATALOG_FILE.read_text(encoding="utf-8")) if CATALOG_FILE.exists() else []

    ensure_release(tag)

    for mod in sources["mods"]:
        try:
            src = mod.get("source", "wgmods")
            resolved = resolve_github(mod) if src == "github" else resolve_wgmods(mod)
            if not resolved:
                print(f"[SKIP] {mod['id']} (source={src})")
                continue

            filename, dl_url = resolved
            local_file = TMP_DIR / filename
            print(f"[DL] {mod['id']} -> {filename}")
            download_file(dl_url, local_file)

            size_mb = max(0.1, local_file.stat().st_size / (1024 * 1024))
            hosted_url = upload_to_release(tag, local_file)
            upsert_catalog(catalog, mod, filename, hosted_url, size_mb)
            print(f"[OK] {mod['id']} ({size_mb:.2f} MB)")
        except Exception as e:
            print(f"[ERR] {mod['id']}: {e}")

    CATALOG_FILE.write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
