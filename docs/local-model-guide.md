# Local model guide

This guide sets up the optional local model: a small open model, trained on your team's review outcomes, that runs on your own Windows PC and that
the review server asks for a second opinion. It is written for the training PC we have, an RTX 3060 with 12 GB of VRAM and 32 GB of RAM, and a
review server on a VPS.

What it does: in the second check, the server asks the local model about each draft finding ("keep or drop?"). Findings it expects your team to
leave unfixed are passed to Claude as a hint, and Claude drops one only when the code agrees. Security, correctness and high-severity findings are
never sent to it, so it can't hide them. If the PC is off or the model doesn't answer, reviews run as normal without it.

The whole setup takes an afternoon. The steps are:

1. Get the training data from the server.
2. Set up Python on the PC.
3. Train the model.
4. Turn it into a file Ollama can run.
5. Serve it with Ollama.
6. Connect the PC and the server privately.
7. Point the server at it and turn it on.

## Before you start

- **Enough data.** Each finding on a merged pull request becomes one training example. With fewer than a few hundred examples the model mostly
  learns "keep", so let the learning loop run for a while first. Learning > Learning data shows how many examples there are.
- **Disk space.** About 50 GB free on the PC: the base model download, the merged model, and the converted files are about 15 GB each.
- **Free RAM.** Close other programs before training. The merge step loads the full 7B model into RAM (about 16 GB).
- **NVIDIA driver.** Any recent Game Ready or Studio driver works. Task Manager > Performance > GPU should show "NVIDIA GeForce RTX 3060" and
  12 GB of dedicated memory.

## 1. Get the training data

You need `finetune.jsonl`. Any one of these works:

- **Learning page:** open Learning > Learning data on the dashboard and click Download next to `finetune.jsonl`.
- **Repository:** turn on "Commit the learning data to each repository" in Learning > Learning data, merge the pull request it opens, and take the file from
  `.pr-review/learning/` in the repository. That copy holds only that repository's outcomes; the other two hold every repository's.
- **Server:** copy it from `DATA/learning-data/all/finetune.jsonl` in the server's data volume.

Put it in a working folder on the PC, for example `C:\review-filter\`.

## 2. Set up Python on the PC

Install Python 3.12 from python.org (tick "Add python.exe to PATH") and Git for Windows. Then, in PowerShell:

```
cd C:\review-filter
git clone https://github.com/example-org/PR-Review-System.git
py -3.12 -m venv .venv
.venv\Scripts\activate
```

Install PyTorch with CUDA. Copy the exact command for Windows, Pip, Python and the newest CUDA version from the install selector on pytorch.org;
it looks like `pip install torch --index-url https://download.pytorch.org/whl/cu128`. Then:

```
pip install -r PR-Review-System\tools\train\requirements.txt
python -c "import torch; print(torch.cuda.is_available(), torch.cuda.get_device_name(0))"
```

The last line should print `True NVIDIA GeForce RTX 3060`. If it prints `False`, the CPU-only PyTorch was installed: run
`pip uninstall torch` and install it again with the CUDA command.

## 3. Train

```
python PR-Review-System\tools\train\train_lora.py --data finetune.jsonl --base-model Qwen/Qwen2.5-7B-Instruct --load-4bit --batch 1 --max-length 384 --out review-filter --merge
```

The first run downloads the base model (about 15 GB). Training takes from a few minutes to an hour, depending on how many examples there are.
At the end it prints a line like:

```
{"held_back": 40, "base_accuracy": 0.55, "trained_accuracy": 0.82}
```

That is how often the model gave the team's real answer on examples it never trained on, before and after training. Only go on if
`trained_accuracy` is clearly higher than `base_accuracy`, and higher than the share of the most common answer (if 80% of findings are "keep",
a model that always says keep scores 0.8). Otherwise, wait for more data.

The result is `review-filter\merged`, the full trained model.

If training stops with "CUDA out of memory", add `--max-length 256`, or train the smaller model instead:

```
python PR-Review-System\tools\train\train_lora.py --data finetune.jsonl --base-model Qwen/Qwen2.5-1.5B-Instruct --out review-filter --merge
```

## 4. Convert it for Ollama

Ollama runs models in the GGUF format. llama.cpp's converter turns the merged model into one:

```
git clone https://github.com/ggml-org/llama.cpp
pip install -r llama.cpp\requirements.txt
python llama.cpp\convert_hf_to_gguf.py review-filter\merged --outfile review-filter-f16.gguf --outtype f16
```

