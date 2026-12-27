import logging
from datetime import date
from typing import Any, Literal
from uuid import UUID

from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage, SystemMessage
from langchain_groq import ChatGroq
from pydantic import ValidationError, create_model

from app.agent.prompts import PARSE_CONTEXT_PROMPT, PARSE_PROMPT
from app.agent.schemas import ParseOutput, QuerySpec
from app.agent.state import AgentState
from app.services.query_aggregations import build_query_statement, format_query_result, resolve_period
from app.services.reminder_recurrence import get_argentina_today

logger = logging.getLogger(__name__)

PARSE_FAILURE_MESSAGE = "Uy, no pude entender eso. ¿Me lo repetís con otras palabras?"
_PARSE_RETRYABLE_ERRORS = (ValidationError, OutputParserException, ValueError, TypeError)


def _get_runtime_llm(state: AgentState):
    llm = state.get("llm")
    if llm is None:
        raise ValueError("LLM is not available in agent state")
    return llm


def _invoke_with_retry(structured_llm, messages, attempts=2):
    """Invoke the structured LLM, retrying parse/validation errors once."""
    last_error = None
    for _ in range(attempts):
        try:
            return structured_llm.invoke(messages)
        except _PARSE_RETRYABLE_ERRORS as exc:
            last_error = exc
    raise last_error


def _render_pending_draft(pending: dict[str, Any] | None) -> str:
    if not pending:
        return "Ninguno."

    parts = []
    if pending.get("type"):
        parts.append(f"Tipo: {pending['type']}")
    if pending.get("description"):
        parts.append(f"Descripción: {pending['description']}")
    if pending.get("amount") is not None:
        parts.append(f"Monto: {pending['amount']}")
    if pending.get("account_id") is None and pending.get("type") in {"expense", "income"}:
        parts.append("Falta: cuenta")
    if pending.get("account_destination_id") is None and pending.get("type") == "transfer":
        parts.append("Falta: cuenta destino")
    return " | ".join(parts) if parts else "Ninguno."


def _build_short_code_fields(ctx: Any):
    account_values = list(dict.fromkeys(getattr(ctx, "account_codes", {}).values()))
    expense_category_values = list(dict.fromkeys(getattr(ctx, "expense_category_codes", {}).values()))
    income_category_values = list(dict.fromkeys(getattr(ctx, "income_category_codes", {}).values()))

    expense_subcategory_values = []
    for subitems in getattr(ctx, "expense_subcategory_codes", {}).values():
        expense_subcategory_values.extend(subitems.values())
    income_subcategory_values = []
    for subitems in getattr(ctx, "income_subcategory_codes", {}).values():
        income_subcategory_values.extend(subitems.values())

    account_field = Literal[tuple(account_values)] | None if account_values else type(None)
    category_field = (
        Literal[tuple(expense_category_values + income_category_values)] | None
        if (expense_category_values or income_category_values)
        else type(None)
    )
    subcategory_field = (
        Literal[tuple(expense_subcategory_values + income_subcategory_values)] | None
        if (expense_subcategory_values or income_subcategory_values)
        else type(None)
    )
    return account_field, category_field, subcategory_field


def _build_query_model(ctx: Any):
    account_field, category_field, subcategory_field = _build_short_code_fields(ctx)

    return create_model(
        "DynamicQuerySpec",
        __base__=QuerySpec,
        category=(category_field, None),
        subcategory=(subcategory_field, None),
        account=(account_field, None),
    )


def _build_parse_model(ctx: Any):
    account_field, category_field, subcategory_field = _build_short_code_fields(ctx)
    query_model = _build_query_model(ctx)

    return create_model(
        "DynamicParseOutput",
        __base__=ParseOutput,
        kind=(Literal["transaction", "query", "chat"], ...),
        reply=(str | None, None),
        tx_type=(Literal["expense", "income", "transfer"] | None, None),
        starts_new_transaction=(bool, False),
        amount=(float | None, None),
        to_amount=(float | None, None),
        description=(str | None, None),
        account=(account_field, None),
        account_destination=(account_field, None),
        category=(category_field, None),
        subcategory=(subcategory_field, None),
        date=(str | None, None),
        currency=(Literal["ARS", "USD"] | None, None),
        installments=(int | None, None),
        note=(str | None, None),
        query=(query_model | None, None),
    )


