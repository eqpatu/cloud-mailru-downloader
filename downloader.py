import os
import re
import sys
import urllib.parse

import requests
from tqdm import tqdm

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120 Safari/537.36")
s = requests.Session()
s.headers.update({"User-Agent": UA, "Accept": "*/*"})


def get_cdn(share):
    """CDN-адрес берём один раз, со страницы корневой публичной ссылки."""
    r = s.get(f"https://cloud.mail.ru/public/{share}")
    r.raise_for_status()
    m = re.search(r'"weblink_get"\s*:\s*\[\s*{\s*"url"\s*:\s*"(.*?)"', r.text)
    if not m:
        m = re.search(r'dispatcher.*?weblink_get.*?"url"\s*:\s*"(.*?)"', r.text)
    if not m:
        raise RuntimeError("Не нашёл dispatcher в HTML страницы")
    return m.group(1)


def get_token():
    """Пробуем взять токен; если 403 — качаем без ключа, как браузер."""
    try:
        r = s.get("https://cloud.mail.ru/api/v2/tokens/download",
                  headers={"Referer": "https://cloud.mail.ru/"})
        if r.status_code == 200:
            return r.json()["body"]["token"]
    except Exception:
        pass
    return None


def list_folder(weblink, offset=0, limit=500):
    """Список содержимого публичной папки (с пагинацией по 500 элементов)."""
    items = []
    while True:
        r = s.get("https://cloud.mail.ru/api/v2/folder",
                  params={"weblink": weblink, "offset": offset,
                          "limit": limit, "api": "2"})
        r.raise_for_status()
        body = r.json()["body"]
        items.extend(body.get("list", []))
        total = body["count"]["folders"] + body["count"]["files"]
        offset += limit
        if offset >= total:
            break
    return items


def collect(items, out_dir, acc):
    """Рекурсивно собирает список файлов и создаёт структуру папок на диске."""
    for item in items:
        item_web = item["weblink"].rstrip("/")
        local = os.path.join(out_dir, *item_web.split("/")[2:])
        if item["type"] == "folder":
            os.makedirs(local, exist_ok=True)
            collect(list_folder(item_web), local, acc)
        else:
            os.makedirs(os.path.dirname(local), exist_ok=True)
            acc.append((item_web, local))


def download_all(files, token, cdn):
    """Скачивает файлы: готовые пропускает, недокачанные продолжает."""
    skipped = 0
    pbar = tqdm(files, unit="файл", bar_format="{l_bar}{bar:40}{r_bar}",
                desc="Скачивание")
    for item_web, local in pbar:
        url = f"{cdn}/{urllib.parse.quote(item_web)}"
        if token:
            url += f"?key={token}"

        already = os.path.getsize(local) if os.path.exists(local) else 0

        # Узнаём серверный размер одним лёгким HEAD-запросом
        try:
            with s.head(url, allow_redirects=True) as h:
                h.raise_for_status()
                remote_size = int(h.headers.get("Content-Length", 0))
        except requests.exceptions.HTTPError:
            remote_size = 0  # если HEAD не поддерживается — качаем обычным способом

        # Файл уже скачан целиком — пропускаем
        if remote_size and already >= remote_size:
            skipped += 1
            continue

        headers = {"Range": f"bytes={already}-"} if already else {}
        try:
            with s.get(url, stream=True, headers=headers) as r:
                r.raise_for_status()
                mode = "ab" if already and r.status_code == 206 else "wb"
                if mode == "wb":
                    already = 0
                with open(local, mode) as f:
                    for chunk in r.iter_content(chunk_size=1 << 16):
                        f.write(chunk)
                        already += len(chunk)
                pbar.set_postfix_str(f"{os.path.basename(local)[:30]} "
                                     f"{already // 1024} КБ")
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 416:
                # сервер считает файл уже скачанным целиком — ок, пропускаем
                skipped += 1
                continue
            raise

    pbar.close()
    print(f"Пропущено (уже скачаны): {skipped} из {len(files)} файлов.")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Использование: python3 script.py <часть_ссылки_после_/public/> [папка_назначения]")
        print('Пример:        python3 script.py "A1b2C3/d4E5f6G7" ~/cloud_download')
        sys.exit(1)

    share = sys.argv[1].strip("/")
    out = sys.argv[2]

    print("Получаю адрес сервера загрузки…")
    cdn = get_cdn(share)

    token = get_token()
    if token is None:
        print("Токен не выдан (403) — качаем без ключа, как браузер.")

    print("Обхожу структуру папок…")
    files = []
    collect(list_folder(share), out, files)
    print(f"Найдено файлов: {len(files)}")

    download_all(files, token, cdn)
    print("Готово.")
