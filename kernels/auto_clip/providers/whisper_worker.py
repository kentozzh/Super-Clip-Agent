"""Private JSON-lines inference child. No credentials, network or application logs."""

import contextlib
import json
import os
import sys


def main() -> None:
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    model = None
    loaded_key = None
    for line in sys.stdin:
        try:
            request = json.loads(line)
            options = request["options"]
            key = (
                request["fingerprint"],
                options["model_path"],
                options["device"],
                options["compute_type"],
                options["device_index"],
                options["cpu_threads"],
            )
            with contextlib.redirect_stdout(sys.stderr):
                if model is None or loaded_key != key:
                    from faster_whisper import WhisperModel

                    model = WhisperModel(
                        options["model_path"],
                        device=options["device"],
                        device_index=options["device_index"],
                        compute_type=options["compute_type"],
                        cpu_threads=options["cpu_threads"],
                        num_workers=1,
                        local_files_only=True,
                    )
                    loaded_key = key
                segments, info = model.transcribe(
                    request["audio_path"],
                    language="en",
                    beam_size=options["beam_size"],
                    word_timestamps=True,
                    condition_on_previous_text=False,
                    vad_filter=False,  # Keep original audio time; existing Silero protects speech.
                )
                result = {
                    "duration": info.duration,
                    "segments": [
                        {
                            "start": item.start,
                            "end": item.end,
                            "text": item.text,
                            "words": [
                                {
                                    "word": word.word,
                                    "start": word.start,
                                    "end": word.end,
                                    "probability": word.probability,
                                }
                                for word in item.words or ()
                            ],
                        }
                        for item in segments
                    ],
                }
        except Exception:  # noqa: BLE001 -- isolation boundary; never serialize native errors
            # Native/CUDA exceptions can contain paths and user input; never serialize them.
            result = {"error": "local_asr_failed"}
        print(json.dumps(result, allow_nan=False, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
