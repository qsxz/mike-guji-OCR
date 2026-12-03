"""Short, local PCM effects for screenshot OCR; no network or media dependencies."""
from array import array
import io
import math
import os
from pathlib import Path
import sys
import wave

EFFECTS = ('ding', 'chime', 'shutter')


def validate_options(effect, volume):
    if effect not in EFFECTS:
        raise ValueError('请选择有效音效')
    if isinstance(volume, bool) or str(volume) not in [str(n) for n in range(101)]:
        raise ValueError('音量须为0至100的整数')
    return effect, int(volume)


def sound_data(effect, volume):
    effect, volume = validate_options(effect, volume)
    rate, duration = 22050, {'ding': .24, 'chime': .42, 'shutter': .16}[effect]
    samples = array('h')
    for n in range(round(rate * duration)):
        t = n / rate
        envelope = min(1, t / .008) * max(0, 1 - t / duration) ** 2
        if effect == 'ding':
            value = math.sin(2 * math.pi * 1046.5 * t)
        elif effect == 'chime':
            frequency = 659.25 if t < .18 else 880
            value = math.sin(2 * math.pi * frequency * t)
        else:
            value = (math.sin(2 * math.pi * 1900 * t) + math.sin(2 * math.pi * 3271 * t)) / 2
            envelope *= math.exp(-t * 18)
        samples.append(round(18000 * volume / 100 * envelope * value))
    if sys.byteorder != 'little':
        samples.byteswap()
    stream = io.BytesIO()
    with wave.open(stream, 'wb') as wav:
        wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(rate)
        wav.writeframes(samples.tobytes())
    return stream.getvalue()


def play(effect, volume):
    effect, volume = validate_options(effect, volume)
    if volume == 0:
        return False
    import winsound
    folder = Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'MikeOCR' / 'sounds'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f'{effect}-{volume}.wav'
    if not path.is_file():
        data = sound_data(effect, volume)
        try:
            with path.open('xb') as stream:
                stream.write(data)
        except FileExistsError:
            pass
    winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
    return True
