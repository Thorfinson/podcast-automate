"""The remaining episodes of an outline written with overlap (D-293).

Each episode keeps a run of its own and every stage of it. Up to MAX_OPEN runs are open at once: while one episode is
reviewed, the next is written and the one after it gets its story material. The order the series is told in stays:

- an episode is written once the one before it has its draft, which its session reads in earlier/ as it reads the
  published ones (story_agent.earlier_scripts);
- it is reviewed once every episode before it is published, and the review is given each turn of those drafts that
  changed on the way (story_agent.earlier_changes), so nothing rests on a sentence the listeners never heard;
- after a run that stops, and when the series is asked to stop after an episode, no later run begins another stage.
  It finishes the one it is in, stays saved, and the next job of the series goes on with it (STATE).

Until 2026-12-24 each episode began when the one before it was published: material and review, over half of an
episode's hour and a half, held up a session that needs neither.
"""
from __future__ import annotations

import json
import threading
from contextvars import copy_context
from pathlib import Path

from .errors import AppError
from .logs import logger
from .models import RunManifest, now
from .runner import manifest_path, run_observer
from .script_artifacts import late_input
from .storage import file_hash, project_lock, read_optional_json, read_yaml, write_json
from .story_agent import drafts_replaced

# Runs open at once: one reviewed, one written, one that collects its material. More would only wait.
MAX_OPEN = 3
# The runs the series has begun and not published, by episode, with what each does: the next job of the series goes on
# with them, and the Studio shows them beside the job's own run.
STATE = Path("studio") / "series_runs.json"
# How often a waiting run looks for the wish to stop after the episode, a file the Studio writes.
POLL_SECONDS = 1.0
WORKING = {"planning": "preparing", "teaching": "preparing", "story": "writing", "review": "reviewing",
           "publish": "reviewing"}


def series_state(root: Path) -> dict:
    """studio/series_runs.json: {} when it is missing or unreadable."""
    saved = read_optional_json(root / STATE, {})
    return saved if isinstance(saved, dict) else {}


def recorded_runs(root: Path, outline: str) -> dict[str, str]:
    """The unpublished runs an earlier job of this outline's series left, by episode."""
    saved = series_state(root)
    if saved.get("outline") != outline:
        return {}
    return {row["episode"]: row["run_id"] for row in saved.get("runs") or []
            if isinstance(row, dict) and isinstance(row.get("episode"), str) and isinstance(row.get("run_id"), str)}


def leave_runs(root: Path) -> list[str]:
    """The worker of a series is gone: none of its unpublished runs works any more. Returns their ids."""
    saved = series_state(root)
    rows = [row for row in saved.get("runs") or [] if isinstance(row, dict) and isinstance(row.get("run_id"), str)]
    if any(row.get("state") != "stopped" for row in rows) or saved.get("stopping"):
        write_json(root / STATE, {**saved, "stopping": False, "runs": [{**row, "state": "stopped"} for row in rows]})
    return [row["run_id"] for row in rows]


class Member:
    """One episode run of the chain, and what its pipeline asks the chain (scripting.run_script's ``place``)."""

    def __init__(self, chain, index: int, episode: str, run_id: str | None):
        self.chain, self.index, self.episode, self.run_id = chain, index, episode, run_id
        self.manifest: RunManifest | None = None
        self.result: RunManifest | None = None
        self.error: BaseException | None = None
        self.ended = self.published = False
        self.thread: threading.Thread | None = None

    def done(self, stage: str) -> bool:
        record = self.manifest.stages.get(stage) if self.manifest is not None else None
        return self.published or (record is not None and record.status == "completed")

    def state(self) -> str:
        """What the run does, as the Studio's page names it (job.ahead.<state>)."""
        if self.ended:
            return "stopped"
        stages = self.manifest.stages if self.manifest is not None else {}
        working = next((name for name, record in stages.items() if record.status == "running"), None)
        if working:
            return WORKING.get(working, "preparing")
        return "written" if self.done("story") else "prepared" if self.done("teaching") else "preparing"

    def may_start(self, stage: str) -> bool:
        return self.chain.may_start(self, stage)

    def drafts(self) -> dict[str, Path]:
        """The accepted drafts of the episodes before this one that are not published yet, by episode."""
        with self.chain.changed:
            before = [m for m in self.chain.members[:self.index] if not m.published and m.run_id]
        return {m.episode: manifest_path(self.chain.root, m.run_id).parent / "drafts" / f"{m.episode}.json"
                for m in before}


