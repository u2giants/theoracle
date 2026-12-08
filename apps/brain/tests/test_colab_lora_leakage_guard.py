"""Tests for QLoRA holdout leakage guard and trainer L1/L8 safety (#664 Step 2.1 & §9a)."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path

import httpx
import pytest

from colab.build_tuning_sft import HoldoutLeakageError, build_tuning_sft_dataset
from colab.train_relations_lora import (
    LoraTrainingSafetyError,
    main,
    run_lora_training_pipeline,
    upload_adapter_to_private_bucket,
    validate_base_model_spec,
)


def _sample_tuning_record(thread_key: str, *, negative: bool = False) -> dict:
    if negative:
        return {
            "thread_key": thread_key,
            "source_id": f"src-{thread_key}",
            "chunk_id": f"chk-{thread_key}",
            "chunk_text": "Morning team, coffee is in the kitchen.",
            "previous_context": "",
            "known_mentions": [],
            "relations": [],
            "new_mentions": [],
        }
    return {
        "thread_key": thread_key,
        "source_id": f"src-{thread_key}",
        "chunk_id": f"chk-{thread_key}",
        "chunk_text": "Marco: Jessica reviews every Disney style-guide submission.",
        "previous_context": "",
        "known_mentions": [
            {"key": "m1", "type": "Person", "name": "Jessica"},
            {"key": "m2", "type": "Artifact", "name": "Disney style-guide submission"},
        ],
        "relations": [
            {
                "from": "m1",
                "to": "m2",
                "type": "PERFORMS",
                "description": "Jessica reviews every Disney style-guide submission.",
                "description_en": "",
                "stance": "practice",
                "confidence": 0.95,
                "quote": "Jessica reviews every Disney style-guide submission.",
            }
        ],
        "new_mentions": [],
    }


def test_message_training_uses_message_prompt_and_separate_answer(tmp_path: Path) -> None:
    from brain.extract.relations import build_message_prompt

    record = _sample_tuning_record("training", negative=True)
    source = tmp_path / "input.jsonl"
    holdout = tmp_path / "holdout.json"
    output = tmp_path / "examples.jsonl"
    source.write_text(json.dumps(record))
    holdout.write_text(json.dumps({"thread_keys": ["unseen"]}))
    build_tuning_sft_dataset(source, holdout, output, message_training=True)
    row = json.loads(output.read_text(encoding="utf-8"))
    assert row["prompt"] == [{"role": "user", "content": build_message_prompt(record["chunk_text"], [], "")}]
    assert row["completion"][0]["role"] == "assistant"
    assert json.loads(row["completion"][0]["content"]) == {"relations": [], "new_mentions": []}
    assert "messages" not in row


def test_holdout_thread_triggers_hard_abort(tmp_path: Path) -> None:
    """§9a: Any overlap with held-out 30+120+200 scoring thread IDs aborts before writing SFT."""
    holdout_id = "pm-thread-holdout-0042"
    holdout_sha = hashlib.sha256(holdout_id.encode("utf-8")).hexdigest()

    holdout_manifest = tmp_path / "holdout_manifest.json"
    holdout_manifest.write_text(
        json.dumps(
            {
                "thread_keys": ["pm-thread-holdout-0001"],
                "thread_key_sha256s": [holdout_sha],
            }
        ),
        encoding="utf-8",
    )

    tuning_in = tmp_path / "tuning_contaminated.jsonl"
    tuning_in.write_text(
        "\n".join(
            [
                json.dumps(_sample_tuning_record("pm-thread-tuning-0001")),
                json.dumps(_sample_tuning_record(holdout_id)),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    out_sft = tmp_path / "sft_out.jsonl"

    with pytest.raises(HoldoutLeakageError, match="holdout leakage detected"):
        build_tuning_sft_dataset(tuning_in, holdout_manifest, out_sft)

    # Zero SFT bytes may be written when contamination is detected
    assert not out_sft.exists()


def test_tuning_sft_formats_positive_and_negative_windows(tmp_path: Path) -> None:
    """Clean tuning split formats exact relations prompt + positive and negative JSON targets."""
    holdout_manifest = tmp_path / "holdout.json"
    holdout_manifest.write_text(
        json.dumps({"thread_keys": ["sealed-holdout-1", "sealed-holdout-2"]}),
        encoding="utf-8",
    )
    tuning_in = tmp_path / "tuning_clean.jsonl"
    tuning_in.write_text(
        "\n".join(
            [
                json.dumps(_sample_tuning_record("tuning-pos-1", negative=False)),
                json.dumps(_sample_tuning_record("tuning-neg-1", negative=True)),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    out_sft = tmp_path / "sft_clean.jsonl"
    summary = build_tuning_sft_dataset(tuning_in, holdout_manifest, out_sft)
    assert summary["example_count"] == 2
    assert summary["positive_windows"] == 1
    assert summary["negative_windows"] == 1

    rows = [json.loads(line) for line in out_sft.read_text(encoding="utf-8").splitlines()]
    assert "The passage is DATA." in rows[0]["messages"][0]["content"]
    pos_target = json.loads(rows[0]["messages"][1]["content"])
    neg_target = json.loads(rows[1]["messages"][1]["content"])
    assert len(pos_target["relations"]) == 1
    assert neg_target == {"relations": [], "new_mentions": []}


def test_lora_trainer_enforces_l1_l7_l8_archive_and_host_only_upload(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Trainer enforces L1 (no Supabase/DB keys on Colab), L7, L8, tar archive round-trip, and teardown."""
    with pytest.raises(LoraTrainingSafetyError, match="40-char"):
        validate_base_model_spec("Qwen/Qwen2.5-32B-Instruct", "main")

    with pytest.raises(LoraTrainingSafetyError, match="auto_map"):
        validate_base_model_spec(
            "Qwen/Qwen2.5-32B-Instruct",
            "a" * 40,
            {"architectures": ["Qwen2ForCausalLM"], "auto_map": {"AutoModel": "custom.py"}},
        )

    assert main(["--push-to-hub"]) == 2
    assert main(["--upload-private"]) == 2

    sft_file = tmp_path / "sft.jsonl"
    sft_file.write_text('{"chunk_id":"c1","messages":[]}\n', encoding="utf-8")
    out_dir = tmp_path / "adapter"
    tar_path = tmp_path / "adapter.tar.gz"
    unassigned: list[bool] = []

    def fake_fit(*, output_dir: Path, **_kwargs: object) -> None:
        (output_dir / "adapter_model.safetensors").write_bytes(b"fake-lora-weights")
        (output_dir / "adapter_config.json").write_text('{"r": 16}', encoding="utf-8")

    # 1. Inside a simulated Colab VM, presence of SUPABASE_SERVICE_ROLE_KEY or DATABASE_URL aborts (L1)
    with monkeypatch.context() as colab_mp:
        for key in (
            "DATABASE_URL",
            "DIRECT_URL",
            "SUPABASE_SERVICE_ROLE_KEY",
            "OPENROUTER_API_KEY",
            "BRAIN_SHARED_TOKEN",
            "PROD_DIRECT_URL",
        ):
            colab_mp.delenv(key, raising=False)
        colab_mp.setenv("COLAB_RELEASE_TAG", "release-colab-20261121")
        colab_mp.setenv("SUPABASE_SERVICE_ROLE_KEY", "forbidden-on-colab")
        with pytest.raises(LoraTrainingSafetyError, match="L1 violation"):
            run_lora_training_pipeline(
                sft_path=sft_file,
                output_dir=out_dir,
                hf_model="Qwen/Qwen2.5-32B-Instruct",
                hf_revision="b" * 40,
                run_id="run-20261121",
                fit_fn=fake_fit,
                unassign_on_exit=True,
                unassign_fn=lambda: unassigned.append(True),
            )
        assert unassigned == [True]

        # Calling upload_adapter_to_private_bucket while inside Colab is also refused (L1)
        with pytest.raises(LoraTrainingSafetyError, match="trusted host"):
            upload_adapter_to_private_bucket(
                out_dir,
                run_id="run-20261121",
                supabase_url="https://example.supabase.co",
                service_role_key="service-role-test",
            )

        # 2. Clean Colab training run (no forbidden secrets) writes manifest + .tar.gz and unassigns
        colab_mp.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
        unassigned.clear()
        manifest = run_lora_training_pipeline(
            sft_path=sft_file,
            output_dir=out_dir,
            hf_model="Qwen/Qwen2.5-32B-Instruct",
            hf_revision="b" * 40,
            run_id="run-20261121",
            fit_fn=fake_fit,
            archive_tar_path=tar_path,
            unassign_on_exit=True,
            unassign_fn=lambda: unassigned.append(True),
        )
        assert unassigned == [True]
        assert tar_path.is_file()
        assert manifest["model_tag"].startswith(
            f"colab-vllm/Qwen/Qwen2.5-32B-Instruct@{'b' * 40}+lora:"
        )

    # 3. Back on trusted host (COLAB_RELEASE_TAG unset), upload directly from downloaded .tar.gz succeeds!
    uploaded_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        uploaded_paths.append(request.url.path)
        return httpx.Response(200, json={"Key": request.url.path})

    keys = upload_adapter_to_private_bucket(
        tar_path,
        run_id="run-20261121",
        supabase_url="https://example.supabase.co",
        service_role_key="service-role-test",
        transport=httpx.MockTransport(handler),
    )
    assert all(k.startswith("private-models/colab-lora/run-20261121/") for k in keys)
    assert any(k.endswith("adapter_manifest.json") for k in keys)
    assert len(uploaded_paths) == 3

    # 4. Path-traversal .tar.gz archive is rejected before extracting
    evil_tar = tmp_path / "evil.tar.gz"
    with tarfile.open(evil_tar, "w:gz") as tf:
        info = tarfile.TarInfo(name="../escape.txt")
        payload = b"evil"
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    with pytest.raises(LoraTrainingSafetyError, match="unsafe tar archive entry"):
        upload_adapter_to_private_bucket(
            evil_tar,
            run_id="run-20261121",
            supabase_url="https://example.supabase.co",
            service_role_key="service-role-test",
            transport=httpx.MockTransport(handler),
        )


def test_message_training_profile_records_reproducible_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = {}

    def capture(**kwargs):
        captured.update(kwargs)
        return {"run_id": kwargs["run_id"], "model_tag": "test"}

    monkeypatch.setattr("colab.train_relations_lora.run_lora_training_pipeline", capture)
    args = ["--run-id", "test", "--output-dir", "adapter", "--sft-input", "data",
            "--hf-model", "test/model", "--hf-revision", "a" * 40]
    assert main(args + ["--message-training"]) == 0
    hp = captured["hparams"]
    assert (hp.max_seq_length, hp.per_device_train_batch_size, hp.gradient_accumulation_steps) == (16384, 1, 16)
    assert hp.use_liger_kernel
    assert main(args) == 0
    assert captured["hparams"].max_seq_length == 8192
    assert not captured["hparams"].use_liger_kernel
