"""组装可复用的推理环境。这里没有歌曲参数，原曲和输出只进入单次任务目录。"""
from dataclasses import dataclass
import hashlib
from io import BytesIO
import json
from pathlib import Path
import re
import tarfile
from tempfile import NamedTemporaryFile


_REMOTE = Path(__file__).with_name("remote")
_ENGINE = ("sing.py", "voice.py", "harmony.py", "mix.py")
_SOURCE = (
    "sv_stems.py", "source/LICENSE", "source/inference.py", "source/hf_utils.py",
    *("source/modules/" + name + ".py" for name in (
        "audio", "commons", "diffusion_transformer", "encodec", "flow_matching",
        "length_regulator", "rmvpe", "wavenet", "campplus/classifier", "campplus/DTDNN",
        "campplus/layers", "bigvgan/activations", "bigvgan/bigvgan", "bigvgan/env",
        "bigvgan/meldataset", "bigvgan/utils", "bigvgan/alias_free_activation/cuda/__init__",
        "bigvgan/alias_free_activation/cuda/activation1d", "bigvgan/alias_free_activation/cuda/load",
        "bigvgan/alias_free_activation/torch/__init__", "bigvgan/alias_free_activation/torch/act",
        "bigvgan/alias_free_activation/torch/filter", "bigvgan/alias_free_activation/torch/resample",
    )),
)
# 仓库、相对路径都由程序指定。清单中的任意其他路径和附加字段不会带到云端。
_PUBLIC = {
    "big/bigvgan_generator.pt": "nvidia/bigvgan_v2_44khz_128band_512x",
    "big/config.json": "nvidia/bigvgan_v2_44khz_128band_512x",
    "whisper/model.safetensors": "openai/whisper-small",
    "whisper/config.json": "openai/whisper-small",
    "whisper/preprocessor_config.json": "openai/whisper-small",
    "camp/campplus_cn_common.bin": "funasr/campplus",
    "rmvpe/rmvpe.pt": "lj1995/VoiceConversionWebUI",
}
_CHUNK = 1024 * 1024


@dataclass(frozen=True)
class Payload:
    archive: Path
    digest: str
    weights: list[dict]
    model_sha256: str


def _file(root, name):
    path = root
    # 逐级检查，避免白名单下的子目录被链接到别处（包括其他本地数据目录）。
    for part in Path(name).parts:
        path = path / part
        if path.is_symlink() or path.is_junction():
            raise ValueError("云端翻唱不支持通过链接读取模型文件。")
    if not path.is_file() or not path.resolve(strict=True).is_relative_to(root.resolve(strict=True)):
        raise ValueError("找不到完整的翻唱环境，请检查音色和模型文件。")
    return path


def _metadata(home):
    try:
        profile = json.loads(_file(home, "cover-profile.json").read_text("utf-8-sig"))
        run = profile["run"]
        if not re.fullmatch(r"training/[A-Za-z0-9_-]{1,100}", run):
            raise ValueError
        files = json.loads(_file(home, "models/manifest.json").read_text("utf-8-sig"))
        records = []
        for name, repo in _PUBLIC.items():
            item, = (w for w in files if w["path"] == name)
            if (item["repo"] != repo or item["filename"] != name.split("/")[1]
                    or not re.fullmatch("[a-f0-9]{40}", item["revision"])
                    or not re.fullmatch("[a-f0-9]{64}", item["sha256"])
                    or type(item["size"]) is not int or item["size"] <= 0
                    or _file(home, "models/" + name).stat().st_size != item["size"]):
                raise ValueError
            records.append({k: item[k] for k in ("path", "repo", "filename", "revision", "sha256", "size")})
        for key in ("checkpoint_sha256", "config_sha256", "reference_sha256"):
            if not re.fullmatch("[a-f0-9]{64}", profile[key]):
                raise ValueError
        config = _file(home, run + "/local.yml").read_bytes()
        if hashlib.sha256(config).hexdigest() != profile["config_sha256"]:
            raise ValueError
        # 推理时已指定本地模型目录，移除训练机器的绝对路径。
        config = re.sub(rb"(?m)^log_dir:.*$", b"log_dir: .", config)
        config = re.sub(rb"(?m)^    name: .*[/\\]models[/\\]whisper[ \t\r]*$",
                        b"    name: openai/whisper-small", config)
    except (TypeError, KeyError, ValueError, RecursionError) as exc:
        raise ValueError("歌声模型清单或音色配置不完整，请先检查本地翻唱环境。") from exc
    return records, run, config, profile["checkpoint_sha256"], profile["reference_sha256"]


