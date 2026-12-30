"""Verify a protected base render before spending the optional second render."""

import asyncio
import time
from datetime import UTC, datetime, timedelta

from auto_clip.editing.output_first import MAX_MS, TARGET_MS, EditPlan, shorten_plan
from auto_clip.enhanced.event_review import verify_events
from auto_clip.enhanced.ranking import changed_segments
from auto_clip.enhanced.wide import load_clip
from auto_clip.jobs.budgets import BudgetExhausted, BudgetLedger
from auto_clip.jobs.cache import CacheStore, content_key
from auto_clip.jobs.output_first import _analysis_deadline, _measure_step, _render
from auto_clip.jobs.store import StaleLeaseError
from auto_clip.media.technical_review import check_bundle_technical
from auto_clip.media.timeline import MediaError
from auto_clip.phase0 import enabled, record

_PUBLISH_RESERVE = timedelta(seconds=20)


class _RenderLedger(BudgetLedger):
    def reserve(self, kind, key, *, now=None):
        # _render only reserves on cache misses. After lease loss the same plan
        # may need encoding again. Charge that work against the physical limit.
        if kind == "render":
            slot = self.used(kind) + 1
            if key != f"render:{slot}":
                key = f"{key}:slot:{slot}"
        return super().reserve(kind, key, now=now)


class _RenderCache(CacheStore):
    def __init__(self, store, job):
        super().__init__(store, job)
        self.job_id = job.job_id

    def _key(self, key):
        return content_key("enhanced-render", {"job": self.job_id, "plan": key})

    def get(self, stage, key, **kwargs):
        hit = super().get(stage, self._key(key), **kwargs)
        if hit is not None and stage == "output-render":
            return load_clip(hit)
        return hit

    def put(self, lease, stage, key, payload, **kwargs):
        super().put(lease, stage, self._key(key), payload, **kwargs)


def _end(report):
    return max(report.video_presentation.end_ms,
               report.audio_presentation.end_ms if report.audio_presentation else 0)


def _can_retry(error):
    if isinstance(error, StaleLeaseError):
        return False
    if isinstance(error, MediaError):
        return error.code in {"job_deadline_exceeded", "media_failed", "candidate_invalid"}
    return isinstance(error, (OSError, BudgetExhausted, ValueError, RuntimeError))


async def _attempt(log, cache, ledger, plan, media, policy, work, number, deadline, *, defer=None):
    store, lease = log.store, log.lease
    key = str(number)
    try:
        with _measure_step(store, lease, "render", key, update_progress=True, defer=defer) as timing:
            if datetime.now(UTC) >= deadline:
                raise MediaError("job_deadline_exceeded", "Insufficient render time")
            clip, timing["cache_hit"] = await _render(
                log.job, lease, store, cache, ledger, plan, media, policy, work, number, deadline,
            )
            if (clip.candidate_id != plan.candidate_id or clip.bundle_hash != plan.bundle_hash
                    or clip.render_map != plan.render_map):
                raise MediaError("candidate_invalid", "Render does not match selected intervals")
        with _measure_step(store, lease, "technical", key, update_progress=True, defer=defer) as timing:
            report = await asyncio.to_thread(
                check_bundle_technical, clip, plan, media, policy, deadline, output_first=True,
            )
            if report.verdict != "pass" or not report.audio_presentation or _end(report) > MAX_MS:
                timing.update(timing_status="failed", detail="technical_failed")
                return None, report, "technical_failed"
            return clip, report, ""
    except (RuntimeError, OSError, ValueError) as error:
        if not _can_retry(error):
            raise
        if isinstance(error, BudgetExhausted):
            return None, None, "render_budget_exhausted"
        return None, None, getattr(error, "code", "render_failed")


def _recovery_plan(originals, report, sources):
    base = originals[0].plan
    if report and _end(report) > MAX_MS:
        cap = min(base.duration_ms - 34, MAX_MS - (_end(report) - MAX_MS) - 34)
        try:
            return shorten_plan(base, sources, cap)
        except ValueError:
            pass
    return originals[1].plan if len(originals) > 1 else None


def _lock_route(log, route, base, proposed):
    # Older jobs used their recovery checkpoint for this render. Never spend
    # the second slot on a different edit, even if its candidate ID is reused.
    if route.get("action") not in (None, "replan", "enhanced_render"):
        return False
    payload = {"base": base.model_dump(mode="json"), "plan": proposed.model_dump(mode="json")}
    if route.get("action") == "enhanced_render" and route.get("plan") != payload["plan"]:
        return False
    key = log.key("render_route", payload)
    if log.store.get_checkpoint(log.job.job_id, "enhanced", "render_route") is not None:
        try:
            return log.read("render_route", key) == payload
        except (KeyError, TypeError, ValueError):
            return False
    log.save("render_route", key, payload)
    return True


def _allow_overlap(log, ledger, policy, route, locked):
    # A recovery replan has already fixed the baseline. It does not authorize
    # another recovery, and a resumed lease never speculates.
    job, store, lease = log.job, log.store, log.lease
    return (
        enabled("A03")
        and lease.epoch == 1
        and not locked
        and route.get("action") in (None, "replan")
        and ledger.config.renders >= 2
        and policy.max_candidates >= 2
        and datetime.now(UTC) + timedelta(seconds=60) < _analysis_deadline(job, lease)
        and ledger.used("render") == 0
        and store.get_checkpoint(job.job_id, "enhanced", "selection") is None
        and store.encode_available(job.snapshot.config.execution.max_encode_jobs)
    )


