"""Safety gate: only the owner-gated order module can send a Coinbase order.

These tests read the source rather than run it, so they fail the moment an
order route, an order preview, or a non-GET Coinbase request is added anywhere
else, whether or not anything calls it yet. Building a Coinbase-shaped order
payload locally (the paper ticket previews do this) is allowed; sending one is
not. How ``coinbase_orders.py`` itself behaves is in test_coinbase_orders.py.

Two modules may use the order module. ``stop_sweep.py`` places many stops from one
request of the owner. ``moving_stops.py`` raises stops that already rest, from its
own thread, and only the ones the owner switched on. The tests below keep those
the only ways in.
"""

import ast
from pathlib import Path
import re

import pytest

REPO = Path(__file__).resolve().parents[2]
SOURCE_ROOTS = (REPO / "backend", REPO / "scripts")
# Coinbase endpoints that create, change or move anything. Read-only history
# lives under /orders/historical and stays allowed.
WRITE_ENDPOINT = re.compile(
    r"brokerage/orders(?!/historical)"
    r"|orders/preview"
    r"|brokerage/convert"
    r"|portfolios/move_funds"
    r"|brokerage/intx/allocate"
    r"|/withdrawals"
    r"|/transactions/send",
)
# The one module allowed to name order endpoints, and the only ones it may name.
# None of them cancels an order.
ORDER_MODULE = REPO / "backend" / "coinbase_orders.py"
ORDER_ENDPOINTS = {
    "/api/v3/brokerage/orders/preview",
    "/api/v3/brokerage/orders",
    "/api/v3/brokerage/orders/edit_preview",
    "/api/v3/brokerage/orders/edit",
}
WRITE_METHODS = {"post", "put", "patch", "delete", "request"}
# The only non-GET request any module may send to a Coinbase host: the OAuth
# token exchange behind "Sign in with Coinbase". It cannot trade.
ALLOWED_COINBASE_WRITES = {"https://api.coinbase.com/oauth/token"}


def _python_sources():
    for root in SOURCE_ROOTS:
        for path in sorted(root.rglob("*.py")):
            parts = set(path.relative_to(REPO).parts)
            if parts & {"tests", "node_modules", ".venv", "venv", "__pycache__"}:
                continue
            yield path


def _parse(path):
    try:
        return ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    except SyntaxError:  # pragma: no cover - a broken file fails its own tests
        return None


def _strings(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.lineno, node.value


def _module_constants(tree):
    constants = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            if isinstance(node.value.value, str):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        constants[target.id] = node.value.value
    return constants


def _literal_text(node, constants):
    """The string a URL argument is built from, as far as the source shows."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return constants.get(node.id, node.id)
    if isinstance(node, ast.JoinedStr):
        return "".join(_literal_text(part, constants) for part in node.values)
    if isinstance(node, ast.FormattedValue):
        return _literal_text(node.value, constants)
    if isinstance(node, ast.BinOp):
        return _literal_text(node.left, constants) + _literal_text(
            node.right, constants
        )
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _non_get_calls(tree):
    """Outbound request calls that are not GETs, with their URL argument."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        method = next(
            (
                k.value
                for k in node.keywords
                if k.arg == "method" and isinstance(k.value, ast.Constant)
            ),
            None,
        )
        if name in WRITE_METHODS and node.args:
            yield node.lineno, node.args[0]
        elif name == "Request" and isinstance(getattr(method, "value", None), str):
            if method.value.upper() != "GET" and node.args:
                yield node.lineno, node.args[0]


def test_no_source_names_a_coinbase_order_or_money_movement_endpoint():
    found = [
        f"{path.relative_to(REPO)}:{line}: {text}"
        for path in _python_sources()
        if path != ORDER_MODULE and (tree := _parse(path)) is not None
        for line, text in _strings(tree)
        if WRITE_ENDPOINT.search(text)
    ]
    assert found == []


def test_no_non_get_request_reaches_a_coinbase_host_except_oauth_sign_in():
    found = []
    for path in _python_sources():
        tree = _parse(path)
        if tree is None or path == ORDER_MODULE:
            continue
        constants = _module_constants(tree)
        for line, target in _non_get_calls(tree):
            text = _literal_text(target, constants)
            if "coinbase" in text.lower() and text not in ALLOWED_COINBASE_WRITES:
                found.append(f"{path.relative_to(REPO)}:{line}: {text}")
    assert found == []


