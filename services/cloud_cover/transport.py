"""优云翻唱传输。控制通道核实主机身份，SSH 只传文件，不记录登录信息。"""

import base64
import hashlib
import ipaddress
import re
import secrets
import shlex
import socket
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Event, Timer

import paramiko

_ROOT = "/root/.doro-cover"
_CHUNK = 64 * 1024**2
_MAX_RESULT = 256 * 1024**2
_IDENTIFY = """set -e
nvidia-smi --query-gpu=name --format=csv,noheader
for f in /etc/ssh/ssh_host_*_key.pub; do
    if [ -f "$f" ]; then cut -d" " -f1-2 "$f"; fi
done
"""


class TransferError(ValueError):
    """只包含可以展示给用户的错误信息。"""


def _retry(operation, check, attempts=3):
    """只重试查询和可重复的文件传输，不重复提交翻唱任务。"""
    for attempt in range(attempts):
        check()
        try:
            return operation()
        except (InterruptedError, TransferError, paramiko.AuthenticationException):
            raise
        except Exception:
            if attempt + 1 == attempts:
                raise
            time.sleep(1.5)


def _endpoint(row):
    parts = shlex.split(row.get("SshLoginCommand") or "")
    host, port = None, 23
    for i, part in enumerate(parts):
        if part.startswith("root@"):
            host = part[5:]
        elif part == "-p":
            port = int(parts[i + 1])
        elif re.fullmatch(r"-p\d+", part):
            port = int(part[2:])
    if not host:
        host = next((v["IP"] for v in row.get("IPSet", [])
                     if v.get("IP") and ipaddress.ip_address(v["IP"]).is_global), "")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}", host) or not 0 < port < 65536:
        raise TransferError("暂时没有可用的云端传输地址。")
    return host, port


def _keys(machine, check):
    def identify():
        lines = machine.command(_IDENTIFY).strip().splitlines()
        keys = {k.strip() for k in lines if k.startswith(("ssh-", "ecdsa-"))}
        if not keys:
            raise OSError("keys not ready")
        if len(lines) != len(keys) + 1 or machine.card not in lines[0]:
            raise TransferError("云端显卡和预订的型号不一致，已停止传输。")
        return keys
    return _retry(identify, check, 5)


@contextmanager
def _channel(machine, keys, command):
    # 先比对云平台 HTTPS 接口读出的本机公钥，再交给 SSH 密码，拒绝自动信任。
    row = machine.row
    with socket.create_connection(_endpoint(row), timeout=12) as stream, \
            closing(paramiko.Transport(stream, default_window_size=16 * 1024**2)) as conn:
        conn.auth_timeout = 12
        conn.start_client(timeout=12)
        key = conn.get_remote_server_key()
        if key.get_name() + " " + key.get_base64() not in keys:
            raise TransferError("云端主机身份校验失败，未发送登录凭据。")
        conn.auth_password("root", base64.b64decode(row["Password"], validate=True).decode())
        if not conn.is_authenticated():
            raise TransferError("未能登录云端翻唱实例。")
        conn.set_keepalive(10)
        with closing(conn.open_session(timeout=12)) as channel:
            channel.settimeout(12)
            # Paramiko 的 exec_command 不遵守频道读写超时。
            timer = Timer(15, conn.close)
            timer.start()
            try:
                channel.exec_command(command)
            finally:
                timer.cancel()
            yield channel


def _exit(channel, check):
    until = time.monotonic() + 15
    while not channel.exit_status_ready():
        check()
        if time.monotonic() > until:
            raise TimeoutError
        time.sleep(.1)
    if channel.recv_exit_status() != 0:
        raise OSError("transfer failed")


