"""Project-specific credentials. Never use a generic key from a proxy setup."""

import ctypes
import os

from . import ledger

NAMES = {"GPT": "ARENA_OPENAI_API_KEY", "DeepSeek": "ARENA_DEEPSEEK_API_KEY"}


class Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("ptr", ctypes.c_void_p)]


def protect(raw, decrypt=False):
    # CryptProtectData uses the current Windows user's DPAPI keys by default.
    crypt = ctypes.windll.crypt32
    call = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    buf = ctypes.create_string_buffer(raw)
    src = Blob(len(raw), ctypes.addressof(buf))
    out = Blob()
    if not call(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(out)):
        raise OSError("无法使用 Windows 凭据加密")
    try:
        return ctypes.string_at(out.ptr, out.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(out.ptr))


def path(model):
    return ledger.DATA / (NAMES[model] + ".dpapi")


def get(model):
    env = os.getenv(NAMES[model], "").strip()
    if env:
        return env
    file = path(model)
    if not file.is_file() or os.name != "nt":
        return ""
    try:
        return protect(file.read_bytes(), True).decode()
    except OSError:
        return ""


def save(model, key):
    if os.name != "nt" or os.getenv(NAMES[model]):
        raise ValueError("此环境请在服务端配置项目专用环境变量")
    dest = path(model)
    if key == "":
        dest.unlink(missing_ok=True)
        return
    if (
        not isinstance(key, str)
        or not key.startswith("sk-")
        or not 20 <= len(key) <= 512
        or not key.isascii()
        or not key.isprintable()
        or " " in key
    ):
        raise ValueError("请检查官方 API 密钥的格式")
    tmp = dest.with_suffix(".tmp")
    tmp.write_bytes(protect(key.encode()))
    tmp.replace(dest)
