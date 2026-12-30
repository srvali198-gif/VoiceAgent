"""An agent's own background sound (custom_settings.ambience) plays during speech and in every pause."""
import os
from types import SimpleNamespace

import numpy as np

from app.audio.ambience import AmbienceMixer, AmbienceController
from app.audio.frames import AudioFrame
from app.pipeline.engine import SpeechToSpeechEngine

ASSETS = os.path.join(os.path.dirname(__file__), "..", "..", "assets", "ambience")


def _session(amb):
    return SimpleNamespace(speech_config={"custom_settings": {"ambience": amb}} if amb is not None else {})


def test_agent_setting_turns_background_on_with_its_level():
    assert SpeechToSpeechEngine._agent_ambience(_session({"enabled": True, "profile": "cafe", "level_db": -16}),
                                               False, "fan", -40.0) == (True, "cafe", -16.0)


def test_no_agent_setting_keeps_platform_default():
    assert SpeechToSpeechEngine._agent_ambience(_session(None), False, "fan", -40.0) == (False, "fan", -40.0)


def test_bad_profile_name_and_extreme_level_are_refused():
    en, prof, lvl = SpeechToSpeechEngine._agent_ambience(
        _session({"enabled": True, "profile": "../etc/passwd", "level_db": 5}), False, "fan", -40.0)
    assert en is True and prof == "fan" and lvl == -6.0


def test_cafe_plays_in_pauses_and_under_speech():
    AmbienceMixer.reset_cache()
    mixer = AmbienceMixer(enabled=True, ambience_type="cafe", level_db=-16.0, ambience_dir=os.path.abspath(ASSETS))
    assert mixer.is_enabled
    ctl = AmbienceController(mixer)
    ctl.start()
    pause = ctl.generate_comfort_frame()
    assert np.abs(np.frombuffer(pause.data, np.int16)).max() > 0  # pause is not silent
    speech = AudioFrame(data=(np.ones(320, np.int16) * 3000).tobytes(), sample_rate=16000, channels=1, sample_width=2)
    out = ctl.process_speech_frame(speech)
    assert not np.array_equal(np.frombuffer(out.data, np.int16), np.frombuffer(speech.data, np.int16))
    AmbienceMixer.reset_cache()