def _upload(machine, keys, path, target, digest, check, advance):
    """每块使用独立的临时文件。中途掉线只重传失败的块。"""
    size = path.stat().st_size
    if not 0 < size <= 2 * 1024**3:
        raise TransferError("待上传的音频或模型大小异常。")
    stop = Event()

    def active():
        check()
        if stop.is_set():
            raise InterruptedError

    def send(offset):
        piece = target + "." + secrets.token_hex(8)
        remaining = min(size - offset, _CHUNK)
        with path.open("rb") as file, _channel(machine, keys, "umask 077; set -C; cat > " + piece) as ch:
            file.seek(offset)
            while remaining > 0:
                active()
                block = file.read(min(256 * 1024, remaining))
                if not block:
                    raise TransferError("上传过程中本地文件发生了变化。")
                ch.sendall(block)
                remaining -= len(block)
            ch.shutdown_write()
            _exit(ch, active)
        return piece

    pieces = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {pool.submit(_retry, lambda n=n: send(n), active): n
                   for n in range(0, size, _CHUNK)}
        try:
            for task in as_completed(futures):
                pieces[futures[task]] = task.result()
                advance(len(pieces) / len(futures))
        finally:
            stop.set()
    check()
    names = " ".join(pieces[offset] for offset in sorted(pieces))
    result = machine.command(f"umask 077; set -Ce; cat {names} > {target}; sha256sum {target}")
    if result.split()[:1] != [digest]:
        raise TransferError("上传文件校验失败，已停止本次翻唱。")


def _download(machine, keys, remote, dest, check):
    info = _retry(lambda: machine.command(f"stat -c %s {remote} && sha256sum {remote}"), check)
    fields = info.split()
    if (len(fields) != 3 or not fields[0].isdigit() or not 0 < int(fields[0]) <= _MAX_RESULT
            or not re.fullmatch("[0-9a-f]{64}", fields[1])):
        raise TransferError("云端成品的大小或校验信息异常。")
    length, digest = int(fields[0]), fields[1]
    temp = dest / ("result-" + secrets.token_hex(8) + ".part")

    def receive():
        hasher = hashlib.sha256()
        with _channel(machine, keys, "cat " + remote) as ch, temp.open("wb") as file:
            while block := ch.recv(256 * 1024):
                check()
                if file.tell() + len(block) > length:
                    raise TransferError("云端成品超过了预期大小。")
                file.write(block)
                hasher.update(block)
            _exit(ch, check)
            if file.tell() != length or hasher.hexdigest() != digest:
                raise OSError("incomplete result")

    try:
        _retry(receive, check)
        temp.replace(dest / "result.tar")
    finally:
        temp.unlink(missing_ok=True)


def _wait(machine, task, check, on_poll=None):
    while True:
        state = _retry(lambda: machine.poll(task), check, attempts=5)
        status = state.get("Status")
        if status == "Finished":
            return state.get("Result", {}).get("RetCode") == 0
        if status in ("Error", "Failed", "Cancelled", "Canceled", "Timeout", "Stopped", "Expired"):
            return False
        if on_poll:
            on_poll()
        for _ in range(6):
            check()
            time.sleep(.5)


# 只有专用目录内、命名符合约定且不是软链接的本次任务目录可以被清理。
_GUARD = r"""
from pathlib import Path
import re, shutil
root = Path('/root/.doro-cover')
jobs, models = root/'jobs', root/'models'

def owned():
    for folder in (root, jobs, models):
        if folder.is_symlink() or not folder.is_dir():
            raise RuntimeError()
    marker = root/'.owner'
    if marker.is_symlink() or marker.read_text() != 'Doro Cloud Cover v1':
        raise RuntimeError()

def remove_job(folder):
    if folder.parent != jobs or not re.fullmatch('[0-9a-f]{32}', folder.name) or folder.is_symlink():
        raise RuntimeError()
    if folder.is_dir():
        shutil.rmtree(folder)
"""

_INIT = r"""
if not root.exists():
    root.mkdir(mode=0o700)
    (root/'.owner').write_text('Doro Cloud Cover v1')
    jobs.mkdir(mode=0o700)
    models.mkdir(mode=0o700)
owned()
for old in jobs.iterdir():
    if re.fullmatch('[0-9a-f]{32}', old.name):
        remove_job(old)
cache = models/digest
if cache.is_symlink():
    raise RuntimeError()
if cache.is_dir():
    marker = cache/'.build'
    if marker.is_symlink() or marker.read_text() != digest:
        raise RuntimeError()
    ready = cache/'.ready'
    required = (cache/name for name in ('run.sh', 'setup.sh', 'runner.py', 'artifacts.sha256'))
    if (not ready.is_symlink() and ready.is_file() and ready.read_text() == digest
            and all(not path.is_symlink() and path.is_file() for path in required)):
        print('cached')
        raise SystemExit
    shutil.rmtree(cache)
cache.mkdir(mode=0o700)
(cache/'.build').write_text(digest)
print('new')
"""


