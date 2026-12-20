"""Windows 安装版入口。先定好个人目录，再导入可能缓存路径的模块。"""
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from services import storage


def set_profile(folder):
    # 静态资源 ASSETS 仍随程序安装；数据和 .env 不写进安装目录。
    storage.ROOT = folder
    storage.DATA_DIR = folder / "data"


def smoke_test(expected_version=None):
    """离线自检。仅在临时目录运行，不读取已有设置或启动后台任务。"""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    with TemporaryDirectory(prefix="Doro-check-") as temp:
        set_profile(Path(temp))
        from PySide6.QtGui import QImageReader, QMovie
        from PySide6.QtWidgets import QApplication
        from core import chat, model
        from services import pricing, updates
        from ui.desktop import Pet, ChatWorker, SETTINGS

        version = updates.current_version()
        if not updates.load_config() or (expected_version and version != expected_version):
            return 21
        if (SETTINGS.parent != storage.DATA_DIR or chat.HISTORY_FILE.parent != storage.DATA_DIR
                or model.ROOT != storage.ROOT or not pricing.PRICE_FILE.is_file()):
            return 11
        app = QApplication([])
        if not {b"webp", b"gif", b"png", b"jpeg"}.issubset(map(bytes, QImageReader.supportedImageFormats())):
            return 12
        with model.OpenAI(api_key="offline-test", base_url=model.BASE_URL) as client:
            if not callable(client.chat.completions.create):
                return 13
        pet = Pet(ChatWorker())
        try:
            pet.show()
            # 不允许因打包漏素材而静默退回蓝色聊天图标。
            if tuple(pet.looks) != ("doro", "doro_still", "doro_four") or pet.look != "doro":
                return 16
            if (not pet.movie.isValid() or pet.movie.frameCount() != 20
                    or pet.movie.state() != QMovie.Running or not pet.movie.jumpToNextFrame()):
                return 17
            for key in ("doro_still", "doro_four", "doro"):
                pet.switch_look(key)
                if (pet.look != key or pet.sprite.isNull() or pet.panel.face.pixmap().isNull()
                        or pet.looks[key].animated != (key == "doro")):
                    return 18
            if pet.movie.state() != QMovie.Running:
                return 19
            pet.start()
            pet.show_panel()
            app.processEvents()
            if not pet.intro or not pet.intro.isVisible() or pet.intro.step != "welcome":
                return 14
            pet.intro.skip.click()
            app.processEvents()
            if pet.intro.step != "connect" or pet.worker.thread is not None:
                return 15
        finally:
            pet.shutdown()
            pet.hide()
        return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--smoke-test"]:
        try:
            result = smoke_test(sys.argv[2] if len(sys.argv) > 2 else None)
        except Exception as error:
            # 只向显式要求自检的调用方报告错误类型，避免把个人数据写进日志。
            if sys.stderr:
                import traceback
                traceback.print_exc()
            result = 20
        raise SystemExit(result)
    set_profile(Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "DoroPreview")
    if sys.argv[1:2] == ["--finish-update"]:
        from services import update_install
        raise SystemExit(update_install.finish(*sys.argv[2:]) if len(sys.argv) == 4 else 2)
    from ui.desktop import main
    raise SystemExit(main())
