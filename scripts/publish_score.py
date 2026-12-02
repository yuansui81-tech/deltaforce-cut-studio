"""Original, beat-synchronised underscore for a reviewed Delta Force edit."""
import math

import numpy as np


TAU = 2 * math.pi


def _beat_grid(shots, duration, fps):
    # Keep one musical clock across cuts. Stretch individual phrases just enough
    # to put each reviewed action on a beat without changing video or game audio.
    active = any(s["music_cue"] in ("push", "neutral") for s in shots)
    beat = 60 / (132 if active else 104)
    positions, times = [0], [0.0]
    for shot in shots:
        event = shot["hit_frame"] / fps
        gap = event - times[-1]
        if gap >= .72 * beat:
            positions.append(positions[-1] + max(1, round(gap / beat)))
            times.append(event)
    remaining = max(beat, duration - times[-1])
    positions.append(positions[-1] + max(1, round(remaining / beat)))
    times.append(times[-1] + remaining)
    return np.interp(np.arange(positions[-1] * 4 + 1) / 4, positions, times)


def _tone(midi, duration, voice, rate):
    """Voices share a tuning but have distinct attacks, spectra and stereo widths."""
    t = np.arange(max(1, round(rate * duration))) / rate
    hz = 440 * 2 ** ((midi - 69) / 12)
    attack, release = {"bass": (.009, .06), "string": (.010, .065),
                       "bow": (.095, .22), "horn": (.102, .22)}[voice]
    env = np.minimum(1, t / attack) * np.minimum(1, (len(t) / rate - t) / release)
    phase = TAU * hz * t
    if voice == "bass":
        body = np.sin(phase) + .48 * np.exp(-4*t)*np.sin(phase*2) + .24*np.sin(3*phase)*np.exp(-7*t)
        body = np.tanh(body * 1.3) * (.65 + .35 * np.exp(-3*t)) * env
        return np.column_stack((body, body))
    if voice == "string":
        # Muted spiccato. Upper harmonics fall away before the body of the note.
        body = np.sin(phase) + .49*np.sin(phase*2.001)*np.exp(-13*t)
        body += .44*np.sin(phase*3.003)*np.exp(-10*t) + .23*np.sin(phase*5.002)*np.exp(-19*t)
        other = .8 * body + .2 * np.sin(phase * 1.004)
        volume = env * np.exp(-t * 6.4)
        return np.column_stack((body * volume, other * volume))
    vibrato = .14 * (1 - np.exp(-t*3)) * np.sin(TAU*4.9*t)
    channels = []
    for detune in (.9988, 1.0012):
        phi = phase*detune + vibrato
        if voice == "bow":
            wave = np.sin(phi) + .54*np.sin(2*phi) + .29*np.sin(3*phi + .15)
            wave += .18*np.sin(4*phi) + .12*np.sin(5*phi) + .07*np.sin(7*phi)
        else:
            brightness = .35 + .65 * np.minimum(1, t / .23)
            wave = .66*np.sin(phi) + brightness*(.62*np.sin(2*phi)+.44*np.sin(3*phi)+.16*np.sin(5*phi))
        channels.append(env * wave)
    return np.column_stack(channels)


def _kit(rate):
    rng = np.random.default_rng(7821)

    def noise(t, low, high):
        f = np.fft.rfftfreq(len(t), 1 / rate)
        response = (1 - np.exp(-(f / low) ** 2)) * np.exp(-(f / high) ** 2)
        a = np.fft.irfft(np.fft.rfft(rng.standard_normal(len(t))) * response, n=len(t))
        return a / max(1e-6, np.sqrt(np.mean(a ** 2)))

    def stereo(a, pan):
        return np.column_stack((a*math.sqrt(1-pan), a*math.sqrt(1+pan)))

    t = np.arange(round(.36*rate)) / rate
    kick = np.sin(TAU*(51*t + 1.85*(1-np.exp(-t*35)))) * np.exp(-t*13)
    kick += .14*np.sin(TAU*103*t)*np.exp(-t*30)
    kick *= np.minimum(1,t/.003)
    t = np.arange(round(.25*rate)) / rate
    shell = np.sin(TAU*(168*t+.43*(1-np.exp(-34*t))))*np.exp(-21*t)
    wires = noise(t, 430, 3500) * np.exp(-24*t)
    snare = (.44*shell+.29*wires) * np.minimum(1,t/.006)
    t = np.arange(round(.13*rate)) / rate
    hat = noise(t, 3300, 7800)*np.exp(-52*t)*np.minimum(1,t/.003)
    t = np.arange(round(.26*rate)) / rate
    open_hat = noise(t, 2700, 6200)*np.exp(-17*t)*np.minimum(1,t/.009)
    return (stereo(kick, 0), stereo(snare, -.14), stereo(hat, .27), stereo(open_hat, -.29))