async def _join_review(run_review, render):
    """Only the first base render may overlap. Keep AI completion mandatory."""
    started, completed = {}, {}

    async def timed(label, callback):
        started[label] = time.monotonic()
        try:
            return await callback()
        finally:
            completed[label] = time.monotonic()

    task = asyncio.create_task(timed("render", render))
    try:
        reviewed = await timed("review", run_review)
        first = await task
    except BaseException:
        # A cancellation must drain render_in_thread before the slot is freed.
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        raise
    record("base_overlap", elapsed_ms=(max(completed.values()) - min(started.values())) * 1000,
           overlap_ms=max(0, min(completed.values()) - max(started.values())) * 1000)
    return reviewed, first


async def deliver(log, originals, decision, summary, sources, media, policy, work, *, run_review=None):
    job, lease, store = log.job, log.lease, log.store
    ledger, cache = _RenderLedger(store, lease), _RenderCache(store, job)
    route = (store.get_checkpoint(job.job_id, "recovery", "round:1") or {}).get("action", {})
    locked = store.get_checkpoint(job.job_id, "enhanced", "render_route") is not None
    can_retry = ledger.config.renders > 1 and ledger.config.recovery_rounds and not route and not locked
    base, plan = originals[0].plan, originals[0].plan
    reason, outcome = "", "base"
    review = {"status": "not_run", "events": []}

    async def attempt(selected, number, deadline=lease.deadline_at, *, defer=None):
        render_policy = policy
        count = len(selected.render_map.segments)
        if count > 8:
            if policy.max_segments != 8 or count > 12 or selected.duration_ms > min(MAX_MS, policy.hard_max_duration_ms):
                return None, None, "candidate_invalid"
            render_policy = policy.model_copy(update={"max_segments": count})
        return await _attempt(log, cache, ledger, selected, media, render_policy, work, number,
                              deadline, **({"defer": defer} if defer is not None else {}))

    first = None
    if run_review is not None:
        if _allow_overlap(log, ledger, policy, route, locked):
            # Physical render budget and cache writes are always lease-fenced.
            # Publish timing/progress only after the original selection checkpoint.
            deferred = []
            (decision, summary), first = await _join_review(
                run_review, lambda: attempt(base, 1, defer=deferred),
            )
            for commit in deferred:
                commit()
        else:
            record("base_overlap", skipped=True)
            decision, summary = await run_review()
    if route.get("action") == "base_recovery" and not locked:
        plan = EditPlan.model_validate(route["plan"])
        clip, report, failure = await attempt(plan, 2)
        reason, outcome = "base_recovery", "fallback"
    else:
        clip, report, failure = first if first is not None else await attempt(base, 1)
        if (not clip and can_retry and ledger.used("render") < ledger.config.renders
                and datetime.now(UTC) < lease.deadline_at):
            retry = _recovery_plan(originals, report, sources)
            if retry:
                ledger.start_recovery({"action": "base_recovery", "plan": retry.model_dump(mode="json")})
                plan = retry
                clip, report, failure = await attempt(plan, 2)
                reason, outcome = "base_recovery", "fallback"
    if not clip:
        raise MediaError("media_failed", f"No verified base render ({failure})")

    if decision.changed_segments and outcome == "base":
        cutoff = lease.deadline_at - _PUBLISH_RESERVE
        proposed = decision.selected.plan
        if ledger.config.renders < 2:
            reason = "budget"
        elif datetime.now(UTC) >= cutoff:
            reason = "time_reserve"
        elif not _lock_route(log, route, base, proposed):
            reason = "render_route_conflict"
        else:
            improved, check, reason = await attempt(proposed, 2, cutoff)
            if improved:
                if _end(check) < min(TARGET_MS, _end(report)):
                    reason = "duration_regression"
                elif improved.media.sha256 == clip.media.sha256:
                    reason = "unchanged_video"
                else:
                    try:
                        review = await asyncio.to_thread(
                            verify_events, improved.media.path, decision, sources, media, cutoff,
                        )
                    except (OSError, ValueError, RuntimeError, KeyError, TypeError, IndexError) as exc:
                        if isinstance(exc, StaleLeaseError) or (
                            isinstance(exc, MediaError) and not _can_retry(exc)
                        ):
                            raise
                        review = {"status": "insufficient", "events": [], "reason": type(exc).__name__}
                    if review["status"] == "matched":
                        clip, report, plan, outcome = improved, check, proposed, "enhanced"
                    else:
                        reason = "event_" + review["status"]
        if reason:
            outcome = "fallback"

    if outcome != "enhanced":
        summary.pop("story", None)
    summary.update(
        input_episode_count=len(sources),
        base_episode_count=len({p.episode_id for p in base.render_map.segments}),
        delivered_episode_count=len({p.episode_id for p in plan.render_map.segments}),
        delivered_segment_count=len(plan.render_map.segments),
        outcome=outcome, fallback_reason=reason or summary.get("fallback_reason", ""),
        candidate_id=plan.candidate_id, changed_segments=list(changed_segments(base, plan)),
        duration_ms=_end(report),
        event_review=review["status"], event_count=len(review["events"]),
    )
    log.save("delivery", log.key("delivery", plan.model_dump(mode="json")), {
        "summary": summary, "plan": plan.model_dump(mode="json"), "event_review": review,
        "report": report.model_dump(mode="json"), "sha256": clip.media.sha256,
    })
    store.publish_success(lease, clip, report, statistics=store.statistics(job.job_id))
    return store.get(job.job_id)
