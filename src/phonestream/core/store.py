import json
import os
import re
import secrets
from datetime import datetime
from pathlib import Path

from phonestream.config import STATE, private
from phonestream.transport.device import jpeg


def new_id():
    return datetime.now().strftime("ps_%Y%m%d_") + secrets.token_hex(6)


def folder(sid):
    if not re.fullmatch("ps_[0-9]{8}_[0-9a-f]{12}", sid):
        raise ValueError("Invalid session id")
    return private(STATE / sid)


def save(path, value):
    tmp = path.with_suffix("." + secrets.token_hex(4))
    with tmp.open("x", encoding="utf8") as f:
        json.dump(value, f, ensure_ascii=False)
    os.replace(tmp, path)


def snapshot(sid, image, output=None):
    path = (
        Path(output).expanduser().absolute()
        if output
        else folder(sid) / (secrets.token_hex(4) + ".jpg")
    )
    if path.suffix.lower() not in {".jpg", ".jpeg", ".png"}:
        raise ValueError("Expected .png or .jpg")
    with open(path, "xb", opener=lambda p, flags: os.open(p, flags, 0o600)) as f:
        if path.suffix.lower() == ".png":
            image.save(f, "PNG")
        else:
            f.write(jpeg(image, 92))
    return str(path)
