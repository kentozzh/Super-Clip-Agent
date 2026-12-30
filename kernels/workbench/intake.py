"""Private, ordered series intake. No credentials or origin URLs in published metadata."""

import hashlib
import io
import json
import math
import os
import re
import stat
import subprocess
import time
from pathlib import Path, PureWindowsPath
from uuid import uuid4
from zipfile import ZipFile

MAX_FILE = 500_000_000
MAX_TOTAL = 50_000_000_000
MAX_SHEET = 5 * 1024**2


class Gate(ValueError):
    """Safe to show to the operator."""


class Changed(Gate):
    def __init__(self, index):
        super().__init__(f"第 {index} 集内容已变更，请补传")
        self.index = index


class _LinkError(Gate):
    def __init__(self, index, message):
        super().__init__(message)
        self.index = index


def stamp(data):
    return hashlib.sha256(
        json.dumps(
            data, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()


def count(n):
    return sum(max(0, n - i) for i in (1, 2, 3))


def safe(value):
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")[:120].rstrip(" .")
    return "_" + s if PureWindowsPath(s).is_reserved() else (s or "未命名")


def draft(title, first, names, manual=False, source="files"):
    title = title.strip()
    if not title or not title.isprintable() or len(title) > 200:
        raise Gate("请填写有效剧名（最多 200 字）")
    if (
        not 1 <= len(names) <= 200
        or type(first) is not int
        or first < 0
        or first + len(names) > 2**53
    ):
        raise Gate("须有 1 至 200 集，集号须为小于 2⁵³ 的非负整数")
    if any(
        not name.isprintable()
        or re.search(r'[<>:"/\\|?*]', name)
        or PureWindowsPath(name).is_reserved()
        or Path(name).suffix.lower() not in (".mp4", ".mov")
        for name in names
    ):
        raise Gate("文件名无效，仅支持 MP4 或 MOV")
    if not manual and len(names) > 1:
        numbers = [re.findall(r"\d+", Path(name).stem) for name in names]
        if not all(numbers) or any(len(n[-1]) > 16 for n in numbers):
            raise Gate("无法确定集序，请手动确认")
        pairs = sorted(
            (int(n[-1]), name) for name, n in zip(names, numbers, strict=True)
        )
        for i, (num, _) in enumerate(pairs):
            if num != pairs[0][0] + i:
                raise Gate(f"文件编号不连续或重复，请核对第 {pairs[0][0] + i} 集")
        names = [name for _, name in pairs]
    return {
        "title": title,
        "first": first,
        "source": source,
        "episodes": [
            {
                "episode_index": i,
                "episode_id": f"ep-{i}",
                "original": name,
                "name": name,
            }
            for i, name in enumerate(names, first)
        ],
    }


def meta(plan):
    return {
        "episodes": [
            {
                "episode_id": e["episode_id"],
                "episode_index": e["episode_index"],
                "file_index": i,
            }
            for i, e in enumerate(plan["episodes"])
        ]
    }


def valid(plan):
    seen = {}
    errors = []
    if len(plan["episodes"]) < 2:
        errors.append("A 至少需要 2 集")
    for e in plan["episodes"]:
        if "sha256" not in e:
            continue
        i = e["episode_index"]
        key = e["sha256"]
        if key in seen:
            errors.append(f"A 第 {i} 集与第 {seen[key]} 集内容相同")
        else:
            seen[key] = i
    return errors


def urls(title, first, lines, sheet=False):
    from auto_clip.media.download import DownloadError, parse_url

    names = []
    items = []
    for value in lines.splitlines():
        if not value.strip():
            continue
        index = first + len(items)
        try:
            addr = parse_url(value.strip(), index)
        except DownloadError:
            raise _LinkError(index, f"第 {index} 集直链无效") from None
        if str(addr) in items:
            raise _LinkError(index, f"第 {index} 集与第 {first + items.index(str(addr))} 集直链重复")
        items.append(str(addr))
        name = Path(addr.path.replace("\\", "/")).name
        ext = Path(name).suffix.lower()
        if sheet:
            name = f"{safe(title)} - EP{index:02}.mp4"
        elif ext not in (".mp4", ".mov") or not name.isprintable() or len(name) > 120:
            name = f"EP{index:02}.mp4"
        names.append(safe(name))
    return draft(title, first, names, True, "xlsx" if sheet else "urls"), items


def read_sheet(data):
    ready, errors = read_sheet_details(data)
    return [(plan, links) for plan, links, _ in ready], {
        title: message for title, (message, _) in errors.items()
    }


def read_sheet_details(data):
    """Read the first worksheet, retaining physical row numbers for each group."""
    from auto_clip.media.episode_sheet import HEADERS, _episode_index
    from openpyxl import load_workbook

    if not 0 < len(data) <= MAX_SHEET:
        raise Gate("XLSX 文件不得超过 5 MiB")
    groups = {}
    errors = {}
    try:
        with ZipFile(io.BytesIO(data)) as z:
            if sum(e.file_size for e in z.infolist()) > 32 * 1024**2:
                raise Gate("工作簿解压后过大")
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
        try:
            sheet = book.worksheets[0]
            sheet.reset_dimensions()
            rows = sheet.iter_rows(values_only=True)
            head = next(rows, ())
            if tuple(head[:3]) != HEADERS or any(v is not None for v in head[3:]):
                raise Gate("首行须依次为短剧名、短剧集号、video_url")
            for n, row in enumerate(rows, 2):
                if n > 10001:
                    raise Gate("工作表超过 10,000 行数据")
                if not any(v is not None for v in row):
                    continue
                if (
                    len(row) < 2
                    or any(v is not None for v in row[3:])
                    or not isinstance(row[0], str)
                    or not row[0].strip()
                    or row[0].startswith("=")
                ):
                    raise Gate(f"第 {n} 行格式错误")
                title = row[0].strip()
                group = groups.setdefault(title, {})
                link = row[2] if len(row) > 2 else None
                try:
                    i = _episode_index(row[1], n)
                    if (
                        i in group
                        or not isinstance(link, str)
                        or not link.strip()
                        or len(link.splitlines()) != 1
                    ):
                        raise ValueError
                    group[i] = (link, n)
                except ValueError:
                    errors[title] = (f"第 {n} 行集号或直链错误", n)
        finally:
            book.close()
    except Gate:
        raise
    except Exception:  # noqa: BLE001 -- workbook parser messages can leak signed URLs
        raise Gate("无法读取 XLSX 文件，请核对格式") from None
    if not groups:
        raise Gate("未找到分集")
    ready = []
    for title, group in groups.items():
        if title in errors:
            continue
        indices = sorted(group)
        first = indices[0]
        problem_row = group[first][1]
        try:
            for expected, actual in enumerate(indices, first):
                if expected != actual:
                    problem_row = group[actual][1]
                    raise Gate("集号不连续")
            plan, links = urls(title, first, "\n".join(group[i][0] for i in indices), True)
            ready.append((plan, links, [group[i][1] for i in indices]))
        except _LinkError as exc:
            errors[title] = (str(exc), group[exc.index][1])
        except Gate as exc:
            errors[title] = (str(exc), problem_row)
    return ready, errors


def checksum(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def receive(folder, index, blocks, expected=None, observe=None, *, library=None):
    from .tail import repair

    if expected is not None and not 0 < expected <= MAX_FILE:
        raise Gate(f"第 {index} 集大小无效")
    dest = folder / f"{index}.media"
    if dest.exists():
        raise Gate(f"第 {index} 集已接收，请勿覆盖")
    temp = folder / (uuid4().hex + ".part")
    h = hashlib.sha256()
    n = 0
    header = b""
    prior = sum(f.stat().st_size for f in folder.glob("*.media"))
    try:
        with temp.open("xb") as out:
            for block in blocks:
                n += len(block)
                if (
                    n > MAX_FILE
                    or n + prior > MAX_TOTAL
                    or (expected is not None and n > expected)
                ):
                    raise Gate(f"第 {index} 集超出大小限制")
                if len(header) < 8:
                    header += block[: 8 - len(header)]
                if len(header) == 8 and header[4:] not in {
                    b"ftyp",
                    b"moov",
                    b"mdat",
                    b"wide",
                    b"free",
                    b"skip",
                }:
                    raise Gate(f"第 {index} 集不是 MP4 或 MOV")
                h.update(block)
                out.write(block)
                if observe:
                    observe(len(block))
            if n < 8 or (expected is not None and n != expected):
                raise Gate(f"第 {index} 集接收不完整")
            out.flush()
            os.fsync(out.fileno())
        digest = h.hexdigest()
        provenance = {}
        if repair(temp):
            provenance = {"original_sha256": digest, "original_size": n}
            n = temp.stat().st_size
            if not 0 < n <= MAX_FILE or n + prior > MAX_TOTAL:
                raise Gate(f"第 {index} 集超出大小限制")
            digest = checksum(temp)
        if library:
            duration = library.duration(folder.name, temp, index, digest, n)
            library.attach(temp, dest, index, n, digest)
        else:
            duration = probe(temp, index)
            os.link(temp, dest)
    finally:
        temp.unlink(missing_ok=True)
    dest.chmod(stat.S_IREAD)
    return {"size": n, "sha256": digest, "duration": duration, **provenance}


def bind_receipt(episode, receipt):
    episode["sha256"] = receipt["sha256"]
    if "original_sha256" in receipt:
        episode.update(original_sha256=receipt["original_sha256"], original_size=receipt["original_size"])


def probe(path, index):
    try:
        raw = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-protocol_whitelist",
                "file",
                "-f",
                "mov",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height:format=duration",
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            check=True,
            timeout=45,
        )
        data = json.loads(raw.stdout)
        seconds = float(data["format"]["duration"])
        if (
            all(data["streams"][0][k] > 0 for k in ("width", "height"))
            and math.isfinite(seconds)
            and seconds > 0
        ):
            return seconds
    except (OSError, ValueError, IndexError, KeyError, subprocess.SubprocessError):
        pass
    raise Gate(f"第 {index} 集无法读取视频轨道或时长")


def inspect(folder, index, expected=None, library=None):
    path = folder / f"{index}.media"
    if not path.is_file() or path.is_symlink():
        raise Gate(f"第 {index} 集尚未接收")
    actual = checksum(path)
    if expected is not None and actual != expected:
        raise Changed(index)
    return {
        "duration": library.duration(
            folder.name, path, index, actual, path.stat().st_size
        )
        if library
        else probe(path, index),
        "size": path.stat().st_size,
        "sha256": actual,
    }


def publish(folder, plan, max_seconds=600, *, library=None):
    episodes = []
    warnings = []
    for e in plan["episodes"]:
        index = e["episode_index"]
        info = inspect(folder, index, e.get("sha256"), library)
        episodes.append({**e, **info})
        if "original_sha256" in e:
            warnings.append(f"第 {index} 集已在导入副本中移除一帧时间戳和像素均相同的重复尾帧，原文件未变。")
        if info["duration"] > max_seconds:
            warnings.append(
                f"第 {index} 集超过 A 的 {max_seconds} 秒限制，由引擎正式判定"
            )
    size = sum(e["size"] for e in episodes)
    if size > MAX_TOTAL or any(not 0 < e["size"] <= MAX_FILE for e in episodes):
        raise Gate("超过母本大小限制")
    return {
        **plan,
        "episodes": episodes,
        "warnings": warnings,
        "bytes": size,
        "fingerprint": stamp(episodes),
    }


class Limited:
    RECOVERY_SECONDS = 300
    MIN_BYTES_PER_SECOND = 1_000_000

    def __init__(self):
        self.limit = None
        self.previous = []
        self.retries = self.strikes = 0
        self.changed = 0
        self.changes = []

    def tick(self, now):
        while self.previous and now - self.changed >= self.RECOVERY_SECONDS:
            self.changed += self.RECOVERY_SECONDS
            self.limit = self.previous.pop()
            self.changes.append((self.changed, self.limit))
            self.strikes = 0

    def retry(self, now, speed):
        self.tick(now)
        self.changed = now
        self.retries += 1
        self.strikes += 1
        if self.strikes == 3:
            self.strikes = 0
            rate = self.limit if self.limit is not None else speed
            if rate > self.MIN_BYTES_PER_SECOND:
                self.previous.append(self.limit)
                self.limit = max(self.MIN_BYTES_PER_SECOND, int(rate * 0.8))
                self.changes.append((now, self.limit))

    def pace(self, start, size):
        self.tick(time.time())
        if self.limit:
            delay = size / self.limit - (time.monotonic() - start)
            if delay > 0:
                time.sleep(delay)
