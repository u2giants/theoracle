---
summary: "Workflow diagram model comparison, selected model, and reproducible synthetic evidence."
kind: archive
status: done
read-when: choosing or rechecking the model for workflow diagrams
---

# Oracle workflow-diagram bake-off

December 10, 2026 (New York). The benchmark compares the 13 requested settings on workflow diagrams only.
36 generated workflow diagrams and one existing company workflow produced 494 measured setting-by-input outcomes. The company workflow was tested at two resolutions. Its two versions count as one independent source.

## Decision

Albert selected Haiku 5.5 medium for workflow diagrams. It read 66 of 67 arrows with one wrong on the resized company diagram and 63 with two wrong at full size. A separate direct Anthropic check found 65 of 67 at both sizes. On generated diagrams, the Haiku route cost about $1.36 per 1,000 reads and the Sonnet route cost $15.82.
Both Terra settings mapped all 67 arrows with zero wrong on the resized diagram. The full-size calls returned provider errors. Terra low is the cheaper Terra setting; its result makes it worth comparing on more real diagrams after resizing.
Muse Spark scored perfectly on generated diagrams and returned zero arrows on the resized company diagram. Its full-size call returned HTTP 400. The application can label diagrams as flowcharts in the read response. A separate workflow routing decision needs both correct identification of ordinary images and correct reconstruction of actual workflows.

## Directed arrows on generated workflows

| Setting | Diagrams | Usable outputs | Arrow precision | Arrow recall | Arrow F1 | Wrong arrows | Reversed arrows | Branch labels | Node recall | p50/p95 seconds | $ per 1,000 | Paired image F1 vs Sonnet, pp (95% interval) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| Sonnet 5.5 low | 36 | 100.0% | 99.6% | 99.6% | 99.6% | 3 | 0 | 48/48 | 100.0% | 6.2/7.4 | $15.82 | reference |
| Muse Ember 1.1 medium | 36 | 100.0% | 99.7% | 99.7% | 99.7% | 2 | 0 | 48/48 | 100.0% | 10.0/24.6 | $1.55 | +0.1 [-0.4, +0.6] |
| Muse Spark 1.3 Contributor | 36 | 100.0% | 100.0% | 100.0% | 100.0% | 0 | 0 | 48/48 | 100.0% | 18.3/30.2 | $0.87 | +0.3 [+0.0, +0.7] |
| Haiku 5.5 medium | 36 | 100.0% | 99.2% | 99.6% | 99.4% | 6 | 1 | 48/48 | 100.0% | 8.4/11.4 | $1.36 | -0.1 [-0.9, +0.6] |
| 6-Luna low | 36 | 100.0% | 98.5% | 99.0% | 98.8% | 11 | 7 | 48/48 | 100.0% | 8.8/11.4 | $0.91 | -0.6 [-1.3, -0.0] |
| 6-Luna medium | 36 | 100.0% | 99.2% | 99.3% | 99.2% | 6 | 3 | 48/48 | 100.0% | 14.5/19.8 | $1.28 | -0.3 [-1.0, +0.4] |
| SubQ Savant 1.4 | 36 | 86.1% | 94.5% | 66.9% | 78.3% | 28 | 20 | 48/48 | 83.3% | 69.4/292.0 | $0.00 | -21.8 [-32.0, -13.0] |
| Qwen3.7 Flash | 36 | 100.0% | 93.9% | 93.1% | 93.5% | 44 | 13 | 48/48 | 100.0% | 33.0/48.8 | $0.74 | -5.1 [-6.6, -3.6] |
| Qwen3.8 Max | 36 | 58.3% | 100.0% | 53.2% | 69.4% | 0 | 0 | 36/48 | 55.0% | 138.7/230.5 | $45.02 | -41.3 [-57.9, -27.2] |
| GPT-6.1 Terra low | 36 | 100.0% | 100.0% | 99.9% | 99.9% | 0 | 0 | 47/48 | 100.0% | 11.9/42.6 | $7.02 | +0.2 [-0.3, +0.6] |
| GPT-6.1 Terra medium | 36 | 100.0% | 100.0% | 100.0% | 100.0% | 0 | 0 | 48/48 | 100.0% | 14.3/33.5 | $8.38 | +0.3 [+0.0, +0.7] |
| Qwen3-VL 30B A3B | 36 | 97.2% | 72.3% | 63.7% | 67.7% | 177 | 85 | 48/48 | 96.7% | 52.1/195.1 | $1.37 | -26.1 [-30.9, -22.7] |
| Qwen3-VL 235B A22B | 36 | 88.9% | 81.7% | 67.8% | 74.1% | 110 | 64 | 48/48 | 86.7% | 72.0/103.3 | $1.34 | -24.0 [-32.4, -17.1] |

