import hashlib
import os
import tempfile
from pathlib import Path

import httpx

from phonestream.config import private

VERSION = "3.3.4"
SHA256 = "8588238c9a5a00aa542906b6ec7e6d5541d9ffb9b5d0f6e1bc0e365e2303079e"
JAR = Path.home() / ".cache/phonestream" / f"scrcpy-server-v{VERSION}"


def cached():
    return JAR.is_file() and hashlib.sha256(JAR.read_bytes()).hexdigest() == SHA256


def install():
    if not cached():
        response = httpx.get(
            f"https://github.com/Genymobile/scrcpy/releases/download/v{VERSION}/{JAR.name}",
            follow_redirects=True,
            timeout=20,
        )
        response.raise_for_status()
        if hashlib.sha256(response.content).hexdigest() != SHA256:
            raise ValueError("scrcpy-server SHA256 mismatch")
        with tempfile.NamedTemporaryFile(dir=private(JAR.parent), delete=False) as f:
            f.write(response.content)
        os.replace(f.name, JAR)
    return JAR
