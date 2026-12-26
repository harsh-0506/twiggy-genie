"""Session-scoped chat with a private checkout state machine."""

import asyncio
import json
import re
import secrets
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import monotonic
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import Field

from app.mcp_tools import TOOLS, public_result
from app.models import AuthToken
from app.planner import Plan, ProviderError, groq, tighten
from app.routes import Bearer, Session, current_token
from app.schemas import CITY_CENTRES, RequestBody

router = APIRouter()
UUID_PATTERN = r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"


class Turn(RequestBody):
    message: str = Field(min_length=1, max_length=800, pattern=r"\S")
    conversation: str | None = Field(None, max_length=64)
    action: Literal["approve", "decline", "edit"] | None = None
    reference: str | None = Field(None, max_length=64)


@dataclass
class Pending:
    quote: dict
    credentials: dict = field(repr=False)
    reference: str = field(default_factory=lambda: secrets.token_urlsafe(18))


@dataclass
class Conversation:
    owner: tuple = field(repr=False)
    touched: float = field(default_factory=monotonic)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    rules: dict = field(default_factory=dict)
    choices: dict = field(default_factory=dict)
    selected: str | None = None
    order: str | None = None
    pending: Pending | None = None
    portions: int = 1
    choosing_swap: bool = False
    offered_quantity: int = 1


class Chats:
    def __init__(self):
        self.states = {}
        self.calls = deque()
        self.provider_calls = deque()

    def reserve_inference(self):
        now = monotonic()
        while self.provider_calls and now - self.provider_calls[0] >= 86400:
            self.provider_calls.popleft()
        if len(self.provider_calls) >= 500:
            raise StopTurn("Daily chat allowance reached. Try again tomorrow.")
        self.provider_calls.append(now)

    def open(self, ref, owner):
        now = monotonic()
        self.states = {
            k: v
            for k, v in self.states.items()
            if v.lock.locked() or now - v.touched < 1800
        }
        while self.calls and now - self.calls[0][0] >= 60:
            self.calls.popleft()
        if len(self.calls) >= 40 or sum(uid == owner[0] for _, uid in self.calls) >= 12:
            raise HTTPException(429, "Please wait before sending another message.")
        self.calls.append((now, owner[0]))
        if ref is None:
            if len(self.states) >= 500:
                raise HTTPException(429, "Chat busy.")
            ref = secrets.token_urlsafe(24)
            self.states[ref] = Conversation(owner)
        state = self.states.get(ref)
        if not state or state.owner != owner:
            raise HTTPException(404, "Conversation unavailable.")
        state.touched = now
        return ref, state

    def invalidate(self, user_id):
        for state in self.states.values():
            if state.owner[0] == user_id:
                state.pending = None


class StopTurn(Exception):
    pass


class Tools:
    def __init__(self, client, emit):
        self.client = client
        self.emit = emit
        self.remaining = 9

    async def __call__(self, name, **args):
        self.remaining -= 1
        if self.remaining < 0:
            raise StopTurn("Please narrow your request.")
        safe = {
            k: v
            for k, v in args.items()
            if k
            in {
                "dish_id",
                "remove_dish_id",
                "restaurant_id",
                "operation",
                "quantity",
                "max_total",
                "min_spice",
                "max_spice",
                "max_eta",
                "max_price",
                "diet",
                "exclude_allergens",
                "limit",
            }
        }
        self.emit("tool_start", name=name, arguments=safe)
        start = monotonic()
        ok = False
        code = "unavailable"
        try:
            async with asyncio.timeout(8):
                result = await self.client.call_tool(name, args)
            if result.isError:
                error = json.loads(result.content[0].text)
                code = error["code"]
                if code == "over_budget":
                    raise StopTurn(
                        f"₹{error['proposed_total']} exceeds your ₹{error['limit']} limit. Try fewer portions or a cheaper dish."
                    )
                raise StopTurn(
                    error["message"] + " Try a different choice or review your cart."
                )
            data = result.structuredContent
            if not isinstance(data, dict) or len(json.dumps(data)) > 64000:
                raise StopTurn("Result too large. Please narrow your search.")
            ok = True
            return data
        finally:
            self.emit(
                "tool_result",
                name=name,
                ok=ok,
                code="ok" if ok else code,
                duration_ms=round((monotonic() - start) * 1000),
            )


def display(state, emit, quote, credentials):
    state.pending = Pending(quote, credentials)
    emit(
        "preview",
        data=public_result(quote)
        | {"destination": {k: quote["destination"][k] for k in ("address", "city")}},
    )
    second = "challenge_id" in credentials
    emit(
        "approval",
        reference=state.pending.reference,
        total=quote["total"],
        stage="SECOND_CONFIRMATION_REQUIRED" if second else "REVIEW",
    )
    return f"{'Second approval required' if second else 'Review your order'} for ₹{quote['total']}. Confirm, edit or decline."


