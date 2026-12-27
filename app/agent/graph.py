import logging
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import LLMResult
from langgraph.graph import END, StateGraph

from app.agent.llm import get_llm
from app.agent.nodes import handle_chat, parse, resolve, run_query
from app.agent.state import AgentState

logger = logging.getLogger(__name__)


class _TokenUsageCallback(BaseCallbackHandler):
    def __init__(self) -> None:
        self.input_tokens: int | None = None
        self.output_tokens: int | None = None
        self.cached_tokens: int | None = None

    def on_llm_end(self, response: LLMResult, **kwargs: Any) -> None:
        generations = response.generations
        if not generations or not generations[0]:
            return
        message = getattr(generations[0][0], "message", None)
        usage_metadata = getattr(message, "usage_metadata", None) or {}
        self.input_tokens = usage_metadata.get("input_tokens")
        self.output_tokens = usage_metadata.get("output_tokens")
        input_details = usage_metadata.get("input_token_details") or {}
        cached_tokens = input_details.get("cache_read")
        if cached_tokens is None:
            raw_usage = (response.llm_output or {}).get("token_usage") or {}
            cached_tokens = (raw_usage.get("prompt_tokens_details") or {}).get("cached_tokens") or (
                raw_usage.get("input_tokens_details") or {}
            ).get("cached_tokens")
        self.cached_tokens = cached_tokens


def _route_after_parse(state: AgentState) -> str:
    parse_output = state.get("parse_output")
    if parse_output is None or parse_output.kind == "chat":
        return "handle_chat"
    if parse_output.kind == "query":
        if getattr(parse_output, "query", None) is None:
            return "handle_chat"
        return "run_query"
    return "resolve"


def _build_graph() -> StateGraph:
    graph = StateGraph(AgentState)

    graph.add_node("parse", parse)
    graph.add_node("handle_chat", handle_chat)
    graph.add_node("run_query", run_query)
    graph.add_node("resolve", resolve)

    graph.set_entry_point("parse")
    graph.add_conditional_edges(
        "parse",
        _route_after_parse,
        {
            "handle_chat": "handle_chat",
            "run_query": "run_query",
            "resolve": "resolve",
        },
    )

    graph.add_edge("handle_chat", END)
    graph.add_edge("run_query", END)
    graph.add_edge("resolve", END)

    return graph.compile()


_agent = _build_graph()


async def run_agent(
    message: str,
    provider: str,
    api_key: str,
    history: list[dict] | None = None,
    pending_draft: dict[str, Any] | None = None,
    agent_context: Any | None = None,
    llm_override: BaseChatModel | None = None,
) -> dict:
    """Run the agent graph and return response_type, message, and data."""
    history = history[-6:] if history else []
    messages: list[AIMessage | HumanMessage] = []
    for msg in history:
        if msg["role"] == "user":
            messages.append(HumanMessage(content=msg["content"]))
        else:
            messages.append(AIMessage(content=msg["content"]))

    messages.append(HumanMessage(content=message))
    llm = llm_override or get_llm(provider=provider, api_key=api_key)

    token_usage = _TokenUsageCallback()
    result = await _agent.ainvoke(
        {
            "messages": messages,
            "llm": llm,
            "pending_draft": pending_draft,
            "agent_context": agent_context,
        },
        config={"callbacks": [token_usage]},
    )

    last_ai_message = result["messages"][-1]
    outcome = result.get("response_type", "answer")
    parse_output = result.get("parse_output")
    tx_type = None
    if parse_output is not None:
        tx_type = getattr(parse_output, "tx_type", None)
    if result.get("response_payload") is not None:
        tx_type = result["response_payload"].get("type", tx_type)

    kind = "transaction" if tx_type is not None else getattr(parse_output, "kind", "chat")
    log_extra = {
        "kind": kind,
        "tx_type": tx_type,
        "outcome": outcome,
        "missing_fields": result.get("missing_fields") or [],
        "inferred_fields": result.get("inferred_fields") or [],
        "had_pending_draft": pending_draft is not None,
        "starts_new_transaction": getattr(parse_output, "starts_new_transaction", False),
        "provider_model": getattr(llm, "model_name", getattr(llm, "model", provider)),
        "input_tokens": token_usage.input_tokens,
        "output_tokens": token_usage.output_tokens,
        "cached_tokens": token_usage.cached_tokens,
    }
    if kind == "query":
        query_meta = result.get("query_meta") or {}
        log_extra.update(
            {
                "query_metric": query_meta.get("query_metric"),
                "query_group_by": query_meta.get("query_group_by"),
                "query_period": query_meta.get("query_period"),
                "query_filter_count": query_meta.get("query_filter_count"),
                "query_status": query_meta.get("query_status"),
            }
        )

    logger.info("agent_turn", extra=log_extra)

    return {
        "response_type": outcome,
        "message": last_ai_message.content,
        "data": result.get("response_payload"),
    }
