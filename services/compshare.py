"""优云智算 HTTPS 客户端。直接执行本文件只查询可用区，导入时不读凭据。"""

import ctypes as ct
import hashlib
import json
import os
import re
import ssl
from contextlib import closing, contextmanager
from ctypes import wintypes as wt
from http.client import HTTPException, HTTPSConnection


class ConnectionCheckError(Exception):
    """适合直接展示的提示，不含密钥、请求正文或原始响应。"""


_TARGET = "Doro.CompShare"
_GENERIC = 1
_PERSIST_LOCAL_MACHINE = 2


class _Credential(ct.Structure):
    _fields_ = [
        ("Flags", wt.DWORD), ("Type", wt.DWORD), ("TargetName", wt.LPWSTR),
        ("Comment", wt.LPWSTR), ("LastWritten", wt.FILETIME),
        ("CredentialBlobSize", wt.DWORD), ("CredentialBlob", ct.c_void_p),
        ("Persist", wt.DWORD), ("AttributeCount", wt.DWORD),
        ("Attributes", ct.c_void_p), ("TargetAlias", wt.LPWSTR), ("UserName", wt.LPWSTR),
    ]


def check_keys(identity, secret) -> tuple[str, str]:
    """沿用旧凭据的字符范围。只清理复制时夹带的首尾空白。"""
    if not isinstance(identity, str) or not isinstance(secret, str):
        raise ConnectionCheckError("请填写 AccessKey ID 和 AccessKey Secret。")
    identity, secret = identity.strip(), secret.strip()
    if not identity or not secret:
        raise ConnectionCheckError("请同时填写 AccessKey ID 和 AccessKey Secret。")
    if any(not re.fullmatch(r"[!-~]{1,1024}", value) for value in (identity, secret)):
        raise ConnectionCheckError("请检查密钥有无多余空格、换行或非英文字符。")
    return identity, secret


def _vault():
    if os.name != "nt":
        raise ConnectionCheckError("请在 Windows 账户下使用优云智算凭据。")
    try:
        api = ct.WinDLL("Advapi32.dll", winmode=0x800, use_last_error=True)
    except OSError:
        raise ConnectionCheckError("无法打开 Windows 凭据管理器。") from None
    api.CredReadW.argtypes = (wt.LPCWSTR, wt.DWORD, wt.DWORD, ct.POINTER(ct.POINTER(_Credential)))
    api.CredReadW.restype = wt.BOOL
    api.CredWriteW.argtypes = (ct.POINTER(_Credential), wt.DWORD)
    api.CredWriteW.restype = wt.BOOL
    api.CredFree.argtypes = (ct.c_void_p,)
    api.CredFree.restype = None
    return api


@contextmanager
def _stored():
    api = _vault()
    cred = ct.POINTER(_Credential)()
    # 从表格复制地址时，有时会多带一个前导制表符。优先匹配标准名称。
    for target in (_TARGET, "\t" + _TARGET):
        if api.CredReadW(target, _GENERIC, 0, ct.byref(cred)):
            break
        code = ct.get_last_error()
        if code != 1168:
            raise ConnectionCheckError(f"Windows 读取凭据失败，系统代码 {code}。")
    else:
        yield None
        return
    try:
        yield cred.contents
    finally:
        if cred.contents.CredentialBlob and cred.contents.CredentialBlobSize:
            ct.memset(cred.contents.CredentialBlob, 0, cred.contents.CredentialBlobSize)
        api.CredFree(cred)


def configured() -> bool:
    """只查普通凭据是否存在，不解码、不展示密钥。"""
    with _stored() as item:
        return item is not None


def _credentials():
    with _stored() as item:
        if item is None:
            raise ConnectionCheckError("当前 Windows 用户没有名为 Doro.CompShare 的普通凭据。")
        identity = (item.UserName or "").strip()
        if not identity or not item.CredentialBlobSize or not item.CredentialBlob:
            raise ConnectionCheckError("Doro.CompShare 的用户名或密码为空。")
        try:
            secret = ct.string_at(item.CredentialBlob, item.CredentialBlobSize).decode(
                "utf-16-le").rstrip("\0").strip()
        except UnicodeError:
            raise ConnectionCheckError("请在 Windows 普通凭据中重新保存 AccessKey Secret。") from None
        return check_keys(identity, secret)


