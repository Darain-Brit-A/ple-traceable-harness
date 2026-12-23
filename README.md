# ple-traceable-harness

An agent harness for [Physical-Engineering's Last Exam](https://github.com/google-research/ple) (PLE).

**Status: the idea has failed so far.** Requiring the model to record where its numbers came from did not improve the score. On the one PLE task tried (`gemini-3.5-flash-lite`, one trial each) it scored 0.048 before the stricter rules and 0.035 and 0.033 after, with more model requests (65 to 180 and 144). Another run scored 0.000 because the model service was overloaded and the harness gave up. Offline tests pass, but they use a fake model. `artifacts/` holds the output of one dev task out of 29.

## Core idea

Every number in a deliverable should trace back to a project file, a stated assumption or a calculation that ran in code.

## How it works

| Part | File | What it does |
|---|---|---|
| Agent loop | `harness.py` | Model calls, tools, retries, context trimming, time limit |
| Ledger | `agent/ledger.py` | Records inputs with quotes, calculates with units |
| Final gate | `harness.py` | Sends the model back if a deliverable is missing or has unsupported numbers |
| Documents | `agent/documents.py` | Reads PDF, DOCX, XLSX, ZIP; zooms into drawings |
| Project tools | `agent/mcp.py` | Searches and calls a task's MCP tools |

The gate runs at most two rounds and then lets the task finish; numbers are checked in the first round only. Recorded values are saved to `/tmp/ledger_values.py` in the task container so scripts can import them. Values read from images are marked unverified.

## Feature switches

| Variable | Default | Feature |
|---|---|---|
| `ENABLE_LEDGER` | `1` | Ledger tools and number check |
| `ENABLE_GATE` | `1` | Checks before finishing |
| `ENABLE_CHECKLIST` | `1` | Requirements list, checked before finishing |
| `ENABLE_REVIEW` | `0` | One extra review call |

Set them under `env:` in `submission.yaml`.

## Run the offline tests

No API key or model calls needed.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt pytest
.venv\Scripts\python -m pytest -q
```

## Run on PLE tasks

This needs Docker, [uv](https://docs.astral.sh/uv/), a clone of the [kit](https://github.com/google-research/ple) and access to its [dev set](https://huggingface.co/datasets/google/physical-engineerings-last-exam). See the kit's README for setup.

For a local run on a Google AI Studio key, set `model_api` in `submission.yaml` to `gemini/<model>`, and put `GEMINI_API_KEY` and `HF_TOKEN` in an env file **outside this repository**. Then, from the kit folder:

```powershell
uv run python eval/run.py <path-to-this-repo> --env-file <path-to-env-file> --tasks wind-diaphragm-shear
```

Some tasks also need an LLM judge; see the kit's `eval/README.md`. A submitted entry must use a `google-cloud/<id>` model.

## License

Apache-2.0. `taskbridge.py` is copied from the PLE kit, and the loop in `harness.py` follows its `minimal` sample (both Copyright 2026 Google LLC).
