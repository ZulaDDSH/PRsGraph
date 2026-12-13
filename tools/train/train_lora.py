"""LoRA fine-tuning of an open model on the PR review outcome dataset (finetune.jsonl from the learning data folder).

Runs on a computer with an NVIDIA GPU, not on the review server. See README.md in this folder for setup, the model to pick for your GPU, and how
to serve the result to the review server through Ollama or vLLM.

    python train_lora.py --data finetune.jsonl --base-model <Hugging Face model id> --out review-filter

It holds back --eval-split of the pull requests (whole pull requests, so the same finding reported by two reviewers never lands on both sides),
trains a LoRA adapter on the rest with the model's own chat template, then reports how often the trained model gives the team's answer (keep or
drop) on the held-back examples, next to how often the base model did. Output: <out>/adapter
(the LoRA weights) and, with --merge, <out>/merged (base and adapter in one model, for converting to GGUF for Ollama).
"""
import argparse
import json
import random
import re
import unicodedata


def load(path):
    with open(path, encoding="utf-8") as fh:
        rows = [json.loads(line) for line in fh if line.strip()]
    return [r for r in rows if isinstance(r.get("messages"), list) and len(r["messages"]) == 3]


def label(text):
    text = text.strip().lower()
    return "drop" if text.startswith("drop") else "keep" if text.startswith("keep") else "?"


MIN_GROUPS = 5


def group_of(row):
    """What must stay on one side of the split: the pull request the example came from, or the example's own prompt when it has no meta."""
    meta = row.get("meta") or {}
    return (meta.get("repo"), meta.get("pr")) if meta.get("pr") is not None else ("prompt", row["messages"][1]["content"])



FINDING_PROMPT = re.compile(r"^Repository .*?\. Draft finding on .*?: (.*?) \(kind (.*?), severity .*?\)\. Keep or drop\?$", re.I | re.S)
CJK_RUN = re.compile(r"([\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af\u3041-\u3096\u30a1-\u30fa\u30fc\uac00-\ud7a3]+)")


def finding_terms(row):
    match = FINDING_PROMPT.match(row["messages"][1]["content"])
    if not match:
        return None
    title = unicodedata.normalize("NFC", match.group(1).casefold())
    words, cjk = set(), False
    for n, part in enumerate(CJK_RUN.split(title)):
        if n % 2:
            cjk = True
            words.update(part[i:i + 2] for i in range(max(1, len(part) - 1)))
        else:
            words.update(re.findall(r"[^\W_]+", part))
    return (match.group(2).lower(), words) if len(words) >= 2 or cjk else None


def near_duplicate(row, index):
    parsed = finding_terms(row)
    if not parsed:
        return False
    kind, words = parsed
    candidates = set().union(*(index.get((kind, word), set()) for word in words))
    numbers = {word for word in words if word.isdigit()}
    return any(numbers == {word for word in other if word.isdigit()} and len(words & other) / len(words | other) >= 0.8 for other in candidates)

def split(rows, fraction, seed):
    """(training rows, held-back rows, number of held-back pull requests). Whole pull requests are held back, and no training row repeats the prompt of
    a held-back one. With fewer than MIN_GROUPS pull requests (or a fraction of 0) nothing is held back, since a split that small says nothing."""
    groups = {}
    for r in rows:
        groups.setdefault(group_of(r), []).append(r)
    keys = sorted(groups, key=repr)
    random.Random(seed).shuffle(keys)
    if fraction <= 0 or len(keys) < MIN_GROUPS:
        return rows, [], 0
    held_keys = keys[:max(1, round(len(keys) * fraction))]
    held = [r for k in held_keys for r in groups[k]]
    seen = {r["messages"][1]["content"] for r in held}
    index = {}
    for row in held:
        parsed = finding_terms(row)
        if parsed:
            kind, words = parsed
            frozen = frozenset(words)
            for word in words:
                index.setdefault((kind, word), set()).add(frozen)
    return [r for k in keys[len(held_keys):] for r in groups[k] if r["messages"][1]["content"] not in seen and not near_duplicate(r, index)], held, len(held_keys)


def token_count(tokenizer, messages):
    return len(tokenizer(tokenizer.apply_chat_template(messages, tokenize=False), add_special_tokens=False)["input_ids"])


def decision(answer):
    """The answer without the team's reason: "drop", "keep" or "keep, lower to low severity"."""
    return answer.split(".")[0].split(":")[0].strip()


def fit(rows, tokenizer, max_length):
    """(rows that fit max_length tokens, number whose answer was cut to the decision, the rows left out). Training would keep the start of a longer
    example, so an answer that does not fit would lose its keep or drop; an example whose prompt plus decision still does not fit is left out."""
    out, shortened, left_out = [], 0, []
    for r in rows:
        if token_count(tokenizer, r["messages"]) <= max_length:
            out.append(r)
            continue
        short = dict(r, messages=r["messages"][:2] + [{"role": "assistant", "content": decision(r["messages"][2]["content"])}])
        if token_count(tokenizer, short["messages"]) <= max_length:
            out.append(short)
            shortened += 1
        else:
            left_out.append(r)
    return out, shortened, left_out


