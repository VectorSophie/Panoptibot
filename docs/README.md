# Panoptibot documentation

**Use it**
- [README](../README.md#run-it): install, configure, run, check.
- [Privacy](privacy.md): what is collected, what never is, opting out.
- [Deployment runbook](operations.md): retire v1, configure, start, watchdog, backups, failure drill, opening the
  gate. Written, not yet run.

**Understand it**
- [Architecture](architecture.md): repository layout, the 2.0 foundation.
- Specs, one per stage of 2.0 ([all specs and plans](superpowers/)):
  1. Foundation: [spec](superpowers/specs/2026-12-09-panoptibot-2-foundation-design.md),
     [plan](superpowers/plans/2026-12-09-panoptibot-2-foundation.md). Implemented, tested, and deployed on the bot host (2026-12-10).
  2. Analysis core: the conversation graph and admin `/recall`:
     [spec](superpowers/specs/2026-12-17-panoptibot-2-analysis-core-design.md), from the accepted
     [roadmap](superpowers/plans/2026-12-16-analysis-core-roadmap.md) and the
     [disentanglement spike](../experiments/disentangle/README.md). Being implemented. Chronicle, Lore Evolution
     and Culture Atlas get their own product designs later. Stage 1 [plan](superpowers/plans/2026-12-17-analysis-core-stage-1.md):
     deployed 2026-12-17. Stage 2 (pipeline): implemented, IRC gate and one bounded live window passed; runbook in
     [deploy.md](operations.md#analysis-pipeline-spec-2-stage-2-migration-run-2026-12-17).
  3. Public surface: The Weekly Observer, recall, time capsule. Not written.
- Analysis methods, models and evaluation: measured so far only in the experimental spike. Production pages come
  with spec 2, holding only measured results.

**Decide**
- [Decisions, approvals and reviews](decisions.md): what is approved, what needs a decision, what only the admins'
  review can supply, and what waits on what.

**History**
- [Devlog](devlog.md): what was built, tried, dropped and decided, newest at the bottom.

**Work on it**
- [CLAUDE.md](../CLAUDE.md): commands and rules for agents and contributors.
- `dev/check.sh`: tests, compile, entry points, package build, doc links. Run before every commit.
