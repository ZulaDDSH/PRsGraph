# Training a local review filter

This folder trains a small open model on your team's finding outcomes, on a computer with an NVIDIA GPU (not the review server), and serves it so
the review server can use it as an optional pre-filter in the second check.

The hosted models the server reviews with (Claude, OpenCode) cannot be fine-tuned from here. This is the part that is real training.

For a full walkthrough on a Windows PC, including Ollama and a private connection to the server, see `docs/local-model-guide.md`.

## What it learns

`finetune.jsonl` (from `.pr-review/learning/` in the repository, Learning > Learning data > Download, or `DATA/learning-data/all/` on the
server) has one example per finding on a closed pull request:

- in: the repository and a draft finding (file, title, kind, severity);
- out: `keep` (the team fixed it), `drop` (the team left it unfixed or dismissed it, with their reason when someone gave one), or
  `keep, at its own severity` for security, correctness and high-severity findings the team left unfixed. Those are never dropped.

The model learns to predict whether your team will act on a finding. With fewer than a few hundred examples it will mostly learn the majority
answer, so let pull requests merge for a while before the first run. The script prints the accuracy on held-back examples before and after training.

## 1. Set up the training computer

```
python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install torch --index-url https://download.pytorch.org/whl/cu124   # pick the build for your CUDA version
pip install -r requirements.txt
```

## 2. Pick the base model

Sized for the training computer: an RTX 3060 with 12 GB of VRAM and 32 GB of RAM. Check your card's memory with `nvidia-smi` (the "MiB" total
in the memory column) or Task Manager > Performance > GPU (Dedicated GPU memory).

- **Recommended for 12 GB:** `Qwen/Qwen2.5-7B-Instruct` (Apache 2.0) with QLoRA (`--load-4bit --batch 1 --max-length 384`). It trains
  comfortably on 12 GB. `--merge` then rebuilds the full model on the CPU, which needs about 16 GB of free RAM, so close other programs first.
- **Smaller and faster:** `Qwen/Qwen2.5-1.5B-Instruct` (Apache 2.0). Plain LoRA in 16-bit uses about 5 GB, trains in minutes and merges
  straight away. Use it for a first run with little data, or on a card with 8 GB (an RTX 3060 Ti has 8 GB).

Both serve easily on the same card: the 7B model takes about 5 GB in Ollama's default 4-bit, the 1.5B model about 1 GB. Both are also cheap
enough for the server's pre-filter calls, which ask one short question per finding.

## 3. Train

```
python train_lora.py --data finetune.jsonl --base-model Qwen/Qwen2.5-7B-Instruct --load-4bit --batch 1 --max-length 384 --out review-filter --merge
```

Output: `review-filter/adapter` (LoRA weights), and with `--merge` `review-filter/merged`, the full model. For the smaller model:

```
python train_lora.py --data finetune.jsonl --base-model Qwen/Qwen2.5-1.5B-Instruct --out review-filter --merge
```

## 4. Serve it

Either one gives the server an OpenAI-compatible endpoint. Allow the server's address through the training computer's firewall, and keep the
port off the internet: the endpoint has no key.

- **vLLM** (Linux): `vllm serve <base model id> --enable-lora --lora-modules review-filter=./review-filter/adapter --host 0.0.0.0 --port 8000`.
  Base URL `http://<pc>:8000/v1`, model name `review-filter`.
- **Ollama** (Windows, macOS, Linux): convert `review-filter/merged` to GGUF with llama.cpp's `convert_hf_to_gguf.py`, write a `Modelfile`
  with `FROM ./review-filter.gguf`, run `ollama create review-filter -f Modelfile` (add `--quantize q4_K_M` for the 7B model so it fits the card), and start Ollama with `OLLAMA_HOST=0.0.0.0`.
  Base URL `http://<pc>:11434/v1`, model name `review-filter`.

## 5. Point the server at it

In the server's `.env`:

```
LOCAL_MODEL_URL=http://<pc>:11434/v1
LOCAL_MODEL_NAME=review-filter
```

Restart the server, then turn on Learning > Local model. The page shows whether the endpoint is reachable and has the model, never the address.
Retrain from time to time as more outcomes come in.