def accuracy(model, tokenizer, rows, device):
    import torch
    if not rows:
        return None
    right, was_training = 0, getattr(model, "training", False)
    model.eval()
    try:
        for r in rows:
            prompt = tokenizer.apply_chat_template(r["messages"][:2], tokenize=False, add_generation_prompt=True)
            ids = tokenizer(prompt, return_tensors="pt").to(device)
            with torch.no_grad():
                out = model.generate(**ids, max_new_tokens=8, do_sample=False, pad_token_id=tokenizer.eos_token_id)
            answer = tokenizer.decode(out[0][ids["input_ids"].shape[1]:], skip_special_tokens=True)
            right += label(answer) == label(r["messages"][2]["content"])
    finally:
        if was_training:
            model.train()
    return round(right / len(rows), 3)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data", required=True, help="finetune.jsonl from .pr-review/learning/")
    ap.add_argument("--base-model", required=True, help="Hugging Face id of an instruct model that fits your GPU (README.md)")
    ap.add_argument("--out", default="review-filter")
    ap.add_argument("--epochs", type=float, default=3)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--rank", type=int, default=16)
    ap.add_argument("--batch", type=int, default=4)
    ap.add_argument("--max-length", type=int, default=512, help="longest example in tokens; the examples are short, and less saves memory")
    ap.add_argument("--eval-split", type=float, default=0.1)
    ap.add_argument("--load-4bit", action="store_true", help="QLoRA: load the base model in 4-bit to fit a smaller GPU (needs bitsandbytes)")
    ap.add_argument("--merge", action="store_true", help="also save base and adapter merged, for GGUF conversion (after --load-4bit this reloads "
                    "the base model in 16-bit on the CPU, which needs about twice its size in billions as GB of RAM)")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    import torch
    from datasets import Dataset
    from peft import LoraConfig
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
    from trl import SFTConfig, SFTTrainer

    train, held, held_prs = split(load(args.data), args.eval_split, args.seed)
    tokenizer = AutoTokenizer.from_pretrained(args.base_model)
    train, shortened, left_out = fit(train, tokenizer, args.max_length)
    if shortened or left_out:
        print(f"{shortened} training examples had their answer cut to keep or drop and {len(left_out)} were left out because the question alone does not "
              f"fit {args.max_length} tokens (raise --max-length to keep them)")
    if not train:
        raise SystemExit(f"No training example fits {args.max_length} tokens. Raise --max-length.")
    drops = sum(label(r["messages"][2]["content"]) == "drop" for r in train)
    print(f"{len(train)} training examples ({drops} drop, {len(train) - drops} keep), {len(held)} held back from {held_prs} pull requests")
    if not held:
        print(f"Warning: fewer than {MIN_GROUPS} pull requests, so nothing is held back and no accuracy is reported. Let more pull requests close first.")
    if len(train) < 50:
        print("Warning: under 50 examples. The model will mostly learn the majority answer; let more pull requests close first.")

    quant = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_compute_dtype=torch.bfloat16) if args.load_4bit else None
    model = AutoModelForCausalLM.from_pretrained(args.base_model, torch_dtype=torch.bfloat16, quantization_config=quant, device_map="auto")
    before = accuracy(model, tokenizer, held, model.device)

    trainer = SFTTrainer(
        model=model, processing_class=tokenizer,
        train_dataset=Dataset.from_list([{"messages": r["messages"]} for r in train]),
        peft_config=LoraConfig(r=args.rank, lora_alpha=args.rank * 2, lora_dropout=0.05, target_modules="all-linear", task_type="CAUSAL_LM"),
        args=SFTConfig(output_dir=f"{args.out}/checkpoints", num_train_epochs=args.epochs, learning_rate=args.lr, per_device_train_batch_size=args.batch,
                       gradient_accumulation_steps=max(1, 16 // args.batch), logging_steps=10, save_strategy="no", bf16=True, seed=args.seed,
                       max_length=args.max_length, gradient_checkpointing=args.load_4bit, assistant_only_loss=False, report_to=[]),
    )
    trainer.train()
    trainer.model.save_pretrained(f"{args.out}/adapter")
    tokenizer.save_pretrained(f"{args.out}/adapter")
    after = accuracy(trainer.model, tokenizer, held, trainer.model.device)
    print(json.dumps({"held_back": len(held), "held_back_prs": held_prs, "base_accuracy": before, "trained_accuracy": after}))

    if args.merge:
        if args.load_4bit:
            from peft import PeftModel
            del trainer, model
            torch.cuda.empty_cache()
            print("Merging on the CPU from a 16-bit copy of the base model...")
            base = AutoModelForCausalLM.from_pretrained(args.base_model, torch_dtype=torch.bfloat16, device_map={"": "cpu"}, low_cpu_mem_usage=True)
            merged = PeftModel.from_pretrained(base, f"{args.out}/adapter").merge_and_unload()
        else:
            merged = trainer.model.merge_and_unload()
        merged.save_pretrained(f"{args.out}/merged")
        tokenizer.save_pretrained(f"{args.out}/merged")
        print(f"Merged model saved to {args.out}/merged")

if __name__ == "__main__":
    main()