class _CheckedReader:
    def __init__(self, stream, check):
        self.stream, self.check = stream, check
        self.hash = hashlib.sha256()

    def read(self, n):
        self.check()
        block = self.stream.read(n)
        self.hash.update(block)
        return block


def _pack(tar, home, engine, check):
    records, run, config, model, reference = _metadata(home)
    hashes = {}
    weights = []

    def add(name, content, expected=None):
        if isinstance(content, Path):
            size, stream = content.stat().st_size, content.open("rb")
        else:
            if not isinstance(content, bytes):
                content = json.dumps(content, sort_keys=True).encode()
            size, stream = len(content), BytesIO(content)
        with stream:
            reader = _CheckedReader(stream, check)
            entry = tarfile.TarInfo(name)
            entry.mode = 0o700 if name.endswith(".sh") else 0o600
            entry.size = size
            tar.addfile(entry, reader)
            hashes[name] = reader.hash.hexdigest()
        if expected is not None and hashes[name] != expected:
            raise ValueError("音色或模型文件校验失败，未启动云端翻唱。")

    for name in ("runner.py", "run.sh", "setup.sh"):
        add(name, _file(_REMOTE, name).read_bytes().replace(b"\r\n", b"\n"))
    for name in _ENGINE:
        add("engine/" + name, _file(engine, name))
    for name in _SOURCE:
        add("Seed-VC/" + name, _file(home, name))
    for name in ("Kim_Vocal_2.onnx", "kim.json"):
        path = "runtime/song-reference/" + name
        add(path, _file(home.parent, path))
    # 本地验证器还检查两份已被专属权重取代的通用模型，云端只校验七份推理文件。
    converter = _file(home, "convert.py").read_bytes()
    if converter.count(b"assert len(items)==9") != 1:
        raise ValueError("本地语音环境版本与云端脚本不匹配。")
    add("Seed-VC/convert.py", converter.replace(b"assert len(items)==9", b"assert len(items)==7")
        .replace("9 个本地文件".encode(), "7 个本地文件".encode()))
    add("Seed-VC/models/manifest.json", records)
    for item in records:
        name = "models/" + item["path"]
        if item["size"] >= _CHUNK:
            weights.append(item)
            hashes["Seed-VC/" + name] = item["sha256"]
        else:
            add("Seed-VC/" + name, _file(home, name), item["sha256"])

    # 从本机模型配置重建最小元数据。训练样本、详细数据集和训练日志不需要上传。
    add("Seed-VC/cover-profile.json", {
        "run": "training/Doro", "checkpoint_sha256": model,
        "reference_sha256": reference, "config_sha256": hashlib.sha256(config).hexdigest(),
    })
    base = "Seed-VC/training/Doro/"
    add(base + "local.yml", config)
    add(base + "Doro-SVC-2000.pth", _file(home, run + "/Doro-SVC-2000.pth"), model)
    add(base + "reference.wav", _file(home, run + "/reference.wav"), reference)
    add(base + "dataset.json", dict(reference_sha256=reference))
    add(base + "checkpoints.json", [dict(step=2000, file="Doro-SVC-2000.pth", sha256=model)])
    add("artifacts.sha256", "".join(f"{sha}  {name}\n" for name, sha in hashes.items()).encode())
    return weights, model


def prepare(home: Path, engine: Path, work: Path, check) -> Payload:
    """在开机前完成打包和核对。确定的文件顺序和时间戳让同一版本可命中缓存。"""
    check()
    work.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=work, suffix=".tar", delete=False) as target:
        path = Path(target.name)
    try:
        with tarfile.open(path, "w", format=tarfile.USTAR_FORMAT, copybufsize=_CHUNK) as tar:
            weights, model = _pack(tar, home, engine, check)
        digest = hashlib.sha256()
        with path.open("rb") as src:
            while chunk := src.read(_CHUNK):
                check()
                digest.update(chunk)
        return Payload(path, digest.hexdigest(), weights, model)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
