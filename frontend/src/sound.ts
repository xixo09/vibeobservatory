/** Alert chimes, synthesised in the browser (no audio files). */
export type Chime = 'done' | 'needs'
export const SOUND_IDS = ['done', 'needs', 'bell', 'drop', 'marimba', 'doubleBeep', 'arpeggio', 'softPulse'] as const
export type SoundId = typeof SOUND_IDS[number]
type Note = [frequency: number, at: number]
type Sound = { notes: Note[]; wave: OscillatorType; duration: number; volume: number; endFrequency?: number }

/** [frequency in Hz, start in s]: done falls softly, needs rises and repeats. */
const SOUNDS: Record<SoundId, Sound> = {
  done: { notes: [[784, 0], [523, 0.16]], wave: 'triangle', duration: 0.4, volume: 0.25 },
  needs: { notes: [[659, 0], [988, 0.12], [659, 0.36], [988, 0.48]], wave: 'triangle', duration: 0.4, volume: 0.25 },
  bell: { notes: [[1047, 0], [2094, 0.015]], wave: 'sine', duration: 1.1, volume: 0.19 },
  drop: { notes: [[1500, 0]], wave: 'sine', duration: 0.34, volume: 0.32, endFrequency: 300 },
  marimba: { notes: [[392, 0], [523, 0.19], [659, 0.38]], wave: 'sine', duration: 0.22, volume: 0.38 },
  doubleBeep: { notes: [[880, 0], [880, 0.26]], wave: 'sine', duration: 0.14, volume: 0.3 },
  arpeggio: { notes: [[523, 0], [659, 0.13], [784, 0.26], [1047, 0.39]], wave: 'triangle', duration: 0.28, volume: 0.25 },
  softPulse: { notes: [[262, 0], [262, 0.42]], wave: 'triangle', duration: 0.32, volume: 0.35 },
}

const choices: Partial<Record<Chime, SoundId>> = {}
export function getChimeSound(kind: Chime): SoundId {
  if (choices[kind]) return choices[kind]
  try {
    const saved = localStorage.getItem(`observatory.chime.${kind}`)
    if (SOUND_IDS.includes(saved as SoundId)) return choices[kind] = saved as SoundId
  } catch { /* storage blocked */ }
  return kind
}

export function setChimeSound(kind: Chime, sound: SoundId) {
  choices[kind] = sound
  try { localStorage.setItem(`observatory.chime.${kind}`, sound) } catch { /* keep the choice for this page */ }
}

let ctx: AudioContext | null = null
let playback = 0
const voices = new Set<{ osc: OscillatorNode; gain: GainNode }>()

function audio(): AudioContext | null {
  try { ctx ??= new AudioContext() } catch { /* not supported */ }
  return ctx
}

/** Browsers keep audio locked until the page is clicked or typed in: call it from those events. */
export function unlockAudio() {
  const a = audio()
  if (a?.state === 'suspended') void a.resume().catch(() => { /* still locked */ })
}

export async function playChime(kind: Chime) {
  return playSound(getChimeSound(kind))
}

export async function playSound(id: SoundId) {
  const request = ++playback
  const a = audio()
  if (!a) return
  for (const voice of voices) {
    voice.gain.gain.cancelScheduledValues(a.currentTime)
    voice.gain.gain.setTargetAtTime(0.0001, a.currentTime, 0.003)
    voice.osc.stop(a.currentTime + 0.015)
  }
  voices.clear()
  if (a.state !== 'running') {
    // A locked context resolves resume() only after a later click: skip instead of playing a stale alert then.
    await Promise.race([a.resume().catch(() => { /* locked */ }), new Promise((r) => setTimeout(r, 500))])
    if ((a.state as AudioContextState) !== 'running') return
  }
  if (request !== playback) return
  const sound = SOUNDS[id]
  for (const [freq, at] of sound.notes) {
    const start = a.currentTime + 0.02 + at
    const osc = a.createOscillator()
    const gain = a.createGain()
    osc.type = sound.wave
    osc.frequency.value = freq
    if (sound.endFrequency) osc.frequency.exponentialRampToValueAtTime(sound.endFrequency, start + sound.duration)
    gain.gain.setValueAtTime(0.0001, start)
    gain.gain.exponentialRampToValueAtTime(sound.volume, start + 0.015)
    gain.gain.exponentialRampToValueAtTime(0.0001, start + sound.duration)
    osc.connect(gain).connect(a.destination)
    osc.start(start)
    const voice = { osc, gain }
    voices.add(voice)
    osc.onended = () => { voices.delete(voice); osc.disconnect(); gain.disconnect() }
    osc.stop(start + sound.duration + 0.02)
  }
}