def render_score(count, shots, fps, rate):
    duration = count / rate
    ticks = _beat_grid(shots, duration, fps)
    result = np.zeros((count, 2), dtype=np.float32)
    # An independent, sparse room return preserves transient definition.
    room = np.zeros_like(result)
    boundaries = np.array([s["end_frame"] / fps for s in shots])
    hits = np.array([s["hit_frame"] / fps for s in shots])
    kick, snare, hat, open_hat = _kit(rate)
    # D minor, Bb(add9), Gm9 and A(sus4). The final phrase comes home to D.
    chords = [(38, (50, 57, 65)), (34, (53, 58, 65)), (31, (50, 57, 62)), (33, (52, 57, 62))]
    motifs = [(65, 64, 62), (69, 65, 62), (67, 65, 62), (64, 67, 69)]

    def play(at, samples, level, send=0):
        a = max(0, round(at * rate))
        n = min(len(samples), count-a)
        if n > 0:
            result[a:a+n] += samples[:n] * level
            if send:
                room[a:a+n] += samples[:n] * (level*send)

    for tick, at in enumerate(ticks[:-1]):
        if at >= duration:
            break
        bar, step = divmod(tick, 16)
        index = min(len(shots)-1, int(np.searchsorted(boundaries, at, side="right")))
        cue = shots[index]["music_cue"]
        hit = hits[index]
        quarter = 4*(ticks[tick+1]-at)
        phrase = bar % 4
        chord = 0 if duration-at < 2.6 else bar // 2 % 4
        root, notes = chords[chord]
        # A combat run ending in a resolution keeps building up to the last
        # confirmed action; the wider harmony only takes over after that payoff.
        final_build = (index == len(shots)-1 and index > 0 and cue == "resolve"
                       and shots[index-1]["music_cue"] == "push" and at < hit)
        intense = cue == "push" or final_build
        quiet = cue in ("suspense", "punchline")
        opening = at < min(1.2, duration*.08)
        ending = duration-at < min(1.1, duration*.12)
        space = -.20 < at-hit < .17
        if step == 0:
            # A bow and its upper fifth carry the harmony even while the kit drops out.
            length = min(quarter*4.15, duration-at)
            for voice, note in enumerate((notes[0], notes[1])):
                play(at, _tone(note, length, "bow", rate), (.071, .042)[voice], .19)
        if step in (0, 6, 10, 14):
            if step == 0 or not (quiet or opening or ending):
                pitch = root+12 if step == 14 else root
                play(at, _tone(pitch, quarter*(1.52 if step==0 else .65), "bass", rate),
                     (.12 if quiet else .24) * (.63 if space else 1))
        if not (quiet or ending):
            if step in ((0, 6, 10) if phrase % 2==0 else (0, 7, 10, 14)) and not space:
                play(at, kick, (.35 if intense else .24) * (.75 if step else 1))
            if not opening and step in ((4, 12, 15) if intense and phrase%2 else (4, 12)) and not space:
                play(at+.008, snare, (.22 if step!=15 else .075) * (1 if intense else .68), .16)
            if not opening and (step%2==0 or (intense and step in (7,15))):
                level = .025 if step % 4 == 0 else (.042 if step%2==0 else .018)
                play(at+(.009 if step%4 else 0), open_hat if step==14 else hat, level*(.44 if space else 1), .10)
        stabs = (0, 3, 6, 8, 11, 14) if intense else (0, 6, 12)
        if not (quiet or ending) and step in stabs:
            note = notes[(stabs.index(step) + phrase//2) % len(notes)]
            play(at, _tone(note, quarter*.56, "string", rate), (.18 if intense else .12)*(.46 if space else 1), .26)
        if (cue == "resolve" and not final_build) or (not quiet and not opening and bar % 2==1):
            if step in (0, 7, 12):
                note = motifs[chord][(0,7,12).index(step)]
                play(at, _tone(note, min(quarter*1.65, duration-at), "horn", rate),
                     (.122 if cue == "resolve" else .088) * (.40 if space else 1), .30)

    for shot, hit in zip(shots, hits):
        cue = shot["music_cue"]
        if cue == "push":
            # The beat at impact belongs to the game; a bowed pickup and low
            # octave answer make the musical landing legible without another hit sound.
            available = min(.42, hit - shot["start_frame"]/fps)
            if available > .06:
                pickup = _tone(57, available, "bow", rate)
                ramp = np.linspace(0, 1, len(pickup))**2
                play(hit-available, pickup*ramp[:, None], .135, .18)
            play(hit+.115, _tone(38, .38, "bass", rate), .22)
        elif cue == "punchline":
            start = hit+.20
            if start < shot["end_frame"]/fps:
                play(start, _tone(74,.18,"string",rate), .19, .21)
        elif cue == "resolve":
            tail = min(1.2, shot["end_frame"]/fps-hit-.18)
            if tail > .12:
                play(hit+.18, _tone(50, tail, "bow", rate), .16, .33)
                play(hit+.18, _tone(57, tail, "horn", rate), .09, .31)
    for delay, gain in ((.049,.35), (.096,.24), (.169,.14), (.247,.08)):
        n = round(delay * rate)
        if 0 < n < count:
            result[n:] += room[:-n, ::-1] * gain
    # A cold opening leaves room for the first movement in the raw recording.
    if duration > 6 and shots[0]["hit_frame"]/fps > .95:
        n = min(count, round(.72*rate))
        result[:n] *= np.interp(np.arange(n)/rate, [0,.28,.72], [.12,.18,1]).astype(np.float32)[:, None]
    # Tape-style saturation catches kit transients before the game mix.
    return (np.tanh(result * 1.25) / 1.25).astype(np.float32)
