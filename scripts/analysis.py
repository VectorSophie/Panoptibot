"""panoptibot-analysis: the analysis pipeline on the GPU host (spec 2, section 6).

  panoptibot-analysis check                          role privileges, Qdrant and the LLM endpoint, from this host
  panoptibot-analysis nightly [--budget H] [--backfill a]
                                                     reconcile 30 days, assign new messages of started containers;
                                                     --backfill a also starts every channel's last 30 days
  panoptibot-analysis audit [--budget H]             GLM-5.3 audit: proposed splits and merges for admins (AUDIT_GPU_RUN)
  panoptibot-analysis backfill --budget H [--container ID ...] [--phase-a-days N] [--phases a|ab --from DATE]
                                                     start containers, then phase A, phase B and the seam rebuild
  panoptibot-analysis rebuild --container ID --since DATE [--until DATE]
  panoptibot-analysis stats                          counts: decisions, flags, sizes, reply checks, titles, backlog
  panoptibot-analysis serve-embed                    /recall query embeddings on the CPU (EMBED_BIND, EMBED_PORT, EMBED_TOKEN)
  panoptibot-analysis derive --run ID                vectors, subtopics, relations (GPU; started by the runs above)
  panoptibot-analysis observer build --week 2026-W52 [--week ...]
                                                     Weekly Observer private drafts (OBSERVER_DIR, SERVER_TZ)
  panoptibot-analysis observer drop|regenerate|edit|notes|approve|refresh --week W [--item KEY] [--note TEXT]
                                                     review a draft; nothing is ever posted
  panoptibot-analysis lore                           Lore Evolution private report (OBSERVER_DIR/lore.html), no model
  panoptibot-analysis chronicle                      Chronicle private report and snapshot (OBSERVER_DIR), no model
  panoptibot-analysis atlas                          Culture Atlas private report (OBSERVER_DIR/atlas.html), no model

Nothing is assigned until `backfill` starts a container; `nightly` then keeps it current. Validate on a bounded
window first (one --container, a small --phase-a-days, --phases a) before an unrestricted backfill.

Every run then derives: the GPU steps as a separate job (GPU_RUN, e.g. "gpuq -L pb-derive -G 1", so no GPU is held
while the LLM assigns; in-process when unset), then titles through the LLM.

Env (ANALYSIS_ENV_FILE, default .env.analysis): ANALYSIS_DATABASE_URL, QDRANT_URL, QDRANT_API_KEY, LLM_ENDPOINT
(llama-swap, .../v1), LLM_MODEL, LLM_CONCURRENCY, CONTAINER_CONCURRENCY, GPU_RUN, HF_HOME, AUDIT_MODEL,
AUDIT_GPU_RUN, OBSERVER_DIR, SERVER_TZ. Prints counts and ids only.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shlex
import subprocess
import sys
import time
import urllib.request
from datetime import UTC, datetime, timedelta

import psycopg
from dotenv import load_dotenv

from panoptibot.analysis import audit as A
from panoptibot.analysis import derive as D
from panoptibot.analysis import pipeline as P
from panoptibot.analysis import relations as R
from panoptibot.analysis.llm import LLM
from panoptibot.analysis.store import begin_run, finish_run


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def _llama_swap(path: str, method: str = "GET") -> bytes:
    root = env("LLM_ENDPOINT").removesuffix("/").removesuffix("/v1")
    with urllib.request.urlopen(urllib.request.Request(root + path, method=method), timeout=30) as r:
        return r.read()


def unload(model: str) -> None:
    try:
        _llama_swap(f"/api/models/unload/{model}", "POST")
    except OSError:
        pass


def model_loaded(model: str) -> bool:
    try:
        return any(m.get("model") == model for m in json.loads(_llama_swap("/running")).get("running", []))
    except (OSError, ValueError):
        return False


async def connect(url: str, attempts: int = 5) -> psycopg.AsyncConnection:
    """An autocommit connection, retried with backoff: the GPU host reaches the database over the tailnet, and one
    dropped connect used to fail the whole night (run 11)."""
    for attempt in range(attempts):
        try:
            return await psycopg.AsyncConnection.connect(url, autocommit=True, connect_timeout=20)
        except psycopg.OperationalError:
            if attempt == attempts - 1:
                raise
            await asyncio.sleep(5 * 2 ** attempt)


async def _streams(url: str, llm: LLM, run_id: int, tally: P.Tally, containers: list, phase: str,
                   deadline: float) -> list:
    """Stream containers concurrently, one connection each; returns those not finished by the deadline. An item may
    be (container, (lo, hi)): one lane of a phase B stage."""
    sem = asyncio.Semaphore(int(env("CONTAINER_CONCURRENCY", "4")))

    async def one(item):
        container, lane = item if isinstance(item, tuple) else (item, None)
        async with sem:
            if time.monotonic() > deadline:
                return item
            try:
                async with await connect(url) as conn:
                    done = await P.stream(conn, llm, run_id, container, tally, phase=phase, deadline=deadline,
                                          lane=lane)
                    return None if done else item
            except psycopg.OperationalError as exc:  # its cursor is committed per message: the next run resumes it
                tally.counts["containers_failed"] += 1
                print(f"container stream failed, left for the next run: {type(exc).__name__}", file=sys.stderr)
                return item

    return [c for c in await asyncio.gather(*map(one, containers)) if c is not None]


async def _started(conn: psycopg.AsyncConnection) -> list[int]:
    """Started containers: the largest phase A backlog first, then smallest first. Containers that are current get
    their new messages before backfilling ones take the remaining slots, and the largest one, which is sequential
    and bounds the whole backfill, holds a slot from the start instead of waiting for all the others."""
    return [c for (c,) in await (await conn.execute(
        "SELECT c.container_id FROM analysis.containers c LEFT JOIN v_messages m"
        " ON m.channel_id = c.container_id AND m.id > c.assigned_through GROUP BY c.container_id"
        " ORDER BY count(m.id) = max(count(m.id)) OVER () DESC, count(m.id), c.container_id")).fetchall()]


async def nightly_work(url, conn, llm, run_id, tally, deadline, args) -> dict:
    if args.backfill == "a":  # start every channel at the recent window; the streams below continue them
        since = datetime.now(UTC) - timedelta(days=args.phase_a_days)
        for (c,) in await (await conn.execute("SELECT DISTINCT channel_id FROM v_messages ORDER BY 1")).fetchall():
            await P.start_container(conn, c, since)
    started = await P.autostart(conn)
    await P.reconcile(conn, llm, run_id, tally)
    containers = await _started(conn)
    pending = await _streams(url, llm, run_id, tally, containers, "a", deadline)
    return {"containers": len(containers), "containers_autostarted": started, "containers_pending": len(pending)}


async def backfill_work(url, conn, llm, run_id, tally, deadline, args) -> dict:
    containers = args.container or [c for (c,) in await (await conn.execute(
        "SELECT DISTINCT channel_id FROM v_messages ORDER BY 1")).fetchall()]
    since = datetime.now(UTC) - timedelta(days=args.phase_a_days)
    for c in containers:
        await P.start_container(conn, c, since)
    pending_a = await _streams(url, llm, run_id, tally, containers, "a", deadline)
    ready_b = [c for c in containers if c not in pending_a] if args.phases == "ab" else []
    floors: dict[int, int] = {}
    if args.from_date and ready_b:      # a bounded stage: only history from that date up to each seam
        for c in ready_b:
            f = await P.stage_floor(conn, c, args.from_date)
            if f is not None:
                floors[c] = f
        ready_b = [c for c in ready_b if c in floors]
    bounds = {c: await P.lane_bounds(conn, c, args.from_date) for c in ready_b} if args.from_date else {}
    work = [(c, b) for c in ready_b if len(bounds.get(c, [])) > 1 for b in bounds[c]]   # lanes first: they bound it
    work += [c for c in ready_b if len(bounds.get(c, [])) <= 1]
    left = await _streams(url, llm, run_id, tally, work, "b", deadline)
    pending_b = sorted({x[0] if isinstance(x, tuple) else x for x in left})
    lane_stats: dict[str, int] = {}
    for c in [c for c in ready_b if len(bounds.get(c, [])) > 1 and c not in pending_b]:
        if time.monotonic() > deadline:
            pending_b.append(c)
            continue
        for k, v in (await P.finish_lanes(conn, llm, run_id, c, bounds[c], tally)).items():
            lane_stats[k] = lane_stats.get(k, 0) + v
    seams, seam_stats = 0, {}
    for (c,) in await (await conn.execute(
            "SELECT container_id FROM analysis.containers WHERE container_id = ANY(%s) AND NOT backfill_complete",
            ([c for c in ready_b if c not in pending_b],))).fetchall():
        if time.monotonic() > deadline:
            break
        for k, v in (await P.seam(conn, llm, run_id, c, tally, floors.get(c, 0))).items():
            seam_stats[f"seam_{k}"] = seam_stats.get(f"seam_{k}", 0) + v
        seams += 1
    remaining = (await (await conn.execute(
        "SELECT count(*) FROM analysis.containers WHERE container_id = ANY(%s) AND NOT backfill_complete",
        (containers,))).fetchone())[0]
    return {"containers": len(containers), "stage_from": args.from_date.date().isoformat() if args.from_date else "",
            "phase_a_pending": len(pending_a), "phase_b_pending": len(pending_b),
            "lanes": sum(len(b) for b in bounds.values() if len(b) > 1), **lane_stats,
            "seams_rebuilt": seams, "backfill_incomplete": remaining} | seam_stats


async def rebuild_work(url, conn, llm, run_id, tally, deadline, args) -> dict:
    until = args.until or datetime.now(UTC)
    return await P.rebuild(conn, llm, run_id, args.container[0], args.since, until, tally)


async def audit_work(url, conn, llm, run_id, tally, deadline, args) -> dict:
    return await A.audit(conn, llm, llm.model, run_id, deadline)


def in_gpuq(variable: str, argv: list[str]) -> bool:
    """Re-run this command as a gpuq job (the runner in `variable`, e.g. "gpuq -L pb-audit -G 2") and wait for it.
    False when unset or already inside the job."""
    runner = shlex.split(env(variable))
    if not runner or env("PB_IN_GPUQ"):
        return False
    env_file = os.path.abspath(env("ANALYSIS_ENV_FILE", ".env.analysis"))
    command = f"cd {shlex.quote(os.getcwd())} && PB_IN_GPUQ=1 ANALYSIS_ENV_FILE={shlex.quote(env_file)} exec " \
              f"{shlex.quote(sys.executable)} -m scripts.analysis {shlex.join(argv)}"
    job = subprocess.run([*runner, "sh", "-c", command], capture_output=True, text=True, check=True).stdout.strip()
    if subprocess.run([runner[0], "-w", job]).returncode != 0:
        sys.exit(f"gpuq job {job} failed")
    return True


async def derive(url: str, run_id: int) -> dict:
    """GPU steps for stale conversations; merges its counts and resources into the run row."""
    from panoptibot.analysis.embed import FALLBACK, Embedder

    import torch

    try:
        embedder = Embedder()
    except torch.cuda.OutOfMemoryError:
        torch.cuda.empty_cache()
        embedder = Embedder(*FALLBACK)
    started = time.monotonic()
    async with await connect(url) as conn:
        touched = await D.touched_conversations(conn)
        counts = {"conversations_stale": len(touched)}
        counts |= await D.sync_vectors(conn, embedder.encode, embedder.dim, env("QDRANT_URL", "http://127.0.0.1:6333"),
                                       env("QDRANT_API_KEY"), run_id)
        counts |= await D.write_subtopics(conn, embedder.encode, run_id, touched)
        counts |= await R.write_candidates(conn, embedder.encode, run_id, touched)
        resources = {"embedding_model": f"{embedder.name}@{embedder.revision[:8]}",
                     "derive_seconds": round(time.monotonic() - started, 1),
                     "derive_peak_gib": round(torch.cuda.max_memory_allocated() / 2**30, 1)}
        embedder.close()
        await conn.execute("UPDATE analysis.runs SET counts = counts || %s, resources = resources || %s WHERE id = %s",
                           (json.dumps(counts), json.dumps(resources), run_id))
    return counts


DERIVE_PATIENCE = 120  # seconds the derive job may wait in gpuq before this run frees the GPU its LLM holds


def derive_job(url: str, run_id: int, free_gpu=None, deadline: float | None = None) -> bool:
    """Run `derive` for this run: through GPU_RUN (gpuq) and wait for it, or in-process when unset. If the job is
    still waiting for a GPU after DERIVE_PATIENCE and `free_gpu` is given (the run loaded the LLM, which holds a GPU
    it does not need during derive), call it once: otherwise derive waits for the model's idle unload while the run
    waits for derive. If it has not started by `deadline` (other jobs hold the GPUs), it is withdrawn and False is
    returned: the next run catches up, since derive embeds whatever lacks a vector and stale conversations stay
    stale. Run 7 waited three hours past its budget here."""
    runner = shlex.split(env("GPU_RUN"))
    if not runner:
        asyncio.run(derive(url, run_id))
        return True
    env_file = os.path.abspath(env("ANALYSIS_ENV_FILE", ".env.analysis"))
    command = f"cd {shlex.quote(os.getcwd())} && ANALYSIS_ENV_FILE={shlex.quote(env_file)} exec " \
              f"{shlex.quote(sys.executable)} -m scripts.analysis derive --run {run_id}"
    job = subprocess.run([*runner, "sh", "-c", command], capture_output=True, text=True, check=True).stdout.strip()
    patience = time.monotonic() + DERIVE_PATIENCE
    while subprocess.run([runner[0], "-s", job], capture_output=True, text=True).stdout.strip() in (
            "queued", "allocating"):
        if free_gpu is not None and time.monotonic() > patience:
            free_gpu()
            free_gpu = None
        if deadline is not None and time.monotonic() > deadline and \
                subprocess.run([runner[0], "-r", job], capture_output=True).returncode == 0:
            return False
        time.sleep(10)
    if subprocess.run([runner[0], "-w", job]).returncode != 0:
        raise RuntimeError(f"derive job {job} failed")
    return True


WORK_SHARE = 0.75  # of the budget for assignment; the rest is kept for derive, titles and relations


async def run(url: str, kind: str, work, args, model: str | None = None, follow: bool = True) -> tuple[int, dict]:
    """One recorded run: `work`, then (if `follow`) derive, titles and relation judging, then the CPU backstops."""
    model = model or env("LLM_MODEL", "Qwen4-35B-A3B")
    started = time.monotonic()
    deadline = started + args.budget * 3600
    loaded_before = model_loaded(model)
    async with await connect(url) as conn:
        config = (A.config(model) if kind == "audit" else P.run_config(model) | R.config()) | {"budget_hours": args.budget, "llm_concurrency": int(env("LLM_CONCURRENCY", "4")), "work_share": WORK_SHARE}
        run_id = await begin_run(conn, kind, config=config)
        tally = P.Tally()
        llm = LLM(env("LLM_ENDPOINT"), model, concurrency=config["llm_concurrency"])

        def resources() -> dict:
            return llm.usage.as_dict() | {"wall_seconds": round(time.monotonic() - started, 1),
                                          "model_was_loaded": loaded_before}

        try:
            async with llm:
                extra = await work(url, conn, llm, run_id, tally, started + args.budget * 3600 * WORK_SHARE, args)
                if follow and (tally.counts["assigned"] or await D.touched_conversations(conn)):
                    free = None if loaded_before or not llm.usage.calls else (lambda: unload(model))
                    if await asyncio.to_thread(derive_job, url, run_id, free, deadline):
                        extra |= await D.write_titles(conn, llm, run_id, await D.touched_conversations(conn), deadline)
                    else:  # titles need this run's subtopics; both wait for the next run
                        extra["derive_deferred"] = 1
                if follow:
                    extra |= await R.judge_relations(conn, llm, run_id, deadline)
            if env("QDRANT_URL"):
                extra |= await D.sweep_vectors(conn, env("QDRANT_URL"), env("QDRANT_API_KEY"))
            (reapplied,), = await (await conn.execute("SELECT analysis.reapply_corrections()")).fetchall()
            extra |= {f"corrections_{k}": v for k, v in reapplied.items()}
            extra |= await P.housekeeping(conn, run_id)
        except BaseException as exc:
            await finish_run(conn, run_id, ok=False, counts=dict(tally.counts), resources=resources(), error=exc)
            raise
        finally:
            if not loaded_before and llm.usage.calls:  # unload what this run loaded, never someone else's
                unload(model)
        derived, derived_resources = await (await conn.execute(
            "SELECT counts, resources FROM analysis.runs WHERE id = %s", (run_id,))).fetchone()
        counts = derived | dict(tally.counts) | extra
        await finish_run(conn, run_id, ok=True, counts=counts, resources=derived_resources | resources())
    return run_id, counts


STATS = {
    "assignments": "SELECT count(*) FROM analysis.assignments",
    "decision_join": "SELECT count(*) FROM analysis.assignments WHERE decision = 'join'",
    "decision_new": "SELECT count(*) FROM analysis.assignments WHERE decision = 'new'",
    "decision_ambient": "SELECT count(*) FROM analysis.assignments WHERE decision = 'ambient'",
    "flag_reply_elsewhere": "SELECT count(*) FROM analysis.assignments WHERE 'reply_elsewhere' = ANY(flags)",
    "flag_schema_retry": "SELECT count(*) FROM analysis.assignments WHERE 'schema_retry' = ANY(flags)",
    "joined_earlier_dialogue": "SELECT count(*) FROM analysis.assignments WHERE evidence->>'historical' = 'true'",
    "conversations_active": "SELECT count(*) FROM analysis.conversations WHERE status = 'active'",
    "conversations_retired": "SELECT count(*) FROM analysis.conversations WHERE status = 'retired'",
    "size_1": "SELECT count(*) FROM (SELECT 1 FROM analysis.assignments GROUP BY conversation_id HAVING count(*) = 1) x",
    "size_2_11": "SELECT count(*) FROM (SELECT 1 FROM analysis.assignments GROUP BY conversation_id"
                 " HAVING count(*) BETWEEN 2 AND 11) x",
    "size_12_149": "SELECT count(*) FROM (SELECT 1 FROM analysis.assignments GROUP BY conversation_id"
                   " HAVING count(*) BETWEEN 12 AND 149) x",
    "size_150_plus": "SELECT count(*) FROM (SELECT 1 FROM analysis.assignments GROUP BY conversation_id"
                     " HAVING count(*) >= 150) x",
    "size_max": "SELECT COALESCE(max(n), 0) FROM (SELECT count(*) n FROM analysis.assignments GROUP BY conversation_id) x",
    # mandatory (spec 9): every explicit reply with both endpoints visible and assigned appears in reply_links
    "replies_both_assigned": "SELECT count(*) FROM v_messages m JOIN analysis.assignments a ON a.message_id = m.id"
                             " JOIN analysis.assignments p ON p.message_id = m.reply_to_id",
    "reply_links": "SELECT count(*) FROM analysis.reply_links",
    # diagnostic: share of those replies whose endpoints share a conversation
    "replies_same_conversation": "SELECT count(*) FROM v_messages m JOIN analysis.assignments a ON a.message_id = m.id"
                                 " JOIN analysis.assignments p ON p.message_id = m.reply_to_id"
                                 " WHERE a.conversation_id = p.conversation_id",
    "titled": "SELECT count(*) FROM analysis.conversations WHERE title IS NOT NULL",
    "described": "SELECT count(*) FROM analysis.conversations WHERE description IS NOT NULL",
    "text_stale": "SELECT count(*) FROM analysis.conversations WHERE status = 'active' AND text_stale",
    "subtopics": "SELECT count(*) FROM analysis.subtopics",
    **{f"relations_{k}": f"SELECT count(*) FROM analysis.relations WHERE kind = '{k}'"
       for k in ("candidate", "continues", "references", "recurring_topic", "similar")},
    "relations_low_confidence": "SELECT count(*) FROM analysis.relations WHERE evidence->>'confidence' = 'low'",
    "replies_cross_conversation": "SELECT count(*) FROM analysis.reply_links WHERE conversation_id <> parent_conversation_id",
    "containers_started": "SELECT count(*) FROM analysis.containers",
    "containers_backfill_complete": "SELECT count(*) FROM analysis.containers WHERE backfill_complete",
    "backlog_phase_a": "SELECT count(*) FROM v_messages m JOIN analysis.containers c ON c.container_id = m.channel_id"
                       " WHERE m.id > c.assigned_through",
    "backlog_phase_b": "SELECT count(*) FROM v_messages m JOIN analysis.containers c ON c.container_id = m.channel_id"
                       " WHERE m.id > c.backfill_through AND m.id <= c.seam_id",
}


async def stats(url: str) -> dict[str, int]:
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        return {k: (await (await conn.execute(q)).fetchone())[0] for k, q in STATS.items()}


async def check(url: str, qdrant_url: str, qdrant_key: str) -> list[tuple[str, bool]]:
    results: list[tuple[str, bool]] = []
    async with await psycopg.AsyncConnection.connect(url, autocommit=True, connect_timeout=10) as conn:
        await conn.execute("SELECT 1 FROM v_messages LIMIT 1")
        results.append(("reads v_messages", True))
        await conn.execute("SELECT 1 FROM analysis.runs LIMIT 1")
        results.append(("reads analysis", True))
        try:
            await conn.execute("SELECT 1 FROM messages LIMIT 1")
            results.append(("cannot read raw messages", False))
        except psycopg.errors.InsufficientPrivilege:
            results.append(("cannot read raw messages", True))
    request = urllib.request.Request(f"{qdrant_url}/readyz", headers={"api-key": qdrant_key})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            results.append(("qdrant ready", response.status == 200))
    except OSError:
        results.append(("qdrant ready", False))
    try:
        models = json.loads(_llama_swap("/v1/models"))["data"]
        results.append(("llm endpoint serves the model", any(m["id"] == env("LLM_MODEL", "Qwen4-35B-A3B") for m in models)))
    except (OSError, ValueError, KeyError):
        results.append(("llm endpoint serves the model", False))
    return results


async def observer(url: str, args) -> dict:
    """Weekly Observer drafts: build, or one review action. The LLM is loaded only when needed and unloaded after
    if this command loaded it."""
    from pathlib import Path
    from zoneinfo import ZoneInfo

    from panoptibot.observer import issue as OI

    root = Path(env("OBSERVER_DIR", "observer")).expanduser()
    tz = ZoneInfo(env("SERVER_TZ", "UTC"))
    model_name = env("LLM_MODEL", "Qwen4-35B-A3B")
    needs_llm = args.action in ("build", "regenerate", "second-opinion")
    loaded_before = model_loaded(model_name) if needs_llm else True
    llm = LLM(env("LLM_ENDPOINT"), model_name, concurrency=int(env("LLM_CONCURRENCY", "4")))
    try:
        async with await connect(url) as conn, llm:
            await OI.refresh_all(conn, root)          # privacy first, for every stored draft, baseline and variant
            names = sorted(n for (n,) in await (await conn.execute("SELECT display_name FROM v_members")).fetchall())
            if args.action == "bundle":    # after the privacy refresh above, so it holds nothing withdrawn
                from panoptibot.observer import bundle as BD
                from panoptibot.observer import compare as CP
                if page := CP.html(root):
                    OI._write(root / "style_compare.html", page)
                if page := CP.formats_html(root):
                    OI._write(root / "formats_compare.html", page)
                if page := CP.models_html(root):
                    OI._write(root / "models_compare.html", page)
                OI._write(root / "review-bundle.html", BD.build(root))
                return {"path": str(root / "review-bundle.html"), "bytes": (root / "review-bundle.html").stat().st_size}
            if args.action == "snapshot":
                dest = OI.snapshot(root, args.name)
                return {"baseline": str(dest), "weeks": len(json.loads((dest / "baseline.json").read_text())["weeks"])}
            if not args.week:
                raise SystemExit("--week is required for this action")
            if args.action == "second-opinion":
                from panoptibot.observer import facts as F
                h = await F.load(conn, tz)
                outs = [await OI.second_opinion(conn, llm, root, week, h) for week in sorted(args.week)]
                return {k: sum(o[k] for o in outs) for k in outs[0] if k != "week"} | {"weeks": len(outs),
                                                                                       "llm_calls": llm.usage.calls}
            if args.action == "build":      # several weeks: oldest first, so each sees the issues before it
                store = root / "variants" / args.variant if args.variant else root   # a variant never touches drafts
                for week in sorted(args.week):
                    issue = await OI.build(conn, llm, week, tz, store, args.layout,
                                           OI.FD.PUBLISHABLE if args.findings == "all" else
                                           tuple(x for x in args.findings.split(",") if x and x != "none"))
            elif args.action == "drop":
                issue = await OI.drop(conn, root, args.week[0], args.item, args.note)
            elif args.action == "regenerate":
                issue = await OI.regenerate(conn, llm, root, args.week[0], args.item, args.note, names)
            elif args.action == "edit":
                issue = await OI.edit(conn, root, args.week[0], args.item, args.heading, Path(args.text_file).read_text(),
                                      names)
            elif args.action == "notes":
                issue = await OI.notes(conn, root, args.week[0], json.loads(Path(args.file).read_text()), args.who)
            elif args.action == "approve":
                issue = await OI.approve(conn, root, args.week[0], args.who)
            else:
                issue = OI.load_issue(root, args.week[0])
    finally:
        if not loaded_before and llm.usage.calls:
            unload(model_name)
    secs = issue["text"]["sections"]
    if "cards" in issue:
        return {"week": issue["week"], "status": issue["status"], **issue["summary"], **issue.get("layout_notes", {}),
                "llm_calls": llm.usage.calls, "path": str(root / issue["week"] / "review.html")}
    return {"week": issue["week"], "status": issue["status"], **issue["summary"], "sections": len(secs),
            "sections_ok": sum(1 for s in secs if s.get("ok") and not s.get("dropped")),
            "sections_failed": sum(1 for s in secs if not s.get("ok")), "llm_calls": llm.usage.calls,
            "path": str(root / issue["week"] / "review.html")}


async def notes(url: str, path: str, who: str) -> dict:
    """Store review notes saved from a draft's page (with the issue) or a report's page (beside the report)."""
    from pathlib import Path

    from panoptibot.observer import issue as OI
    from panoptibot.observer import review as RV

    root = Path(env("OBSERVER_DIR", "observer")).expanduser()
    data = json.loads(Path(path).read_text())
    pages = data["bundle"] if "bundle" in data else [data]      # the offline review document saves every page at once
    out: dict = {"pages": len(pages)}
    async with await connect(url) as conn:
        for d in pages:
            if "week" in d:
                issue = await OI.notes(conn, root, d["week"], d, who)
                last = issue["review_notes"][-1]
                out[d["week"]] = sum(len(v) for v in last.values() if isinstance(v, dict))
            else:
                out[d.get("page", "?")] = RV.store(root, d, who)["entries"]
    OI.write_index(root)
    return out


async def atlas(url: str) -> dict:
    from pathlib import Path
    from zoneinfo import ZoneInfo

    from panoptibot.observer import atlas as AT
    from panoptibot.observer import facts as F
    from panoptibot.observer import issue as OI

    root = Path(env("OBSERVER_DIR", "observer")).expanduser()
    async with await connect(url) as conn:
        h = await F.load(conn, ZoneInfo(env("SERVER_TZ", "UTC")))
    page, counts = AT.report(h)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    OI._write(root / "atlas.html", page)
    OI.write_index(root)
    return counts | {"path": str(root / "atlas.html")}


async def lore(url: str, classify: bool = False) -> dict:
    """The private Lore Evolution report. --classify first asks the local model, for qualifying expressions it has
    not read before, whether each is known outside the server (only the expression is sent); readings are cached
    in OBSERVER_DIR/lore_known.json with the model name."""
    import json as _json
    from pathlib import Path
    from zoneinfo import ZoneInfo

    from panoptibot.observer import facts as F
    from panoptibot.observer import issue as OI
    from panoptibot.observer import lore_report

    root = Path(env("OBSERVER_DIR", "observer")).expanduser()
    async with await connect(url) as conn:
        h = await F.load(conn, ZoneInfo(env("SERVER_TZ", "UTC")))
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    cache = root / "lore_known.json"
    known = _json.loads(cache.read_text()) if cache.exists() else {}
    model_name = env("LLM_MODEL", "Qwen4-35B-A3B")
    asked = 0
    if classify:
        _, lives, _ = lore_report.qualifying(h)
        todo = [l.term for l in lives if l.term not in known.get(model_name, {})]
        loaded_before = model_loaded(model_name)
        try:
            async with LLM(env("LLM_ENDPOINT"), model_name, concurrency=int(env("LLM_CONCURRENCY", "4"))) as llm:
                known.setdefault(model_name, {}).update(await lore_report.classify(llm, todo))
        finally:
            if not loaded_before:
                unload(model_name)
        asked = len(todo)
        OI._write(cache, _json.dumps(known, ensure_ascii=False, indent=1))
    from panoptibot.observer import review as RV
    page, counts = lore_report.build(h, known.get(model_name, {}), prune=lambda terms: RV.prune(root, "lore", terms))
    OI._write(root / "lore.html", page)
    OI.write_index(root)
    return counts | {"model_asked": asked, "path": str(root / "lore.html")}


async def chronicle(url: str) -> dict:
    import json as _json
    from datetime import timedelta as _td
    from pathlib import Path
    from zoneinfo import ZoneInfo

    from panoptibot.observer import chronicle as C
    from panoptibot.observer import facts as F
    from panoptibot.observer import issue as OI
    from panoptibot.observer import lore as L

    root = Path(env("OBSERVER_DIR", "observer")).expanduser()
    tz = ZoneInfo(env("SERVER_TZ", "UTC"))
    asof = datetime.now(UTC)
    async with await connect(url) as conn:
        h = await F.load(conn, tz)
        names = frozenset(p.lower() for n in h.names.values() for p in n.split() if len(p) >= 3)
        week_start = lambda at: (at.astimezone(tz) - _td(days=at.astimezone(tz).weekday())).date()
        counts = L.count(((m.id, m.author, m.at, m.text) for m in h.msgs), week_start, names)
        events = await C.conversations(conn, h, counts, asof) + C.lore_births(h, counts)
    C.mark_sleepers(events)
    from panoptibot.observer import review as RV
    pruned = RV.prune(root, "chronicle", {e.key for e in events})   # notes about conversations gone from view
    snaps = root / "chronicle"
    snaps.mkdir(mode=0o700, parents=True, exist_ok=True)
    previous = sorted(snaps.glob("*.json"))
    snap = C.snapshot(events, asof, _json.loads(previous[-1].read_text()) if previous else None)
    OI._write(snaps / f"{asof:%Y-%m-%dT%H%M}.json", C.dumps(snap))
    OI._write(root / "chronicle.html", C.report(h, events, snap))
    OI.write_index(root)
    convs = [e for e in events if e.kind == "conversation"]
    done = [e for e in convs if e.horizon_complete]
    return {"conversations": len(convs), "horizon_complete": len(done),
            "with_later_evidence": sum(e.significance > 0 for e in done),
            "sleepers": sum(e.sleeper for e in convs), "lore_births": len(events) - len(convs),
            "spearman_prominence_significance": round(C.spearman([e.prominence for e in done],
                                                                 [e.significance for e in done]), 3),
            "sleeper_evidence": [{"relations": len(e.evidence["later_relations"]),
                                  "replies_in": len(e.evidence["replies_in_from_later"]),
                                  "expressions": len(e.evidence["lore_first_observed_here"]),
                                  "messages": e.evidence["messages"]} for e in convs if e.sleeper],
            "changed_since_previous": len(snap["changed"]), "notes_pruned": pruned,
            "path": str(root / "chronicle.html")}


def _date(s: str) -> datetime:
    d = datetime.fromisoformat(s)
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def main() -> None:
    load_dotenv(env("ANALYSIS_ENV_FILE", ".env.analysis"))
    ap = argparse.ArgumentParser(prog="panoptibot-analysis", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("check")
    sub.add_parser("stats")
    n = sub.add_parser("nightly")
    n.add_argument("--budget", type=float, default=4.0, help="hours")
    n.add_argument("--backfill", choices=("none", "a"), default="none",
                   help="a: also start every channel at the recent window (phase A); never the older archive")
    n.add_argument("--phase-a-days", type=float, default=30.0)
    au = sub.add_parser("audit")
    au.add_argument("--budget", type=float, default=3.0, help="hours")
    b = sub.add_parser("backfill")
    b.add_argument("--budget", type=float, required=True, help="hours")
    b.add_argument("--container", type=int, action="append")
    b.add_argument("--phase-a-days", type=float, default=30.0)
    b.add_argument("--phases", choices=("a", "ab"), default="ab", help="a: recent window only (bounded validation)")
    b.add_argument("--from", dest="from_date", type=_date,
                   help="phase B stage: history from this date up to each seam (required with --phases ab)")
    r = sub.add_parser("rebuild")
    r.add_argument("--container", type=int, action="append", required=True)
    r.add_argument("--since", type=_date, required=True)
    r.add_argument("--until", type=_date)
    r.add_argument("--budget", type=float, default=24.0, help=argparse.SUPPRESS)
    sub.add_parser("serve-embed")
    d = sub.add_parser("derive")
    d.add_argument("--run", type=int, required=True)
    o = sub.add_parser("observer")
    o.add_argument("action", choices=("build", "drop", "regenerate", "edit", "notes", "approve", "refresh", "snapshot",
                                      "second-opinion", "bundle"))
    o.add_argument("--week", action="append", help="ISO week, e.g. 2026-W52 (build: repeatable)")
    o.add_argument("--name", help="snapshot: the baseline's name")
    o.add_argument("--variant", help="build: write into OBSERVER_DIR/variants/NAME, leaving the drafts alone")
    o.add_argument("--layout", choices=("minimal", "sections"), default="minimal",
                   help="build: cards with minimal prose (default) or the first drafts' prose sections")
    o.add_argument("--findings", default="all",
                   help="build: discovery families offered as candidates (all, none, or a comma list; minimal layout)")
    o.add_argument("--item", help="section key (see the review page)")
    o.add_argument("--note", default="", help="the editor's reason or instruction (kept as feedback)")
    o.add_argument("--heading")
    o.add_argument("--text-file", help="edit: a file with the section's new text")
    o.add_argument("--file", help="notes: the review notes file saved from the review page")
    o.add_argument("--who", default="an admin")
    sub.add_parser("lore").add_argument("--classify", action="store_true",
                                        help="ask the local model which expressions are known outside the server")
    sub.add_parser("chronicle")
    nt = sub.add_parser("notes", help="store review notes saved from a draft's or a report's page")
    nt.add_argument("--file", required=True)
    nt.add_argument("--who", required=True)
    sub.add_parser("atlas")
    args = ap.parse_args()
    if args.command == "backfill" and args.phases == "ab" and not args.from_date:
        ap.error("phase B runs in stages: give --from DATE (an approved stage, see docs/operations.md); "
                 "there is no unbounded archive run")
    if args.command == "serve-embed":
        from panoptibot.analysis.embed import serve

        if not env("EMBED_TOKEN"):
            sys.exit("EMBED_TOKEN is not set")
        rerank_env = None
        if env("RERANK_SERVE") == "1" and env("LLM_ENDPOINT") and env("ANALYSIS_DATABASE_URL"):
            endpoint = env("LLM_ENDPOINT")
            rerank_env = {"endpoint": endpoint, "model": env("RERANK_MODEL", env("LLM_MODEL", "Qwen4-35B-A3B")),
                          "swap_url": env("RERANK_SWAP_URL", endpoint.rsplit("/v1", 1)[0]),
                          "db_url": env("ANALYSIS_DATABASE_URL"), "budget": float(env("RERANK_BUDGET", "20")),
                          "metrics_url": env("RERANK_METRICS_URL", ""), "gte_dir": env("RERANK_GTE_DIR", "")}
        serve(env("EMBED_BIND", "127.0.0.1"), int(env("EMBED_PORT", "8460")), env("EMBED_TOKEN"),
              rerank_env=rerank_env)
        return
    url = env("ANALYSIS_DATABASE_URL")
    if not url:
        sys.exit("ANALYSIS_DATABASE_URL is not set")
    if args.command == "check":
        results = asyncio.run(check(url, env("QDRANT_URL", "http://127.0.0.1:6333"), env("QDRANT_API_KEY")))
        for name, ok in results:
            print(f"{'ok  ' if ok else 'FAIL'} {name}")
        sys.exit(0 if all(ok for _, ok in results) else 1)
    if args.command == "stats":
        for k, v in asyncio.run(stats(url)).items():
            print(f"{k}={v}")
        return
    if args.command == "derive":
        print(" ".join(f"{k}={v}" for k, v in sorted(asyncio.run(derive(url, args.run)).items())))
        return
    if args.command == "atlas":
        print(" ".join(f"{k}={v}" for k, v in asyncio.run(atlas(url)).items()))
        return
    if args.command == "chronicle":
        print(" ".join(f"{k}={v}" for k, v in asyncio.run(chronicle(url)).items()))
        return
    if args.command == "notes":
        print(" ".join(f"{k}={v}" for k, v in asyncio.run(notes(url, args.file, args.who)).items()))
        return
    if args.command == "lore":
        print(" ".join(f"{k}={v}" for k, v in asyncio.run(lore(url, args.classify)).items()))
        return
    if args.command == "observer":
        print(" ".join(f"{k}={v}" for k, v in asyncio.run(observer(url, args)).items()))
        return
    if args.command == "audit":
        if in_gpuq("AUDIT_GPU_RUN", sys.argv[1:]):   # the audit model needs both GPUs: hold them in gpuq
            return
        run_id, counts = asyncio.run(run(url, "audit", audit_work, args, model=env("AUDIT_MODEL", "GLM-5.3-Flash"),
                                         follow=False))
        print(f"run={run_id} status=ok " + " ".join(f"{k}={v}" for k, v in sorted(counts.items())))
        return
    work = {"nightly": nightly_work, "backfill": backfill_work, "rebuild": rebuild_work}[args.command]
    run_id, counts = asyncio.run(run(url, args.command, work, args))
    print(f"run={run_id} status=ok " + " ".join(f"{k}={v}" for k, v in sorted(counts.items())))


if __name__ == "__main__":
    main()