def test_the_order_module_can_only_preview_create_and_edit():
    tree = _parse(ORDER_MODULE)
    named = {
        text
        for _, text in _strings(tree)
        if WRITE_ENDPOINT.search(text) and "/api/portfolio/" not in text
    }
    assert named == ORDER_ENDPOINTS
    client = _class(tree, "CoinbaseOrderClient")
    inside = range(client.lineno, client.end_lineno + 1)
    writes = [line for line, _ in _non_get_calls(tree)]
    assert len(writes) == 1 and writes[0] in inside


def _mentions(module):
    return {
        path.relative_to(REPO).as_posix()
        for path in _python_sources()
        if path.stem != module
        and re.search(rf"\b{module}\b", path.read_text(encoding="utf-8-sig"))
    }


def _used_from(tree, name):
    return {
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == name
    }


def _imports(tree):
    return {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    }


def _functions(tree):
    return {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}


def _user_finder(functions):
    def users_of(name):
        """The functions that name ``name``, themselves or on another module."""
        return {
            function
            for function, node in functions.items()
            if function != name
            for part in ast.walk(node)
            if getattr(part, "id", getattr(part, "attr", None)) == name
        }

    return users_of


def test_paper_and_automation_code_never_imports_the_order_module():
    # app.py registers the routes; portfolio_mode.py only mentions it in its docs.
    assert _mentions("coinbase_orders") == {
        "backend/app.py",
        "backend/portfolio_mode.py",
        "backend/stop_sweep.py",
        "backend/moving_stops.py",
    }
    app = _parse(REPO / "backend" / "app.py")
    assert _used_from(app, "coinbase_orders") == {"orders_bp", "configure"}


def test_the_order_module_never_starts_anything_by_itself():
    # It only mentions the two in its docs.
    assert not {"stop_sweep", "moving_stops"} & _imports(_parse(ORDER_MODULE))


def test_only_the_order_module_itself_can_edit_an_order():
    functions = _functions(_parse(ORDER_MODULE))
    users_of = _user_finder(functions)
    # Each edit endpoint has one sender, and each sender one way in.
    assert users_of("EDIT_PATH") == {"_raise_stop"}
    assert users_of("EDIT_PREVIEW_PATH") == {"_can_raise"}
    assert users_of("_raise_stop") == {"raise_stop"}
    assert users_of("_can_raise") == {"can_raise"}
    # Both read the order again behind the owner, server and key checks, and a real
    # edit also has to pass the rule that only lets a stop go up.
    gates = [ast.unparse(node) for node in functions["_for_moving"].body]
    assert gates[0] == "require_order_access(user)"
    assert "require_trade_key(client)" in gates
    assert users_of("_for_moving") == {"_raise_stop", "_can_raise"}
    steps = functions["_raise_stop"].body
    assert steps[0].value.func.id == "_for_moving"
    assert ast.unparse(steps[2]).startswith("_require_raise(now, new, ")


def test_nothing_but_the_owners_request_can_start_a_sweep():
    assert _mentions("stop_sweep") == {"backend/app.py", "backend/coinbase_orders.py"}
    app = _parse(REPO / "backend" / "app.py")
    assert _used_from(app, "stop_sweep") == {"stops_bp", "configure"}

    sweep = _parse(REPO / "backend" / "stop_sweep.py")
    functions = _functions(sweep)
    users_of = _user_finder(functions)

    # Orders are sent in one place, which only leads back to the start route.
    assert users_of("submit") == users_of("preview") == {"_place"}
    assert users_of("begin") == {"_placed"}
    assert users_of("_placed") == {"_place", "_look_up_lost"}
    assert users_of("_place") == {"_place_all"}
    assert users_of("_place_all") == {"_work"}
    assert users_of("_work") == {"_start"}
    assert users_of("_start") == {"start_stops"}
    route = functions["start_stops"].decorator_list[0]
    assert route.args[0].value == "/api/portfolio/stops/start"
    assert [m.value for k in route.keywords for m in k.value.elts] == ["POST"]
    # And it asks for the owner and the server switch before anything else.
    first = functions["_start"].body[1].value
    assert first.func.attr == "require_order_access"
    # The plan reads with the client that can only GET.
    assert users_of("CoinbaseAdvancedTradeClient") == {"_read_client"}
    used = _used_from(sweep, "orders") | _used_from(sweep, "client")
    assert not (SENDERS | {"raise_stop", "can_raise"}) & used
    # It can have a stop followed, and nothing more.
    assert _used_from(sweep, "moving_stops") == {"begin", "enabled"}


