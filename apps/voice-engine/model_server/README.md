# Self-hosted models

Sarvam stays the default until these models are tested on your GPU. Each model is switched by its own variable, so you can change one at a time or roll back.

| Role | Model | Licence | Languages | Served by |
| --- | --- | --- | --- | --- |
| STT | Faster-Whisper large-v3-turbo | MIT | en, hi, te | `server.py` |
| TTS | Indic Parler-TTS (gated download) | Apache-2.0 | en, hi, te | `server.py` |
| TTS, premium en/hi | Kokoro 82M | Apache-2.0 | en, hi (no Telugu) | `server.py` |
| LLM | Qwen2.5-7B-Instruct(-AWQ) | Apache-2.0 | Hindi and Telugu are **not** in Qwen's listed languages | vLLM |

## GPU and RAM (estimates, not measured with all models loaded)

| Setup | GPU | System RAM | Disk |
| --- | --- | --- | --- |
| Minimum for all four | one 16 GB (tight) | 32 GB | 40 GB |
| Recommended | one 24 GB (L4, A5000, 3090, 4090) | 32-64 GB | 60 GB |

A 6 GB card cannot hold the full set. vLLM needs Linux (or WSL2).

## Setup (Linux GPU host, Python 3.12)

```bash
# 1. Speech models
python3.12 -m venv ~/models-env && . ~/models-env/bin/activate
pip install -r requirements.txt
sudo apt-get install -y espeak-ng
export HF_TOKEN=...   # accept the terms of ai4bharat/indic-parler-tts on Hugging Face first
uvicorn server:app --host 127.0.0.1 --port 8100

# 2. LLM, in its own environment
python3.12 -m venv ~/vllm-env && . ~/vllm-env/bin/activate
pip install vllm
vllm serve Qwen/Qwen2.5-7B-Instruct-AWQ --host 127.0.0.1 --port 8200 \
  --max-model-len 8192 --gpu-memory-utilization 0.45
```

Start the LLM first, then the speech server. `--gpu-memory-utilization` is the share of the card vLLM reserves; 0.45 suits 24 GB.

Neither server has authentication. Keep both on loopback or a private network.

## Voice engine settings

```
STT_PROVIDER=faster_whisper
TTS_PROVIDER=selfhosted
LLM_PROVIDER=vllm
LLM_MODEL=Qwen/Qwen2.5-7B-Instruct-AWQ
STT_ENDPOINT=http://127.0.0.1:8100
TTS_ENDPOINT=http://127.0.0.1:8100
LLM_BASE_URL=http://127.0.0.1:8200/v1
```

Remove `SARVAM_API_KEY` and `ELEVENLABS_API_KEY` from the engine once all three are switched; otherwise startup warm-up, the health probe and approved-phrase recording still call them.

## Backend settings (message writer, prompt generator, WhatsApp bot)

```
SELF_HOSTED_LLM_URL=http://127.0.0.1:8200/v1
SELF_HOSTED_LLM_MODEL=Qwen/Qwen2.5-7B-Instruct-AWQ
```

## Model server settings

See the header of `server.py`. Model paths: `STT_MODEL_PATH`, `PARLER_MODEL_PATH`, `KOKORO_MODEL_PATH`; the LLM path is the argument to `vllm serve`.

## Behaviour that differs from the paid services

- Per-agent Sarvam speakers, cloned voices, ElevenLabs voice ids, pace and loudness settings are ignored. There is one voice per language.
- Whisper transcribes after the caller stops, not while they speak.
- Parler returns audio one clause at a time, not word by word.
- The dashboard's voice previews, instruction transcription and voice library still use Sarvam and ElevenLabs.
