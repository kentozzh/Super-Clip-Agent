"""Freeze a matched pair of completed batches. Never open a writable source DB."""

import argparse
import hashlib
import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "runtime"
FIXTURE = RUNTIME / "sample"


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def database(folder):
    # Only consume committed stable historical rows. No SHM, locks or recovery in production.
    uri = (folder / "jobs.sqlite3").resolve().as_uri() + "?mode=ro&immutable=1"
    return closing(sqlite3.connect(uri, uri=True))


def extract(a, b, args, dest):
    jobs, episodes = {}, {}
    rows = a.execute(
        "SELECT job_id,bundle_json,snapshot_json,manifest_json,status FROM jobs "
        "WHERE batch_id=? ORDER BY rowid",
        (args.batch_a,),
    )
    for job_id, bundle, snapshot, manifest, status in rows:
        if status != "succeeded":
            raise ValueError("This fixture requires a completed successful A batch")
        items = json.loads(bundle)["episodes"]
        indices = []
        for item in items:
            index = item["episode_index"]
            indices.append(index)
            entry = dict(
                index=index,
                id=item["episode_id"],
                sha256=item["asset"]["sha256"],
                name=item["asset"]["original_name"],
            )
            if episodes.setdefault(index, entry) != entry:
                raise ValueError("Inconsistent episode identities within A")
        checks = {
            k: json.loads(v)
            for k, v in a.execute(
                "SELECT item_key,payload FROM checkpoints WHERE job_id=? AND stage='enhanced'", (job_id,)
            )
        }
        timings = list(
            a.execute(
                "SELECT logical_call_id,event_type,at FROM call_events WHERE job_id=? ORDER BY at",
                (job_id,),
            )
        )
        jobs[job_id] = dict(
            indices=indices,
            snapshot=json.loads(snapshot),
            checks=checks,
            calls=timings,
            output=json.loads(manifest)["files"][0]["sha256"],
        )
    if not jobs:
        raise ValueError("No historical A jobs found")
    [(job_id, state)] = b.execute("SELECT id,state FROM episodes WHERE batch_id=?", (args.batch_b,))
    if state != "completed":
        raise ValueError("Historical highlighter must be complete")
    records = {
        k: json.loads(v)
        for k, v in b.execute("SELECT stage,payload FROM checkpoints WHERE job_id=?", (job_id,))
    }
    decision = records["decision"]
    if len(decision["context"]["inputs"]) != len(episodes):
        raise ValueError("A and B have different episode counts")
    ordered = sorted(episodes.values(), key=lambda e: e["index"])
    (dest / "media").mkdir()
    for i, episode in enumerate(ordered, 1):
        name = "source.mp4" if i == 1 else f"source-{i}.mp4"
        source = (args.b_root / args.batch_b / job_id / name).resolve()
        if not source.is_relative_to(args.b_root.resolve()):
            raise ValueError("Media is outside the batch folder")
        target = dest / "media" / name
        shutil.copyfile(source, target)
        if sha(target) != episode["sha256"]:
            raise ValueError(f"Shared input mismatch for episode {i}")
        episode["file"] = name
    write(dest / "a.json", jobs)
    write(dest / "b.json", records)
    write(
        dest / "inputs.json",
        dict(
            batch_a=args.batch_a,
            batch_b=args.batch_b,
            episodes=ordered,
            a=sha(dest / "a.json"),
            b=sha(dest / "b.json"),
        ),
    )
    print(
        f"Matched {len(ordered)} episodes, {len(jobs)} combinations, "
        f"{len(decision['data']['highlights'])} highlights"
    )


def load(engine):
    data = read(FIXTURE / "inputs.json")
    path = FIXTURE / (engine + ".json")
    if data[engine] != sha(path):
        raise ValueError("Checkpoint fixture changed")
    for ep in data["episodes"]:
        path_ep = (FIXTURE / "media" / ep["file"]).resolve()
        if not path_ep.is_relative_to(FIXTURE / "media") or sha(path_ep) != ep["sha256"]:
            raise ValueError("Source fixture changed")
    return data, read(path)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--a-root", type=Path, default=ROOT.parent / "auto-clip/data")
    cli.add_argument("--b-root", type=Path, default=ROOT.parent / "highlight-auto-clip/jobs")
    cli.add_argument("--batch-a", default="e99cc3c499bf41e7ab297299543452f9")
    cli.add_argument("--batch-b", default="1602cb352bad47e682fb60a1734c709d")
    args = cli.parse_args()
    RUNTIME.mkdir(exist_ok=True)
    if FIXTURE.exists():
        raise FileExistsError("A fixture is already frozen. Archive it before changing inputs.")
    # Inherit the local workspace ACL, including on Windows under an isolated runner.
    with database(args.a_root) as a, database(args.b_root) as b:
        dest = RUNTIME / ("partial-" + uuid4().hex)
        dest.mkdir()
        extract(a, b, args, dest)
        dest.rename(FIXTURE)


if __name__ == "__main__":
    main()
