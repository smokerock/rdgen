"""Validate a Windows client profile and apply it to a fresh RustDesk 1.5.0 tree."""

import argparse
import base64
import ipaddress
import json
import os
import re
import subprocess
import uuid
from pathlib import Path


def validate_host(value):
    if re.fullmatch(r"[0-9.]+", value):
        ipaddress.IPv4Address(value)
        return
    label = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    if len(value) > 253 or not all(re.fullmatch(label, x) for x in value.split(".")):
        raise ValueError("Укажите IPv4 или DNS-имя сервера.")


def validate_endpoint(value):
    host, sep, port = value.partition(":")
    validate_host(host)
    if sep and not (re.fullmatch(r"[1-9][0-9]{0,4}", port) and int(port) <= 65535):
        raise ValueError("Порт должен быть в диапазоне 1–65535.")


def validate(profile):
    fields = {"name", "company", "server", "key", "relay", "api", "build"}
    if not isinstance(profile, dict) or profile.keys() - fields:
        raise ValueError("Неизвестные поля профиля.")
    if not all(isinstance(v, str) for v in profile.values()):
        raise ValueError("Все значения профиля должны быть строками.")
    data = {field: profile.get(field, "").strip() for field in fields}
    name = data["name"]
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{1,39}", name) or re.fullmatch(
        r"CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]|RustDesk|.*install", name, re.IGNORECASE
    ):
        raise ValueError(
            "Нужно уникальное имя приложения из 2–40 латинских букв, цифр и дефисов."
        )
    data["company"] = data["company"] or name
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 .,-]{0,62}", data["company"]):
        raise ValueError("Укажите название компании латиницей.")
    if (
        not re.fullmatch(r"[1-9][0-9]{0,4}", data["build"])
        or int(data["build"]) > 65535
    ):
        raise ValueError("Номер сборки MSI должен быть в диапазоне 1–65535.")
    validate_endpoint(data["server"])
    if data["relay"]:
        validate_endpoint(data["relay"])
    if data["api"]:
        data["api"] = data["api"].removesuffix("/")
        if not data["api"].startswith(("https://", "http://")):
            raise ValueError("Формат API: https://api.example.com[:порт]")
        validate_endpoint(data["api"].split("://", 1)[1])
    key = data["key"]
    if (
        not re.fullmatch(r"[A-Za-z0-9+/]{43}=", key)
        or base64.b64encode(base64.b64decode(key)).decode() != key
    ):
        raise ValueError("Нужен публичный ключ из id_ed25519.pub в формате Base64.")
    return data


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise ValueError(
            f"Исходники отличаются от RustDesk 1.5.0, проверьте фрагмент {old[:50]}"
        )
    return text.replace(old, new)


