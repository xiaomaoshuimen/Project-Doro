"""本机密钥只保存在 .env，验证时只向 DeepSeek 查询账户是否可用。"""
import base64
import json
import os
import re
from contextlib import closing
from http.client import HTTPException, HTTPSConnection
from io import StringIO
from pathlib import Path
from tempfile import NamedTemporaryFile

from dotenv.parser import parse_stream

NAME = "DEEPSEEK_API_KEY"
INVALID = "请检查 API Key 是否完整，不要包含空格、引号或换行。"
BALANCE = "账户余额不足，请充值后再连接。"
UNAVAILABLE = "暂时无法确认账户状态，请稍后重试。"
WINDOWS = os.name == "nt"
PROTECTED = "dpapi:"


def _valid(key):
    return isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,512}", key) is not None


def _dpapi(data: bytes, *, decrypt: bool) -> bytes:
    """只使用当前 Windows 用户的密钥，禁止系统弹窗。"""
    import ctypes as ct
    from ctypes import wintypes

    class Blob(ct.Structure):
        _fields_ = [("size", wintypes.DWORD), ("ptr", ct.c_void_p)]

    crypt = ct.WinDLL("crypt32")
    transform = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    transform.argtypes = (ct.POINTER(Blob), ct.c_void_p, ct.POINTER(Blob), ct.c_void_p,
                          ct.c_void_p, wintypes.DWORD, ct.POINTER(Blob))
    transform.restype = wintypes.BOOL
    free = ct.WinDLL("kernel32").LocalFree
    free.argtypes = (ct.c_void_p,)
    free.restype = ct.c_void_p
    buffer = ct.create_string_buffer(data)
    source = Blob(len(data), ct.addressof(buffer))
    result = Blob()
    try:
        # CRYPTPROTECT_UI_FORBIDDEN = 1，不启用 LOCAL_MACHINE。
        if not transform(ct.byref(source), None, None, None, None, 1, ct.byref(result)):
            raise OSError("Windows 无法处理此密钥。")
        return ct.string_at(result.ptr, result.size)
    finally:
        ct.memset(source.ptr, 0, source.size)
        if result.ptr:
            ct.memset(result.ptr, 0, result.size)
            free(result.ptr)


def decode_key(value: str | None) -> str:
    """兼容手动配置的明文。换用户、换设备或数据损坏时，不能将密文当作密钥发送。"""
    if not value or not value.startswith(PROTECTED):
        return value or ""
    if not WINDOWS or len(value) > 16384:
        return ""
    try:
        data = base64.b64decode(value[len(PROTECTED):], validate=True)
        key = _dpapi(data, decrypt=True).decode("ascii") if data else ""
    except (OSError, ValueError):
        return ""
    return key if _valid(key) else ""


def _bindings(project):
    path = project / ".env"
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise OSError("无法安全访问 .env。")
    try:
        text = path.read_text(encoding="utf-8-sig", newline="")
    except FileNotFoundError:
        text = ""
    except UnicodeError:
        raise ValueError("请检查 .env 是否使用 UTF-8 编码。") from None
    # 与聊天端共用 dotenv 语法，多行值中的同名文本也能原样保留。这里不展开环境变量。
    return parse_stream(StringIO(text))


def read_key(project: Path) -> str:
    key = ""
    for item in _bindings(project):
        if item.key == NAME:
            key = item.value
    key = decode_key(key)
    return key if _valid(key) else ""


def save_key(project: Path, key: str) -> None:
    if not _valid(key):
        raise ValueError(INVALID)
    if WINDOWS:
        encrypted = _dpapi(key.encode("ascii"), decrypt=False)
        key = PROTECTED + base64.b64encode(encrypted).decode("ascii")
    lines = []
    found = False
    for item in _bindings(project):
        if item.error:
            raise ValueError("请检查 .env 格式，原文件已保留。")
        line = item.original.string
        if item.key == NAME:
            # 合并重复配置，避免更换密钥后文件内还留着旧密钥。
            ending = "\r\n" if line.endswith("\r\n") else "\n"
            prefix = line[:len(line) - len(line.lstrip())]
            line = prefix.rstrip(" \t") if found else f"{prefix}{NAME}={key}{ending}"
            found = True
        lines.append(line)
    if not found:
        if lines and not lines[-1].endswith(("\r", "\n")):
            lines.append("\n")
        lines.append(f"{NAME}={key}\n")

    file = NamedTemporaryFile("w", dir=project, prefix=".env.", suffix=".tmp",
                              encoding="utf-8", newline="", delete=False)
    temp = Path(file.name)
    try:
        with file:
            file.writelines(lines)
            file.flush()
            os.fsync(file.fileno())
        temp.replace(project / ".env")
    finally:
        temp.unlink(missing_ok=True)


def validate_key(key: str) -> str:
    """成功时返回空字符串。固定主机，不跟随重定向，不发聊天请求。"""
    if not _valid(key):
        return INVALID
    try:
        with closing(HTTPSConnection("api.deepseek.com", timeout=8)) as connection:
            connection.request("GET", "/user/balance", headers={"Authorization": f"Bearer {key}"})
            with connection.getresponse() as response:
                if response.status == 401:
                    return "API Key 无效，请检查后重试。"
                if response.status == 402:
                    return BALANCE
                if response.status == 429:
                    return "请求太频繁，请稍等一下再连接。"
                if 500 <= response.status < 600:
                    return "DeepSeek 服务暂时不可用，请稍后重试。"
                if response.status != 200:
                    return UNAVAILABLE
                data = json.loads(response.read(65536))
        if isinstance(data, dict) and type(data.get("is_available")) is bool:
            return "" if data["is_available"] else BALANCE
    except (OSError, HTTPException):
        return "连接失败，请检查网络后重试。"
    except (ValueError, RecursionError):
        pass
    return UNAVAILABLE
