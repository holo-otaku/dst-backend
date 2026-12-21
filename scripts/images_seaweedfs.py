"""圖片檔案在本機資料夾和 SeaweedFS 之間搬移，以資料庫的 image 表為準。不會改資料庫、不會刪任何檔案。

用法（在 backend/ 底下，搬移時先停 backend）:
    python -m scripts.images_seaweedfs push                   # Image.path 指的本機檔案 → SeaweedFS
    python -m scripts.images_seaweedfs pull [資料夾]           # SeaweedFS → 資料夾（預設 IMG_PATH），備份或回退用

本來就遺失的檔案（資料列還在、檔案不見）會列出來並當成失敗，確認過後加 --allow-missing。

兩個方向都可以中斷後重跑，已經完成的檔案會跳過。push 最後會把每個檔案讀回來和本機逐 byte 比對。
有任何問題時離開碼是 1，不要繼續上線。
"""
import argparse
import os
import sys
from collections import defaultdict

from flask import current_app

from controller import image_store
from models.image import Image
from models.shared import db


def _images():
    return db.session.query(Image.id, Image.path).order_by(Image.id).all()


def _bad_names(images):
    """SeaweedFS 只用檔名當 key：沒有檔名，或不同路徑同檔名，都會讀到別的檔案。"""
    paths = defaultdict(set)
    for _, path in images:
        paths[os.path.basename(path)].add(os.path.normpath(path))
    return [f"檔名 {name!r} 對到 {sorted(found)}" for name, found in paths.items()
            if not name or len(found) > 1]


def _read_local(path):
    with open(path, "rb") as file:
        return file.read()


def push(allow_missing=False):
    images = _images()
    errors = _bad_names(images)
    if errors:
        print("檔名有問題，沒有搬任何檔案：", *errors, sep="\n  ")
        return False

    uploaded = skipped = 0
    missing = []
    local = []
    for image_id, path in images:
        remote = image_store.get_file(path)
        if not os.path.isfile(path):
            # 切換後才上傳的圖片只在 SeaweedFS
            if remote is None:
                missing.append((image_id, path))
            else:
                skipped += 1
            continue
        local.append((image_id, path))
        data = _read_local(path)
        if remote == data:
            skipped += 1
            continue
        image_store.put_file(path, data)
        uploaded += 1

    different = [(image_id, path) for image_id, path in local
                 if image_store.get_file(path) != _read_local(path)]

    print(f"image 資料列 {len(images)}：上傳 {uploaded}、已存在 {skipped}、"
          f"遺失 {len(missing)}、比對不符 {len(different)}")
    for title, rows in (("兩邊都沒有檔案", missing), ("內容不一致", different)):
        for image_id, path in rows:
            print(f"  {title}: image {image_id} {path}")
    return not different and (allow_missing or not missing)


def pull(directory, allow_missing=False):
    images = _images()
    errors = _bad_names(images)
    if errors:
        print("檔名有問題，沒有抓任何檔案：", *errors, sep="\n  ")
        return False

    os.makedirs(directory, exist_ok=True)
    downloaded = skipped = 0
    missing = []
    for image_id, path in images:
        target = os.path.join(directory, os.path.basename(path))
        # 檔案寫入後不會再改內容，已經有的就不用再抓
        if os.path.exists(target):
            skipped += 1
            continue
        data = image_store.get_file(path)
        if data is None:
            missing.append((image_id, path))
            continue
        # 先寫暫存檔再改名，中斷時不會留下被當成已完成的半個檔案
        with open(f"{target}.part", "wb") as file:
            file.write(data)
        os.replace(f"{target}.part", target)
        downloaded += 1

    print(f"image 資料列 {len(images)}：下載 {downloaded}、已存在 {skipped}、遺失 {len(missing)}")
    for image_id, path in missing:
        print(f"  SeaweedFS 沒有檔案: image {image_id} {path}")
    return allow_missing or not missing


def main():
    parser = argparse.ArgumentParser(description="圖片檔案搬移：本機資料夾 <-> SeaweedFS")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("push")
    commands.add_parser("pull").add_argument("directory", nargs="?")
    for command in commands.choices.values():
        command.add_argument("--allow-missing", action="store_true")
    args = parser.parse_args()

    from app import app
    with app.app_context():
        if args.command == "push":
            ok = push(args.allow_missing)
        else:
            ok = pull(args.directory or current_app.config["IMG_PATH"], args.allow_missing)
    print("完成" if ok else "失敗：請先處理上面列出的問題")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