def save_credentials(identity, secret) -> None:
    """写入当前 Windows 用户在本机的普通凭据。一次替换整对密钥。"""
    identity, secret = check_keys(identity, secret)
    api = _vault()
    user = ct.create_unicode_buffer(identity)
    blob = ct.create_unicode_buffer(secret)
    try:
        item = _Credential(Type=_GENERIC, TargetName=_TARGET, Persist=_PERSIST_LOCAL_MACHINE,
                           UserName=ct.cast(user, wt.LPWSTR), CredentialBlob=ct.addressof(blob),
                           CredentialBlobSize=ct.sizeof(blob) - ct.sizeof(ct.c_wchar))
        if not api.CredWriteW(ct.byref(item), 0):
            raise ConnectionCheckError(f"Windows 保存凭据失败，系统代码 {ct.get_last_error()}。")
    finally:
        ct.memset(blob, 0, ct.sizeof(blob))
        ct.memset(user, 0, ct.sizeof(user))


_ZONES = "DescribeCompShareSupportZone"
_ACTIONS = {_ZONES, "GetProjectList", "CheckCompShareResourceCapacity",
            "GetCompShareInstancePrice", "DescribeCompShareInstance", "StartCompShareInstance",
            "UpdateCompShareStopScheduler", "StopCompShareInstance", "RunCompShareInstanceCommand",
            "GetCompShareInstanceCommandResult"}


def _signed_request(action, params, *, credentials=None):
    if action not in _ACTIONS or {"Action", "PublicKey", "Signature"}.intersection(params):
        raise ConnectionCheckError("不支持此云端操作。")
    if credentials is None:
        identity, secret = _credentials()
    elif isinstance(credentials, tuple) and len(credentials) == 2:
        identity, secret = check_keys(*credentials)
    else:
        raise ConnectionCheckError("请同时填写 AccessKey ID 和 AccessKey Secret。")
    fields = {"Action": action, "PublicKey": identity, **params}
    # 遵循 UCloud OpenAPI 的签名格式。Secret 只在本机计算签名，不进入请求。
    digest = hashlib.sha1()
    for name in sorted(fields):
        digest.update((name + str(fields[name])).encode("utf-8"))
    digest.update(secret.encode("utf-8"))
    fields["Signature"] = digest.hexdigest()
    return json.dumps(fields).encode("utf-8")


def request(action, *, credentials=None, **params):
    """每次只发一个请求。开机和提交渲染都不能在超时后盲目重发。"""
    body = _signed_request(action, params, credentials=credentials)
    limit = 65536 if action == _ZONES else 4 * 1024 * 1024
    try:
        with closing(HTTPSConnection("api.compshare.cn", timeout=12)) as conn:
            conn.request("POST", "/", body=body, headers={"Content-Type": "application/json"})
            with conn.getresponse() as response:
                status = response.status
                if 300 <= status < 400:
                    raise ConnectionCheckError("接口要求重定向，未转发鉴权请求。")
                raw = response.read(limit + 1)
    except ssl.SSLError:
        raise ConnectionCheckError("优云智算 HTTPS 握手或证书验证失败。") from None
    except TimeoutError:
        raise ConnectionCheckError("连接优云智算超时。") from None
    except (OSError, HTTPException) as exc:
        raise ConnectionCheckError(f"网络通信失败（{type(exc).__name__}）。") from None

    try:
        data = json.loads(raw) if len(raw) <= limit else None
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict) or type(data.get("RetCode")) is not int:
        raise ConnectionCheckError(f"未收到有效的优云智算接口响应（HTTP {status}）。")
    if status != 200 or data["RetCode"] != 0:
        raise ConnectionCheckError(f"优云智算请求失败（HTTP {status}，RetCode {data['RetCode']}）。")
    if data.get("Action") not in (None, action, action + "Response"):
        raise ConnectionCheckError("优云智算返回了其他操作的结果。")
    return data


def support_zones(*, credentials=None):
    """查询支持的可用区 ID，不查询账户资产或实例。"""
    data = request(_ZONES, credentials=credentials)
    zones = data.get("ZoneInfo")
    if (data.get("Action") != "DescribeCompShareSupportZoneResponse"
            or not isinstance(zones, list) or not zones
            or not all(isinstance(z, dict) and isinstance(z.get("Zone"), str)
                       and re.fullmatch(r"[a-z0-9-]{3,48}", z["Zone"]) for z in zones)):
        raise ConnectionCheckError("优云智算已返回成功状态，但可用区列表格式不符。")
    return [z["Zone"] for z in zones]


if __name__ == "__main__":
    try:
        found = support_zones()
    except ConnectionCheckError as error:
        raise SystemExit(str(error)) from None
    except Exception as error:
        raise SystemExit(f"连接检查未完成（{type(error).__name__}）。") from None
    print(f"HTTP 200，RetCode 0，查询到 {len(found)} 个可用区。")
