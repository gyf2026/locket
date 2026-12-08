"use strict";

class PCMRecorder extends AudioWorkletProcessor {
  constructor() {
    super();
    this.pcm = new Int16Array(1600);
    this.at = 0;
  }

  process(inputs) {
    const input = inputs[0]?.[0];
    if (!input) return true;
    for (const sample of input) {
      const clipped = Math.max(-1, Math.min(sample, 1));
      this.pcm[this.at++] = Math.round(clipped * (clipped < 0 ? 32768 : 32767));
      if (this.at === this.pcm.length) {
        this.port.postMessage(this.pcm.buffer, [this.pcm.buffer]);
        this.pcm = new Int16Array(1600);
        this.at = 0;
      }
    }
    return true;
  }
}

registerProcessor("locket-pcm", PCMRecorder);