def customize(source, data):
    config = source / "libs/hbb_common/src/config.rs"
    content = config.read_text(encoding="utf-8")
    name = data["name"]
    content = replace_once(
        content,
        'RwLock::new("RustDesk".to_owned())',
        f'RwLock::new("{name}".to_owned())',
    )
    content = replace_once(content, '"rs-ny.rustdesk.com"', f'"{data["server"]}"')
    content = replace_once(
        content, "OeVuKk5nlHiXp+APNn0Y3pC1Iwpwn44JGqrQCsWqmBw=", data["key"]
    )
    options = {
        "custom-rendezvous-server": data["server"],
        "key": data["key"],
        "relay-server": data["relay"],
        "api-server": data["api"],
    }
    entries = "\n".join(
        f'        ("{key}".to_owned(), "{value}".to_owned()),'
        for key, value in options.items()
        if value
    )
    declaration = "pub static ref DEFAULT_SETTINGS: RwLock<HashMap<String, String>> = "
    content = replace_once(
        content,
        declaration + "Default::default();",
        declaration + "RwLock::new(HashMap::from([\n" + entries + "\n    ]));",
    )
    updates = {config: content}
    for path in [source / "Cargo.toml", source / "libs/portable/Cargo.toml"]:
        manifest = path.read_text(encoding="utf-8")
        for field, old, new in [
            ("ProductName", "RustDesk", name),
            ("OriginalFilename", "rustdesk.exe", name + ".exe"),
            ("FileDescription", "RustDesk Remote Desktop", name),
        ]:
            manifest = replace_once(
                manifest, f'{field} = "{old}"', f'{field} = "{new}"'
            )
        updates[path] = manifest

    runner = source / "flutter/windows/runner/Runner.rc"
    resources = runner.read_text(encoding="utf-8")
    for field, old, new in [
        ("CompanyName", "Purslane Tech Pte. Ltd.", data["company"]),
        ("FileDescription", "RustDesk Remote Desktop", name),
        ("InternalName", "rustdesk", name),
        ("OriginalFilename", "rustdesk.exe", name + ".exe"),
        ("ProductName", "RustDesk", name),
    ]:
        resources = replace_once(
            resources, f'VALUE "{field}", "{old}"', f'VALUE "{field}", "{new}"'
        )
    updates[runner] = resources

    logo = Path(__file__).with_name("logo.png")
    if logo.is_file():
        from PIL import Image

        with Image.open(logo, formats=["PNG"]) as image:
            if max(image.size) > 4096:
                raise ValueError("Размер логотипа не должен превышать 4096 пикселей.")
            image.convert("RGBA").save(source / "flutter/assets/logo.png")
    icon = Path(__file__).with_name("icon.png")
    if icon.is_file():
        apply_icon(source, icon)
    for path, content in updates.items():
        path.write_text(content, encoding="utf-8")


def apply_icon(source, path):
    from PIL import Image

    with Image.open(path, formats=["PNG"]) as image:
        if image.width != image.height or not 256 <= image.width <= 2048:
            raise ValueError("Нужен квадратный PNG от 256 до 2048 пикселей.")
        image = image.convert("RGBA")
    res = source / "res"
    assets = source / "flutter/assets"
    sizes = [(n, n) for n in (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)]
    for dest in [
        res / "icon.ico",
        source / "flutter/windows/runner/resources/app_icon.ico",
        assets / "icon.ico",
    ]:
        image.save(dest, sizes=sizes)
    image.save(res / "tray-icon.ico", sizes=[(32, 32)])
    image.resize((256, 256), Image.Resampling.LANCZOS).save(res / "icon.png")
    image.resize((48, 48), Image.Resampling.LANCZOS).save(assets / "icon.png")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "profile", type=Path, nargs="?", help="JSON file, defaults to CLIENT_PROFILE"
    )
    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "--source", type=Path, help="Apply to a fresh RustDesk source tree"
    )
    action.add_argument(
        "--dispatch", metavar="OWNER/REPO", help="Run the workflow via GitHub CLI"
    )
    args = parser.parse_args()
    try:
        raw = (
            args.profile.read_text(encoding="utf-8-sig")
            if args.profile
            else os.environ.get("CLIENT_PROFILE", "")
        )
        data = validate(json.loads(raw))
        version = "1.5." + data["build"]
        upgrade = uuid.uuid5(uuid.NAMESPACE_OID, data["name"] + ".exe")
        print(f"{data['name']} x64 | MSI {version} | UpgradeCode {upgrade}", flush=True)
        if args.dispatch:
            subprocess.run(
                [
                    "gh",
                    "workflow",
                    "run",
                    "rustdesk-windows.yml",
                    "--repo",
                    args.dispatch,
                    "--json",
                ],
                input=json.dumps(data),
                text=True,
                check=True,
            )
        elif args.source:
            customize(args.source, data)
            if os.environ.get("GITHUB_OUTPUT"):
                with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                    output.write(f"name={data['name']}\ncompany={data['company']}\n")
                    output.write(f"version={version}\nupgrade={upgrade}\n")
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
