from collections import Counter
from math import lcm
import os

WINDOW_VERSION = 1
WINDOW_WIDTHS = (2, 3, 4)
OVERLAP_SCALE = lcm(*range(1, 2 * max(WINDOW_WIDTHS) + 1))


def windows(first: int, last: int, count: int | None) -> list[tuple[int, int]]:
    """Enumerate native order or choose a strict subset by coverage and overlap."""
    candidates = [(start, start + width - 1) for width in WINDOW_WIDTHS
                  for start in range(first, last - width + 2)]
    if count is None or count >= len(candidates):
        return candidates

    masks = {pair: ((1 << (pair[1] - pair[0] + 1)) - 1) << (pair[0] - first)
             for pair in candidates}
    overlap = dict.fromkeys(candidates, 0)
    by_width = Counter()
    covered = 0
    chosen = []

    def rank(pair):
        width = pair[1] - pair[0] + 1
        return (-(masks[pair] & ~covered).bit_count(), by_width[width], overlap[pair], pair[0], width)

    for _ in range(count):
        pair = min(masks, key=rank)
        mask = masks.pop(pair)
        covered |= mask
        by_width[mask.bit_count()] += 1
        chosen.append(pair)
        for other, other_mask in masks.items():
            intersection = (mask & other_mask).bit_count()
            if intersection:
                union = (mask | other_mask).bit_count()
                # The common denominator makes ties exact for every possible width.
                overlap[other] = max(overlap[other], intersection * (OVERLAP_SCALE // union))
    return chosen


def snapshot(raw):
    from auto_clip.config import AppConfig, ConfigSnapshot, freeze_config

    data = AppConfig.model_validate(raw["config"]).model_dump(mode="json")
    for profile in ("asr_default", "asr_gpu"):
        data["profiles"][profile]["options"]["model_path"] = ".cache/models/faster-whisper-base.en"
    data["roles"]["asr"] = "asr_default"
    data["profiles"]["asr_default"]["options"].update(device="cpu", compute_type="int8",
                                                        cpu_threads=min(4, os.cpu_count() or 1))
    data["execution"].update(max_active_jobs=1, max_encode_jobs=1, max_prepare_concurrency=1,
                             job_timeout_s=7200)
    data["output"]["video_encoder"] = "libx264"
    return freeze_config(AppConfig.model_validate(data)).with_editing_strategy("enhanced")
