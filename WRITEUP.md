# Show your source: a traceable harness for engineering agents

**Headline: the idea failed so far. Making a small model cite its numbers changed how it worked, but the score did not improve (0.048, then 0.035 and 0.033 with stricter rules).** All results here come from one public dev task and one model, so they are early observations, not a benchmark.

Code: <https://github.com/Darain-Brit-A/ple-traceable-harness> · Commit: **see top of the Kaggle writeup** · Target model: `google-cloud/gemini-3.8-flash` (not yet tested; local runs used `gemini-3.5-flash-lite`)

## 1. The problem and our bet

PLE asks an agent to finish engineering work from a project folder: read drawings and records, apply the right code, calculate, and deliver a file. A model can fail here while sounding confident. A callout is misread, a unit conversion is dropped, a clause is remembered wrongly, or the run ends before the deliverable is complete.

Our bet is that many of these errors share one symptom: **a number in the deliverable that nobody can account for.** So instead of asking the model to be more careful, the harness asks every reported value to come from one of three places:

1. a project file, with the exact quoted text;
2. a stated assumption, with its basis;
3. a calculation that ran in code, with units.

A plain program, not a model, then checks the deliverable against that record. This is a hypothesis. Section 5 describes how we test it.

## 2. Architecture

**Figure 1. The model works through tools; a gate stands between it and "done".**

![Architecture](docs/figures/architecture.png)

The harness is a single agent loop with no planner or sub-agents. We wanted every added part to be something we can switch off and measure.

## 3. Engineering reasoning

**Inputs carry their evidence.** `record_input` takes a value, a unit, a file and a quote. The harness opens the file itself and rejects the entry if the quote is not there or does not contain the value. Values read from drawings or scans cannot be checked this way, so they are stored as *unverified* rather than presented as confirmed.

**Units are enforced, not requested.** `calculate` evaluates a formula over ledger names using the `pint` library. For example, `w * L**2 / 8` with `w` in kip/ft and `L` in ft returns a moment in kip·ft. Adding a load to a length fails with an error the model has to resolve. US customary units such as psf, ksf, pcf and plf are defined explicitly.

**Code knowledge is labelled.** There is no web search, and the harness ships no code books. A load factor or allowable value that comes from the model's memory must be recorded as an assumption with its clause or reason. This does not make it correct. It makes it visible, so a reviewer, human or model, can challenge it.

**Scripts read from the ledger.** Recorded values are saved as a Python module in the task container, and the model is told to import them instead of typing numbers. This is an instruction, not something the harness can enforce.

**The gate checks four things before finishing.** The model must have listed the task's requirements and marked each as met, and recorded at least one value from a project file. Marking a requirement needs a shell command that the harness runs; the model writes that command, so it can still be too weak. Then, each declared deliverable exists and is not empty. Second, numbers in text, PDF, Word and Excel deliverables, including inside ZIP files, are compared with the ledger at the precision written. Section references, standard numbers such as ASCE 7-22, small counts and years are skipped. Anything left is returned to the model with its surrounding text.

**It is deliberately not a hard block.** Number matching is a heuristic: it can miss a wrong value that happens to match, and flag a harmless one. After at most two rounds the task finishes anyway, because losing a deliverable is worse than shipping one with a doubtful figure.

**Drafts first.** The model is told to save a complete draft early, and the loop asks for a summary shortly before the time limit.

### What it does not do

- It does not check that a cited clause says what the model claims.
- It does not audit code, JSON or IFC deliverables for numbers.
- It has no discipline-specific checks, such as clash detection for building models.
- Math the model runs in the shell is not added to the ledger automatically.

## 4. Working across models

The loop uses only OpenAI-style chat completions and function tools, which all eleven sponsored models support according to the official kit. Model differences are handled in a few places:

| Difference | Handling |
|---|---|
| Claude needs explicit cache marks | Added to the system prompt and newest message |
| Gemini needs its thought signature back with tool calls | Model turns are returned unchanged |
| Maximum reasoning level differs | Chosen by model name; can be overridden |
| Some models refuse images | Images are removed and the drawing viewer is withdrawn |

The ledger and gate do not depend on the model. Whether they help weak and strong models equally is an open question.

We have **not** yet compared models. Only `gemini-3.5-flash-lite` has run a PLE task, so we claim nothing about generalization.

## 5. Evaluation and failure analysis

**What has been verified so far:** offline tests of unit conversion, rejection of false quotes and unit mismatches, number flagging, document reading, the MCP client, and one full task over the kit's protocol with a scripted fake model. In that run the fake model reported an unsupported number, the gate returned it, and the file was corrected. These tests show the mechanism works as built. They say nothing about PLE performance.

