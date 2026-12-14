export class LocalWavRecorder {
  private stream: MediaStream | null = null;
  private audioCtx: AudioContext | null = null;
  private source: MediaStreamAudioSourceNode | null = null;
  private processor: ScriptProcessorNode | null = null;
  private silentGain: GainNode | null = null;
  private chunks: Float32Array[] = [];
  private totalSamples = 0;
  private lastExportedSamples = 0;
  private sampleRate = 16000;
  private peakRms = 0;

  async start(): Promise<void> {
    if (!navigator.mediaDevices?.getUserMedia) {
      throw new Error('Tu navegador no soporta captura de microfono.');
    }
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    });
    const Ctx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    this.audioCtx = new Ctx();
    if (this.audioCtx.state === 'suspended') {
      await this.audioCtx.resume();
    }
    this.sampleRate = this.audioCtx.sampleRate || 48000;
    this.chunks = [];
    this.totalSamples = 0;
    this.lastExportedSamples = 0;
    this.peakRms = 0;

    this.source = this.audioCtx.createMediaStreamSource(this.stream);
    this.processor = this.audioCtx.createScriptProcessor(4096, 1, 1);
    this.silentGain = this.audioCtx.createGain();
    this.silentGain.gain.value = 0;

    this.processor.onaudioprocess = (ev) => {
      const input = ev.inputBuffer.getChannelData(0);
      const copy = new Float32Array(input.length);
      copy.set(input);
      this.chunks.push(copy);
      this.totalSamples += copy.length;

      let sumSq = 0;
      for (let i = 0; i < copy.length; i += 4) {
        sumSq += copy[i] * copy[i];
      }
      const rms = Math.sqrt(sumSq / Math.max(1, Math.floor(copy.length / 4)));
      if (rms > this.peakRms) this.peakRms = rms;
    };

    this.source.connect(this.processor);
    this.processor.connect(this.silentGain);
    this.silentGain.connect(this.audioCtx.destination);
  }

  getDurationSec(): number {
    return this.sampleRate > 0 ? this.totalSamples / this.sampleRate : 0;
  }

  hasNewAudio(): boolean {
    return this.totalSamples > this.lastExportedSamples;
  }

  hasSpeechActivity(): boolean {
    return this.peakRms > 0.004;
  }

  exportWav(): Blob | null {
    if (this.totalSamples === 0) return null;
    this.lastExportedSamples = this.totalSamples;

    const merged = new Float32Array(this.totalSamples);
    let offset = 0;
    for (const chunk of this.chunks) {
      merged.set(chunk, offset);
      offset += chunk.length;
    }

    const resampled = resampleTo16k(merged, this.sampleRate);
    return encodeWav16kMono(resampled);
  }

  async stop(): Promise<{ wav: Blob | null; durationSec: number; hasSpeech: boolean }> {
    const durationSec = this.getDurationSec();
    const hasSpeech = this.hasSpeechActivity();
    const wav = durationSec >= 0.25 && hasSpeech ? this.exportWav() : null;

    try {
      this.processor?.disconnect();
      this.source?.disconnect();
      this.silentGain?.disconnect();
      this.stream?.getTracks().forEach((t) => t.stop());
      if (this.audioCtx && this.audioCtx.state !== 'closed') {
        await this.audioCtx.close();
      }
    } finally {
      this.processor = null;
      this.source = null;
      this.silentGain = null;
      this.stream = null;
      this.audioCtx = null;
    }
    return { wav, durationSec, hasSpeech };
  }
}

function resampleTo16k(samples: Float32Array, srcRate: number): Float32Array {
  const dstRate = 16000;
  if (srcRate === dstRate) return samples;
  const ratio = srcRate / dstRate;
  const outLen = Math.max(1, Math.floor(samples.length / ratio));
  const out = new Float32Array(outLen);
  if (ratio > 1) {
    // Promedio por ventana para evitar aliasing al bajar de 48/44.1 kHz a 16 kHz
    for (let i = 0; i < outLen; i += 1) {
      const start = Math.floor(i * ratio);
      const end = Math.min(samples.length, Math.max(start + 1, Math.floor((i + 1) * ratio)));
      let sum = 0;
      for (let j = start; j < end; j += 1) {
        sum += samples[j];
      }
      out[i] = sum / (end - start);
    }
    return out;
  }
  for (let i = 0; i < outLen; i += 1) {
    const pos = i * ratio;
    const idx = Math.floor(pos);
    const frac = pos - idx;
    const s0 = samples[idx] ?? 0;
    const s1 = samples[Math.min(idx + 1, samples.length - 1)] ?? s0;
    out[i] = s0 + (s1 - s0) * frac;
  }
  return out;
}

function encodeWav16kMono(samples: Float32Array): Blob {
  const sampleRate = 16000;
  const dataBytes = samples.length * 2;
  const buffer = new ArrayBuffer(44 + dataBytes);
  const view = new DataView(buffer);

  writeAscii(view, 0, 'RIFF');
  view.setUint32(4, 36 + dataBytes, true);
  writeAscii(view, 8, 'WAVE');
  writeAscii(view, 12, 'fmt ');
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeAscii(view, 36, 'data');
  view.setUint32(40, dataBytes, true);

  let offset = 44;
  for (let i = 0; i < samples.length; i += 1) {
    const clamped = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(offset, clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff, true);
    offset += 2;
  }
  return new Blob([buffer], { type: 'audio/wav' });
}

function writeAscii(view: DataView, offset: number, text: string) {
  for (let i = 0; i < text.length; i += 1) {
    view.setUint8(offset + i, text.charCodeAt(i));
  }
}
