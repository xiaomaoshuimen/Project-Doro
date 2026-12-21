"""Wikimedia Commons 的七部 CC0 短片。只接受片库中的说明页，媒体地址由本地映射。"""
import hashlib
import time
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener, getproxies

PAGE = "https://commons.wikimedia.org/wiki/File:"
MEDIA = "https://upload.wikimedia.org/wikipedia/commons/"
USER_AGENT = "DoroVideoBot/1.0 (+https://github.com/xiaomaoshuimen/Project-Doro)"
TIMEOUT = 8
DEADLINE = 60


@dataclass(frozen=True)
class _Clip:
    path: str
    size: int
    sha1: str
    title: str
    author: str
    category: str
    summary: str


# 大小和文件校验码取自 Commons 的 imageinfo。若媒体被替换，重新核对授权后再更新。
_CLIPS = (
    _Clip("4/4f/Howling_Husky_Dog.webm", 1861058, "020d36d09d762f9fa7ecd3ab653054837668f686",
          "哈士奇的独奏", "Klaudya Teodora", "小动物", "一只哈士奇的日常片段。"),
    _Clip("c/c6/Moomin1.webm", 4937564, "b8cc558859ad4acfc423ed62d0837e9b1f29576f",
          "猫咪和棉签", "Tet", "小动物", "一只家猫和一根小小的棉签。"),
    _Clip("6/6f/Kitten_jumping_on_bamboo_mat.webm", 3105866, "e1cd5bf83894786e931be68c1f7079202ad33d05",
          "竹席上的小猫", "Fumikas Sagisavas", "小动物", "小猫在竹席上的几秒钟。"),
    _Clip("2/2d/Flight_over_clouds.webm", 6232161, "1842a7d21ee5e8f26d7bc75a61bf620c67a136dd",
          "云层上空", "L. Shyamal", "旅行风光", "飞行途中的云层延时摄影。"),
    _Clip("c/c0/Robot_Senku_-_Robotics_Creators_Bolivia.webm", 5735242, "75a832796240fde57ac5ae0f187b4cf14f83e70d",
          "四足机器人 Senku", "SilvEsth", "机器人", "来自玻利维亚的四足机器人。"),
    _Clip("3/38/Rain_in_Rivne_2.webm", 17204090, "b4a0d786d97bb2f4dbcb87dc53b6f6160e1f4c15",
          "里夫内的雨", "Ата", "旅行风光", "乌克兰里夫内的一个雨天。"),
    _Clip("d/d8/Snowstorm_in_Quebec_City.webm", 27911364, "917da4ac271672eed2864742568b48d0270b6161",
          "魁北克城的暴风雪", "Wilfredor", "旅行风光", "加拿大魁北克城的冬日街景。"),
)
_BY_PAGE = {PAGE + clip.path.rsplit("/", 1)[1]: clip for clip in _CLIPS}


def catalog():
    return [dict(source="clip", title=c.title, author=c.author, category=c.category,
                 summary=c.summary, url=url) for url, c in _BY_PAGE.items()]


def valid(url):
    return isinstance(url, str) and url in _BY_PAGE


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _open(clip):
    # 匿名读取。不向代理发送账号信息，不复用聊天和浏览器的请求头或 Cookie。
    proxy = getproxies().get("https", "")
    proxies = {"https": proxy} if proxy and "@" not in proxy else {}
    opener = build_opener(ProxyHandler(proxies), _NoRedirect())
    request = Request(MEDIA + clip.path, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"})
    try:
        return opener.open(request, timeout=TIMEOUT)
    except HTTPError as error:
        error.close()
        raise OSError("短片暂时无法获取") from None


def download(url: str, folder: Path, cancelled=lambda: False) -> Path:
    """只写入调用方的临时目录。未校验成功的文件会立即清理。"""
    if not valid(url):
        raise ValueError("未知短片")
    clip = _BY_PAGE[url]
    deadline = time.monotonic() + DEADLINE

    def check():
        if cancelled():
            raise InterruptedError
        if time.monotonic() >= deadline:
            raise TimeoutError("短片下载超时")

    check()
    path = None
    try:
        with _open(clip) as response:
            headers = response.headers
            if (response.status != 200 or headers.get("Content-Encoding", "identity") != "identity"
                    or headers.get("Content-Type", "").partition(";")[0].strip().lower() != "video/webm"
                    or headers.get("Content-Length", str(clip.size)) != str(clip.size)):
                raise ValueError("短片格式或大小不符")
            checksum = hashlib.sha1(usedforsecurity=False)
            remaining = clip.size
            with NamedTemporaryFile(dir=folder, suffix=".webm", delete=False) as output:
                path = Path(output.name)
                while True:
                    check()
                    chunk = response.read1(min(65536, remaining + 1))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    if remaining < 0:
                        raise ValueError("短片过大")
                    checksum.update(chunk)
                    output.write(chunk)
            check()
            if remaining or checksum.hexdigest() != clip.sha1:
                raise ValueError("短片校验未通过")
        return path
    except BaseException as error:
        if path is not None:
            path.unlink(missing_ok=True)
        if isinstance(error, HTTPException):
            raise OSError("短片传输中断") from None
        raise