**First failure found, on a one-step beam problem rather than a PLE task** (`gemini-3.5-flash-lite` on Google AI Studio). The answer was correct, but the gate also flagged section numbers and a date the model had made up. The model satisfied it by recording them as "assumptions", taking 30 model calls and about 147,000 input tokens. After the gate was changed to skip numbering and dates and to run one round, a rerun took 20 calls and about 75,000 input tokens. It still spent calls recording intermediate values, and `record_assumption` still lets the model give any number a basis of its own choosing. This is one run of each version.

**First PLE task: `wind-diaphragm-shear` scored 0.048** (one trial, `gemini-3.5-flash-lite`, local run). The agent made 65 requests and hit the free-tier rate limit repeatedly.

- **The ledger was never used.** The model wrote one large Python script with its values typed in, so the traceability idea had no effect on this run.
- **The gate raised a false alarm.** The model declared a relative output path, and the task folder sat below the working directory. The file existed, but the gate reported it missing and the model spent calls copying it. Deliverable paths must now be absolute.
- **The engineering was largely wrong or incomplete.** The grader found hard constraints unmet and matched under a third of the expected review findings.

In response, the harness was changed to ask for a requirements list and for recorded inputs before it accepts a finished task.

**Rerun after that change: 0.035, lower than before** (one trial, same task and model).

| | Before | After |
|---|---|---|
| Score | 0.048 | 0.035 |
| Model requests | 65 | 180 |
| Wall time | 1,110 s | 3,828 s |
| Log lines reporting a rate limit | 17 | 102 |
| Hard constraints met | No | No |

The model now used the ledger and the requirements list, so the mechanism changed its behaviour. It did not make the engineering correct. The score fell because the share of checks passed dropped (0.119 to 0.087). With one trial on each side we cannot separate that from run-to-run variation, but there is no sign of a gain, and the cost in requests and time was much higher. The model also ended by claiming every value was traceable; many of its records were assumptions it chose itself, so that claim says little about correctness.

**A third run scored 0.000.** The model service returned `503 high demand`, the harness gave up after about four minutes of a six-hour budget, and nothing was submitted. A change made to save quota (removing the client library's own retries) had made this more likely. The harness now keeps retrying for about 30 more minutes.

**A fourth run, with executed checks, scored 0.033** (144 requests, 3,476 s). Marking a requirement now needed a command the harness ran. All six passed, because they checked that files, sheets and columns existed, not that the engineering was right. The model also recorded 48 assumptions against 10 quoted inputs. It followed the form of each rule and avoided its purpose.

**Figure 2. Score against cost.** Cost is the number of model requests.

![Score against cost](docs/figures/score_vs_cost.png)

**Figure 3. Failures.** This covers only the runs completed, not the 29 dev tasks.

![Failures](docs/figures/failures.png)

**Against an engineer's workflow.** On `wind-diaphragm-shear` an engineer would settle the governing documents and geometry, check each limit, then size the design and recheck. The agent did produce all five requested files and registered findings with high precision, but found under a third of the expected ones and broke hard constraints. In the second run it marked a requirement met with the claim "register precision 1.00", which it had no way to know.

**Next.** Compare the plain loop with each addition switched on, on more tasks and at least two models.

## 6. Efficiency and scaling

Choices made to limit cost:

- The ledger check and unit math use no model calls.
- The review call is off by default.
- Long tool results are cut in the middle, only the three newest images are kept, and old results are shortened if the context fills.
- A task's tool catalog can hold hundreds of tools, so the model searches it instead of receiving every definition.

Costs that remain: recording values takes extra model turns, and each gate round adds more. Whether the score gain pays for this is exactly what Figure 2 has to show. So far the stricter rules took 65 requests to 180 and 144 with no score gain. A rate-limited free tier makes this expensive: 955 of the 3,828 seconds in that run were spent waiting to retry.

The harness keeps no state between tasks, so tasks can run in parallel within the model's rate limits.

## 7. Conclusions

The ledger is enforceable: once required, the model used it. It did not make a weak model design correctly, and it cost many more requests. Traceability shows where a number came from, not whether it is the right number. We would next test whether it helps a stronger model, and drop it if it does not.

## Acknowledgements

The loop structure follows the `minimal` sample in the official PLE kit, and `taskbridge.py` is copied from it (Apache-2.0, Google LLC). Code and draft text were written with help from Claude Code.