def parse(state: AgentState) -> dict:
    """Parse the last user message into a structured patch."""
    llm = _get_runtime_llm(state)
    ctx = state.get("agent_context")
    schema = _build_parse_model(ctx)
    llm_model = (
        llm.with_structured_output(schema, method="json_schema")
        if isinstance(llm, ChatGroq)
        else llm.with_structured_output(schema)
    )

    account_lines = []
    if getattr(ctx, "account_codes", {}):
        for name, code in getattr(ctx, "account_codes", {}).items():
            account_lines.append(f"{code} {name}")
    account_text = ", ".join(account_lines) if account_lines else "No hay cuentas definidas."

    expense_categories = getattr(ctx, "expense_category_codes", {})
    expense_category_lines = []
    for name, code in expense_categories.items():
        subitems = getattr(ctx, "expense_subcategory_codes", {}).get(code, {})
        if subitems:
            sub_text = ", ".join(f"{sub_code} {sub_name}" for sub_name, sub_code in subitems.items())
            expense_category_lines.append(f"{code} {name} → {sub_text}")
        else:
            expense_category_lines.append(f"{code} {name}")

    income_categories = getattr(ctx, "income_category_codes", {})
    income_category_lines = []
    for name, code in income_categories.items():
        subitems = getattr(ctx, "income_subcategory_codes", {}).get(code, {})
        if subitems:
            sub_text = ", ".join(f"{sub_code} {sub_name}" for sub_name, sub_code in subitems.items())
            income_category_lines.append(f"{code} {name} → {sub_text}")
        else:
            income_category_lines.append(f"{code} {name}")

    context_prompt = PARSE_CONTEXT_PROMPT.replace("{accounts}", account_text)
    context_prompt = context_prompt.replace(
        "{expense_categories}", "; ".join(expense_category_lines) or "Sin categorías de gastos."
    )
    context_prompt = context_prompt.replace(
        "{income_categories}", "; ".join(income_category_lines) or "Sin categorías de ingresos."
    )
    context_prompt = context_prompt.replace("{today}", date.today().isoformat())
    context_prompt = context_prompt.replace("{pending_draft}", _render_pending_draft(state.get("pending_draft")))

    try:
        result = _invoke_with_retry(
            llm_model,
            [SystemMessage(content=PARSE_PROMPT), SystemMessage(content=context_prompt), *state["messages"]],
        )
        return {"parse_output": result}
    except _PARSE_RETRYABLE_ERRORS:
        fallback = ParseOutput(kind="chat", reply=PARSE_FAILURE_MESSAGE)
        return {
            "parse_output": fallback,
            "messages": [AIMessage(content=fallback.reply)],
        }


def resolve(state: AgentState) -> dict:
    from app.agent.resolve import resolve_transaction

    result = resolve_transaction(
        patch=state["parse_output"],
        pending=state.get("pending_draft"),
        ctx=state.get("agent_context"),
        today=date.today(),
    )

    return {
        "response_type": result["response_type"],
        "response_payload": result["payload"],
        "messages": [AIMessage(content=result["message"])],
        "missing_fields": result.get("missing_fields", []),
        "inferred_fields": result.get("inferred_fields", []),
    }


def _query_answer(message: str, *, status: str, spec: QuerySpec | None = None) -> dict:
    query_meta = {"query_status": status}
    if spec is not None:
        query_meta.update(
            {
                "query_metric": spec.metric,
                "query_group_by": spec.group_by,
                "query_period": spec.period,
                "query_filter_count": sum(1 for value in (spec.category, spec.subcategory, spec.account) if value),
            }
        )
    return {
        "response_type": "answer",
        "response_payload": None,
        "messages": [AIMessage(content=message)],
        "query_meta": query_meta,
    }