async def approve(state, previous, turn, tools, emit):
    if (
        not previous
        or previous.reference != turn.reference
        or datetime.fromisoformat(previous.quote["expires_at"]) <= datetime.now(UTC)
    ):
        raise StopTurn("That approval is stale. Request a new preview.")
    result = await tools("place_order", **previous.credentials)
    if result["status"] == "SECOND_CONFIRMATION_REQUIRED":
        return display(
            state,
            emit,
            previous.quote,
            previous.credentials | {"challenge_id": result["challenge_id"]},
        )
    if result["status"] != "PLACED":
        raise StopTurn("Check order history before retrying.")
    state.order = result["order_id"]
    state.rules.clear()
    state.choices.clear()
    state.selected = None
    state.portions = 1
    emit("order", data=public_result(result))
    return "Simulated order placed. You can track it here."


async def execute(turn, state, tools, emit, planner, settings, budget):
    msg = turn.message.strip().lower().rstrip(".!")
    previous = state.pending
    if turn.action and (not previous or previous.reference != turn.reference):
        raise StopTurn("Stale action. Review the latest preview.")
    state.pending = None
    if turn.action == "approve" and msg in ("yes", "confirm", "approve"):
        return await approve(state, previous, turn, tools, emit)
    if turn.action == "decline" or msg in ("no", "decline", "no thanks"):
        return "Approval discarded. Your cart is unchanged."
    if turn.action == "edit":
        return "What should I change in your cart?"
    if msg in ("yes", "confirm", "approve", "place order", "order now"):
        return "Use Confirm on a fresh preview. What would you like to order?"
    match = re.fullmatch(
        r"(track|cancel)(?: my)?(?: order)?(?: (" + UUID_PATTERN + r"))?", msg
    )
    if match:
        verb, order = match.groups()
        if verb == "track":
            order = order or state.order
        if not order:
            return "Which order? Use the order ID in your history."
        result = await tools(verb + "_order", order_id=order)
        emit("order", data=public_result(result))
        return f"Order {result['order_id']} is {result['status']}."
    if "cancel" in msg:
        return "Which order? Send cancel followed by its full order ID."
    change = re.search(r"\bmake (?:it|that) (one|two|\d+)\b", msg)
    chosen = next(
        (
            key
            for key in state.choices
            if msg in ("add " + key.lower(), "swap " + key.lower())
        ),
        None,
    )
    if chosen:
        plan = Plan(
            quantity=state.offered_quantity,
            intent="swap"
            if state.choosing_swap or msg.startswith("swap ")
            else "order",
        )
    elif change:
        n = change[1]
        plan = Plan(intent="quantity", quantity=int({"one": "1", "two": "2"}.get(n, n)))
    elif msg in ("preview", "preview order", "preview cart", "checkout", "view cart"):
        plan = Plan(intent="cart" if msg == "view cart" else "preview")
    elif msg in ("clear cart", "clear my cart"):
        cart = await tools("add_to_cart", operation="clear")
        state.rules.clear()
        state.choices.clear()
        state.selected = None
        state.portions = 1
        emit("cart", data=public_result(cart))
        return "Cart cleared."
    else:
        raw, usage = await planner(settings, turn.message, state.rules)
        plan = Plan.model_validate(raw, strict=True)
        if usage:
            emit("usage", **usage)
    if plan.intent in ("quantity", "swap", "order") and re.search(
        r"\b(show|browse|suggest|recommend|don.t|do not|just looking|what if)\b", msg
    ):
        plan.intent = "browse"
    if plan.intent in ("quantity", "swap") and not re.search(
        r"\b(make|change|set|increase|reduce|swap|replace|instead|switch|double)\b", msg
    ):
        return "Which dish should I change, and how?"
    if plan.intent == "clarify":
        return "Which single dish or cuisine would you like?"
    if plan.intent == "track":
        if not state.order:
            return "Which order ID should I track?"
        result = await tools("track_order", order_id=state.order)
        emit("order", data=public_result(result))
        return f"Your order is {result['status']}."
    return await prepare(state, tools, emit, plan, msg, budget)


