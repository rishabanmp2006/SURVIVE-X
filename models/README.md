# SURVIVE-X — Offline Language Model (LLM) Integration

SURVIVE-X provides offline conversational AI assistance for emergency wilderness triage, equipment troubleshooting, water purification instructions, and survival decision-making. No internet or cloud connectivity is required.

---

## 1. Model Specifications

- **Model Family**: Qwen 2.5 Instruct
- **Parameter Count**: 0.5 Billion (500M) parameters
- **Format**: GGUF (`qwen2.5-0.5b-instruct-q4_k_m.gguf`)
- **Quantization**: `Q4_K_M` (4-bit medium quantization, optimal quality/speed balance)
- **File Size**: ~397 MB
- **Context Length**: 512 to 2,048 tokens (512 tokens recommended for 2GB RAM budget)
- **Execution Engine**: `llama.cpp` / `llama-server` compiled for ARM64 NEON

---

## 2. Hardware Memory Budget on Arduino UNO Q (2GB)

The Arduino UNO Q base edition features 2GB LPDDR4 RAM shared between the Linux operating system, GPU buffers, and user processes:

| Component | Resident Memory (RSS) | Description |
|:---|:---:|:---|
| **Linux OS & System Services** | ~280 MB | Debian 13 minimal kernel + systemd |
| **Arduino Router Bridge (RPMSG)**| ~70 MB | Inter-core IPC daemon |
| **Qwen 2.5 0.5B GGUF (Q4_K_M)** | **~450 MB** | llama-server with 512 context, 4 threads |
| **SQLite Spatial Engines** | ~60 MB | `places.db` + GeoNames mmap cache |
| **SURVIVE-X Host UI / Pygame** | ~65 MB | Graphical display pipeline |
| **Available Free Headroom** | **~1,075 MB** | Dynamic disk cache & safety margin |
| **Total System RAM** | **2,048 MB** | Full 2GB physical budget |

Even during active inference, system memory utilization remains under 50%, completely avoiding Linux OOM killer activation.

---

## 3. Downloading the Model

Due to file size constraints, weights are not committed to Git. Download the verified GGUF weights to the `models/` directory:

### Option A: Using `curl`
```bash
mkdir -p models
curl -L -o models/qwen2.5-0.5b-instruct-q4_k_m.gguf \
  https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/qwen2.5-0.5b-instruct-q4_k_m.gguf
```

### Option B: Using `huggingface-cli`
```bash
pip install huggingface_hub
huggingface-cli download Qwen/Qwen2.5-0.5B-Instruct-GGUF \
  qwen2.5-0.5b-instruct-q4_k_m.gguf \
  --local-dir models/ \
  --local-dir-use-symlinks False
```

### Checksum Verification
Verify the SHA-256 integrity of the downloaded file:
```bash
# Target SHA-256 for qwen2.5-0.5b-instruct-q4_k_m.gguf:
# 60c0f993d7cb5f98bb4b8304910cf9e735da3c604be17ba60ca69bfa3d88bdfd
shasum -a 256 models/qwen2.5-0.5b-instruct-q4_k_m.gguf
```

---

## 4. Running the Local AI Worker

In production deployment, the background worker is started by `ai_worker.py`:

```bash
# Run standalone llama-server for testing:
llama-server \
  -m models/qwen2.5-0.5b-instruct-q4_k_m.gguf \
  -c 512 \
  -t 4 \
  --port 8080 \
  --host 127.0.0.1
```

### Safety & Timeout Fallback
If the LLM fails to respond within 10 seconds, or if memory allocation fails:
- The request gracefully times out.
- SURVIVE-X displays deterministic emergency triage protocols directly from the local expert knowledge base.
- System navigation and sensor telemetry remain completely unaffected.