# What only the order module itself may touch.
SENDERS = {"send", "CoinbaseOrderClient", "_order_client", "_raise_stop"}


def test_a_stop_only_moves_from_the_thread_and_only_once_it_was_switched_on():
    study = "scripts/calibration/moving_tiers.py"  # replays the rule on old prices
    assert _mentions("moving_stops") == {
        "backend/app.py",
        "backend/coinbase_orders.py",
        "backend/stop_sweep.py",
        study,
    }
    assert _used_from(_parse(REPO / study), "moving_stops") == {"MOVE_SHARE"}
    app = _parse(REPO / "backend" / "app.py")
    assert _used_from(app, "moving_stops") == {
        "moving_bp",
        "configure",
        "enabled",
        "loop",
    }

    moving = _parse(REPO / "backend" / "moving_stops.py")
    functions = _functions(moving)
    users_of = _user_finder(functions)
    # A move is sent in one place, which only leads back to the thread.
    assert users_of("raise_stop") == {"_act"}
    assert users_of("_act") == {"_look"}
    assert users_of("_look") == {"tick"}
    assert users_of("tick") == {"loop"}
    assert users_of("loop") == set()
    # Coinbase is asked, without changing anything, when one is switched on.
    assert users_of("can_raise") == {"_act", "_switch_on"}
    # A stop is followed only from the owner's request, or their own new order.
    assert users_of("begin") == {"_switch_on"}
    assert users_of("_switch_on") == {"switch_on"}
    route = functions["switch_on"].decorator_list[0]
    assert route.args[0].value == "/api/portfolio/stops/moving/on"
    assert [m.value for k in route.keywords for m in k.value.elts] == ["POST"]
    # It can place no order, and reads with the client that can only GET.
    assert users_of("CoinbaseAdvancedTradeClient") == {"_read_client"}
    used = _used_from(moving, "orders") | _used_from(moving, "client")
    assert not (SENDERS | {"submit", "preview", "shape_stop"}) & used
    # Practice returns before the only line that sends a move.
    act = ast.unparse(functions["_act"])
    assert act.index("if not follow.live:") < act.index("orders.raise_stop(")


def _class(tree, name):
    return next(
        n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == name
    )


def test_the_authenticated_coinbase_client_can_only_send_get_requests():
    tree = _parse(REPO / "backend" / "portfolio_mode.py")
    client = _class(tree, "CoinbaseAdvancedTradeClient")
    methods = {n.name for n in client.body if isinstance(n, ast.FunctionDef)}
    assert not methods & WRITE_METHODS
    http_calls = {
        node.func.attr
        for node in ast.walk(client)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "http"
    }
    assert http_calls == {"get"}
    signed = [
        node.args[0].value
        for node in ast.walk(client)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "_jwt"
        and node.args
        and isinstance(node.args[0], ast.Constant)
    ]
    assert signed and set(signed) == {"GET"}


def test_the_public_quote_paths_only_read():
    collector = _parse(REPO / "scripts" / "coinbase_paper_depth_collect.py")
    opens = [
        node
        for node in ast.walk(collector)
        if isinstance(node, ast.Call)
        and getattr(node.func, "id", getattr(node.func, "attr", ""))
        in ("urlopen", "opener")
    ]
    assert opens, "the collector should read the public book"
    for call in opens:
        assert len(call.args) == 1, "urlopen with a body would be a POST"
        assert not any(k.arg == "data" for k in call.keywords)
    context = _parse(REPO / "backend" / "agents" / "cycle_context.py")
    assert not [line for line, _ in _non_get_calls(context)]


@pytest.mark.parametrize(
    "snippet",
    [
        'requests.post("https://api.coinbase.com/api/v3/brokerage/orders", json={})',
        'URL = "https://api.coinbase.com/api/v3/brokerage/orders"\nsession.post(URL)',
        'session.post(f"{BASE}/api/v3/brokerage/orders/preview")',
        'Request("https://api.coinbase.com/api/v3/brokerage/orders", method="POST")',
        'self.http.post("https://api.exchange.coinbase.com/orders")',
    ],
)
def test_the_gate_itself_catches_an_order_route(snippet):
    tree = ast.parse(snippet)
    constants = _module_constants(tree)
    named = [text for _, text in _strings(tree) if WRITE_ENDPOINT.search(text)]
    sent = [
        _literal_text(target, constants)
        for _, target in _non_get_calls(tree)
        if "coinbase" in _literal_text(target, constants).lower()
        or WRITE_ENDPOINT.search(_literal_text(target, constants))
    ]
    assert named or sent
