"""给本地翻唱留出显卡空档。采样、等待均在翻唱子进程内执行。"""
from __future__ import annotations

from contextlib import ExitStack
from time import monotonic, sleep

if __package__:
    from .win_load import WindowsLoad
else:  # 独立语音环境用 -I 执行 sing.py
    from win_load import WindowsLoad


DEFAULT = 50
POLL_SECONDS = .8
PROBE_SECONDS = .15


class LoadPolicy:
    """繁忙时尽快让位，持续空闲才提速。输入空闲本身不代表显卡空闲。"""

    def __init__(self):
        self.target = DEFAULT
        self._candidate = None
        self._since = self._last = 0.

    def _choose(self, gpu, cpu, idle):
        if gpu >= 45 or cpu >= 80:
            return 30
        if self.target == 30 and (gpu >= 35 or cpu >= 68):
            return 30
        if gpu >= 22 or cpu >= 48:
            return DEFAULT
        if self.target <= DEFAULT and (gpu >= 15 or cpu >= 35):
            return DEFAULT
        if idle >= 60 and gpu < 12 and cpu < 25:
            return 100
        if self.target == 100 and idle >= 60 and gpu < 17 and cpu < 32:
            return 100
        return 70

    def update(self, sample, now):
        if sample is None:
            self._candidate = None
            self.target = DEFAULT
            return self.target
        desired = self._choose(*sample)
        if desired <= self.target:
            self.target = desired
            self._candidate = None
        elif self._candidate != desired or now - self._last > 3:
            self._candidate, self._since = desired, now
        elif now - self._since >= 5:
            # 先恢复到下一档，防止刚退出高负载任务就瞬间跑满。
            self.target = {30: 50, 50: 70, 70: 100}[self.target]
            self._candidate = None
        self._last = now
        return self.target


class GpuPacer:
    """在模型完成一组运算后短暂停顿，不改变音频、精度、种子或推理次数。"""

    def __init__(self, notify):
        self.policy = LoadPolicy()
        self.notify = notify
        self._cleanup = ExitStack()
        self._meter = None
        self._next = self._start = 0.
        self._targets = {DEFAULT}
        self._samples = self._missing = 0
        self._rest = 0.

    def attach(self, sync, model, pitch, vocoder):
        self._sync = sync
        try:
            self._meter = WindowsLoad()
        except (OSError, AttributeError):
            # 性能计数器不可用时仍可按计算时间做固定 50% 限速。
            self._meter = None
        if self._meter is not None:
            self._cleanup.callback(self._meter.close)

        def after(module):
            if hasattr(module, "register_forward_hook"):
                handle = module.register_forward_hook(self._pace)
                self._cleanup.callback(handle.remove)

        after(getattr(getattr(pitch, "__self__", None), "model", None))
        after(model.length_regulator)
        estimator = model.cfm.estimator
        for layer in list(getattr(getattr(estimator, "transformer", None), "layers", ()))[3::4]:
            after(layer)
        after(estimator)
        for block in getattr(vocoder, "resblocks", ()):
            convs = [*getattr(block, "convs1", ()), *getattr(block, "convs2", ())]
            for layer in convs or [block]:
                after(layer)
        after(vocoder)
        self._next = monotonic() + POLL_SECONDS
        self.notify(DEFAULT)

    def begin_window(self):
        # 不将前一段音频的剪切、混音或读盘时间算入本段 GPU 工作时间。
        self._start = monotonic()

    def _poll(self, now):
        if self._meter is None or now < self._next:
            return
        self._next = now + POLL_SECONDS
        try:
            sample = self._meter.sample()
            if sample is not None and sample[0] >= 12:
                # 有些驱动会把桌面绘图等待计算队列的时间计入其他程序的 3D 占用。
                # 在已同步的空档复测，沿用较长时间窗的 CPU 数据。这段时间抵扣本轮等待。
                sleep(PROBE_SECONDS)
                self._rest += PROBE_SECONDS
                quiet = self._meter.sample()
                sample = (quiet[0], sample[1], quiet[2]) if quiet is not None else None
        except (OSError, AttributeError, ValueError):
            sample = None
        if sample is None:
            self._missing += 1
        else:
            self._samples += 1
        old = self.policy.target
        target = self.policy.update(sample, now)
        if target != old:
            self._targets.add(target)
            self.notify(target)

    def _pace(self, module, args, output):
        # GPU 异步执行，先等待这组指令算完，再让出显卡。即使不限速也要继续观察负载。
        self._sync()
        now = monotonic()
        work = now - self._start
        if work < .085:
            return
        self._poll(now)
        # 50% 时每算 0.2 秒让出约 0.2 秒。首次编译可能很慢，不能积累几十秒的等待。
        delay = min(2., work * (100 / self.policy.target - 1)) - (monotonic() - now)
        if delay > 0:
            sleep(delay)
            self._rest += delay
        self._start = monotonic()

    def report(self):
        return dict(default_percent=DEFAULT, targets_used=sorted(self._targets),
                    load_samples=self._samples, missing_samples=self._missing,
                    scheduled_rest_seconds=round(self._rest, 2))

    def close(self):
        self._cleanup.close()
