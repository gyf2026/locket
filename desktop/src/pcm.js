"use strict";

class PCMRecorder extends AudioWorkletProcessor {
  constructor() {
    super();
    this.pcm = new Int16Array(1600);
    this.at = 0;
    this.flushing = false;
    this.port.onmessage = ({ data }) => {
      if (data !== "flush") return;
      this.flushing = true;
      if (this.at) {
        const last = this.pcm.slice(0, this.at);
        this.port.postMessage(last.buffer, [last.buffer]);
        this.at = 0;
      }
      this.port.postMessage({ type: "flushed" });
    };
  }

  process(inputs) {
    const input = inputs[0]?.[0];
    if (!input || this.flushing) return true;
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
