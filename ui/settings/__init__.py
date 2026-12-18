"""设置页彼此独立。新增页面只需在 window.MODULES 里登记。"""


def require_idle(pet):
    """聊天线程空闲时才允许管理记录，避免连发、续说或主动问候带回旧内容。"""
    worker, panel = pet.worker, pet.panel
    worker.cancel_greeting()
    if not worker.started or not panel.dialogue.online_label or getattr(worker.link, "reason", "") == "history":
        raise ValueError("聊天记录暂不可用，请检查保存位置并在 Doro 就绪后重试。")
    if panel.dialogue.held:
        raise ValueError("还有暂停的对话，请先接着说或输入「算了」。")
    if panel.busy or worker.check_job is not None:
        raise ValueError("Doro 还在处理消息，请等这轮结束后再操作。")
