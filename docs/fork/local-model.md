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

### Estimated requirements

Leave **Use all of this computer** off alongside an editor or game. The table
shows the suggested computer size and the minimum free memory in that mode.
Memory is in GB (1,024 MB). The graphics check uses the exact MB reported by
the driver. Downloads are decimal GB for the weights alone. Setup counts the
programs and unpacking space too, and subtracts files and parts already there.

| Model                                                                     | Good for                                             | Download | Context | Graphics / RAM installed | Graphics / RAM free |
| ------------------------------------------------------------------------- | ---------------------------------------------------- | -------: | ------: | -----------------------: | ------------------: |
| [Qwen3.5 4B](https://huggingface.co/Qwen/Qwen3.5-4B) Q4_K_M               | Short questions and drafts                           |   2.7 GB |     32k |                   4 / 16 |               3 / 6 |
| [Qwen3.5 9B](https://huggingface.co/Qwen/Qwen3.5-9B) Q4_K_M               | Writing, questions and simple edits only             |   5.7 GB |     32k |                   4 / 16 |             3.5 / 9 |
| [Qwen3.6 35B A3B](https://huggingface.co/Qwen/Qwen3.6-35B-A3B) UD-IQ3_XXS | First drafts of tests on a smaller computer          |  13.2 GB |     64k |                   8 / 16 |              7 / 12 |
| [Qwen4 35B A3B](https://huggingface.co/Qwen/Qwen4-35B-A3B) UD-IQ2_S       | Coding with other programs open                      |  25.5 GB |     64k |                   8 / 32 |              6 / 17 |
| Qwen4 35B A3B UD-IQ4_XS                                                   | Coding with less compression                         |  32.0 GB |     64k |                  10 / 32 |              9 / 21 |
| [Qwen3.8 27B](https://huggingface.co/Qwen/Qwen3.8-27B) UD-IQ3_XXS         | Writing, questions and code on 12 or 16 GB cards     |  10.9 GB |     32k |                  12 / 16 |             10 / 10 |
| Qwen3.8 27B UD-Q5_K_XL                                                    | Longer documents, questions and code on a 24 GB card |  21.0 GB |     64k |                  24 / 32 |             20 / 14 |

**Use all of this computer** also lets the larger Qwen4 run on an 8 GB
card with 7 GB free and 19 GB of RAM free. It keeps 1 GB of graphics memory
in reserve instead of 2 GB. Other choices keep their limits. With 64 GB
of RAM the same list applies. More RAM cannot replace the graphics card.

### What we checked

The links above show the publisher’s evidence for the tasks. We have yet to
compare all seven choices in a single trial. All use the Apache 2.0 licence.
The [model list](../../packages/provider-pi/src/server/fork/catalog.ts) pins
the Unsloth releases, file sizes and SHA-256 checksums.

- In our November trial on a 16 GB RTX 5070 Ti, Qwen3.6 at 64k with 24 expert
  layers on the CPU used 6.6–7 GB of graphics memory and 7.2 GB of RAM.
  Setup lets llama.cpp decide the split, so even this row is an estimate.
- Dense 7–9B models failed our coding trial. Check every edit. With about
  4 GB of graphics memory and 10 GB of RAM free beside a large editor,
  the 9B model is an estimated fit. We have no measurement for that workload.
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
