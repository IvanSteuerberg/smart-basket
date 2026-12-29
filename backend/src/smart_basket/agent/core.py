"""In-house perceive-act harness for the recommender agent (ADR 0022).

The loop starts on an observation, lets a `Policy` choose one candidate action, and applies its
effect in two phases (`propose` → `validate` → `apply`). It enforces a step cap, a time budget,
bounded retries with a deterministic fallback, a low-confidence override that asks the shopper,
and a pause/resume cycle around `waiting_shopper`. The module is pure: no network, no database.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from smart_basket.agent.actions import ActionKind, CandidateAction, valid_actions
from smart_basket.agent.observations import Observation, ObservationKind, jsonable
from smart_basket.agent.state import AgentState, PendingQuestion, RunStatus
from smart_basket.llm.base import LLMQuotaError


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    """What a policy returns: the chosen candidate key and, when available, its confidence."""

    action_key: str
    confidence: float | None = None
    probabilities: dict[str, float] | None = None
    raw_response: str | None = None
    model_name: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "action_key": self.action_key,
            "confidence": self.confidence,
            "probabilities": jsonable(self.probabilities),
            "raw_response": self.raw_response,
            "model_name": self.model_name,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PolicyDecision:
        return cls(
            action_key=str(data["action_key"]),
            confidence=data.get("confidence"),
            probabilities=_probabilities(data),
            raw_response=data.get("raw_response"),
            model_name=data.get("model_name"),
        )


class Policy(Protocol):
    """Anything that can choose one candidate action for an observation."""

    name: str

    def choose(
        self,
        state: AgentState,
        observation: Observation,
        candidates: Sequence[CandidateAction],
    ) -> PolicyDecision: ...


@dataclass(frozen=True, slots=True)
class Proposal:
    """First phase of an effect: what the executor intends to do, before touching the state."""

    action: CandidateAction
    summary: str
    payload: dict[str, Any] = field(default_factory=dict)


class AlreadySo(str):
    """Why an action is not needed: the plan is already as it asks. The shopper can read it."""


class ActionExecutor(Protocol):
    """Two-phase effect: propose, validate, then apply. `validate` returns an error or None."""

    def propose(self, state: AgentState, action: CandidateAction) -> Proposal: ...

    def validate(self, state: AgentState, proposal: Proposal) -> str | None: ...

    def apply(self, state: AgentState, proposal: Proposal) -> AgentState: ...


class NoOpExecutor:
    """Executor that always succeeds and keeps the state: `no_hacer_nada` and tests."""

    def propose(self, state: AgentState, action: CandidateAction) -> Proposal:
        return Proposal(action=action, summary=action.label)

    def validate(self, state: AgentState, proposal: Proposal) -> str | None:
        return None

    def apply(self, state: AgentState, proposal: Proposal) -> AgentState:
        return state


_DEFAULT_ACTION_KINDS: dict[ObservationKind, ActionKind] = {
    ObservationKind.VAGUE_LINE: ActionKind.PREGUNTAR,
    ObservationKind.MISSING_EVERYWHERE: ActionKind.DEJAR_SIN_COMPRAR,
    ObservationKind.NEAR_TIE: ActionKind.NO_HACER_NADA,
    ObservationKind.SHOPPER_REQUEST: ActionKind.NO_HACER_NADA,
}


class DefaultPolicy:
    """Deterministic degradation mode: a fixed table, no model, used for the ablation (FR-41)."""

    name = "default"

    def choose(
        self,
        state: AgentState,
        observation: Observation,
        candidates: Sequence[CandidateAction],
    ) -> PolicyDecision:
        target = _DEFAULT_ACTION_KINDS[observation.kind]
        chosen = next((item for item in candidates if item.kind is target), None)
        if chosen is None:
            chosen = next(
                (item for item in candidates if item.kind is ActionKind.NO_HACER_NADA),
                candidates[0] if candidates else None,
            )
        key = chosen.key if chosen is not None else ActionKind.NO_HACER_NADA.value
        return PolicyDecision(action_key=key)


ScriptedItem = (
    PolicyDecision | str | Exception | Callable[[AgentState, Observation], PolicyDecision | str]
)


class ScriptedPolicy:
    """Policy for deterministic tests: replays decisions, keys, exceptions or callables."""

    name = "scripted"

    def __init__(self, script: Sequence[ScriptedItem]) -> None:
        self._script = list(script)
        self._position = 0

    def choose(
        self,
        state: AgentState,
        observation: Observation,
        candidates: Sequence[CandidateAction],
    ) -> PolicyDecision:
        if self._position >= len(self._script):
            raise RuntimeError("ScriptedPolicy script exhausted")
        item = self._script[self._position]
        self._position += 1
        if isinstance(item, Exception):
            raise item
        if isinstance(item, PolicyDecision):
            return item
        if callable(item):
            item = item(state, observation)
            if isinstance(item, PolicyDecision):
                return item
        return PolicyDecision(action_key=str(item))


@dataclass(frozen=True, slots=True)
class StepRecord:
    """One row of the run trace: the observation, the choice and what happened."""

    step_number: int
    observation: Observation | None
    candidates: tuple[CandidateAction, ...]
    chosen_action: str | None
    action_args: dict[str, Any]
    confidence: float | None
    probabilities: dict[str, float] | None
    retries: int
    result: str | None
    latency_ms: float
    error: str | None
    used_default: bool
    overridden: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_number": self.step_number,
            "observation": self.observation.to_dict() if self.observation is not None else None,
            "candidates": [item.to_dict() for item in self.candidates],
            "chosen_action": self.chosen_action,
            "action_args": jsonable(self.action_args),
            "confidence": self.confidence,
            "probabilities": jsonable(self.probabilities),
            "retries": self.retries,
            "result": self.result,
            "latency_ms": self.latency_ms,
            "error": self.error,
            "used_default": self.used_default,
            "overridden": self.overridden,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> StepRecord:
        observation = data.get("observation")
        return cls(
            step_number=int(data["step_number"]),
            observation=Observation.from_dict(observation) if observation is not None else None,
            candidates=tuple(
                CandidateAction.from_dict(item) for item in data.get("candidates") or ()
            ),
            chosen_action=data.get("chosen_action"),
            action_args=dict(data.get("action_args") or {}),
            confidence=data.get("confidence"),
            probabilities=_probabilities(data),
            retries=int(data.get("retries", 0)),
            result=data.get("result"),
            latency_ms=float(data.get("latency_ms", 0.0)),
            error=data.get("error"),
            used_default=bool(data.get("used_default", False)),
            overridden=bool(data.get("overridden", False)),
        )


@dataclass(frozen=True, slots=True)
class RunResult:
    """Outcome of one run: the final state, its trace and the limit that stopped it.

    `stopped_reason` is `"max_steps"` when pending observations remain after the step cap,
    `"time_budget"` on timeout, `"waiting_shopper"` when the run paused and `None` when it
    completed normally.
    """

    state: AgentState
    steps: tuple[StepRecord, ...]
    status: RunStatus
    total_latency_ms: float
    policy_name: str
    model_name: str | None
    stopped_reason: str | None = None


@dataclass(frozen=True, slots=True)
class HarnessConfig:
    """Limits fixed by ADR 0022: six steps and two retries, with an optional time budget."""

    max_steps: int = 6
    time_budget_ms: int = 10_000
    max_retries: int = 2
    low_confidence_threshold: float | None = None


class AgentHarness:
    """Runs the perceive-act loop of a `Policy`, enforcing every limit of ADR 0022.

    The loop is agent-agnostic. It only needs the state to expose `observations`,
    `steps_taken` and `status` (and to support `dataclasses.replace`), and the candidates to
    expose `key`, `kind`, `args`, `label` and `to_dict()`. The four keyword parameters let a
    second agent reuse the exact same loop with its own vocabulary:

    * `candidate_generator` lists the valid candidates (defaults to `valid_actions`);
    * `fallback_policy` is the degradation mode after repeated failures (defaults to
      `DefaultPolicy`);
    * `low_confidence_action` is the kind the loop forces when the confidence is too low
      (defaults to `ActionKind.PREGUNTAR`); `None` disables the override;
    * `pause_action` is the kind that pauses the run into `waiting_shopper` (defaults to
      `ActionKind.PREGUNTAR`); `None` disables pausing, as the offline catalog agent needs;
    * `request_handler` reads a shopper's message whole and does everything it asks (ADR 0041),
      when the policy can read messages; without it a message gets one action like the rest.
    """

    def __init__(
        self,
        config: HarnessConfig | None = None,
        *,
        candidate_generator: Callable[[Any, Any], Sequence[Any]] | None = None,
        fallback_policy: Any | None = None,
        low_confidence_action: Any | None = ActionKind.PREGUNTAR,
        pause_action: Any | None = ActionKind.PREGUNTAR,
        request_handler: Callable[..., tuple[Any, tuple[StepRecord, ...], str | None]]
        | None = None,
    ) -> None:
        self.config = config if config is not None else HarnessConfig()
        self.candidate_generator = (
            candidate_generator if candidate_generator is not None else valid_actions
        )
        self.fallback_policy = fallback_policy if fallback_policy is not None else DefaultPolicy()
        self.low_confidence_action = low_confidence_action
        self.pause_action = pause_action
        self.request_handler = request_handler

    def run(
        self,
        state: AgentState,
        policy: Policy,
        executors: Mapping[ActionKind, ActionExecutor],
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> RunResult:
        return self._loop(state, policy, executors, clock)

    def resume(
        self,
        state: AgentState,
        answer: Mapping[str, Any],
        policy: Policy,
        executors: Mapping[ActionKind, ActionExecutor],
        *,
        apply_answer: Callable[[AgentState, Mapping[str, Any]], AgentState] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> RunResult:
        """Continue a paused run with the shopper's answer.

        `apply_answer` may turn the answer into state changes or new observations. Without it,
        the answer's `message` becomes a `shopper_request` observation so the loop can react.
        Only a run paused on `waiting_shopper` can be resumed, and `steps_taken` keeps counting
        towards the hard step cap of ADR 0022.
        """
        if state.status is not RunStatus.WAITING_SHOPPER:
            raise ValueError("cannot resume a run that is not waiting_shopper")
        if apply_answer is not None:
            updated = apply_answer(state, answer)
        else:
            message = answer.get("message")
            observations = state.observations
            if isinstance(message, str) and message.strip():
                observations = (
                    *observations,
                    Observation(
                        kind=ObservationKind.SHOPPER_REQUEST,
                        summary=message.strip(),
                        details={"message": message.strip()},
                    ),
                )
            updated = replace(
                state,
                observations=observations,
                shopper_message=message if isinstance(message, str) else state.shopper_message,
            )
        updated = replace(updated, pending_question=None, status=RunStatus.RUNNING)
        return self._loop(updated, policy, executors, clock)

    def _loop(
        self,
        state: AgentState,
        policy: Policy,
        executors: Mapping[ActionKind, ActionExecutor],
        clock: Callable[[], float],
    ) -> RunResult:
        started = clock()
        steps: list[StepRecord] = []
        model_name: str | None = None
        status = RunStatus.COMPLETED
        stopped_reason: str | None = None
        #: Steps that came out of one reading: only the reading counts towards the cap.
        followed = 0

        while True:
            if state.status is RunStatus.WAITING_SHOPPER:
                status, stopped_reason = RunStatus.WAITING_SHOPPER, "waiting_shopper"
                break
            if state.status is RunStatus.FAILED:
                status = RunStatus.FAILED
                break
            if not state.observations:
                status = RunStatus.COMPLETED
                break
            if state.steps_taken - followed >= self.config.max_steps:
                status, stopped_reason = RunStatus.COMPLETED, "max_steps"
                break
            if (clock() - started) * 1000.0 >= self.config.time_budget_ms:
                status, stopped_reason = RunStatus.TIMED_OUT, "time_budget"
                break

            step_started = clock()
            observation = state.observations[0]
            remaining = state.observations[1:]
            step_policy = policy
            if (
                self.request_handler is not None
                and observation.kind is ObservationKind.SHOPPER_REQUEST
                and not (state.shopper_message or "").strip()
            ):
                # A stale request can outlive its message. Catalog text is never a
                # shopper instruction. Keep the remaining observations and history.
                state = replace(state, shopper_message=None)
                kind = ActionKind.NO_HACER_NADA
                candidates = (CandidateAction(kind.value, kind, {}, "Sin mensaje del comprador"),)
                step_policy = DefaultPolicy()
            elif (
                self.request_handler is not None
                and observation.kind is ObservationKind.SHOPPER_REQUEST
                and callable(getattr(policy, "read_request", None))
            ):
                state, read_steps, read_model = self.request_handler(
                    policy,
                    replace(state, observations=remaining),
                    observation,
                    executors,
                    clock=clock,
                )
                model_name = read_model or model_name
                steps.extend(read_steps)
                followed += max(0, len(read_steps) - 1)
                state = replace(state, observations=_still_open(state))
                continue
            else:
                candidates = self.candidate_generator(state, observation)
            decision, action, retries, used_default, error = self._choose(
                step_policy, state, observation, candidates
            )
            if decision.model_name is not None:
                model_name = decision.model_name
            action, overridden = self._apply_confidence_override(decision, action, candidates)

            # Executors work on a state where the handled observation is already consumed.
            working = replace(state, observations=remaining)
            new_state = working
            result: str | None = None
            if action is None:
                error = error or "no valid action to apply"
                applied = False
            elif (executor := executors.get(action.kind)) is None:
                error = f"no executor for action {action.kind.value}"
                applied = False
            else:
                applied, new_state, result, execution_error = self._execute(
                    executor, working, action
                )
                if execution_error is not None:
                    error = execution_error

            step_number = state.steps_taken + 1
            state = replace(new_state if applied else working, steps_taken=step_number)

            if (
                applied
                and action is not None
                and self.pause_action is not None
                and action.kind == self.pause_action
            ):
                state = replace(
                    state,
                    pending_question=state.pending_question or _question_for(action, observation),
                    status=RunStatus.WAITING_SHOPPER,
                )

            steps.append(
                StepRecord(
                    step_number=step_number,
                    observation=observation,
                    candidates=candidates,
                    chosen_action=action.key if action is not None else None,
                    action_args=dict(action.args) if action is not None else {},
                    confidence=decision.confidence,
                    probabilities=decision.probabilities,
                    retries=retries,
                    result=result,
                    latency_ms=(clock() - step_started) * 1000.0,
                    error=error,
                    used_default=used_default,
                    overridden=overridden,
                )
            )

        return RunResult(
            state=replace(state, status=status),
            steps=tuple(steps),
            status=status,
            total_latency_ms=(clock() - started) * 1000.0,
            policy_name=policy.name,
            model_name=model_name,
            stopped_reason=stopped_reason,
        )

    def _choose(
        self,
        policy: Policy,
        state: AgentState,
        observation: Observation,
        candidates: Sequence[CandidateAction],
    ) -> tuple[PolicyDecision, CandidateAction | None, int, bool, str | None]:
        attempts = 0
        retries = 0
        last_error: str | None = None
        while True:
            attempts += 1
            try:
                decision = policy.choose(state, observation, candidates)
                action = _resolve(candidates, decision.action_key)
                if action is None:
                    raise ValueError(f"unknown action_key {decision.action_key!r}")
                return decision, action, attempts - 1, False, None
            except Exception as exc:  # a policy may raise anything; the harness retries
                last_error = _describe(exc)
                retries = attempts - 1
                if isinstance(exc, LLMQuotaError):
                    break
                if attempts > self.config.max_retries:
                    break
        fallback = self.fallback_policy.choose(state, observation, candidates)
        action = _resolve(candidates, fallback.action_key)
        if action is None and candidates:
            action = candidates[0]
        return fallback, action, retries, True, last_error

    def _apply_confidence_override(
        self,
        decision: PolicyDecision,
        action: CandidateAction | None,
        candidates: Sequence[CandidateAction],
    ) -> tuple[CandidateAction | None, bool]:
        """Return the action to run and whether the low-confidence rule replaced the choice."""
        threshold = self.config.low_confidence_threshold
        if (
            threshold is None
            or decision.confidence is None
            or decision.confidence >= threshold
            or self.low_confidence_action is None
        ):
            return action, False
        ask = next((item for item in candidates if item.kind == self.low_confidence_action), None)
        if ask is None or ask is action:
            return action, False
        return ask, True

    def _execute(
        self,
        executor: ActionExecutor,
        state: AgentState,
        action: CandidateAction,
    ) -> tuple[bool, AgentState, str | None, str | None]:
        # `propose` and `apply` are third-party code: either may raise. A failure must never
        # corrupt the run, so each phase is guarded and the loop keeps `state` untouched,
        # recording the error in the step instead of losing the run.
        try:
            proposal = executor.propose(state, action)
        except Exception as exc:
            return False, state, None, _describe(exc)
        try:
            problem = executor.validate(state, proposal)
        except Exception as exc:
            return False, state, None, _describe(exc)
        if problem is not None:
            # The caller already consumed the observation. Dropping it without applying is
            # safe: the state stays intact, no partial effect happens, and the step records
            # why, instead of retrying the same rejected observation forever.
            return False, state, None, f"validation failed: {problem}"
        try:
            return True, executor.apply(state, proposal), proposal.summary, None
        except Exception as exc:
            return False, state, None, _describe(exc)


def _resolve(candidates: Sequence[CandidateAction], key: str) -> CandidateAction | None:
    return next((item for item in candidates if item.key == key), None)


def _probabilities(data: Mapping[str, Any]) -> dict[str, float] | None:
    """Rebuild the optional probability map shared by `PolicyDecision` and `StepRecord`."""
    raw = data.get("probabilities")
    return dict(raw) if raw else None


def _question_for(action: CandidateAction, observation: Observation) -> PendingQuestion:
    index = action.args.get("line_index")
    message = observation.details.get("message") or observation.details.get("text")
    if observation.kind is ObservationKind.SHOPPER_REQUEST and message:
        prompt = f"No estoy seguro de cómo aplicar «{message}». ¿Puedes concretarlo?"
    else:
        prompt = observation.summary
    return PendingQuestion(
        line_index=index if isinstance(index, int) else None,
        prompt=prompt,
        options=tuple(dict(item) for item in action.args.get("options") or ()),
    )


def _describe(exc: Exception) -> str:
    message = str(exc)
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


def _still_open(state: AgentState) -> tuple[Observation, ...]:
    """What is left to look at once a message was answered.

    The list was observed before the message, which may have settled it, and the answer already
    says what cannot be bought: only a line whose type is still unknown needs a question.
    """
    vague = {line.index for line in state.lines if line.status == "vague"}
    return tuple(
        seen
        for seen in state.observations
        if seen.kind is ObservationKind.VAGUE_LINE and seen.line_index in vague
    )