async def prepare(
    state: Conversation, tools: Tools, emit, plan: Plan, msg: str, budget: int
):
    state.rules = tighten(state.rules, plan, msg)
    rules = state.rules
    restrictions = {
        k: v
        for k, v in rules.items()
        if k in ("max_total", "diet", "exclude_allergens")
    }
    filters = {k: v for k, v in rules.items() if k != "max_total"}
    cart = await tools("view_cart")
    emit("cart", data=public_result(cart))
    cap = min(budget, cart["limit"], rules.get("max_total", budget))
    filters["max_price"] = cap
    filters["exclude_allergens"] = sorted(
        set(cart["excluded_allergens"]) | set(filters.get("exclude_allergens", []))
    )
    if plan.intent == "cart":
        return "Here is your current cart."
    items = {i["dish_id"]: i for i in cart["items"]}
    selected = (
        state.selected
        if state.selected in items
        else next(iter(items))
        if len(items) == 1
        else None
    )
    if plan.intent in ("quantity", "swap") and not selected:
        return "Which dish should I change?"
    if plan.intent == "quantity" and not plan.quantity:
        return "How many portions?"
    if re.search(r"\bfor (two|2)\b", msg):
        state.portions = 2
    quantity = plan.quantity or state.portions
    if plan.intent == "swap":
        quantity = items[selected]["quantity"]
    constrained = any(k in rules for k in ("max_eta", "min_spice", "max_spice"))
    if items and constrained:
        menu = await tools(
            "get_menu", restaurant_id=cart["restaurant_id"], limit=50, **filters
        )
        valid = {d["id"] for d in menu["dishes"]}
        if set(items) - ({selected} if plan.intent == "swap" else set()) - valid:
            return "A cart item conflicts with your preferences. Choose a replacement or explicitly clear cart."
    if plan.intent in ("browse", "order", "swap"):
        dish_id = await choose(
            state, tools, emit, plan, msg, cart, selected, filters, quantity
        )
        edit = {"dish_id": dish_id, "quantity": quantity}
        if plan.intent == "swap":
            edit.update(operation="swap", remove_dish_id=selected)
    elif plan.intent == "quantity":
        dish_id = selected
        edit = {"operation": "set_quantity", "dish_id": selected, "quantity": quantity}
    else:
        edit = None
    if edit:
        cart = await tools("add_to_cart", **edit, **restrictions)
        state.selected = dish_id
        state.choosing_swap = False
        emit("cart", data=public_result(cart))
    if not cart["items"]:
        return "Your cart is empty. Which dish would you like?"
    quote = await tools("preview_order", **restrictions)
    credentials = {"confirmation_id": quote.pop("confirmation_id")}
    return display(state, emit, quote, credentials)


class Clarify(Exception):
    """End a turn without mutating the cart."""