def _python(script):
    return "umask 077; python3 - <<'PY'\n" + script + "\nPY"


def _cleanup(machine, job):
    script = _GUARD + f"\nowned()\nremove_job(Path({job!r}))\nprint('clean')"
    for _ in range(2):
        try:
            if machine.command(_python(script)).strip() == "clean":
                return
        except Exception:
            pass
    machine.cleanup_pending = True


# 公共模型按固定版本下载。网络不可用或不匹配时，由本地上传缺少的权重。
_FETCH = r"""
import subprocess, concurrent.futures, hashlib, os
def fetch(item):
    name,url,size,digest=item
    temp=name+'.part'
    try:
        subprocess.run(['curl','-fsSL','--proto','=https','--proto-redir','=https',
                        '--connect-timeout','8','--max-time','230','--max-filesize',str(size),
                        '-o',temp,url],check=True,stderr=subprocess.DEVNULL)
        if os.stat(temp).st_size==size:
            with open(temp,'rb') as f:
                sha=hashlib.sha256()
                for block in iter(lambda:f.read(1024**2),b''):
                    sha.update(block)
            if sha.hexdigest()==digest:
                os.replace(temp,name)
    except (OSError,subprocess.SubprocessError):
        pass
with concurrent.futures.ThreadPoolExecutor(4) as pool:
    list(pool.map(fetch,items))
"""


def _public_files(weights, job):
    files = []
    for i, w in enumerate(weights):
        if (not re.fullmatch(r"(big|camp|rmvpe|whisper)/[\w-][\w.-]*", w["path"], re.ASCII)
                or not re.fullmatch(r"[\w-]+/[\w.-]+", w["repo"], re.ASCII)
                or not re.fullmatch(r"[\w-][\w.-]*", w["filename"], re.ASCII)
                or not re.fullmatch("[0-9a-f]{40}", w["revision"])
                or not re.fullmatch("[0-9a-f]{64}", w["sha256"])
                or type(w["size"]) is not int or not 0 < w["size"] <= 2 * 1024**3):
            raise TransferError("模型清单格式异常。")
        url = "https://hf-mirror.com/{repo}/resolve/{revision}/{filename}".format(**w)
        files.append((f"{job}/public{i}", url, w["size"], w["sha256"]))
    return files


def _install(machine, bundle, home, keys, cache, job, check, progress):
    files = _public_files(bundle.weights, job)
    fetch = machine.submit(_python(f"items={files!r}\n" + _FETCH))
    progress(20, "首次使用这套音色，正在传输模型")
    archive = job + "/bundle.tar"
    _upload(machine, keys, bundle.archive, archive, bundle.digest, check,
            lambda ratio: progress(20 + int(14 * ratio), "正在传输音色模型"))
    progress(35, "正在核对云端基础模型")
    _wait(machine, fetch, check)
    setup = ["set -eu", "umask 077", f"cd {cache}", f"tar -xf {archive}"]
    for (remote, _, _, digest), w in zip(files, bundle.weights):
        valid = f"if test -f {remote}; then sha256sum {remote}; else echo missing; fi"
        if _retry(lambda: machine.command(valid), check).split()[:1] != [digest]:
            remote += ".local"
            progress(37, "正在补传未能下载的基础模型")
            local = home / "models" / w["path"]
            if local.is_symlink() or not local.resolve().is_relative_to(home.resolve()):
                raise TransferError("补传的模型路径异常。")
            with local.open("rb") as file:
                if hashlib.file_digest(file, "sha256").hexdigest() != digest:
                    raise TransferError("本地基础模型校验失败，未上传。")
            _upload(machine, keys, local, remote, digest, check, lambda _: None)
        target = "Seed-VC/models/" + w["path"]
        setup.extend((f"mkdir -p {target.rsplit('/', 1)[0]}", f"mv {remote} {target}"))
    setup.extend((f"bash setup.sh > {job}/setup.log 2>&1", "cp .build .ready"))
    check()
    progress(40, "正在安装和检查云端歌声环境")
    if not _wait(machine, machine.submit("\n".join(setup)), check):
        raise TransferError("云端歌声环境准备失败，请稍后重试。")


