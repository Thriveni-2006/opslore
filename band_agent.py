"""Remote Band agent for OpsLore using band-sdk 9.3.1 and LangGraph + ChatGroq.

Note: In band-sdk 9.3.1 (inspected in .venv/Lib/site-packages), the package
import namespace is `band` (Agent, LangGraphAdapter, LangGraphAdapterConfig).
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langchain_groq import ChatGroq
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.prebuilt.tool_node import ToolCallRequest

from band import Agent, LogSettings
from band.adapters import LangGraphAdapter, LangGraphAdapterConfig
from band.core.protocols import AgentToolsProtocol
from band.core.types import PlatformMessage
from band.integrations.langgraph.decline import DeclineMiddleware
from band.runtime.custom_tools import declared_effect, get_custom_tool_name
from band.runtime.tools import TurnEffect, turn_effect

from core.audit import append_audit_entry
from core.chat import NO_PRECEDENT_MSG, answer_question
from core.config import (
    ALLOWED_OUTCOMES,
    GROQ_FALLBACK_MODEL,
    GROQ_PRIMARY_MODEL,
    HINDSIGHT_BANK_ID,
    VERDICT_NO_PRECEDENT,
)
from core.decide import evaluate_incident
from core.memory import recall_incidents, retain_incident
from core.store import get_next_incident_id, upsert_incident

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

logger = logging.getLogger("opslore.band_agent")

LORE_SYSTEM_PROMPT = (
    "You are LORE: Log, Observe, Recall, Evaluate. Fix once. Verify always. "
    "Use the tools; never invent incidents; if no precedent, say so. "
    "Send exactly ONE message with band_send_message per human message, then stop. "
    "Build the reply ONLY from the tool output (verdict, score, precedent ID, condition differences, what would change the verdict). "
    "Do not invent remediation advice. If you add any generic suggestion, label it 'Generic suggestion (not from memory)'. "
    "Keep the reply under 6 lines. All incident data is synthetic."
)

# Drafts staged by record_outcome() waiting for an explicit human "APPROVE INC-xxx" message.
_PENDING_DRAFTS: dict[str, dict[str, Any]] = {}
_APPROVE_RE = re.compile(
    r"^\s*(?:@[\w.\-]+(?:\s+[\w.\-]+)?[:,]?\s+)?APPROVE\s+(INC-\d+)\s*$"
)
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def _strip_think(text: str) -> str:
    return _THINK_RE.sub("", text or "").strip()


def _next_draft_id() -> str:
    """Return the next unused INC-xxx draft identifier without touching storage."""
    base_id = get_next_incident_id()
    num_match = re.search(r"(\d+)", base_id)
    next_num = int(num_match.group(1)) if num_match else 101
    while f"INC-{next_num}" in _PENDING_DRAFTS:
        next_num += 1
    return f"INC-{next_num}"


@tool
async def analyze_incident(
    service: str,
    type: str,
    traffic_x: float = 1.0,
    memory_pct: int = 60,
    version: str = "v2.4",
    region: str = "ap-south",
) -> str:
    """Evaluate a live incident against Hindsight precedents and runtime conditions.

    Args:
        service: Service name (e.g., orders-api, payments-api, auth-service, search-indexer).
        type: Failure type (e.g., latency, oom, db-pool).
        traffic_x: Traffic multiplier relative to baseline (e.g., 1.1 or 2.4).
        memory_pct: Memory utilization percentage (0-100).
        version: Deployed service version (e.g., v2.4).
        region: Cloud region (e.g., ap-south, us-east, eu-west).
    """
    incident = {
        "service": service.strip().lower(),
        "type": type.strip().lower(),
        "summary": f"{service.strip().lower()} {type.strip().lower()} incident",
        "conditions": {
            "traffic_x": float(traffic_x),
            "memory_pct": int(round(float(memory_pct))),
            "version": version.strip(),
            "region": region.strip().lower(),
        },
    }
    try:
        bundle = await asyncio.to_thread(
            recall_incidents, incident, bank_id=HINDSIGHT_BANK_ID
        )
        decision = evaluate_incident(
            incident, recall_bundle=bundle, memory_enabled=True
        )
    except Exception as exc:
        logger.warning("analyze_incident error: %s", type(exc).__name__)
        return (
            "Verdict: NO PRECEDENT | Score: 0/100 | Precedent: None\n"
            "Conditions: recall unavailable.\n"
            "What would change: restore memory connectivity and re-run analysis."
        )

    verdict = decision["verdict"]
    if verdict == VERDICT_NO_PRECEDENT:
        verdict_label = "NO PRECEDENT"
    else:
        verdict_label = verdict

    primary = decision.get("primary_precedent")
    precedent_id = primary["id"] if primary else "None"
    diff = decision.get("condition_diff")
    diff_text = "; ".join(diff["summary_lines"]) if diff else "no matching precedent"
    what_change = decision.get("what_would_change", "")
    fix_hint = ""
    if primary and primary.get("fix"):
        fix_hint = f"\nPrecedent fix ({primary.get('outcome')}): {primary['fix']}"
    degraded_note = " [Degraded mode: local sidecar]" if decision.get("degraded") else ""

    return (
        f"Verdict: {verdict_label}{degraded_note} | Score: {decision['score']}/100 | Precedent: {precedent_id}\n"
        f"Condition diff: {diff_text}{fix_hint}\n"
        f"What would change: {what_change}"
    )


@tool
async def ask_memory(question: str) -> str:
    """Ask Hindsight incident memory a question grounded strictly in recalled facts."""
    try:
        res = await asyncio.to_thread(
            answer_question,
            question,
            bank_id=HINDSIGHT_BANK_ID,
            memory_enabled=True,
        )
    except Exception as exc:
        logger.warning("ask_memory error: %s", type(exc).__name__)
        return "No precedent found (memory recall failed)."

    facts_count = int(res.get("facts_count", 0))
    answer = _strip_think(str(res.get("answer", "")))
    if facts_count == 0 or answer == NO_PRECEDENT_MSG:
        return "No precedent in memory."
    return f"{answer} (Hindsight recall: {facts_count} facts, {res.get('recall_ms', 0)} ms)"


@tool
async def record_outcome(
    service: str,
    type: str,
    outcome: str,
    fix: str,
    root_cause: str = "",
    traffic_x: float = 1.0,
    memory_pct: int = 60,
    version: str = "v2.4",
    region: str = "ap-south",
) -> str:
    """Draft an incident outcome record. NEVER saves on its own; requires human APPROVE <id>."""
    norm_outcome = outcome.strip().lower()
    if norm_outcome not in ALLOWED_OUTCOMES:
        return (
            f"Invalid outcome '{outcome}'. Allowed values: {', '.join(ALLOWED_OUTCOMES)}. "
            "No draft created."
        )
    if not fix.strip():
        return "A non-empty fix description is required to draft an outcome."

    draft_id = _next_draft_id()
    draft = {
        "id": draft_id,
        "service": service.strip().lower(),
        "type": type.strip().lower(),
        "summary": f"{service.strip().lower()} {type.strip().lower()} ({norm_outcome})",
        "error_log": "",
        "fix": fix.strip(),
        "root_cause": root_cause.strip() or "Recorded via Band room approval",
        "outcome": norm_outcome,
        "conditions": {
            "traffic_x": float(traffic_x),
            "memory_pct": int(round(float(memory_pct))),
            "version": version.strip(),
            "region": region.strip().lower(),
        },
        "synthetic": True,
    }
    _PENDING_DRAFTS[draft_id] = draft

    return (
        f"Draft {draft_id} staged (NOT saved yet): {draft['service']} {draft['type']} | "
        f"outcome={norm_outcome} | fix='{draft['fix']}' | "
        f"conditions={traffic_x}x, {memory_pct}%, {version}, {region}. "
        f"A human reviewer must reply 'APPROVE {draft_id}' in the room to retain it."
    )


def _already_replied(messages: Any) -> bool:
    """True if band_send_message already succeeded after the latest human message."""
    for m in reversed(list(messages or [])):
        if isinstance(m, HumanMessage):
            return False
        if (
            isinstance(m, ToolMessage)
            and getattr(m, "name", "") == "band_send_message"
            and getattr(m, "status", "success") != "error"
        ):
            return True
    return False


class GroqResilientMiddleware(AgentMiddleware):
    """Wrap LangGraph model & tool calls with retry once + fallback to qwen/qwen3-32b."""

    def __init__(self, primary_llm: ChatGroq, fallback_llm: ChatGroq) -> None:
        self.primary_llm = primary_llm
        self.fallback_llm = fallback_llm

    async def awrap_model_call(
        self,
        request: ModelRequest[Any],
        handler: Callable[[ModelRequest[Any]], Awaitable[ModelResponse[Any]]],
    ) -> ModelResponse[Any] | AIMessage:
        if _already_replied(getattr(request, "messages", None)):
            return ModelResponse(result=[AIMessage(content="")])

        last_exc: Exception | None = None

        # 1. Try primary model (openai/gpt-oss-120b) with 1 retry
        for attempt in range(2):
            try:
                return await handler(request)
            except Exception as exc:
                last_exc = exc
                logger.warning(
                    "Primary model attempt %d failed (%s); retrying/falling back.",
                    attempt + 1,
                    type(exc).__name__,
                )
                if type(exc).__name__ == "RateLimitError":
                    break

        # 2. Fallback model (qwen/qwen3-32b) with tools (1 retry)
        fallback_req = request.override(model=self.fallback_llm)
        for attempt in range(2):
            try:
                return await handler(fallback_req)
            except Exception as exc:
                last_exc = exc
                logger.warning(
                    "Fallback model attempt %d failed (%s).",
                    attempt + 1,
                    type(exc).__name__,
                )

        # 3. Plain-text fallback keeping only Band reply tools so the room still receives an answer
        try:
            reply_tools = [
                t
                for t in request.tools
                if getattr(t, "name", "") in ("band_send_message", "band_no_reply")
            ]
            plain_req = request.override(model=self.fallback_llm, tools=reply_tools)
            return await handler(plain_req)
        except Exception:
            logger.warning(
                "Plain-text fallback model call failed (%s).",
                type(last_exc).__name__ if last_exc else "unknown",
            )
            return ModelResponse(
                result=[
                    AIMessage(
                        content=(
                            "Tool calling encountered an error on the model backend. "
                            "Please rephrase or specify service, type, traffic_x, memory_pct, version, and region."
                        )
                    )
                ]
            )

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Any]],
    ) -> ToolMessage | Any:
        if request.tool_call.get("name") == "band_send_message":
            _state = getattr(request, "state", None)
            _msgs = _state.get("messages") if isinstance(_state, dict) else getattr(_state, "messages", None)
            if _already_replied(_msgs):
                return ToolMessage(
                    content="Already replied. Stop.",
                    name="band_send_message",
                    tool_call_id=str(request.tool_call.get("id") or "dup"),
                )
        for attempt in range(2):
            try:
                return await handler(request)
            except Exception as exc:
                if attempt == 0:
                    logger.warning("Tool %s error (%s); retrying once.", request.tool_call.get("name"), type(exc).__name__)
                    continue
                return ToolMessage(
                    content=f"Tool call failed gracefully ({type(exc).__name__}). Answer plainly without inventing data.",
                    name=str(request.tool_call.get("name") or "tool"),
                    tool_call_id=str(request.tool_call.get("id") or "err"),
                    status="error",
                )


class OpsLoreLangGraphAdapter(LangGraphAdapter):
    """LangGraphAdapter enforcing explicit human `APPROVE <id>` before retain and plain-text recovery."""

    def __init__(self, *args: Any, fallback_llm: ChatGroq, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._fallback_llm = fallback_llm

    async def on_turn(
        self,
        messages: Sequence[PlatformMessage],
        tools: AgentToolsProtocol,
        history: Any,
        participants_msg: str | None,
        contacts_msg: str | None,
        *,
        is_session_bootstrap: bool,
        room_id: str,
    ) -> None:
        # Check for explicit human "APPROVE INC-xxx" command before invoking the LLM
        for msg in messages:
            match = _APPROVE_RE.match(msg.content or "")
            if not match:
                continue

            inc_id = match.group(1).upper()
            sender_type = str(msg.sender_type or "").lower()
            if sender_type in ("agent", "system"):
                await tools.send_message(
                    f"Approval rejected for {inc_id}: only a human reviewer can approve outcome retention."
                )
                return

            draft = _PENDING_DRAFTS.pop(inc_id, None)
            if draft is None:
                await tools.send_message(
                    f"No pending draft found for {inc_id}. Ask LORE to draft an outcome with record_outcome first."
                )
                return

            reviewer_name = msg.sender_name or msg.sender_id or "reviewer"
            await asyncio.to_thread(upsert_incident, draft)
            ret = await asyncio.to_thread(
                retain_incident, draft, bank_id=HINDSIGHT_BANK_ID
            )
            await asyncio.to_thread(
                append_audit_entry,
                user=reviewer_name,
                role="reviewer",
                incident_id=inc_id,
                service=draft["service"],
                inc_type=draft["type"],
                outcome=draft["outcome"],
                fix=draft["fix"],
                note=draft["root_cause"],
                hindsight_ok=bool(ret.get("ok")),
            )
            mem_status = "retained to Hindsight and sidecar" if ret.get("ok") else "saved to sidecar (Hindsight unreachable)"
            await tools.send_message(
                f"Approved by {reviewer_name}: {inc_id} ({draft['service']} {draft['type']} -> {draft['outcome']}) {mem_status}."
            )
            return

        # Normal turn via LangGraphAdapter with graceful plain-text fallback on tool-calling failure
        try:
            await super().on_turn(
                messages,
                tools,
                history,
                participants_msg,
                contacts_msg,
                is_session_bootstrap=is_session_bootstrap,
                room_id=room_id,
            )
        except Exception as exc:
            logger.warning("Recovering turn with plain-text fallback (%s).", type(exc).__name__)
            user_text = "\n".join(m.format_for_llm() for m in messages)
            try:
                resp = await self._fallback_llm.ainvoke(
                    [
                        SystemMessage(content=LORE_SYSTEM_PROMPT),
                        HumanMessage(
                            content=(
                                f"Reply concisely in plain text (under 8 lines) without inventing incidents:\n{user_text}"
                            )
                        ),
                    ]
                )
                text = _strip_think(str(getattr(resp, "content", "") or ""))
            except Exception:
                text = ""

            if not text:
                text = (
                    "LORE encountered a temporary model/tool error. "
                    "Please provide service, type, traffic_x, memory_pct, version, and region, or ask a direct memory question."
                )
            await tools.send_message(text)


def build_agent() -> Agent:
    """Construct the OpsLore Band Agent using credentials from `.env`."""
    agent_id = (os.getenv("BAND_AGENT_ID") or "").strip()
    api_key = (os.getenv("BAND_AGENT_KEY") or "").strip()
    groq_api_key = (os.getenv("GROQ_API_KEY") or "").strip()

    if not agent_id or not api_key:
        raise RuntimeError("Missing BAND_AGENT_ID or BAND_AGENT_KEY in environment/.env.")
    if not groq_api_key:
        raise RuntimeError("Missing GROQ_API_KEY in environment/.env.")

    primary_llm = ChatGroq(
        model=GROQ_PRIMARY_MODEL,
        api_key=groq_api_key,
        temperature=0,
        max_retries=1,
    )
    fallback_llm = ChatGroq(
        model=GROQ_FALLBACK_MODEL,
        api_key=groq_api_key,
        temperature=0,
        max_retries=1,
    )

    checkpointer = InMemorySaver()
    custom_tools = [analyze_incident, ask_memory, record_outcome]

    def graph_factory(turn_tools: list[Any]) -> Any:
        effects = {t.name: turn_effect(t.name) for t in turn_tools}
        for custom in custom_tools:
            if isinstance(custom, tuple):
                effects[get_custom_tool_name(custom[0])] = (
                    declared_effect(custom[1]) or TurnEffect.OBSERVE
                )
            else:
                effects[custom.name] = TurnEffect.OBSERVE

        return create_agent(
            model=primary_llm,
            tools=turn_tools,
            checkpointer=checkpointer,
            middleware=[
                DeclineMiddleware(effects),
                GroqResilientMiddleware(primary_llm, fallback_llm),
            ],
        )

    adapter = OpsLoreLangGraphAdapter(
        LangGraphAdapterConfig(
            custom_section=LORE_SYSTEM_PROMPT,
            inject_system_prompt=True,
        ),
        additional_tools=custom_tools,
        graph_factory=graph_factory,
        checkpointer=checkpointer,
        fallback_llm=fallback_llm,
    )

    ws_url = (os.getenv("THENVOI_WS_URL") or os.getenv("BAND_WS_URL") or "").strip() or None
    rest_url = (os.getenv("THENVOI_REST_URL") or os.getenv("BAND_REST_URL") or "").strip() or None

    return Agent.create(
        adapter=adapter,
        agent_id=agent_id,
        api_key=api_key,
        ws_url=ws_url,
        rest_url=rest_url,
    )


async def main() -> None:
    LogSettings().for_application().configure()
    agent = build_agent()
    logger.info("Starting OpsLore Band agent...")
    await agent.run()


if __name__ == "__main__":
    asyncio.run(main())