Ollama's own `--quantize` does not take GGUF files and, in recent versions, only offers `int4`/`int8` for safetensors, so shrink the file with llama.cpp's
`llama-quantize` instead. Download the `llama-*-bin-win-cpu-x64.zip` build from the llama.cpp releases page, unzip it, and run:

```
llama-quantize.exe review-filter-f16.gguf review-filter-q4.gguf Q4_K_M
```

Next to the new file, create a text file named `Modelfile` (no extension) with exactly this content:

```
FROM ./review-filter-q4.gguf
TEMPLATE """{{- if .System }}<|im_start|>system
{{ .System }}<|im_end|>
{{ end }}{{- range .Messages }}{{ if ne .Role "system" }}<|im_start|>{{ .Role }}
{{ .Content }}<|im_end|>
{{ end }}{{ end }}<|im_start|>assistant
"""
PARAMETER stop "<|im_end|>"
PARAMETER temperature 0
```

The template is the chat format Qwen models are trained with, so Ollama asks the questions the same way training did.

## 5. Serve it with Ollama

Install Ollama for Windows from ollama.com. Then, in the folder with the `Modelfile`:

```
ollama create review-filter -f Modelfile
ollama list
```

The Q4_K_M file from step 4 is about 5 GB, so it loads quickly and leaves room on the card. `ollama list` should show
`review-filter:latest`. Try it:

```
ollama run review-filter "Repository owner/repo. Draft finding on app/main.py: Variable name could be clearer (kind style, severity low). Keep or drop?"
```

It should answer with a line that starts with `keep` or `drop`.

By default Ollama only listens to the PC itself. To let the server reach it, open Windows Settings > System > About > Advanced system settings >
Environment Variables, add a user variable `OLLAMA_HOST` with the value `0.0.0.0:11434`, then quit Ollama from the system tray and start it
again.

## 6. Connect the PC and the server privately

Two ways work: Tailscale (below) or an SSH reverse tunnel (the last part of this step) when you would rather not install a VPN.

Ollama has no password, so port 11434 must never be open to the internet. The review server is a VPS, not on your home network, so connect the
two with a private network. Tailscale is the simplest:

1. Install Tailscale on the PC and on the VPS, and sign in to the same account on both.
2. Note each one's Tailscale address (they start with `100.`): `tailscale ip -4` on the VPS, and the Tailscale tray icon on the PC.
3. On the PC, in PowerShell run as administrator, allow only the server to reach Ollama:

   ```
   New-NetFirewallRule -DisplayName "Ollama from review server" -Direction Inbound -Protocol TCP -LocalPort 11434 -RemoteAddress <VPS Tailscale address> -Action Allow
   ```

   If Windows asked whether to allow Ollama through the firewall when it first started and you clicked Allow, open Windows Defender Firewall >
   Advanced settings > Inbound Rules, find the "ollama" rules, and turn them off, so only the rule above lets traffic in.
4. Do not forward port 11434 on your router.

Check from the VPS:

```
curl http://<PC Tailscale address>:11434/v1/models
```

It should list `review-filter:latest`. WireGuard or another VPN works the same way; the server only needs to reach the PC's port 11434.

### Alternative: an SSH reverse tunnel

The PC opens an outbound SSH connection to the VPS, and the VPS reaches Ollama through it. Ollama stays on `127.0.0.1` and no firewall port opens on the PC.

1. On the PC, make a key just for this: `ssh-keygen -t ed25519 -N "" -f tunnel_key`.
2. On the VPS, add the public key to the login user's `authorized_keys` with `restrict,port-forwarding,permitlisten="<docker gateway>:11434",command="/bin/false"` in front of it. The docker gateway is the gateway of the network the `pr-review` container is on (`docker inspect pr-review`), for example `172.18.0.1`.
3. If the server's sshd forbids forwarding, add a drop-in file that sorts before the hardening one, for example `/etc/ssh/sshd_config.d/00-a-tunnel.conf`: `Match User <login>`, then `AllowTcpForwarding remote`, `GatewayPorts clientspecified` and `PermitListen <docker gateway>:11434`. Check with `sshd -t`, then reload sshd.
4. Let the container reach the port, for example with ufw: `ufw allow from <docker subnet> to <docker gateway> port 11434 proto tcp`.
5. On the PC, keep the tunnel up: `ssh -i tunnel_key -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -N -R <docker gateway>:11434:127.0.0.1:11434 <login>@<VPS>`, run from a loop in a scheduled task at logon so it reconnects after a drop. Use `powershell.exe`, not the `pwsh.exe` Store alias, which Task Scheduler cannot start.
6. In the server's `.env`, set `LOCAL_MODEL_URL=http://<docker gateway>:11434/v1`.