async def choose(state, tools, emit, plan, msg, cart, selected, filters, quantity):
    explicit = next(
        (
            key
            for key in state.choices
            if re.search(r"(?<!\w)" + re.escape(key.lower()) + r"(?!\w)", msg)
        ),
        None,
    )
    if explicit:
        rid = state.choices[explicit]
        menu = await tools("get_menu", restaurant_id=rid, limit=50, **filters)
        rows = [menu | {"dishes": [d for d in menu["dishes"] if d["id"] == explicit]}]
    else:
        query = plan.model_dump(
            include={"dish_name", "restaurant_name", "cuisine"}, exclude_none=True
        )
        rows = (await tools("search_restaurants", **query, **filters, limit=10))[
            "restaurants"
        ]
    remaining = filters["max_price"] - (cart["total"] or 0)
    if plan.intent == "swap":
        remaining += next(
            i["line_total"] or 0 for i in cart["items"] if i["dish_id"] == selected
        )

    def options(rows):
        candidates = []
        state.choices = {}
        for row in rows:
            if cart["restaurant_id"] and row["id"] != cart["restaurant_id"]:
                continue
            for dish in row["dishes"]:
                if plan.intent == "swap" and dish["id"] == selected:
                    continue
                if dish["price"] * quantity > remaining:
                    continue
                state.choices[dish["id"]] = row["id"]
                candidates.append({"restaurant": row["name"], **public_result(dish)})
        return candidates

    candidates = options(rows)
    alternative = not candidates
    if alternative and remaining >= quantity:
        if cart["restaurant_id"]:
            rows = [
                await tools(
                    "get_menu", restaurant_id=cart["restaurant_id"], limit=50, **filters
                )
            ]
        else:
            rows = (
                await tools(
                    "search_restaurants",
                    **(filters | {"max_price": remaining // quantity}),
                    limit=5,
                )
            )["restaurants"]
        candidates = options(rows)
    if not candidates:
        raise Clarify(
            "No match fits the cart and restrictions. Try fewer portions or a different dish. Switching restaurants requires clearing your cart."
        )
    state.offered_quantity = quantity
    state.choosing_swap = plan.intent == "swap"
    emit(
        "choices",
        data=candidates,
        operation="swap" if state.choosing_swap else "add",
    )
    if alternative:
        raise Clarify(
            "That choice doesn't fit. Would you like one of these alternatives instead?"
        )
    requested = re.search(
        r"\b(order|add|get me|bring me|swap|replace|instead|buy|i want)\b", msg
    )
    if plan.intent == "browse" or not requested:
        raise Clarify("Which option would you like to add?")
    if plan.dish_name and not explicit and plan.dish_name.casefold() not in msg:
        raise Clarify("Please choose a match before I change the cart.")
    if len(candidates) != 1 or not (
        explicit or plan.dish_name or plan.cuisine or state.rules
    ):
        raise Clarify("Which dish should I use? Choose one of the matches.")
    return candidates[0]["id"]


async def respond(turn, state, emit, settings, planner, authorization, budget):
    try:
        async with asyncio.timeout(35), state.lock:  # noqa: SIM117 - keep SDK context grouped
            async with (
                httpx.AsyncClient(
                    headers={"Authorization": authorization},
                    trust_env=False,
                    follow_redirects=False,
                    timeout=10,
                ) as http,
                streamable_http_client(
                    f"http://127.0.0.1:{settings.port}/mcp", http_client=http
                ) as (read, write, _),
                ClientSession(read, write) as client,
            ):
                await client.initialize()
                if {t.name for t in (await client.list_tools()).tools} != set(TOOLS):
                    raise ValueError
                try:
                    reply = await execute(
                        turn,
                        state,
                        Tools(client, emit),
                        emit,
                        planner,
                        settings,
                        budget,
                    )
                except Clarify as exc:
                    reply = str(exc)
                except StopTurn as exc:
                    emit("error", message=str(exc))
                    return
                except ProviderError as exc:
                    emit(
                        "error",
                        provider_error=exc.category,
                        provider_status=exc.status,
                        message="Provider busy. Please wait."
                        if exc.status == 429
                        else "Provider unavailable.",
                    )
                    return
                except httpx.HTTPStatusError as exc:
                    emit(
                        "error",
                        message="Provider busy. Please wait."
                        if exc.response.status_code == 429
                        else "Provider unavailable.",
                    )
                    return
                except ValueError:
                    emit("error", message="Please clarify your dish and restrictions.")
                    return
                for start in range(0, len(reply), 32):
                    emit("text", text=reply[start : start + 32])
                    await asyncio.sleep(0)
    except Exception:  # noqa: BLE001 - suppress SDK exception groups and provider payloads
        emit(
            "error", message="Chat interrupted. Check cart and orders before retrying."
        )
    finally:
        emit("done")


@router.post("/api/chat")
async def chat(
    turn: Turn,
    request: Request,
    session: Session,
    bearer: Bearer,
    token: Annotated[AuthToken, Depends(current_token)],
):
    app = request.app.state
    profile = token.user.profile
    budget = profile.budget
    owner = (token.user_id, token.digest)
    if profile.address and profile.address.casefold() in turn.message.casefold():
        raise HTTPException(422, "Use profile settings for delivery details.")
    mentioned = {
        city
        for city in CITY_CENTRES
        if re.search(r"\bin " + city + r"\b", turn.message, re.IGNORECASE)
    }
    if mentioned - {profile.city}:
        raise HTTPException(
            422, "Search uses your saved city. Update your profile to change it."
        )
    if (
        re.search(
            r"(?i)\b(bearer\s+|password|api.key|deliver to|my address|confirmation_id|challenge_id)\b",
            turn.message,
        )
        or bearer.credentials in turn.message
    ):
        raise HTTPException(422, "Keep credentials and street addresses out of chat.")
    await session.close()
    if app.plan is groq and not app.settings.groq_api_key:
        raise HTTPException(503, "Chat unavailable. Groq is not configured.")
    ref, state = app.chats.open(turn.conversation, owner)

    async def plan(*args):
        app.chats.reserve_inference()
        return await app.plan(*args)

    async def stream():
        events = asyncio.Queue()

        def emit(kind, **data):
            events.put_nowait({"type": kind, **data})

        emit("conversation", conversation=ref)
        task = asyncio.create_task(
            respond(
                turn,
                state,
                emit,
                app.settings,
                plan,
                "Bearer " + bearer.credentials,
                budget,
            )
        )
        try:
            while True:
                event = await events.get()
                yield json.dumps(event) + "\n"
                if event["type"] == "done":
                    break
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    return StreamingResponse(
        stream(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