class SeriesChain:
    """Writes ``episodes``, the outline's unwritten ones in order. ``write(episode, run_id, place)`` runs one episode's
    run to its end, a new one or ``run_id`` where it stopped; ``finished(run)`` follows each published one, in order;
    ``stop_asked()`` says whether the series is to end after the episode it writes. ``known`` are runs an earlier job
    left (recorded_runs), taken up where ``reusable`` allows; ``resumed`` is the episode whose run the user resumes,
    which goes on as it is or stops with its reason."""

    def __init__(self, root: Path, outline: str, episodes: list[str], *, write, finished, stop_asked,
                 known: dict[str, str] | None = None, resumed: str | None = None, reusable=lambda run_id: True):
        self.root, self.outline, self.episodes = root, outline, episodes
        self.write, self.finished, self.stop_asked = write, finished, stop_asked
        self.resumed, self.reusable = resumed, reusable
        self.waiting = {episode: run_id for episode, run_id in (known or {}).items() if episode in episodes}
        self.members: list[Member] = []
        # Reentrant: a change is told to the job's observer and starts the next run while the lock is held.
        self.changed = threading.Condition(threading.RLock())
        # The episode after which the series ends because it was asked to, and whether nothing begins any more.
        self.stop_at: int | None = None
        self.closing = False
        self.observer = run_observer.get()
        self.context = copy_context()
        self.pointed = self.shown = self.saved = None

    @property
    def stopping(self) -> bool:
        return self.closing or self.stop_at is not None

    # --- what the runs ask and tell ---------------------------------------------------------------

    def may_start(self, member: Member, stage: str) -> bool:
        """Wait until ``member`` may begin ``stage``; False when the series ends before it may."""
        with self.changed:
            while True:
                before = self.members[:member.index]
                if self.stopping or any(m.ended and not m.published for m in before):
                    return False
                waiting = [m for m in before if not m.published]
                if not waiting:
                    return True
                # Asked to stop after the episode, the runs ahead begin nothing new; the wish can be taken back until
                # that episode is published.
                if stage in ("planning", "teaching", "story") and not self.stop_asked() and (
                        stage != "story" or all(m.done("story") for m in waiting)):
                    return True
                self.changed.wait(POLL_SECONDS)

    def seen(self, member: Member, manifest: RunManifest) -> None:
        """A run saved its manifest (runner.run_observer)."""
        with self.changed:
            member.run_id, member.manifest = manifest.run_id, manifest.model_copy(deep=True)
            self.told(member)

    def told(self, member: Member | None = None) -> None:
        """Tell everyone what changed. The job shows the first run still at work, so one that stopped gives way to the
        run finishing its stage; runs/latest.json names the first one not published, which a resume goes on with."""
        first = next((m for m in self.members if not m.published), None)
        if first is not None and first.run_id and first.run_id != self.pointed:
            write_json(self.root / "runs/latest.json", {"run_id": first.run_id})
            self.pointed = first.run_id
        shown = next((m for m in self.members if not m.ended and m.manifest is not None), None)
        if shown is not None and self.observer and (shown is member or shown is not self.shown):
            self.observer(shown.manifest)
        self.shown = shown or self.shown
        self.save()
        self.start_due()
        self.changed.notify_all()

    def save(self, over=False) -> None:
        begun = {m.episode: m for m in self.members}
        rows = []
        for episode in self.episodes:
            member = begun.get(episode)
            if member is None:
                if episode in self.waiting:
                    rows.append({"episode": episode, "run_id": self.waiting[episode], "state": "stopped"})
            elif member.run_id and not member.published:
                rows.append({"episode": episode, "run_id": member.run_id, "state": member.state()})
        state = {"outline": self.outline, "stopping": self.stopping and not over, "runs": rows}
        if state != self.saved:
            write_json(self.root / STATE, {**state, "updated_at": now()})
            self.saved = state

    # --- the runs -----------------------------------------------------------------------------------

    def start_due(self) -> None:
        """Begin the next episode's run once it may: the first one not published at once, a later one when the run
        before it has its material and MAX_OPEN allows another."""
        while len(self.members) < len(self.episodes) and not self.stopping:
            before = self.members
            if any(m.ended and not m.published for m in before):
                return
            if any(not m.published for m in before) and (
                    not before[-1].done("teaching") or self.stop_asked()
                    or sum(not m.published for m in before) >= MAX_OPEN):
                return
            episode = self.episodes[len(before)]
            member = Member(self, len(before), episode, self.usable(episode))
            self.waiting.pop(episode, None)
            self.members.append(member)
            member.thread = threading.Thread(target=self.context.copy().run, args=(self.write_member, member),
                                             name=f"series-{episode}", daemon=True)
            member.thread.start()

    def usable(self, episode: str) -> str | None:
        """The run an earlier job left for ``episode``, unless it cannot be this series' any more: gone, finished, of
        another outline, refused by ``reusable``, or written after a draft of an earlier episode that is written anew."""
        run_id = self.waiting.get(episode)
        if run_id is None:
            return None
        work = manifest_path(self.root, run_id).parent
        try:
            manifest = RunManifest.model_validate(read_yaml(work / "run_manifest.yaml"))
            request = json.loads((work / "script_request.json").read_text(encoding="utf-8"))
            same = (request.get("episode") == episode and manifest.status != "completed" and
                    file_hash(work / "series_plan.json") ==
                    file_hash(manifest_path(self.root, self.outline).parent / "series_plan.json"))
        except (OSError, ValueError, AttributeError, AppError):
            return None
        drafts = {m.episode: manifest_path(self.root, m.run_id).parent / "drafts" / f"{m.episode}.json"
                  if m.run_id else None for m in self.members if not m.published}
        if same and (episode == self.resumed or self.reusable(run_id)) and \
                not drafts_replaced(self.root, work, episode, drafts):
            return run_id
        logger("worker").info("Der begonnene Lauf %s für %s passt nicht mehr; die Folge beginnt neu.", run_id, episode)
        return None

    def write_member(self, member: Member) -> None:
        run_observer.set(lambda manifest: self.seen(member, manifest))
        result = error = None
        try:
            try:
                result = self.write(member.episode, member.run_id, member)
            except AppError as exc:
                if member.run_id is None or member.manifest is not None or exc.code != "inputs_changed" or \
                        member.episode == self.resumed:
                    raise
                # The brief changed since that run began ahead: the episode starts over with today's.
                logger("worker").info("Eingaben seit %s geändert; %s beginnt neu.", member.run_id, member.episode)
                member.run_id = None
                result = self.write(member.episode, None, member)
        except BaseException as exc:  # noqa: BLE001  (raised by run() once this episode is the series' next)
            error = exc
        with self.changed:
            member.result, member.error = result, error
            if result is not None:
                member.run_id, member.manifest = result.run_id, result.model_copy(deep=True)
            member.ended, member.published = True, error is None and result.status == "completed"
            if member.published and self.stop_at is None and self.stop_asked():
                self.stop_at = member.index
            self.told(member)

    def ended(self, index: int) -> Member:
        with self.changed:
            while True:
                self.start_due()
                if index < len(self.members) and self.members[index].ended:
                    return self.members[index]
                self.changed.wait(POLL_SECONDS)

    def run(self) -> tuple[RunManifest | None, bool]:
        """Write the episodes; returns the run of the first one that stopped, else of the last one written, and whether
        the series ended because it was asked to. The project stays locked for the whole chain: its runs share it."""
        last, interrupted = None, False
        with project_lock(self.root):
            try:
                for index in range(len(self.episodes)):
                    member = self.ended(index)
                    if member.error is not None:
                        raise member.error
                    last = member.result
                    if not member.published:
                        break
                    self.finished(last)
                    if self.stop_at == index:
                        break
            except KeyboardInterrupt:
                interrupted = True
                raise
            finally:
                with self.changed:
                    self.closing = True
                    self.save()
                    self.changed.notify_all()
                if not interrupted:
                    # The runs ahead end with the stage they are in; what they did stays for the next job.
                    for member in list(self.members):
                        member.thread.join()
                    self.save(over=True)
        return last, self.stop_at is not None


def keeps(root: Path, *, minutes, choice: dict | None, renew_stopped: bool):
    """Which recorded run goes on (SeriesChain.reusable): one begun at the length asked for and, for a series started
    anew (``renew_stopped``), with today's text ``choice`` and not stopped by an error of its own, which a fresh run may
    not meet again. A resume of the series goes on with every one."""
    def reusable(run_id: str) -> bool:
        work = manifest_path(root, run_id).parent
        if late_input(work, "episode_minutes") != minutes:
            return False
        if not renew_stopped:
            return True
        saved = (read_optional_json(work / "script_request.json", {}) or {}).get("text_generation")
        return saved == choice and read_yaml(work / "run_manifest.yaml").get("status") not in ("blocked", "failed")
    return reusable
