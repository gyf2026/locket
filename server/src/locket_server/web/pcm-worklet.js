// AudioWorklet:把麦克风音频降采样到 16kHz、转成 16bit 整数,每 100 毫秒发一块给主线程。
"use strict";

const TARGET_RATE = 16000;
const CHUNK = 1600; // 100 毫秒

class PcmDownsampler extends AudioWorkletProcessor {
  constructor() {
    super();
    this.ratio = sampleRate / TARGET_RATE;
    this.pos = 0; // 下一个输出样本在输入中的位置(小数)
    this.prev = 0;
    this.out = new Int16Array(CHUNK);
    this.n = 0;
    this.peak = 0;
  }

  process(inputs) {
    const input = inputs[0] && inputs[0][0];
    if (!input) return true;
    // 线性插值重采样;pos 相对当前块开头,负数表示落在上一块的最后一个样本和本块第一个样本之间
    while (this.pos < input.length) {
      const i = Math.floor(this.pos);
      const frac = this.pos - i;
      const a = i < 0 ? this.prev : input[i];
      const b = i + 1 < input.length ? input[i + 1] : input[input.length - 1];
      const v = Math.max(-1, Math.min(1, a + (b - a) * frac));
      this.peak = Math.max(this.peak, Math.abs(v));
      this.out[this.n++] = v < 0 ? v * 0x8000 : v * 0x7fff;
      if (this.n === CHUNK) {
        this.port.postMessage({ pcm: this.out.buffer, peak: this.peak }, [this.out.buffer]);
        this.out = new Int16Array(CHUNK);
        this.n = 0;
        this.peak = 0;
      }
      this.pos += this.ratio;
    }
    this.pos -= input.length;
    this.prev = input[input.length - 1];
    return true;
  }
}

registerProcessor("pcm-downsampler", PcmDownsampler);
