# SURVIVE-X — Offline Language Model (LLM) Integration

SURVIVE-X provides offline conversational AI assistance for emergency wilderness triage, equipment troubleshooting, water purification instructions, and survival decision-making. No internet or cloud connectivity is required.

---

## 1. Model Specifications

- **Model Family**: Qwen3.5 Instruct
- **Parameter Count**: 0.8 Billion (800M) parameters
- **Format**: GGUF (`Qwen3.5-0.8B-Q4_K_M.gguf`)
- **Quantization**: `Q4_K_M` (4-bit medium quantization, optimal quality/speed balance)
- **File Size**: `541,903,360` bytes (516.80 MB)
- **Model Architecture**: `qwen35` hybrid recurrent/linear attention with full attention every 4 layers (25 layers total)
- **Context Length**: 512, 1024, or 2048 tokens. Context 1024 costs only 6.0 MiB of KV cache (25.0 MiB vs 31.0 MiB) due to hybrid recurrent/linear attention.
- **Execution Engine**: `llama.cpp` / `llama-server` compiled for ARM64 NEON

---

## 2. Hardware Memory Budget on Arduino UNO Q (4GB)

The production Arduino UNO Q features **4GB LPDDR4 RAM / 32GB eMMC storage** shared between the Linux operating system, GPU buffers, and user processes:

| Component | Resident Memory (RSS) | Description |
|:---|:---:|:---|
| **Linux OS & System Services** | ~280 MB | Debian 13 minimal kernel + systemd |
| **Arduino Router Bridge (RPMSG)**| ~70 MB | Inter-core IPC daemon |
| **Qwen3.5-0.8B GGUF (Q4_K_M)** | **~516 MB** | Model weights memory-mapped in RAM |
| **KV Cache & Compute Buffers** | ~112 MB | Context 1024, 4 CPU threads |
| **SQLite Spatial Engines** | ~60 MB | `places.db` + GeoNames mmap cache |
| **SURVIVE-X Host UI / Pygame** | ~65 MB | Graphical display pipeline |
| **Total Active Memory** | **~1,043.8 MB** | ~25.5% of physical memory budget |
| **Available Free Headroom** | **~2,956.2 MB** | Over 74% free headroom for page cache |
| **Total System RAM** | **4,096 MB** | Full 4GB physical budget |

With over 2.9 GB of free headroom, the system operates with zero memory pressure, completely avoiding Linux OOM killer activation.

---

## 3. Downloading the Model

Due to file size constraints, weights are not committed to Git. Download the verified GGUF weights to the `models/` directory:

### Option A: Using `curl`
```bash
mkdir -p models
curl -L -o models/Qwen3.5-0.8B-Q4_K_M.gguf \
  https://huggingface.co/Qwen/Qwen3.5-0.8B-GGUF/resolve/main/Qwen3.5-0.8B-Q4_K_M.gguf
```

### Option B: Using `huggingface-cli`
```bash
pip install huggingface_hub
huggingface-cli download Qwen/Qwen3.5-0.8B-GGUF \
  Qwen3.5-0.8B-Q4_K_M.gguf \
  --local-dir models/ \
  --local-dir-use-symlinks False
```

### Checksum Verification
Verify the SHA-256 integrity of the downloaded file:
```bash
# Verify downloaded model integrity:
shasum -a 256 models/Qwen3.5-0.8B-Q4_K_M.gguf
```

---

## 4. Running the Local AI Worker

In production deployment, the background worker is started by `ai_worker.py`:

```bash
# Run standalone llama-server for testing:
llama-server \
  -m models/Qwen3.5-0.8B-Q4_K_M.gguf \
  -c 1024 \
  -t 4 \
  --port 8080 \
  --host 127.0.0.1
```

### Safety & Timeout Fallback
If the LLM fails to respond within 10 seconds, or if memory allocation fails:
- The request gracefully times out.
- SURVIVE-X displays deterministic emergency triage protocols directly from the local expert knowledge base.
- System navigation and sensor telemetry remain completely unaffected.