## 7. Point the server at it and turn it on

On the VPS, add two lines to `.env` next to `docker-compose.yml`:

```
LOCAL_MODEL_URL=http://<PC Tailscale address>:11434/v1
LOCAL_MODEL_NAME=review-filter
```

Recreate the container so it reads them:

```
docker compose up -d
```

Open Learning > Local model on the dashboard. It should say the endpoint is set and reachable, and that it has the model. Then turn on
"Use the local model in the second check" there. The page never shows the address.

From then on, the second check asks the local model about each draft finding. It asks at most 15 per review, one short question each, so it adds
a few seconds. When the PC is off or asleep, the server notes the failure in its log and carries on without the hint.

## Retraining

Retrain every few weeks, or after a few hundred more pull requests have merged:

1. Download the new `finetune.jsonl`.
2. Run step 3 again with the same `--out review-filter`.
3. Run the conversion in step 4 again.
4. Run `ollama create review-filter -f Modelfile` again. It replaces the old model under the same name, so the server
   needs no change.

Compare the accuracy line with the last run, and keep the old model if the new one isn't better: rename the folder before you retrain.

## Turning it off

Turn off "Use the local model in the second check" in Learning > Local model. Reviews go back to running without it straight away. To remove it fully, delete the two
lines from the server's `.env` and run `docker compose up -d`.

## Troubleshooting

- **`torch.cuda.is_available()` prints False:** the CPU-only PyTorch is installed. Reinstall it with the CUDA command from pytorch.org.
- **CUDA out of memory while training:** close games and browsers that use the GPU, add `--max-length 256`, or use the 1.5B model.
- **The merge step is very slow or the PC freezes:** it is out of RAM. Close other programs and run it again.
- **`train_lora.py --merge` stops with "Cannot copy out of meta tensor":** the merge ran out of room for the 16-bit copy and offloaded part of it. Skip `--merge`, and merge the saved adapter with a plain CPU load instead: load the base model with `torch_dtype=torch.bfloat16` (no `device_map`), `PeftModel.from_pretrained(base, "review-filter/adapter").merge_and_unload()`, then `save_pretrained("review-filter/merged")` and save the tokenizer next to it.
- **`ollama create` says create-time quantization is only supported for safetensors imports:** quantize the GGUF with `llama-quantize` (step 4), not with `--quantize`.
- **The VPS cannot open the tunnel port:** `sshd -T -C user=<login>,host=x,addr=<PC address>` shows the effective `allowtcpforwarding` and `permitlisten`; a hardening file that sorts first wins over a later one.
- **The Learning page says "not reachable":** check that Ollama is running on the PC, that `OLLAMA_HOST` is set, that Tailscale is connected on
  both machines, and that the `curl` check in step 6 works from the VPS.
- **Reachable, but no model:** `LOCAL_MODEL_NAME` must match the name in `ollama list` (without `:latest` is fine).
- **The model answers with long text instead of keep or drop:** the `TEMPLATE` in the `Modelfile` is missing or different. Copy it again exactly
  and rerun `ollama create`.

For what each part of the training script does, see `tools/train/README.md`.

## Repository memory and the pre-read (optional, needs a bigger card)

With the local model switched on, the server also uses two more models on the local model PC. Install them once:

```
ollama pull nomic-embed-text
ollama pull qwen2.5:14b-instruct-q4_K_M
```

Then make a copy of the 14B model with a context that fits a 12 GB card next to it (save these three lines as `Modelfile.triage`):

```
FROM qwen2.5:14b-instruct-q4_K_M
PARAMETER num_ctx 8192
PARAMETER temperature 0.1
```

```
ollama create review-triage -f Modelfile.triage
```

- `nomic-embed-text` builds a searchable index of each repository from the review's checkout. Each review then gets code elsewhere in the repository that looks like the change, plus what earlier reviews found in the same files.
- `review-triage` reads the diff first and writes a one-line summary and a risk level for every file, so the reviewer knows where to look.

Names can be changed with `LOCAL_EMBED_MODEL` and `LOCAL_TRIAGE_MODEL` in the server's environment. Nothing breaks if these models are missing: the steps are skipped and the review runs as before. Measured on an RTX 3060 (12 GB): the 14B pre-read of a 14 file, 88k character diff takes about 30 s, and the embeddings model indexes about 60 chunks a second, so a repository with 20,000 chunks finishes over a few reviews.
