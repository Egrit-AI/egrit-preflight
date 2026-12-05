# Three Jetson AI design decisions

Three five-minute exercises for someone moving from their first image classifier to a deployment decision. Use a pencil or a spreadsheet. All numbers below are invented teaching data. No model, board, account or installation is needed.

## 1. Which model would you ship?

Imagine a Jetson Orin Nano sorting Earth-observation images. Your application requires at least 90 correct classifications per 100 images and a 95th-percentile latency of at most 50 ms. In other words, at least 95% of images must finish within the time budget. Assume the same images, preprocessing, runtime, batch size of one and 15 W power mode for both candidates.

| Candidate | Correct out of 100 | 95th-percentile time | Cloudy images incorrectly kept out of 20 cloudy images |
|---|---:|---:|---:|
| Small | 91 | 38 ms | 5 |
| Large | 95 | 68 ms | 1 |

Pick a candidate. Now raise the budget to 75 ms and add a requirement to keep at most two cloudy images out of 20. Would you change your decision?

**Worked answer.** Small meets both original requirements. Large meets the revised requirements and rejects more cloudy images. If you keep the 50 ms limit and add the cloud requirement, neither qualifies. Record which requirement failed before spending time optimising.

## 2. What did the benchmark time?

Your application promises an answer within 50 ms from the arrival of an image. A colleague measures 32 ms inside the model and calls it done. On one frame you also observe 9 ms decoding, 8 ms resizing and 6 ms writing the result. The stages run one after another.

**Try it.** Draw the boundary around what the user waits for. Does this frame meet the deadline? What could you conclude about the whole run?

**Worked answer.** The frame took 55 ms end to end and missed its deadline. One frame cannot establish the 95th percentile. Timestamp arrival and completion for each frame in a representative replay and compute the percentile across those durations. Log cold-start timing separately. Record the board, power mode, software versions and model identifier so someone can repeat the comparison.

## 3. Did fine-tuning earn its place?

The small model from exercise 1 struggles with cloudy scenes. You fine-tune it on additional labelled scenes. On a separate validation set it keeps only two of 20 cloudy images, but it also starts discarding more clear scenes.

**Try it.** Before opening the final test set, write down how many cloudy images may be kept, how many clear ones may be discarded, and the latency budget. What comparison would justify replacing the original model?

**Worked answer.** Freeze those criteria. Keep scenes from the same acquisition together when splitting data. Compare both model versions on the same untouched test scenes, with the same preprocessing and target settings. Count both kinds of error and measure end-to-end latency. The validation result alone leaves the release decision open.

## Repeat with your own model

Copy this line for each candidate. Mark every result as measured or illustrative and leave unknowns blank.

| Model/version | Board and runtime | Power mode | Dataset/split | Input and preprocessing | Correct/total | Error counts by type | End-to-end p95 | Release decision and reason |
|---|---|---|---|---|---|---|---|---|
| | | | | | | | | |

For board setup, use [NVIDIA's Jetson getting-started guide](https://developer.nvidia.com/embedded/learn/getting-started-jetson). For an inference example to adapt, see [Hello AI World](https://github.com/dusty-nv/jetson-inference). To describe the intended software environment, see the [declared Orin Nano target](target-orin-nano-jetpack-6.2.json). A target record identifies the intended configuration. Timing and prediction quality come from running the workload.
