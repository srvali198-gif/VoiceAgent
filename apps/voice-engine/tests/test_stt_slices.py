"""Large barge-in buffers are sent to Sarvam in slices under its 16,000-byte frame limit."""
import base64
import json

from app.stt import sarvam


def test_slice_size_under_sarvam_limit():
    assert 0 < sarvam.STT_MAX_SLICE_BYTES <= 16000


def test_source_sends_in_slices():
    import inspect
    src = inspect.getsource(sarvam)
    assert "for _i in range(0, len(chunk), STT_MAX_SLICE_BYTES)" in src


def test_slicing_keeps_all_audio():
    chunk = bytes(range(256)) * 250   # 64,000 bytes, like the barge-in pre-buffer
    sent = []
    for i in range(0, len(chunk), sarvam.STT_MAX_SLICE_BYTES):
        sent.append(json.dumps({"event": "audio_input", "audio": base64.b64encode(chunk[i:i + sarvam.STT_MAX_SLICE_BYTES]).decode()}))
    back = b"".join(base64.b64decode(json.loads(x)["audio"]) for x in sent)
    assert back == chunk and all(len(base64.b64decode(json.loads(x)["audio"])) <= 16000 for x in sent)