def _resolve_query_filters(spec: QuerySpec, ctx: Any) -> tuple[dict[str, Any], str | None]:
    resolved: dict[str, Any] = {}

    if spec.category:
        category_code_to_id = getattr(ctx, f"{spec.tx_type}_category_code_to_id", {})
        category_id = category_code_to_id.get(spec.category)
        if category_id is None:
            return {}, "category"
        resolved["category_id"] = UUID(category_id)

    if spec.subcategory:
        subcategory_code_maps = getattr(ctx, f"{spec.tx_type}_subcategory_code_to_id", {})
        for code_map in subcategory_code_maps.values():
            subcategory_id = code_map.get(spec.subcategory)
            if subcategory_id is not None:
                resolved["subcategory_id"] = UUID(subcategory_id)
                break
        else:
            return {}, "subcategory"

    if spec.account:
        account_id = getattr(ctx, "account_code_to_id", {}).get(spec.account)
        if account_id is None:
            return {}, "account"
        resolved["account_id"] = UUID(account_id)

    return resolved, None


def _missing_filter_message(field: str) -> str:
    if field == "category":
        return "No encontré esa categoría. Revisá el nombre y probá de nuevo."
    if field == "subcategory":
        return "No encontré esa subcategoría. Revisá el nombre y probá de nuevo."
    return "No encontré esa cuenta. Revisá el nombre y probá de nuevo."


async def run_query(state: AgentState) -> dict:
    """Execute a structured, user-scoped aggregation. The LLM never writes SQL."""
    output = state["parse_output"]
    spec = getattr(output, "query", None)
    if spec is None:
        return _query_answer(
            "No entendí qué querés consultar. Probá preguntándome, por ejemplo, cuánto gastaste este mes.",
            status="invalid",
        )

    ctx = state.get("agent_context")
    session = getattr(ctx, "session", None)
    user_id = getattr(ctx, "user_id", None)
    if session is None or user_id is None:
        logger.warning("agent_query_context_missing")
        return _query_answer(
            "No pude calcular eso ahora. Probá de nuevo en un rato.",
            status="error",
            spec=spec,
        )

    try:
        start, end, period_label = resolve_period(
            spec.period,
            spec.date_from,
            spec.date_to,
            get_argentina_today(),
        )
    except ValueError:
        return _query_answer(
            'No pude interpretar el período. Probá con "este mes", "el mes pasado" o "este año".',
            status="invalid",
            spec=spec,
        )

    resolved_filters, missing_filter = _resolve_query_filters(spec, ctx)
    if missing_filter is not None:
        return _query_answer(_missing_filter_message(missing_filter), status="invalid", spec=spec)

    try:
        statement = build_query_statement(spec, user_id, start, end, resolved_filters)
        result = await session.execute(statement)
        rows = result.all()
        message = format_query_result(spec, rows, period_label)
    except Exception as exc:
        logger.warning("agent_query_failed", extra={"error_type": type(exc).__name__})
        return _query_answer(
            "No pude calcular eso ahora. Probá de nuevo en un rato.",
            status="error",
            spec=spec,
        )

    status = "empty" if not rows else "ok"
    return _query_answer(message, status=status, spec=spec)


def handle_chat(state: AgentState) -> dict:
    output = state["parse_output"]
    text = (
        output.reply
        or "¡Hola! Soy Vaquita, tu asistente de finanzas personales. Puedo ayudarte a registrar gastos, ingresos y transferencias — por texto o audio — y responder preguntas sobre tus datos, como qué categoría usaste más este mes."
    )
    return {
        "response_type": "answer",
        "response_payload": None,
        "messages": [AIMessage(content=text)],
    }
