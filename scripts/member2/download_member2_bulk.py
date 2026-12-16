import argparse
import hashlib
import json
import time
from pathlib import Path
import requests

GIFT_API = "https://gift.uni-goettingen.de/api/extended/index2.0.php"
AUSTRAITS_URL = "https://zenodo.org/records/24543275/files/austraits-8.0.0.zip?download=1"
AUSTRAITS_MD5 = "b71c45021dd9d2400ddeaceaa99740c3"
NHM_COMMIT = "4843c22bb2fc91018d9828dcddebf067c83b1097"
NHM_DIR = f"https://raw.githubusercontent.com/NaturalHistoryMuseum/plant-traits/{NHM_COMMIT}/output/raw/ocr-traits/"
NHM_FILES = ("bhl.csv", "ecoflora.csv", "efloras.flora_of_china.csv",
             "efloras.flora_of_north_america.csv", "efloras.flora_of_pakistan.csv")
GIFT_IDS = ("1.2.1", "1.2.2", "3.16.1", "4.12.1", "4.13.1", "4.14.1",
            "4.6.1", "4.6.2", "4.6.3", "4.7.1", "4.7.2", "4.7.3")


def download(session, path, url, params=None, md5=None):
    if path.is_file() and path.stat().st_size:
        if md5 is None:
            return path
        with path.open("rb") as f:
            if hashlib.file_digest(f, "md5").hexdigest() == md5:
                return path
    tmp = path.with_suffix(path.suffix + ".part")
    for attempt in range(3):
        try:
            print(f"Downloading {path.name}", flush=True)
            with session.get(url, params=params, timeout=(15, 150), stream=True) as response:
                response.raise_for_status()
                with tmp.open("wb") as file:
                    for part in response.iter_content(chunk_size=1024 * 1024):
                        file.write(part)
            if md5:
                with tmp.open("rb") as f:
                    if hashlib.file_digest(f, "md5").hexdigest() != md5:
                        raise ValueError(f"Checksum mismatch: {path.name}")
            if path.suffix == ".json":
                read_array(tmp)
            tmp.replace(path)
            return path
        except (requests.RequestException, ValueError):
            if attempt == 2:
                raise
            time.sleep(2 ** (attempt + 1))
    raise RuntimeError("Download failed")


def read_array(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, list):
        raise ValueError(f"Expected a JSON array in {path.name}")
    return data


def gift_pages(session, folder, query, trait=None):
    limit = 100_000
    previous = None
    for start in range(0, 10_000_000, limit):
        stem = f"gift_{trait or query}_{start:07}"
        params = dict(query=query, startat=start, limit=limit)
        if trait:
            params.update(traitid=trait, biasref=1, biasderiv=1)
        path = download(session, folder / f"{stem}.json", GIFT_API, params)
        rows = read_array(path)
        if rows and (rows[0]["work_ID"] == previous):
            raise ValueError(f"GIFT pagination repeated the previous page for {stem}")
        if rows:
            previous = rows[0]["work_ID"]
        if len(rows) < limit:
            return
    raise ValueError(f"Unexpected GIFT pagination depth for {trait or query}")


def main():
    parser = argparse.ArgumentParser(description="Cache versioned public bulk trait downloads")
    parser.add_argument("sources", nargs="+", choices=("gift", "nhm", "austraits"))
    parser.add_argument("--cache", type=Path, default=Path("data/bulk_inputs"))
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    with requests.Session() as session:
        for source in args.sources:
            if source == "gift":
                download(session, args.cache / "gift_references.json", GIFT_API, {"query": "references"})
                gift_pages(session, args.cache, "species")
                for trait in GIFT_IDS:
                    gift_pages(session, args.cache, "traits", trait)
            elif source == "nhm":
                for filename in NHM_FILES:
                    download(session, args.cache / f"nhm_{filename}", NHM_DIR + filename)
            elif source == "austraits":
                download(session, args.cache / "austraits-8.0.0.zip", AUSTRAITS_URL, md5=AUSTRAITS_MD5)


if __name__ == "__main__":
    main()
