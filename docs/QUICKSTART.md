# Quick start

This guide gets the local-first Core tier running. Nothing here sends your data
over the network.

## Requirements

- **Python 3.14+**
- A local LLM runtime — [Ollama](https://ollama.com) is the default.
- ~Several GB of disk for models and local data.

## 1. Get the code

```bash
git clone https://github.com/antaresdk/koan.git
cd koan
```

## 2. Create a virtual environment

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
# Linux / macOS:
source .venv/bin/activate
```

## 3. Install dependencies

```bash
pip install -r requirements.txt
```

## 4. Pull a local model

Install Ollama, then pull a model. The recommended default is `qwen3.5:9b` —
it doubles as the vision model, so a single pull covers both chat and
screen/image understanding:

```bash
ollama pull qwen3.5:9b
```

You can use other models; see the model-compatibility notes in the code for
which features (tools, vision, "thinking") each profile supports.

## 5. Run

```bash
python -m koan gui
```

Open <http://127.0.0.1:3000> in your browser.

## Where your data goes

Everything Koan writes lives in a local `data/` directory you control — SQLite +
JSON you can open yourself. See [DATA.md](DATA.md).

## Next steps

- [ARCHITECTURE.md](ARCHITECTURE.md) — how it works
- [TIERS.md](TIERS.md) — what's included and what's experimental
- [RELAY_AND_SATELLITE.md](RELAY_AND_SATELLITE.md) — optional cross-device use
- [../SECURITY.md](../SECURITY.md) — before enabling experimental capabilities

## Troubleshooting

- **Model not found / connection refused:** make sure Ollama is running
  (`ollama serve`) and the model is pulled.
- **Port 3000 in use:** stop the other process or configure a different port.
- **Python version errors:** confirm `python --version` is 3.14 or newer inside
  your activated virtual environment.
