"""Share one lazy synthesizer across explicitly opted-in outputs."""
from io import BytesIO
import base64
import threading
import wave
import numpy as np

from .lifecycle import LazyResource, ResourceUnavailable


class Narration:
    def __init__(self, factory, terminals):
        self._lock = threading.RLock()
        self._synthesis = threading.Lock()
        self._resource = LazyResource()
        self._factory = None
        self._grants = {}
        self.terminals = frozenset()
        self.configure(factory, terminals)

    def configure(self, factory, terminals):
        with self._lock:
            selected = frozenset(terminals)
            # Retain a grant only while the same terminal remains continuously enabled.
            self._grants = {key: self._grants.get(key, object()) for key in selected}
            if factory is not self._factory or bool(selected) != bool(self.terminals):
                self._resource.configure(factory, enabled=bool(selected))
                self._factory = factory
            self.terminals = selected

    def release(self):
        self._resource.release()

    @property
    def loaded(self):
        return self._resource.loaded

    def synthesize(self, terminal, text):
        with self._synthesis:
            return self._render(terminal, text)

    def _render(self, terminal, text):
        with self._lock:
            if terminal not in self.terminals:
                raise ValueError("该终端未启用语音讲述")
            grant = self._grants[terminal]
            gen = self._resource.generation
        try:
            with self._resource.use() as engine:
                samples, rate = engine.synthesize(text)
        except ResourceUnavailable as exc:
            raise ValueError("播报设置已变化") from exc
        with self._lock:
            if self._resource.generation != gen or self._grants.get(terminal) is not grant:
                raise ValueError("播报设置已变化")
        return samples, rate

    def desktop(self, text):
        if not isinstance(text, str) or not text.strip() or len(text) > 500:
            raise ValueError("请输入 1 至 500 字")
        samples, rate = self.synthesize("desktop", text)
        data = BytesIO()
        with wave.open(data, "wb") as out:
            out.setparams((1, 2, rate, 0, "NONE", ""))
            out.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
        return {"wav": base64.b64encode(data.getvalue()).decode("ascii")}
