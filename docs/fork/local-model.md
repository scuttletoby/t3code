# Run a local model

In **Settings → Providers**, select the computer that will run the model and open
**Local model**. On a linked computer the download, storage and graphics card all
belong to that computer. Choose **Set up** next to the suggested model. Once it
says **Ready**, choose **Local model** in a new thread and send your first message.

Setup supports Windows and Linux on x64 with an NVIDIA card and a compatible
driver. Setup checks the card, free memory and remaining disk space. It needs the system archive tool
and, on Windows, the Microsoft Visual C++ x64 runtime. It checks that the
programs run before fetching weights.
You need a connection for the downloads. You do not need a cloud account or an
existing Pi installation.

## Which model to choose

Choose **Coding** (the default) or **Writing and questions**. Look for
**Suggested for this computer**. You can pick any available model. When a
choice is grey, its explanation tells you what is missing. Closing a game
or editor can free memory. Two smaller graphics cards cannot pool their memory.

Choose **Check again** after closing a program, freeing disk space or changing
cards. This only reads the computer and files. You can check while a model is
enabled, too. Stop it first to see the memory it was using. Turn it off to
choose another one. Only **Set up** or **Resume** saves a selection.

### How much free memory each model needs

Leave **Use all of this computer** off alongside an editor or game. Memory is in
GB (1,024 MB). Downloads are decimal GB for the weights alone. Setup counts the
programs and unpacking space too, and subtracts files and parts already there.

Some models have more than one setting. The more of the model is on the graphics
card, the faster it writes. T3 starts the first setting in the table that fits
the memory that is free at that moment.