_RENDER = r"""
from pathlib import Path
import os, signal, subprocess, time
with open(job+'/render.log','xb') as log:
    proc = subprocess.Popen(['bash','run.sh',job,ext],stdout=log,stderr=log,start_new_session=True)
    while proc.poll() is None:
        if not Path(job+'/song.'+ext).is_file():
            os.killpg(proc.pid,signal.SIGKILL)
            break
        time.sleep(.5)
    raise SystemExit(proc.wait())
"""


def _render(machine, cache, job, ext, check, progress):
    progress(49, "正在分离人声和伴奏")
    script = _python(f"job={job!r}\next={ext!r}\n" + _RENDER)
    task = machine.submit(f"cd {cache} || exit 1\n" + script)
    next_read = 0

    def read_stage():
        nonlocal next_read
        if time.monotonic() < next_read:
            return
        next_read = time.monotonic() + 10
        # 只读进度数字。原始日志和文件名不进入界面。
        query = f"""grep -a '^DORO_COVER ' {job}/render.log 2>/dev/null | tail -1 | grep -oE '"percent": *[0-9]+' | tr -cd '0-9'"""
        try:
            value = machine.command(query).strip()
        except Exception:
            return
        if re.fullmatch(r"[0-9]{1,3}", value) and 0 <= (pct := int(value)) <= 100:
            stage = "正在分离人声和伴奏" if pct < 26 else "正在转换歌声" if pct < 91 else "正在混音和质检"
            progress(49 + pct * 35 // 100, stage)

    if not _wait(machine, task, check, read_stage):
        # 平台可能在长任务完成后丢失返回状态。只认原子发布的完整成品，绝不重跑。
        check()
        if machine.command(f"if test -s {job}/result.tar; then echo ok; else echo no; fi").strip() != "ok":
            raise TransferError("云端没有生成完整歌声，请检查音源后再试。")


def execute(machine, bundle, home: Path, source: Path, dest: Path, check, progress):
    """仅操作本次租用的实例。关机和停止确认由调用方统一处理。"""
    if not re.fullmatch("[0-9a-f]{64}", bundle.digest):
        raise TransferError("音色包校验信息异常。")
    if source.suffix.lower() != ".wav" or not 0 < source.stat().st_size <= 200 * 1024**2:
        raise TransferError("这首歌的格式或文件大小不符合云端要求。")
    progress(18, "正在核实云端主机和显卡")
    keys = _keys(machine, check)
    cache = f"{_ROOT}/models/{bundle.digest}"
    job = f"{_ROOT}/jobs/{secrets.token_hex(16)}"
    check()
    state = machine.command(_python(f"digest={bundle.digest!r}\n" + _GUARD + _INIT)).strip()
    if state not in ("cached", "new"):
        raise TransferError("无法安全使用云端翻唱目录。")
    try:
        if machine.command(f"mkdir -m 700 {job} && echo ok").strip() != "ok":
            raise TransferError("云端临时目录创建失败。")
        if state == "new":
            _install(machine, bundle, home, keys, cache, job, check, progress)
        check()
        progress(44, "正在上传本次翻唱的音频")
        with source.open("rb") as audio:
            digest = hashlib.file_digest(audio, "sha256").hexdigest()
        _upload(machine, keys, source, job + "/song.wav", digest, check,
                lambda ratio: progress(44 + int(4 * ratio), "正在传输本次音频"))
        check()
        _render(machine, cache, job, "wav", check, progress)
        progress(85, "唱好啦，正在取回成品")
        _download(machine, keys, job + "/result.tar", dest, check)
        progress(90, "成品已取回，正在清理临时音频")
    finally:
        _cleanup(machine, job)
