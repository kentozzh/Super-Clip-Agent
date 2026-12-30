# Super Clip Agent

English | [Simplified Chinese](README-zh.md)

Super Clip Agent is a desktop editor for short drama series. Select a folder of numbered episodes or request a download by title, then describe the edit in Chinese. The app previews the plan and saves verified MP4 files on your computer.

**Already have the desktop ZIP?** Follow the [quick start](#quick-start) and try the [five-episode example](#worked-example). **Working from source?** Start with the [offline tests](#development). This repository distributes source code. The desktop runtime, model weights and release ZIPs are separate.

## Features

| Goal | Mode | What you get |
| --- | --- | --- |
| Save episodes for later | Download only | Verified episodes from an available source. No editing job runs. |
| Combine consecutive episodes | Montage | One montage per selected group of 2 to 4 consecutive episodes. |
| Share a short scene | Standalone highlight | A standalone highlight without a full episode attached. |
| Lead into an episode | Highlight followed by a full episode | A highlight followed by the full episode where it starts. The highlight must start at least 15 seconds into that episode. |

Request both highlight variants to use the same selection for two exports. The preview shows an upper bound. If too few scenes pass review, the batch may deliver fewer files.

## Security and privacy

- **Before sending a request**, check the planning endpoint and the selected folder name. The planner receives recent conversation content and the folder name. Planning can incur charges even if you cancel the edit.
- **Before confirming production**, make sure you have permission to process the footage and send excerpts and story information to the editing service. Editing uses Bailian and is billed separately. Any cost shown is an estimate based on available usage data.
- Transcription and encoding run locally on the CPU. The speech model targets English dialogue. Windows uses the enhanced montage pipeline with Paddle OCR. macOS uses the original montage pipeline.
- Keys and passwords entered in the UI last for the current session. The app stores settings, paths, conversation history, download records and job receipts locally. Keep private mappings, credentials and footage out of Git.

## Quick start

Use a trusted build for your platform. Keep the entire extracted folder together. The bundle includes Electron, Python, FFmpeg, FFprobe, PyMySQL, the download and editing engines, and speech recognition and voice activity detection models.

| Platform | Archive | Launch |
| --- | --- | --- |
| Windows x64 | `SuperClip-1.1.3-Windows-x64.zip` | Extract to a short path and run `SuperClip/Super Clip.exe`. Keep `resources` in place. |
| macOS 14+ / Apple silicon | `SuperClip-1.1.3-macOS-arm64.zip` | Extract with Archive Utility and move `Super Clip.app` to Applications. |
| macOS 14+ / Intel | `SuperClip-1.1.3-macOS-x64.zip` | Follow the same Mac steps. |

The Mac build is unsigned and has not been notarized. macOS may block the first launch.

The current interface is in Chinese. This guide translates the controls into English and identifies them by icon or position.

1. Open **Settings** using the gear icon in the header. For the default Bailian planner, leave `qwen-plus` selected and enter a key, or set `DASHSCOPE_API_KEY` before launch. The default endpoint allows the editor to share that key.
2. Expand **Local storage and YC source** to change the input and output folders. Use writable absolute paths and leave YC blank for local footage. Click **Save settings**, the primary button at the bottom.
3. Reopen Settings and click **Check configuration** beside the save button. Verify that the download engine and built-in CPU editor are available and that both keys are loaded. You can ignore the missing YC configuration for local files. This check does not validate a remote login or account balance.

## Worked example

Turn five local episodes into one highlight followed by its complete starting episode. The following file names are synthetic. Supply your own authorized footage.

1. Put `E001.mp4` through `E005.mp4` in a folder named `Demo`. Click the plus button below the message box and select that folder.
2. Copy the five-episode prompt from the worked example in the [Chinese guide](README-zh.md) and click the up arrow to send it. Here is its English translation.

   > Use all 5 episodes in the selected folder. Save 1 video that opens with a highlight and then plays the entire episode where the highlight begins. Skip downloads, standalone highlights and montages.

3. Check that the preview shows 5 episodes, a maximum of 1 output and only the highlight followed by a full episode. If the scope is wrong, choose **Cancel plan** and revise the request. Cancellation keeps saved source copies.
4. To proceed with paid editing, choose **Confirm charges and start** and leave the app running. When the job finishes, open **My videos** using the film icon in the header. Click the button beside the filename to reveal the file in its folder.
5. A successful run produces one file whose name ends in `01.mp4`. Play through the transition and check that the full episode starts at its beginning, the dialogue stays in sync and the ending is intact. The selected episode depends on the footage.

For a download and montage, start a new conversation without an attached folder. Choose the first preset, enter the full series title and change the request to download the first 5 episodes and make 1 montage. Check the title, language and episode range before approving any repeat download.

## Input and output

Process one series per request. Use 1 to 200 consecutive MP4 or MOV episodes with the episode number at the end of each file stem. Montages need at least two episodes. Allow disk space for copies, temporary renders and exports.

| Location | Contents |
| --- | --- |
| Source folder under `Super Clip` in the system videos folder | Downloads and staged copies of local episodes, grouped by task |
| Output folder under `Super Clip` in the system videos folder | Final MP4s grouped by series and batch. Each export passes an audio and video decode check. |
| `download` and `local-jobs` in the app user data directory | Download ledger, plans, working files and receipts |

The default source and output folders have Chinese names. You can see their exact paths in Settings.

The app keeps its own records. For files saved by an older workbench or a separate downloader, select the existing folder to avoid another download. Check unfinished legacy jobs in the original workbench.

## Configuration

### Models

The planner also accepts an OpenAI Chat Completions compatible endpoint that returns JSON. Enter its key separately and supply a Bailian editing key. For editing, an explicit key takes precedence, followed by the planner key at the default Bailian endpoint, then `DASHSCOPE_API_KEY`. Initial planner settings can come from `SUPER_CLIP_MODEL` and `SUPER_CLIP_ENDPOINT`.

### Optional YC source

Complete these steps only if you use YC.

1. Copy the [fictional mapping example](config/yc-schema.example.json) to `.super-clip/yc-schema.local.json` under your home directory, or point `YC_SCHEMA_FILE` to an absolute path outside the repository. Move the mapping separately when switching computers.
2. Keep the JSON keys. In `catalog`, supply the table, primary key, display name, episode total and language. In `parts`, supply the table, parent reference, sequence number, file URL column and playlist URL column. Use identifiers of up to 64 ASCII letters, digits or underscores, starting with a letter or underscore. Keep passwords out of this file.
3. Use a read-only connection in Settings or set `YC_HOST`, `YC_PORT` (default `3306`), `YC_DATABASE`, `YC_USER` and `YC_PASSWORD`. Windows can also use an existing protected configuration for the current account. With a manual connection, table names entered in Settings take priority over `YC_TITLE_TABLE` and `YC_EPISODE_TABLE`, followed by the mapping.

## Troubleshooting

| Symptom | What to do |
| --- | --- |
| The folder is rejected | Check for gaps, duplicate numbers and mixed series. Select the folder containing the video files directly. |
| A previous download is detected | Choose **Confirm repeat download** only if you want another copy. Otherwise use the existing folder. |
| The app closes during production | Open **Conversation history** using the history icon and choose **Check original batch** when offered. Check receipts and files before starting another paid job. |
| A batch finishes with missing clips | Review verified files and reported issues. Check disk space and eligible scenes. Replan only what is missing. |

## Development

From the repository root, use Node.js 22+ with FFmpeg and FFprobe on `PATH`. Run the offline tests before preparing a desktop runtime. They use test doubles and synthetic media and require no model key.

```sh
node --test tests/*.test.cjs
node --test kernels/download/tests/offline.mjs
```

Expect zero failed tests. To launch the desktop app from source, install dependencies with `npm install`. Under `.build/runtime`, prepare the directory for your platform (`win32-x64`, `darwin-arm64` or `darwin-x64`). It needs the bundled Python, native libraries, media tools and models. If you used the assembly script below, copy the contents of `common/.cache/models` into the platform directory's `.cache/models` for development. Run `npm start` to launch Electron 45.8.3 via `src/main.cjs`.

### Building desktop archives

Use Windows PowerShell with Python 3.11+, Pillow and `curl.exe`. Prepare the external runtime installations first. `MAAC_HOST` points to the host runtime with its interpreters, native packages, tools and models. `SHORT_SKILL` provides the download dependencies unless `.build/yc-lib` is available. Check `tools/assemble.py` for the expected layout.

```powershell
.\tools\fetch.ps1
python tools/runtime_assets.py
python tools/assemble.py
python tools/check_macos.py
python tools/package.py --fresh
```

The scripts verify Electron archives and pinned dependencies, stage the runtimes and check Mac binary architectures and library names. Find the ZIPs and `SHA256SUMS.txt` in `dist`. Omit `--fresh` to reuse the base archives for app-only changes. For an offline native check, run `tools/check_native.py` with the bundled Python from `resources/runtime`, put its `bin` on `PATH`, set `PYTHONPATH` to the absolute `resources/app/kernels` directory and unset `DASHSCOPE_API_KEY`.

`src/local.cjs` manages planning, job queues and receipts. `kernels/worker.py` runs the two editing engines. The download scripts come from short-download-skill. The auto_clip, clipper, phasezero and workbench modules come from Multi-Auto-Clip.

## Changelog

- **1.1.3** ignores the download cache when identifying a series and records average transfer speed and disconnect retries per task. Mac builds include the MP4 numbering and temporary path fixes.
- **1.1.2** shortens temporary paths for highlight review on Windows.
- **1.1.1** corrects the first episode number in MP4 previews. Cancel and regenerate unconfirmed plans from older builds.

## License and support

The project code is licensed under [Apache-2.0](LICENSE). Third-party software, model weights and media remain subject to their respective terms.

Use the repository's **Issues** tab for bug reports. Include the app version, operating system, CPU architecture, reproduction steps and a sanitized error excerpt. Remove keys, connection details, private paths, source URLs and real footage.
