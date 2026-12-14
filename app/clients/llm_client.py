"""One thin OpenAI-compatible client per AI-team role.

Every role is configured independently (base_url/model/api_key) so a
future deployment can point one role at a different provider without
touching any business logic that calls it — nothing in ingestion/,
retrieval/, or reasoning/ constructs a client or knows a base_url.

Base URLs are never hardcoded: every value here comes from
app.config.get_config(), which reads env vars (specs/v4.2, "config via
env vars / a settings file, do not hardcode base_urls").
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Callable

from openai import APIStatusError, APITimeoutError, OpenAI

from .. import core_store
from ..config import get_config
from .anthropic_client import AnthropicLLMClient
from .local_embedder import LocalEmbedderClient

cfg = get_config()

# Superadmin-toggled (app/main.py's /api/superadmin/llm-provider), not an
# env var — meant to be flipped live, without a redeploy. "nebius" is the
# default/fallback for any value that isn't "anthropic".
_PROVIDER_SETTING_KEY = "llm_provider"


# A generation call must fail fast, not hang — found live: with max_tokens
# raised to 100_000 (to stop truncation crashes) and no request timeout,
# a slow/verbose response on a broad question left a traversal hop
# blocked on a raw socket read for 3+ minutes with no error, "running..."
# forever in the UI. 90s is generous for any of this app's real prompts
# (the largest observed real call — a full traversal judge on 20+
# candidates — finished in a few seconds) while still turning a genuine
# stall into a clean, fast openai.APIError instead of an indefinite hang.
_CHAT_TIMEOUT_SECONDS = 90.0
_STREAM_MAX_SECONDS = 150.0  # total wall-clock ceiling for a single streamed call

# embed() had no timeout at all until found live, 2026-11-25: with a
# dedicated embedding deployment unreachable, a request/consult/library-
# chat call hung indefinitely on a raw socket read instead of failing
# with a clean error — the same failure mode _CHAT_TIMEOUT_SECONDS above
# already exists to prevent, just never applied here. 30s is generous
# for an embedding call (far cheaper than a generation call) while still
# turning a genuine stall into a fast openai.APIError.
_EMBED_TIMEOUT_SECONDS = 30.0

# Disables hidden reasoning for every model family this app has hit so
# far — moonshotai/Kimi-K3's "thinking" costs 30-120s+ per call with no
# visible quality difference on this app's prompts (found live,
# 2026-09-14); a dedicated Qwen3 deployment (Qwen3-32B-Ckn0Os, found
# live 2026-09-15) turned out to default to thinking-on too, but is
# controlled by a *different* key (chat_template_kwargs.enable_thinking)
# and — unlike Kimi — inlines the <think>...</think> block directly in
# the message content instead of a separate reasoning_tokens field,
# which would silently break chat_json()'s strict JSON parsing, not
# just add latency. Both keys are included so this one constant works
# regardless of which model a role resolves to — confirmed live that
# each family ignores the other's key harmlessly rather than erroring,
# so there's no need to branch on model name per call site.
NO_THINKING = {
    "thinking": {"type": "disabled"},
    "chat_template_kwargs": {"enable_thinking": False},
}


class Role(str, Enum):
    READER = "reader"
    GRAPH_BUILDER = "graph_builder"
    EMBEDDER = "embedder"
    ANSWER_ENGINE = "answer_engine"
    REASONER = "reasoner"
    # LLM-as-judge Checker (app/reasoning/llm_checker.py) — distinct from
    # the local HF-classifier Checker (app/reasoning/checker.py, cfg.
    # checker_model/checker_threshold), which isn't a chat role at all.
    CHECKER = "checker_llm"


# Role.ANSWER_ENGINE makes several small, fast judging/decomposition calls
# per retrieval (decompose_query, rerank, seed judging, hop judging) —
# normally 1-3s each on Qwen3-30B-Instruct. Found live, 2026-12-02: Nebius's
# shared endpoint has real tail latency (one otherwise-identical call
# measured 6.6s vs 99s back to back earlier this session), and at the full
# 90s timeout a single unlucky call in that chain can single-handedly turn
# a normally-fast retrieval phase into the dominant cost of a whole
# request — a user reported a 2.5-minute answer where "Retrieving from the
# library" was by far the longest step. A tighter timeout plus one fast
# retry (chat_json, below) bounds that per-call worst case to ~2x this
# instead of up to 90s, without touching Reasoner/Checker, which
# legitimately need the full budget for a real answer.
_FAST_TIMEOUT_SECONDS = 20.0
_FAST_TIMEOUT_ROLES = {Role.ANSWER_ENGINE}


# Anthropic model each role maps to when the provider is "anthropic" — no
# Role.EMBEDDER entry: Anthropic has no embeddings endpoint, so Embedder
# always stays on Nebius regardless of this setting (see get_client()).
#
#   Reasoner (final, user-facing answer) -> Opus 5: quality matters most
#   here, it's the one thing the practitioner actually reads.
#   Checker (LLM-as-judge anti-hallucination) -> Sonnet 5: needs real
#   judgment to catch unsupported claims, but runs once per answer
#   (batched), not per passage, so Opus-tier cost isn't justified.
#   Reader (per-source summary/grade, once per ingest) -> Sonnet 5: same
#   reasoning as Checker — quality-sensitive, low volume.
#   Graph-builder (per-passage extraction) and Answer-engine (per-hop
#   relevance judging) -> Haiku 4.5: both run many times per
#   ingest/consult (ThreadPoolExecutor fan-out in app/main.py/
#   retrieval/traversal.py), so speed/cost matters more than on the
#   other three roles.
_ANTHROPIC_MODELS = {
    Role.READER: "claude-sonnet-5",
    Role.GRAPH_BUILDER: "claude-haiku-4-5-20251001",
    Role.ANSWER_ENGINE: "claude-haiku-4-5-20251001",
    Role.REASONER: "claude-opus-5",
    Role.CHECKER: "claude-sonnet-5",
}


@dataclass(frozen=True)
class RoleConfig:
    model: str
    base_url: str
    api_key: str


def _role_config(role: Role) -> RoleConfig:
    # Every role defaults to the shared Nebius endpoint (cfg.nebius_base_url
    # / cfg.nebius_api_key) but can be pointed elsewhere independently via
    # its own <ROLE>_BASE_URL / <ROLE>_API_KEY env var — see config.py.
    model, base_url, api_key = {
        Role.READER: (cfg.reader_model, cfg.reader_base_url, cfg.reader_api_key),
        Role.GRAPH_BUILDER: (cfg.graph_builder_model, cfg.graph_builder_base_url,
                             cfg.graph_builder_api_key),
        Role.EMBEDDER: (cfg.embedder_model, cfg.embedder_base_url, cfg.embedder_api_key),
        Role.ANSWER_ENGINE: (cfg.retrieval_model, cfg.retrieval_base_url, cfg.retrieval_api_key),
        Role.REASONER: (cfg.reasoner_model, cfg.reasoner_base_url, cfg.reasoner_api_key),
        Role.CHECKER: (cfg.checker_llm_model, cfg.checker_llm_base_url, cfg.checker_llm_api_key),
    }[role]
    return RoleConfig(model=model, base_url=base_url, api_key=api_key)


class LLMClient:
    """An OpenAI-compatible client bound to one AI-team role.

    Construction is cheap (no network call) and clients are safe to cache
    per-role at module level in callers — see get_client() below.
    """

    def __init__(self, role: Role):
        self.role = role
        self._rc = _role_config(role)
        self.model = self._rc.model
        self._client = OpenAI(base_url=self._rc.base_url, api_key=self._rc.api_key)

    @staticmethod
    def _check_budget() -> None:
        """Every LLMClient call is a Nebius call (AnthropicLLMClient is a
        separate class entirely) — raises NebiusBudgetExhausted before
        placing the request if tracked spend has already reached the
        configured balance. See app/nebius_budget.py's module docstring
        for why this is manual-balance-based, not a live Nebius check."""
        from app.nebius_budget import check_budget
        check_budget()

    def chat_json(self, system: str, prompt: str, schema: dict,
                  max_tokens: int = 20_000, extra_body: dict | None = None) -> tuple[dict, dict]:
        """One structured-output call. Returns (parsed_dict, usage).

        max_tokens defaults to 20_000, not 100_000 — a dedicated Qwen3-32B
        deployment (Qwen3-32B-Ckn0Os, found live 2026-09-15) caps
        max_tokens at 40_960 and rejects anything higher outright (a
        BadRequestError, not a truncation), so a ceiling that has to work
        across every role's model can't assume a huge shared-catalog
        context window. 20_000 is still far above any real response shape
        this app's chat_json() schemas produce.

        Retries once on a broken response — found live against Nebius, two
        distinct failure shapes from otherwise-healthy models on a strict
        json_schema call: empty content (no choice text at all), and
        truncated content (a real JSON string cut off mid-value by
        max_tokens before it closed, so json.loads() fails on the partial
        string). Both are provider/token-budget flakiness, not a
        malformed-schema problem, and a second attempt succeeds
        essentially every time — worth absorbing here once, not repeated
        as a retry loop at every one of chat_json's call sites.

        Bounded by _CHAT_TIMEOUT_SECONDS, same as ping_role() — found live:
        raising max_tokens to remove truncation (see that failure mode
        above) also removed the one thing that kept a verbose response
        bounded in wall-clock time. A traversal hop stuck 3+ minutes on
        "running..." with no error was this: nothing timed out, it was
        just still generating. A timeout turns that into a clean, fast
        openai.APIError instead of an indefinite hang.
        """
        import json

        self._check_budget()
        timeout = _FAST_TIMEOUT_SECONDS if self.role in _FAST_TIMEOUT_ROLES else _CHAT_TIMEOUT_SECONDS

        def _call():
            # max_retries=0, scoped to this call only — the SDK's own
            # default (2 retries, 3 attempts) was silently multiplying
            # chat_json()'s own 2-attempt loop below into 6x the per-call
            # timeout, turning a 20s _FAST_TIMEOUT_SECONDS ceiling into a
            # 123s stall per hop (found live, 2026-12-02). A client-level
            # max_retries=0 fixed that but also disabled the SDK's retry
            # for chat_text_stream/chat_text/the tool-calling loop below,
            # none of which have a compensating retry of their own — the
            # Reasoner's one-shot streaming answer call then failed
            # outright on the first transient blip instead of the SDK
            # silently retrying it, surfacing as "The AI service is
            # temporarily unavailable" for what used to be invisible
            # (found live again, same day, investigating that error).
            # Scoping the override to just this call fixes the stacking
            # bug without taking away every other call's retry safety net.
            response = self._client.with_options(timeout=timeout, max_retries=0).chat.completions.create(
                model=self.model,
                max_tokens=max_tokens,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
                response_format={
                    "type": "json_schema",
                    "json_schema": {"name": "response", "schema": schema, "strict": True},
                },
                extra_body=extra_body,
            )
            return response.choices[0].message.content, response

        def _attempt():
            # A timeout on a _FAST_TIMEOUT_ROLES call is treated the same as
            # a broken response below — one retry at the same short budget,
            # rather than letting the first attempt's timeout propagate
            # straight out (which is what let one slow draw on a shared
            # endpoint cost the full _CHAT_TIMEOUT_SECONDS with no recovery).
            try:
                text, response = _call()
            except APITimeoutError:
                return None, None, True
            except APIStatusError as exc:
                if exc.status_code in (429, 500, 502, 503, 504, 529):
                    import time as _time
                    _time.sleep(1.0)
                    return None, None, False
                raise
            if text is None:
                return None, None, False
            try:
                return json.loads(text), response, False
            except json.JSONDecodeError:
                return None, None, False

        parsed, response, timed_out = _attempt()
        if parsed is None:
            parsed, response, timed_out = _attempt()
        if parsed is None:
            if timed_out:
                raise TimeoutError(f"{self.model} ({self.role.value}) timed out twice at {timeout}s each")
            raise ValueError(f"{self.model} ({self.role.value}) returned no usable JSON (twice)")
        usage = self._usage(response)
        self._record_usage(usage)
        return parsed, usage

    def chat_text(self, system: str, prompt: str, max_tokens: int = 100_000,
                 extra_body: dict | None = None,
                 model_override: str | None = None,
                 fallback_model: str | None = None) -> tuple[str, dict]:
        """One free-text call. Returns (text, usage). Bounded by
        _CHAT_TIMEOUT_SECONDS — see chat_json's docstring.

        `extra_body` is a passthrough for provider/model-specific request
        fields — e.g. moonshotai/Kimi-K3 (Role.REASONER) needs
        {"thinking": {"type": "disabled"}} to skip its hidden chain-of-
        thought pass: found live, an *unset* thinking mode costs 30-120s+
        per call (reasoning_tokens in the raw response, invisible in the
        parsed text) for no visible quality difference on this app's
        prompts; disabled, the same call is ~1-2s. Caller's responsibility
        to know which models need which fields — this method stays a
        thin, generic passthrough rather than special-casing a model name.
        """
        self._check_budget()
        model_to_use = model_override or self.model
        try:
            response = self._client.with_options(timeout=_CHAT_TIMEOUT_SECONDS).chat.completions.create(
                model=model_to_use,
                max_tokens=max_tokens,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
                extra_body=extra_body,
            )
        except Exception:
            if not fallback_model or fallback_model == model_to_use:
                raise
            response = self._client.with_options(timeout=_CHAT_TIMEOUT_SECONDS).chat.completions.create(
                model=fallback_model,
                max_tokens=max_tokens,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
                extra_body=extra_body,
            )
        text = (response.choices[0].message.content or "").strip()
        usage = self._usage(response)
        self._record_usage(usage)
        return text, usage

    def chat_text_stream(self, system: str, prompt: str, max_tokens: int = 100_000,
                         extra_body: dict | None = None,
                         model_override: str | None = None,
                         fallback_model: str | None = None):
        """Same contract as chat_text, but streamed: yields ("delta", text)
        for each chunk as it arrives, then exactly one ("done", usage) at
        the end — same (kind, payload) shape app/retrieval/traversal.py's
        retrieve_streaming() already uses, for the same reason: a ~20-40s
        blocking call left a practitioner watching "Answering…" with
        nothing to show for the whole span. Lets app/reasoning/reasoner.py's
        answer_streaming() forward real text to the SSE consult stream as
        it's generated.

        Also yields ("thinking", text) for a model's hidden chain-of-thought
        (confirmed live, 2026-12-01: moonshotai/Kimi-K3's OpenAI-compatible
        stream exposes this as a `reasoning_content` delta field, arriving
        almost immediately, well before any real "delta" content) — this is
        raw, unverified reasoning, never checked against evidence the way
        the final answer text is; callers must never treat it as part of
        the answer or persist it as such.

        `stream_options={"include_usage": True}` is an OpenAI-specific
        request field — unverified whether Nebius's OpenAI-compatible
        endpoint honors it; if not, usage silently stays {0, 0} for this
        one call (an inaccuracy in token tracking, not a functional
        failure) rather than erroring, since every other call site's usage
        tracking is best-effort already (see the try/except around
        record_tokens below).
        """
        self._check_budget()
        import time as _time
        deadline = _time.monotonic() + _STREAM_MAX_SECONDS
        usage = dict(input_tokens=0, output_tokens=0)
        got_answer = False
        used_model = model_override or self.model
        stream = None
        for attempt in range(2):
            try:
                stream = self._client.with_options(timeout=_CHAT_TIMEOUT_SECONDS).chat.completions.create(
                    model=used_model, max_tokens=max_tokens,
                    messages=[
                        {"role": "system", "content": system},
                        {"role": "user", "content": prompt},
                    ],
                    extra_body=extra_body, stream=True, stream_options={"include_usage": True},
                )
                break
            except APIStatusError as exc:
                # Nebius returns HTTP 529 ("System is overloaded") on busy
                # deployments, which the OpenAI SDK does not retry by default.
                if exc.status_code in (429, 500, 502, 503, 504, 529):
                    if attempt == 0:
                        _time.sleep(1.0)
                        continue
                    if fallback_model and fallback_model != used_model:
                        import logging as _logging
                        _logging.warning(
                            "%s (%s) returned HTTP %s after retry — falling back to %s",
                            used_model, self.role.value, exc.status_code, fallback_model,
                        )
                        used_model = fallback_model
                        stream = self._client.with_options(timeout=_CHAT_TIMEOUT_SECONDS).chat.completions.create(
                            model=used_model, max_tokens=max_tokens,
                            messages=[
                                {"role": "system", "content": system},
                                {"role": "user", "content": prompt},
                            ],
                            extra_body=extra_body, stream=True, stream_options={"include_usage": True},
                        )
                        break
                raise
        try:
            for chunk in stream:
                if _time.monotonic() > deadline:
                    if not got_answer:
                        raise TimeoutError(
                            f"{used_model} ({self.role.value}) stream exceeded {_STREAM_MAX_SECONDS}s before emitting answer text"
                        )
                    break
                if getattr(chunk, "usage", None):
                    usage = {"input_tokens": chunk.usage.prompt_tokens,
                             "output_tokens": chunk.usage.completion_tokens}
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                reasoning = getattr(delta, "reasoning_content", None)
                if reasoning:
                    yield "thinking", reasoning
                if delta.content:
                    got_answer = True
                    yield "delta", delta.content
        finally:
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass
        self._record_usage(usage, model=used_model)
        yield "done", usage

    def chat_agentic(self, system: str, prompt: str, tools: list[dict],
                     tool_fn: Callable[[str, dict], dict], max_turns: int = 6,
                     extra_body: dict | None = None) -> tuple[dict | None, list[dict], dict]:
        """ReAct-style loop: the model picks a tool each turn, tool_fn(name,
        input) executes it and the result goes back as the next turn's
        input, repeating until the model calls the terminal "submit_answer"
        tool or max_turns is exhausted. Returns (submit_answer_input, trace,
        usage) — submit_answer_input is None if max_turns was hit with no
        terminal call (the caller decides how to handle that, same as any
        other "didn't get a usable answer" case). `trace` is
        [{"tool": name, "input": input, "output": output}, ...] — the full
        audit-trail/trajectory-logging record, one entry per actual tool
        call, in order.

        `tools` is the provider-neutral shape app/retrieval/agentic.py
        defines ({"name", "description", "input_schema"}, Anthropic's own
        naming used as the shared shape) — translated to OpenAI's
        {"type": "function", "function": {...}} wire format here so
        nothing outside clients/ needs to know which provider it's
        talking to, same reasoning every other method on this class
        already follows.

        Bounded by max_turns as this loop's own circuit breaker, same
        reasoning app/retrieval/traversal.py's max_depth already documents
        for the old hop loop — a model that never calls submit_answer must
        not hang the caller indefinitely. Each turn is still individually
        bounded by _CHAT_TIMEOUT_SECONDS, same as chat_json/chat_text.

        Prompt-caching note (not currently exercised — this role defaults
        to the Nebius/OpenAI-compatible path only when the superadmin
        provider toggle is set away from "anthropic", which it isn't as of
        2026-11-25 — but kept correct for when it is): the OpenAI-compatible
        surface has no manual cache_control marker like Anthropic's (see
        anthropic_client.AnthropicLLMClient.chat_agentic's _move_cache_
        breakpoint for that side's equivalent) — caching there is automatic
        server-side prefix matching, which this loop already supports
        structurally by construction (`messages` is strictly append-only
        turn over turn, never rewritten, so each turn's request is a
        verbatim-prefix extension of the last). `prompt_cache_key` is
        OpenAI's own hint for routing repeated-prefix requests to the same
        cache partition consistently; passed defensively via extra_body
        (same pattern as `stream_options` above) since whether Nebius's
        backend honors it at all is unverified — harmless if ignored.
        """
        import json
        import uuid

        openai_tools = [
            {"type": "function", "function": {
                "name": t["name"], "description": t["description"], "parameters": t["input_schema"],
            }}
            for t in tools
        ]
        messages: list[dict] = [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ]
        trace: list[dict] = []
        total_usage = dict(input_tokens=0, output_tokens=0)
        cache_key = uuid.uuid4().hex
        loop_extra_body = {**(extra_body or {}), "prompt_cache_key": cache_key}

        for _turn in range(max_turns):
            self._check_budget()
            response = self._client.with_options(timeout=_CHAT_TIMEOUT_SECONDS).chat.completions.create(
                model=self.model, max_tokens=20_000, messages=messages,
                tools=openai_tools, extra_body=loop_extra_body,
            )
            usage = self._usage(response)
            total_usage["input_tokens"] += usage["input_tokens"]
            total_usage["output_tokens"] += usage["output_tokens"]
            choice = response.choices[0].message
            if not choice.tool_calls:
                # A model that answers in plain text instead of calling a
                # tool gets one nudge rather than silently losing the turn
                # — a real failure shape some tool-calling models show
                # when they "forget" the terminal tool exists partway
                # through a long loop.
                messages.append({"role": "assistant", "content": choice.content or ""})
                messages.append({"role": "user", "content": "Call a tool — search for more "
                                 "evidence, or submit_answer if you have enough."})
                continue
            messages.append({"role": "assistant", "content": choice.content,
                             "tool_calls": [tc.model_dump() for tc in choice.tool_calls]})
            for tc in choice.tool_calls:
                name = tc.function.name
                try:
                    tool_input = json.loads(tc.function.arguments)
                except json.JSONDecodeError:
                    tool_input = {}
                if name == "submit_answer":
                    self._record_usage(total_usage)
                    return tool_input, trace, total_usage
                try:
                    output = tool_fn(name, tool_input)
                except Exception as exc:
                    # A tool execution error (a bad id, an unavailable
                    # store) must come back to the model as a tool result
                    # it can react to — reformulate, try another tool — not
                    # an unhandled exception that kills the whole loop over
                    # one bad call.
                    output = {"error": str(exc)}
                trace.append({"tool": name, "input": tool_input, "output": output})
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": json.dumps(output)})
        self._record_usage(total_usage)
        return None, trace, total_usage

    def _record_usage(self, usage: dict, model: str | None = None) -> None:
        used_model = model or self.model
        inp = usage.get("input_tokens", 0)
        out = usage.get("output_tokens", 0)
        try:
            from app.token_tracker import record_tokens
            record_tokens(self.role, inp, out, used_model)
        except Exception:
            pass
        try:
            from app.nebius_budget import record_cost
            record_cost(used_model, inp, out)
        except Exception:
            pass

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        self._check_budget()
        response = self._client.with_options(timeout=_EMBED_TIMEOUT_SECONDS).embeddings.create(
            model=self.model, input=texts)
        est_tokens = sum(max(1, len(t.split()) * 2) for t in texts)
        self._record_usage({"input_tokens": est_tokens, "output_tokens": 0})
        return [d.embedding for d in response.data]

    def ping(self) -> None:
        """Validate credentials without spending tokens — lists models
        rather than retrieving the role's specific one. Found live
        against the real Nebius endpoint: GET /models/{id}
        (models.retrieve) 404s unconditionally, for every model id,
        even ones models.list() itself just returned; only the list
        endpoint is actually implemented there."""
        scoped = self._client.with_options(timeout=_PING_TIMEOUT_SECONDS)
        models = {m.id for m in scoped.models.list().data}
        if self.model not in models:
            raise ValueError(f"{self.model} ({self.role.value}) not found in the provider's model catalog")

    @staticmethod
    def _usage(response) -> dict:
        return {"input_tokens": response.usage.prompt_tokens,
                "output_tokens": response.usage.completion_tokens}


_clients: dict[tuple[Role, str], LLMClient | AnthropicLLMClient] = {}


def get_provider() -> str:
    """The superadmin-toggled provider for the five Anthropic-mappable
    chat roles. Embedder ignores this entirely (see get_client() below)."""
    value = core_store.get_setting(_PROVIDER_SETTING_KEY, "nebius")
    return value if value == "anthropic" else "nebius"


def set_provider(provider: str) -> None:
    if provider not in ("nebius", "anthropic"):
        raise ValueError(f"unknown provider: {provider}")
    core_store.set_setting(_PROVIDER_SETTING_KEY, provider)
    _clients.clear()


def get_client(role: Role) -> LLMClient | AnthropicLLMClient:
    """Cached per-(role, provider) singleton — avoids reconstructing a
    client (and its underlying HTTP connection pool) on every call, while
    still picking up a live provider switch (set_provider() clears the
    cache) without a process restart.

    Role.EMBEDDER always resolves to Nebius: Anthropic has no embeddings
    endpoint, so there's nothing in _ANTHROPIC_MODELS for it to map to.
    EMBEDDER_FORCE_LOCAL (cfg.embedder_force_local) is a separate,
    emergency-only override of that — found live 2026-11-02: Nebius's
    account ran out of budget (402 credit_balance_exhausted) mid-demo,
    which blocks every consult at the seed-search embedding step
    regardless of the Anthropic toggle above, since Embedder never moves
    off Nebius on its own. Flips Embedder to a CPU-local model instead
    (app/clients/local_embedder.py) with no billing dependency at all —
    the vector index and every stored chunk embedding must be rebuilt at
    that model's dimension for this to actually work (specs/ hotfix
    runbook, not part of normal boot)."""
    if role == Role.EMBEDDER and cfg.embedder_force_local:
        key = (role, "local")
        if key not in _clients:
            _clients[key] = LocalEmbedderClient()
        return _clients[key]
    provider = get_provider() if role != Role.EMBEDDER else "nebius"
    key = (role, provider)
    if key not in _clients:
        if provider == "anthropic":
            _clients[key] = AnthropicLLMClient(role, _ANTHROPIC_MODELS[role])
        else:
            _clients[key] = LLMClient(role)
    return _clients[key]


# Every chat-model role that /api/health should report on individually.
# Named here (not just implied by the Role enum) so ping_all()'s output
# order is stable and every caller iterates the same list.
ALL_ROLES = (Role.READER, Role.GRAPH_BUILDER, Role.EMBEDDER,
            Role.ANSWER_ENGINE, Role.REASONER)


# A health check must fail fast, not hang — the openai SDK's default
# timeout is many minutes (tuned for a real generation call, not a
# credential probe), so a degraded/unreachable Nebius endpoint would
# otherwise make /api/health itself hang for that long instead of
# reporting "degraded" quickly. Found live: this exact hang, testing
# against a sandbox with no route to Nebius's real endpoint.
_PING_TIMEOUT_SECONDS = 8.0


def ping_role(role: Role) -> None:
    """Validate one role's credentials without spending tokens. Raises on
    failure — callers that want a non-raising per-role status (the health
    endpoint) should wrap this themselves, same as every other health
    check in app/main.py does via its own probe() helper.

    Delegates to the resolved client's own ping() — found live: this used
    to reach into client._client.models.list() directly, which only the
    openai-SDK-backed LLMClient has; get_client(Role.EMBEDDER) with
    EMBEDDER_FORCE_LOCAL on resolves to LocalEmbedderClient, which has no
    _client at all, so /api/health reported it "down" with an
    AttributeError instead of actually checking it."""
    get_client(role).ping()


def ping() -> bool:
    """Validate every chat-model role's credentials without spending
    tokens — kept as a single all-or-nothing check for callers that just
    want a bool (nothing in this codebase currently does, but it's the
    natural complement to ping_role()).

    Each of the 5 chat-model roles can independently override its own
    base_url/api_key (config.py's <ROLE>_BASE_URL/<ROLE>_API_KEY) — a
    health check that only probed one role (as this used to) would
    report "nebius: ok" even with a typo'd key for a different role,
    silently letting that role start failing in production undetected.
    See app/main.py's /api/health for the per-role breakdown instead.
    """
    for role in ALL_ROLES:
        ping_role(role)
    return True