## Existing workflows

| Setting | Workflow | Correct arrows | Wrong arrows | Expected arrows | Branch labels | Seconds | Cost per read | Result |
|---|---|---:|---:|---:|---:|---:|---:|---|
| Sonnet 5.5 low | Company workflow, resized | 5 | 0 | 67 | 2/11 | 7.6 | $0.0228 | ok |
| Sonnet 5.5 low | Company workflow, full size | 47 | 0 | 67 | 11/11 | 18.0 | $0.0451 | ok |
| Muse Ember 1.1 medium | Company workflow, resized | 51 | 9 | 67 | 10/11 | 19.2 | $0.0030 | ok |
| Muse Ember 1.1 medium | Company workflow, full size | 0 | 0 | 67 | 0/11 | 0.3 | — | 400 |
| Muse Spark 1.3 Contributor | Company workflow, resized | 0 | 0 | 67 | 0/11 | 19.3 | $0.0012 | ok |
| Muse Spark 1.3 Contributor | Company workflow, full size | 0 | 0 | 67 | 0/11 | 1.1 | — | 400 |
| Haiku 5.5 medium | Company workflow, resized | 66 | 1 | 67 | 11/11 | 32.6 | $0.0050 | ok |
| Haiku 5.5 medium | Company workflow, full size | 63 | 2 | 67 | 10/11 | 23.9 | $0.0040 | ok |
| 6-Luna low | Company workflow, resized | 0 | 0 | 67 | 0/11 | 10.4 | $0.0019 | ok |
| 6-Luna low | Company workflow, full size | 45 | 3 | 67 | 6/11 | 28.1 | $0.0027 | ok |
| 6-Luna medium | Company workflow, resized | 38 | 1 | 67 | 5/11 | 20.7 | $0.0028 | ok |
| 6-Luna medium | Company workflow, full size | 55 | 8 | 67 | 9/11 | 48.9 | $0.0041 | ok |
| SubQ Savant 1.4 | Company workflow, resized | 0 | 0 | 67 | 0/11 | 292.1 | — | ReadTimeout |
| SubQ Savant 1.4 | Company workflow, full size | 13 | 12 | 67 | 0/11 | 92.8 | $0.0000 | ok |
| Qwen3.7 Flash | Company workflow, resized | 41 | 21 | 67 | 7/11 | 53.0 | $0.0014 | ok |
| Qwen3.7 Flash | Company workflow, full size | 38 | 19 | 67 | 7/11 | 46.8 | $0.0011 | ok |
| Qwen3.8 Max | Company workflow, resized | 0 | 0 | 67 | 0/11 | 343.6 | $0.1028 | ok |
| Qwen3.8 Max | Company workflow, full size | 44 | 23 | 67 | 8/11 | 342.9 | $0.1023 | ok |
| GPT-6.1 Terra low | Company workflow, resized | 67 | 0 | 67 | 11/11 | 30.1 | $0.0231 | ok |
| GPT-6.1 Terra low | Company workflow, full size | 0 | 0 | 67 | 0/11 | 6.7 | — | provider error |
| GPT-6.1 Terra medium | Company workflow, resized | 67 | 0 | 67 | 11/11 | 83.0 | $0.0282 | ok |
| GPT-6.1 Terra medium | Company workflow, full size | 0 | 0 | 67 | 0/11 | 6.9 | — | provider error |
| Qwen3-VL 30B A3B | Company workflow, resized | 10 | 48 | 67 | 0/11 | 280.2 | $0.0051 | ok |
| Qwen3-VL 30B A3B | Company workflow, full size | 14 | 128 | 67 | 0/11 | 177.4 | $0.0056 | ok |
| Qwen3-VL 235B A22B | Company workflow, resized | 26 | 48 | 67 | 0/11 | 291.6 | $0.0052 | ok |
| Qwen3-VL 235B A22B | Company workflow, full size | 26 | 46 | 67 | 2/11 | 394.5 | $0.0085 | ok |

