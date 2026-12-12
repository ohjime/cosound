// The page turns capture on only around a test. The AudioContext clock keeps
// running between stops, and all chunks carry their actual sample frame index.
class CalibrationCapture extends AudioWorkletProcessor {
    constructor() {
        super();
        this.capture = false;
        this.buffer = new Float32Array(4096);
        this.used = 0;
        this.port.onmessage = ({data}) => {
            if (data === "start") {
                this.used = 0;
                this.capture = true;
            }
            if (data === "stop") {
                this.capture = false;
                this.flush();
                this.port.postMessage({done: true});
            }
        };
    }

    flush() {
        if (!this.used) return;
        const samples = this.buffer.slice(0, this.used);
        this.port.postMessage({frame: this.frame, samples}, [samples.buffer]);
        this.used = 0;
    }

    process(inputs) {
        const signal = inputs[0]?.[0];
        if (!this.capture || !signal) return true;
        for (let i = 0; i < signal.length; i++) {
            if (!this.used) this.frame = currentFrame + i;
            this.buffer[this.used++] = signal[i];
            if (this.used === this.buffer.length) this.flush();
        }
        return true; // Output remains silent; do not route the microphone to the speakers.
    }
}
registerProcessor("calibration-capture", CalibrationCapture);
