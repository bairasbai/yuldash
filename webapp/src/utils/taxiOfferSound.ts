type AudioWindow = Window & {
  AudioContext?: typeof AudioContext;
  webkitAudioContext?: typeof AudioContext;
};

/** One audio graph per driver screen; never queue a tone in a suspended graph. */
export class TaxiOfferSound {
  private context: AudioContext | null = null;
  private resuming: AudioContext | null = null;

  private getContext(): AudioContext | null {
    if (this.context && this.context.state !== "closed") return this.context;
    const audioWindow = window as AudioWindow;
    const Context = audioWindow.AudioContext ?? audioWindow.webkitAudioContext;
    this.context = Context ? new Context() : null;
    return this.context;
  }

  /** Invoke synchronously in a trusted user gesture, before any network await. */
  unlock() {
    try {
      const context = this.getContext();
      if (!context || context.state === "running" || this.resuming === context) return;
      this.resuming = context;
      void context.resume().catch(() => {}).finally(() => {
        if (this.resuming === context) this.resuming = null;
      });
    } catch {
      this.resuming = null;
    }
  }

  ring() {
    try {
      const context = this.getContext();
      if (context?.state === "running") {
        const oscillator = context.createOscillator();
        const gain = context.createGain();
        const start = context.currentTime;
        oscillator.connect(gain);
        gain.connect(context.destination);
        oscillator.type = "sine";
        oscillator.frequency.value = 880;
        gain.gain.setValueAtTime(0.001, start);
        gain.gain.exponentialRampToValueAtTime(0.25, start + 0.05);
        gain.gain.exponentialRampToValueAtTime(0.001, start + 0.6);
        oscillator.onended = () => {
          oscillator.disconnect();
          gain.disconnect();
        };
        oscillator.start(start);
        oscillator.stop(start + 0.65);
      }
    } catch {
      // Audio availability must not affect the offer card.
    }
    try {
      navigator.vibrate?.([200, 100, 200]);
    } catch {
      // Some browsers do not allow vibration.
    }
  }

  close() {
    const context = this.context;
    this.context = null;
    this.resuming = null;
    try {
      if (context && context.state !== "closed") void context.close().catch(() => {});
    } catch {
      // Nothing to release through this screen after closing.
    }
  }
}