## Same workflow through the direct Claude service

| Setting | Input | Correct arrows | Wrong arrows | Result |
|---|---|---:|---:|---|
| Sonnet 5.5 low direct | full size | 3 | 0 | ok |
| Sonnet 5.5 low direct | resized | 7 | 1 | ok |
| Haiku 5.5 medium direct | full size | 65 | 2 | ok |
| Haiku 5.5 medium direct | resized | 65 | 1 | ok |

## Reading and readiness

| Setting | Detected flowcharts | Attempt outcomes | Truncated replies |
|---|---:|---|---:|
| Sonnet 5.5 low | 38/38 | ok=38 | 0 |
| Muse Ember 1.1 medium | 37/38 | 400=1, ok=37 | 0 |
| Muse Spark 1.3 Contributor | 37/38 | 400=1, ok=37 | 0 |
| Haiku 5.5 medium | 38/38 | ok=38 | 0 |
| 6-Luna low | 38/38 | ok=38 | 0 |
| 6-Luna medium | 38/38 | ok=38 | 0 |
| SubQ Savant 1.4 | 32/38 | ReadTimeout=6, ok=32 | 0 |
| Qwen3.7 Flash | 38/38 | ok=38 | 0 |
| Qwen3.8 Max | 22/38 | ok=38 | 1 |
| GPT-6.1 Terra low | 37/38 | ok=37, provider error=1 | 0 |
| GPT-6.1 Terra medium | 37/38 | ok=37, provider error=1 | 0 |
| Qwen3-VL 30B A3B | 36/38 | ok=38 | 1 |
| Qwen3-VL 235B A22B | 34/38 | 429=1, ok=37 | 0 |

## Method

- Oracle’s image-reading prompt received the same file for every setting on each input. Generated diagrams were at most 1,750 pixels on the long edge. The company diagram was tested at 2,850 pixels and at its full 6,359 × 7,610 resolution, with JPEG encoding. The exact models and requested low or medium reasoning were used. Savant used its high default, and Qwen3.8 Max used the 0902 release.
- The generated answer keys specify node labels, arrow direction and any displayed branch label. Existing workflows use the earlier annotated references. The scorer excludes explicitly ambiguous reference arrows and allows close node-label matches on existing diagrams. Wrong arrows include reversed and unsupported arrows.
- The paired intervals resample diagrams within the generated layout families. Layout templates are shared, and the small existing-workflow group limits real-world generalization.
- Latency includes gateway time and applicable retries. Metered gateway costs are reported per 1,000 attempted diagrams with reported costs. Muse Ember uses an estimate from Meta token counts. Payment figures reflect the routes tested, with provider transport or validation errors recorded as failed attempts. Savant was on its free week. Usage probes are outside the figures.
- The real evidence is a single company workflow. The two public reference files returned HTTP 403 and were excluded from the comparison. Workflow recognition is measured on positive examples only. Automatic routing also needs evaluation on images without workflows.
- Ground truth was scored directly from the reference answers. No external judge graded the benchmark.

Provider documentation includes [SubQ Savant](https://docs.subq.ai/using-the-api/models/) and the [OpenRouter model catalog](https://openrouter.ai/api/v1/models).

## Test data

The [synthetic inputs and answer key](synthetic-inputs.zip) preserve the exact generated image bytes and SHA-256 checks. The [per-input scores](synthetic-scores.csv) record 468 outcomes. Real company inputs, answer keys, and model responses stay in approved private storage. Only their aggregate scores appear here.

## Runtime configuration

In the Brain runtime, set `BRAIN_WORKFLOW_VISION_MODEL` to
`anthropic-direct/claude-haiku-5-5` with the existing Anthropic credential.
The earlier benchmark used OpenRouter and repeated the company workflow
through native Anthropic. The production OpenRouter key rejects Haiku by
model policy, so the workflow reader uses the verified Anthropic route.
The general image reader identifies flowcharts, then the workflow reader
extracts their arrows at medium reasoning effort. When the workflow read fails,
the general read remains available and the source records a read warning.
Clear the optional setting to disable the second pass on rollback. Verify a
generated workflow and an ordinary image through the normal reader before
processing a larger batch.