| Model                                                                     | Good for                                             | Download | Context | On the CPU      | Graphics free: beside programs / whole computer |               RAM free | Numbers    |
| ------------------------------------------------------------------------- | ---------------------------------------------------- | -------: | ------: | --------------- | ----------------------------------------------: | ---------------------: | ---------- |
| [Qwen3.5 4B](https://huggingface.co/Qwen/Qwen3.5-4B) Q4_K_M               | Short questions and drafts                           |   2.7 GB |     32k | llama.cpp picks |                                           3 / 3 |                      6 | Estimate   |
| [Qwen3.5 9B](https://huggingface.co/Qwen/Qwen3.5-9B) Q4_K_M               | Writing, questions and simple edits only             |   5.7 GB |     64k | nothing         |                                       8.1 / 7.1 |                      6 | Measured   |
|                                                                           | The pick beside a large editor                       |          |         | all FFN layers  |                                       4.2 / 4.2 |                    8.5 | Measured   |
| [Qwen3.6 35B A3B](https://huggingface.co/Qwen/Qwen3.6-35B-A3B) UD-IQ3_XXS | First drafts of tests                                |  13.2 GB |     64k | 10 MoE layers   |                                       12.5 / 12 |                    8.7 | Measured   |
|                                                                           |                                                      |          |         | 17 MoE layers   |                                     10.6 / 10.1 |                     11 | Measured   |
|                                                                           | An 8 GB card with nothing else on it                 |          |         | 24 MoE layers   |                                       8.5 / 7.5 |                   12.2 | Measured   |
|                                                                           | Beside other programs, with much RAM                 |          |         | 36 MoE layers   |                                         5.5 / 5 |                   15.5 | Calculated |
| [Qwen4 35B A3B](https://huggingface.co/Qwen/Qwen4-35B-A3B) UD-IQ2_S       | Coding                                               |  25.5 GB |     64k | 10 MoE layers   |                                     13.7 / 12.7 |                    9.6 | Measured   |
|                                                                           |                                                      |          |         | 17 MoE layers   |                                     11.7 / 10.7 |                   12.1 | Measured   |
|                                                                           | Coding with other programs open                      |          |         | 36 MoE layers   |                                       6.4 / 5.4 |                   15.5 | Calculated |
| Qwen4 35B A3B UD-IQ4_XS                                                   | Coding with less compression                         |  32.0 GB |     64k | llama.cpp picks |                                           9 / 7 | 21 (19 whole computer) | Estimate   |
| [Qwen3.8 27B](https://huggingface.co/Qwen/Qwen3.8-27B) UD-IQ3_XXS         | Writing, questions and code on 12 or 16 GB cards     |  10.9 GB |     32k | llama.cpp picks |                                         10 / 10 |                     10 | Estimate   |
| Qwen3.8 27B UD-Q5_K_XL                                                    | Longer documents, questions and code on a 24 GB card |  21.0 GB |     64k | llama.cpp picks |                                         20 / 20 |                     14 | Estimate   |

- **Measured:** we ran the model with this setting and read its memory use.
- **Calculated:** llama.cpp worked the numbers out. Nobody has run this setting yet.
- **Estimate:** never loaded in our trials. Qwen4 UD-IQ4_XS is listed below the
  measured 35B models for that reason, so it is not suggested ahead of them.

The graphics column is what the model used plus a part of the card that stays
free: 1.5 to 2 GB beside other programs, 0.5 to 1 GB with **Use all of this
computer**. The 9B setting beside an editor uses its measured peak with nothing
added. The RAM column is the most the model used plus 4 GB that stays free for
you. More RAM cannot replace the graphics card.

### What we checked

The links above show the publisher’s evidence for the tasks. All choices use the
Apache 2.0 licence. The [model list](../../packages/provider-pi/src/server/fork/catalog.ts)
pins the Unsloth releases, file sizes and SHA-256 checksums.

All runs used a 16 GB RTX 5070 Ti and a 64k context. Memory use should be close
on other NVIDIA cards. Speed will not be.

| Model and setting             |   Graphics memory used | RAM used                 | Writing (tokens per second) |
| ----------------------------- | ---------------------: | ------------------------ | --------------------------: |
| Qwen3.5 9B, whole card        |                 6.6 GB | 1.5 GB (November)        |                     114–123 |
| Qwen3.5 9B, FFN on the CPU    | 3.9 GB, 4.2 GB at peak | 4.5 GB                   |                       18–19 |
| Qwen3.6 35B, 10 layers        |                11.0 GB | 3.7–4.7 GB               |                     110–117 |
| Qwen3.6 35B, 17 layers        |                 9.1 GB | 6.0 GB, one short prompt |                         104 |
| Qwen3.6 35B, 24 layers        |                 7.0 GB | 7.2 GB (November)        |                       57–64 |
| Qwen3.6 35B, 36 layers        |      4.0 GB calculated | 9.9–11.5 GB calculated   |                     not run |
| Qwen4 35B UD-IQ2_S, 10 layers |                11.7 GB | 3.6–5.6 GB               |                       94–97 |
| Qwen4 35B UD-IQ2_S, 17 layers |                 9.7 GB | 6.1 GB, one short prompt |                          83 |
| Qwen4 35B UD-IQ2_S, 36 layers |      4.4 GB calculated | 10.0–11.6 GB calculated  |                     not run |

- For 17 and 24 layers the RAM limit also counts the growth seen while the
  10-layer run worked: 1 GB for Qwen3.6 and 2 GB for Qwen4.
- The rows marked November come from an earlier trial with an older llama.cpp.
- The 9B on both settings and both 35B models at 10 layers passed five of five
  small Pi tasks. Dense 7–9B models failed our wider coding trial, so check every
  edit.
- Not tried yet: any model beside a real Unreal Editor.
- On Windows, setup checks free RAM and free graphics memory, but not committed
  memory. Without a mapped file, Windows counts the model’s RAM and graphics
  memory together there, so a small page file can still stop a start.

### How the model is started

llama.cpp runs with one slot, flash attention, a q8_0 KV cache, at most 512 MB
of prompt cache and 8 context checkpoints. Models that are partly in RAM load
without a mapped file (`--load-mode none`), because Windows otherwise pulls the
whole file into memory for a moment. Measured and calculated settings start with
exactly the split in the table. For estimates, llama.cpp picks the split with
`--fit`. On Windows it does not see what other programs hold on the card, so T3
adds that to the part it must leave free.

### Not available yet

- Pictures are unavailable. Pi sends text only and setup does not fetch or
  load a picture adapter. Supporting pictures needs a verified adapter,
  its own disk and memory allowance and a working end-to-end test.
- AMD and CPU-only computers need separate runtime support. The Windows
  Vulkan archive still needs a matching device and memory check, launch
  settings and a trial. CPU-only setup needs its own build and RAM limits.
  The current launcher selects a single NVIDIA CUDA device.

If an older choice disappears from the list, go back to setup and choose
another. T3 keeps the previous files and never picks a replacement for you.

Each cold start checks free memory. If it is too low, close a large program
and send another message, or turn the provider off and choose the smaller model. The selection
never changes automatically. **Stop model** releases the model and keeps the
provider ready for another message. It also stops after five quiet minutes.

## Tools and recovery

New local threads start in **Supervised**. Reads and searches can reach outside
the project. Check edits and commands before approving them. You can change the
permission mode. Pi runs commands with PowerShell on Windows and Bash on Linux.
When T3 tools are available, Pi can find more through `tool_search`. This setup
uses its own Pi folder. It does not import your personal Pi settings, skills or
MCP servers. There is no separate web search service.

Use **Pause download** or **Turn off** to keep files for later. Return to setup
and choose **Resume** after a network interruption or after freeing disk space.
Setup verifies file lengths and SHA-256 checksums, retries from partial files
when the source supports it, and replaces damaged downloads. A failed checksum
on a new download requires another resume. Turning off keeps the files on disk.

On restart T3 reuses the unpacked programs and verified files without a new
download. If a file changes or loses its verification record, T3 checks it again.
After an abrupt exit, llama.cpp unloads the model after ten idle minutes but can
keep listening. The next local provider startup stops a leftover server only
when its recorded owner is gone and the executable, process ID and start time
match. Cleanup leaves the model files in place.
