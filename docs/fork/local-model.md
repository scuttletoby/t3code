# Run a local coding thread

In **Settings → Providers**, select the computer that will run the model and open
**Local model**. On a linked computer the download, storage and graphics card all
belong to that computer. Choose **Set up** next to the suggested model. Once it
says **Ready**, choose **Local model** in a new thread and send your first message.

Setup supports Windows and Linux on x64 with an NVIDIA card and a compatible
driver. Setup checks the card, installed memory and remaining disk space. You
can set up the model while a game is running. It needs the system archive tool
and, on Windows, the Microsoft Visual C++ x64 runtime. It checks that the
programs run before fetching weights.
You need a connection for the downloads. You do not need a cloud account or an
existing Pi installation.

## Which model to choose

Leave **Use all of this computer** off when working alongside an editor or game.
The suggestion uses the free memory at setup. Estimates may change after hardware
testing. The sizes below cover the weights. Setup also counts the programs and
room to unpack them.

| Choice                  | Download | Context | When to pick it                                  |
| ----------------------- | -------: | ------: | ------------------------------------------------ |
| Qwen4 35B A3B UD-IQ2_S  |  25.6 GB |     64k | Leave room for other programs                    |
| Qwen4 35B A3B UD-IQ4_XS |  32.1 GB |     64k | Use more memory with other large programs closed |
| Qwen3.5 9B Q4_K_M       |   5.7 GB |     32k | Small, simple changes only                       |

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
