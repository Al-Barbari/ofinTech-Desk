"""Keeping data inside: payments the assistant may never touch, and connections that may never leave.

Two levels, both enforced in code rather than by the model's instructions:

* A **sealed workspace** (``workspaces.egress_policy = 'sealed'``) hides and refuses every tool that sends data to
  an outside service (e-mail, chat apps, Google Drive, MCP servers, outgoing webhooks) and accepts only a language
  model on the local network.
* A **sealed server** (``DESK_SEALED=1``) seals every workspace and wraps the engine's HTTP client so that no
  connection to an address outside the private network can be opened, whatever code asks for it. Hosts a sealed
  server may still reach (an internal accounting system, a licensed open-banking gateway) are listed in
  ``DESK_EGRESS_ALLOW``. The network around the server should enforce the same (deploy/sealed.compose.yml).

Payments: OfinTech Desk reads banking and accounting data; it never initiates, approves, schedules or changes a
payment, a transfer or a beneficiary. Tools that would are refused when they are registered (built-in tools) or
listed (MCP tools), and again when they are called.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import httpx2 as httpx

from .errors import Forbidden

if TYPE_CHECKING:
    from .agent.tools import Tool
    from .app import Engine

# ---- payments ------------------------------------------------------------------------------------------------------
_PAY_NAME = re.compile(
    r"(^|[_\-.\s])(pay|pays|payment|payments|payout|payouts|transfer|transfers|wire|remit|remittance|disburse|"
    r"disbursement|refund|refunds|beneficiary|beneficiaries|payee|payees|sepa|swift|sadad|sarie|ach|pis|"
    r"standing[_\-.\s]?order|direct[_\-.\s]?debit)([_\-.\s]|$)", re.I)
_PAY_TEXT = re.compile(
    r"\b(initiat\w* (a |the )?(payment|transfer)|create (a |the )?(payment|transfer|payout|beneficiary)|"
    r"send (money|funds|a payment)|make (a )?payment|transfer (money|funds)|approve (a |the )?payment|"
    r"schedule (a |the )?payment|add (a |the )?(beneficiary|payee)|payment initiation|wire (money|funds))\b", re.I)


_PAY_EXTRA = re.compile(
    r"(^|_)(send_money|move_money|release_funds|transfer_funds|funds_transfer|bank_details|bank_account_details|iban|"
    r"vendor_bank|supplier_bank|payee_bank|bill_pay|paybill|pay_bill|payment_order|payment_run|sadad|mada|"
    r"paiement|paiements|virement|virements|pago|pagos|transferencia|transferencias|zahlung|ueberweisung)(_|$)")


def _words(name: str) -> str:
    """createPayment, Create-Payment and create.payment all become create_payment."""
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def is_payment_tool(name: str, description: str = "", *, acts: bool = True) -> bool:
    """A tool that moves money or changes who receives it. ``acts`` is False for built-in tools known to only read or
    compute (a loan schedule's "payment" column is not a payment); tools from MCP servers always count as acting."""
    if not acts:
        return False
    words = _words(name)
    return bool(_PAY_NAME.search(words) or _PAY_EXTRA.search(words) or _PAY_TEXT.search(description or "")
                or re.search(r"\b(bank details|beneficiary details|release (the )?funds|move money|send money|"
                             r"payment order|change (the )?iban|update (the )?iban)\b", description or "", re.I))


# ---- what leaves the workspace -------------------------------------------------------------------------------------
# built-in tools that send workspace data to a service outside the organization
EGRESS_TOOLS = frozenset({
    "gmail_send", "gmail_create_draft", "gmail_search", "gmail_read", "gmail_import_attachment", "gmail_save_to_documents",
    "drive_add_document", "drive_find_spreadsheets", "drive_import_spreadsheet", "message_colleague",
})
SEALED_MESSAGE = ("This workspace keeps its data inside the organization, so tools that send data to outside services "
                  "are switched off. Nothing was sent.")


def server_sealed(engine: Engine) -> bool:
    return bool(getattr(engine.settings, "sealed", False))


def workspace_sealed(engine: Engine, workspace: dict[str, Any] | str | None) -> bool:
    if server_sealed(engine):
        return True
    if workspace is None:
        return False
    ws_id = workspace if isinstance(workspace, str) else workspace.get("id")
    if ws_id:   # read now, not from a copy taken when a run started: sealing applies to runs already in progress
        row = engine.db.one("SELECT egress_policy FROM workspaces WHERE id = ?", (ws_id,))
        return bool(row and row["egress_policy"] == "sealed")
    return isinstance(workspace, dict) and workspace.get("egress_policy") == "sealed"


def tool_sends_out(tool: Tool) -> bool:
    return tool.name in EGRESS_TOOLS or tool.category == "mcp"


# ---- hosts ---------------------------------------------------------------------------------------------------------
_LOCAL_NAMES = ("localhost", "host.docker.internal")
_LOCAL_SUFFIXES = (".local", ".internal", ".lan", ".localdomain", ".home.arpa")


# 100.64.0.0/10 is shared address space (carrier-grade NAT, overlay networks such as Tailscale, and some cloud
# metadata services); Python counts it as neither private nor reserved, so it is named here.
_CGNAT = ipaddress.ip_network("100.64.0.0/10")

_EXTERNAL_V6 = [ipaddress.ip_network(n) for n in ("2002::/16", "64:ff9b::/96", "64:ff9b:1::/48", "2001::/32")]


def _ip(addr: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Any IP literal, including the forms the C resolver accepts (134744072, 0x8080808, 010.0.0.1, 8.8.2056)."""
    try:
        return ipaddress.ip_address(addr)
    except ValueError:
        pass
    if re.fullmatch(r"[0-9a-fx.]+", addr) and any(ch.isdigit() for ch in addr):
        try:
            return ipaddress.IPv4Address(socket.inet_aton(addr))
        except OSError:
            return None
    return None


def _ip_internal(addr: str) -> bool:
    ip = _ip(addr)
    if ip is None:
        return False
    if ip.version == 6:
        if ip.ipv4_mapped is not None:
            return _ip_internal(str(ip.ipv4_mapped))
        if any(ip in n for n in _EXTERNAL_V6):   # 6to4, NAT64 and Teredo carry traffic to public IPv4 hosts
            return False
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip in _CGNAT


def host_internal(host: str | None, allow: frozenset[str] = frozenset(), *, resolve: bool = False) -> bool:
    """True when ``host`` is on the organization's own network: loopback and private addresses, single-label names
    (Docker services such as ``ollama``), local suffixes, or a host listed in DESK_EGRESS_ALLOW. Names are not resolved
    by default: a DNS lookup of a public name would itself leave the network."""
    if not host:
        return False
    h = host.strip("[]").lower().rstrip(".")
    if h in allow or any(h.endswith("." + a) for a in allow):
        return True
    if _ip(h) is not None:          # an address in any notation is judged as an address, never as a name
        return _ip_internal(h)
    if h in _LOCAL_NAMES or h.endswith(_LOCAL_SUFFIXES) or ("." not in h and ":" not in h):
        return True
    if not resolve:
        return False
    try:
        infos = socket.getaddrinfo(h, None, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    return bool(infos) and all(_ip_internal(i[4][0]) for i in infos)


def url_internal(url: str, allow: frozenset[str] = frozenset()) -> bool:
    return host_internal(urlparse(url).hostname, allow)


def allowed_hosts(engine: Engine) -> frozenset[str]:
    return frozenset(getattr(engine.settings, "egress_allow", ()) or ())


def check_model_endpoint(engine: Engine, workspace: dict[str, Any] | str, base_url: str) -> None:
    """A sealed workspace may only talk to a language model on its own network."""
    if workspace_sealed(engine, workspace) and not url_internal(base_url or "", allowed_hosts(engine)):
        raise Forbidden("This workspace keeps its data inside the organization: choose a model that runs on your own "
                        "network (for example Ollama or vLLM), not a cloud model.", code="egress_blocked")


def image_egress_allowed(engine: Engine, workspace: dict[str, Any] | str, base_url: str) -> bool:
    """Images may always go to a model on the organization's own network; sending them to a cloud model requires the
    workspace's ``cloud_vision`` setting (off by default)."""
    if url_internal(base_url or "", allowed_hosts(engine)):
        return True
    if workspace_sealed(engine, workspace):
        return False
    if isinstance(workspace, str):
        row = engine.db.one("SELECT cloud_vision FROM workspaces WHERE id = ?", (workspace,))
        return bool(row and row["cloud_vision"])
    return bool(isinstance(workspace, dict) and workspace.get("cloud_vision"))


class EgressBlocked(httpx.ConnectError):
    pass


class PrivateNetworkGuard(httpx.AsyncBaseTransport):
    """On a Team Server that does not allow private-network URLs, refuses every request whose host is, or resolves
    to, an address on the private network, at the moment the request is made.

    ``security.check_outbound_url`` makes the same judgement when a URL is saved, but a name can change what it
    resolves to between then and the connection (DNS rebinding), a redirect can point somewhere else, and some
    URLs are only ever checked once. Judging the host again here, for every request including redirects, closes that
    window. Hosts the operator lists in DESK_EGRESS_ALLOW, and the configured S3 endpoint, are exempt because they are
    the operator's own infrastructure. A name that does not resolve is let through: nothing can be reached at it,
    and the connection fails on its own with the ordinary error.
    """

    CACHE_SECONDS = 60

    def __init__(self, inner: httpx.AsyncBaseTransport | None, allow: frozenset[str] = frozenset()) -> None:
        self.inner = inner or httpx.AsyncHTTPTransport()
        self.allow = frozenset(h.lower() for h in allow)
        self.blocked: list[str] = []
        self._cache: dict[str, tuple[float, bool]] = {}

    def _exempt(self, host: str) -> bool:
        return host in self.allow or any(host.endswith("." + a) for a in self.allow)

    async def _internal(self, host: str) -> bool:
        import asyncio
        import time

        if _ip(host) is not None:
            return _ip_internal(host)
        hit = self._cache.get(host)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        try:
            infos = await asyncio.to_thread(socket.getaddrinfo, host, None, proto=socket.IPPROTO_TCP)
        except OSError:
            return False
        internal = any(_ip_internal(i[4][0]) for i in infos)
        self._cache[host] = (time.monotonic() + self.CACHE_SECONDS, internal)
        return internal

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = (request.url.host or "").strip("[]").lower().rstrip(".")
        local_name = host in _LOCAL_NAMES or host.endswith(_LOCAL_SUFFIXES) or ("." not in host and ":" not in host)
        if not self._exempt(host) and (local_name or await self._internal(host)):
            self.blocked.append(host)
            raise EgressBlocked(f"Blocked: the Team Server does not connect to private or local network addresses ({host}).",
                                request=request)
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


class SealedTransport(httpx.AsyncBaseTransport):
    """Wraps the engine's HTTP transport on a sealed server: requests to hosts outside the private network fail
    before any connection is opened."""

    def __init__(self, inner: httpx.AsyncBaseTransport | None, allow: frozenset[str] = frozenset()) -> None:
        self.inner = inner or httpx.AsyncHTTPTransport()
        self.allow = allow
        self.blocked: list[str] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if not host_internal(host, self.allow):
            self.blocked.append(host)
            raise EgressBlocked(f"Blocked: this server keeps data inside the organization and may not connect to {host}.",
                                request=request)
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


# ---- bank identifiers the model never needs in full ----------------------------------------------------------------
_SEP = r"[ \u00a0\-.]?"
# An IBAN is never part of a longer identifier: the engine's own ids (doc_…, ds_…, run_…) are random hex after an
# underscore and must not be masked, or the model could not refer to them.
_IBAN = re.compile(rf"(?<![A-Za-z0-9_])([A-Za-z]{{2}}\d{{2}})((?:{_SEP}[A-Za-z0-9]{{4}}){{2,7}}(?:{_SEP}\d{{1,4}})?)", re.I)
# A card may open a field: after a comma ("Ahmed,4111…", a CSV row) or a full stop ("no.4111…"). It may not follow a
# digit and a full stop, which is a decimal fraction (0.4539148803870225); after a digit and a comma the callback
# decides. What follows may not be one or two decimals: that is an amount, however long, unless another field follows
# them ("4111…,12,2027" is a card and when it expires).
_CARD = re.compile(r"(?<!\d)(?<!\d\.)[2-6]\d{3}(?:[ \u00a0\-.]?\d){9,15}(?!\d|\.\d\d?(?!\d)|,\d\d?(?!\d|,\S))")
# Where each country's IBAN ends, in characters (SWIFT's IBAN registry, with the countries that use the format
# without being in it, as listed at https://www.iban.com/structure on 6 Dec 2026). Without it the pattern above
# cannot tell the last group from the word or the number after it: "… 6789 1234 paid today" lost "paid" and the
# last four. A country not listed here is masked by shape, as before.
_IBAN_LENGTH = {
    "AD": 24, "AE": 23, "AL": 28, "AT": 20, "AZ": 28, "BA": 20, "BE": 16, "BG": 22, "BH": 22, "BI": 27, "BR": 29,
    "BY": 28, "CH": 21, "CR": 22, "CY": 28, "CZ": 24, "DE": 22, "DJ": 27, "DK": 18, "DO": 28, "EE": 20, "EG": 29,
    "ES": 24, "FI": 18, "FK": 18, "FO": 18, "FR": 27, "GB": 22, "GE": 22, "GI": 23, "GL": 18, "GR": 27, "GT": 28,
    "HN": 28, "HR": 21, "HU": 28, "IE": 22, "IL": 23, "IQ": 23, "IS": 26, "IT": 27, "JO": 30, "KW": 30, "KZ": 20,
    "LB": 28, "LC": 32, "LI": 21, "LT": 20, "LU": 20, "LV": 21, "LY": 25, "MC": 27, "MD": 24, "ME": 22, "MK": 19,
    "MN": 20, "MR": 27, "MT": 31, "MU": 30, "NI": 28, "NL": 18, "NO": 15, "OM": 23, "PK": 24, "PL": 28, "PS": 29,
    "PT": 25, "QA": 29, "RO": 24, "RS": 22, "RU": 33, "SA": 24, "SC": 31, "SD": 18, "SE": 24, "SI": 19, "SK": 24,
    "SM": 27, "SO": 23, "ST": 25, "SV": 28, "TL": 23, "TN": 24, "TR": 26, "UA": 29, "VA": 22, "VG": 24, "XK": 20,
    "YE": 30,
    "AO": 25, "BF": 28, "BJ": 28, "CF": 27, "CG": 27, "CI": 28, "CM": 27, "CV": 25, "DZ": 24, "GA": 27, "GQ": 27,
    "GW": 25, "IR": 26, "KM": 27, "MA": 28, "MG": 27, "ML": 28, "MZ": 25, "NE": 28, "SN": 28, "TD": 27, "TG": 28,
}


# What is an identifier and not a bank number, whatever digits it happens to hold: a UUID, and a string of sixteen or
# more lowercase hexadecimal characters with a letter in it (the engine's own ids after their prefix, a digest, a
# commit). Thirteen digits in a row inside one pass the card check one time in ten, and one that opens with two
# letters and two digits has the shape of an IBAN. The exception is two letters followed by digits only: that is how
# a German, Belgian or Emirati IBAN reads when typed in lowercase, and it stays a bank number, unless it follows an
# underscore, where no IBAN is looked for and it can only be the end of an id.
_NOT_BANK = re.compile(r"(?<![0-9A-Za-z])(?:[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}"
                       r"|(?=[0-9]*[a-f])(?:(?<=_)|(?![a-f]{2}[0-9]+(?![0-9a-f])))[0-9a-f]{16,})(?![0-9A-Za-z])")


_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
        alt = not alt
    return total % 10 == 0


def mask_messages(messages: list[Any]) -> list[Any]:
    """Every message on its way to a language model: user text, tool results, documents, memory and workflow steps."""
    from dataclasses import replace
    return [replace(m, content=mask_bank_identifiers(m.content)) if isinstance(getattr(m, "content", None), str) else m
            for m in messages]


class MaskedModel:
    """Wraps a chat model so that nothing reaches it with a full IBAN or card number, whichever code built the
    messages, and images never leave for a non-local model unless the workspace allows cloud vision."""

    def __init__(self, inner: Any, *, allow_images: bool = True) -> None:
        self.inner = inner
        self.allow_images = allow_images

    async def stream(self, messages: list[Any], tools: list[Any], **kw: Any) -> Any:
        if not self.allow_images and any(getattr(m, "images", None) for m in messages):
            raise Forbidden("Sending document images to cloud models is off for this workspace. Enable cloud vision "
                            "in Settings -> Data boundaries, or use a local model.", code="egress_blocked")
        async for event in self.inner.stream(mask_messages(messages), tools, **kw):
            yield event

    async def list_models(self) -> list[str]:
        return await self.inner.list_models()

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


def mask_bank_identifiers(text: str) -> str:
    """IBANs keep their country, check digits and last four characters; card numbers keep their last four. Reports and
    reconciliations still work on the last four; a full number never reaches a language model or its logs. A UUID
    or a long hexadecimal identifier is left exactly as it is (``_NOT_BANK``)."""
    if not text:
        return text
    if any("\u0660" <= ch <= "\u0669" or "\u06f0" <= ch <= "\u06f9" for ch in text):
        text = text.translate(_ARABIC_DIGITS)   # a card written in Arabic-Indic digits is still a card

    def ibans(piece: str) -> str:
        out, at = [], 0
        while m := _IBAN.search(piece, at):
            head, tail, end = m.group(1).upper(), m.group(2), m.end()
            need = _IBAN_LENGTH.get(head[:2], 0) - 4
            for i, ch in enumerate(tail):   # the registry's length, counted in letters and digits
                need -= ch not in " \u00a0-."
                if need == 0:
                    tail, end = tail[:i + 1], m.start(2) + i + 1
                    break
            body = re.sub(r"[ \u00a0\-.]", "", tail)
            if 11 <= len(body) <= 30 and sum(c.isdigit() for c in body) >= 8:
                out += [piece[at:m.start()], f"{head} **** {body[-4:]}"]
            else:
                out.append(piece[at:end])
            at = end   # what the pattern took beyond the IBAN's own length is read again: it may open the next one
        return "".join(out) + piece[at:] if at else piece

    def card(m: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        seps = set(re.sub(r"\d", "", m.group(0)))
        if len(seps) > 1 or not 13 <= len(digits) <= 19 or not _luhn(digits):   # one kind of separator, like a card
            return m.group(0)
        if re.fullmatch(r"\d,", m.string[max(0, m.start() - 2):m.start()]) and not m.string.startswith(",", m.end()):
            return m.group(0)   # "0,666666666666667" is two thirds in a European export; between two commas it is a field
        if not seps and len(digits) == 15 and digits[0] == digits[-1] == "3" and digits[1] not in "47":
            # Fifteen digits that begin and end with 3: a Saudi VAT registration number. The network that issues
            # fifteen-digit cards beginning with 3 is American Express, on 34 and 37, and those stay masked.
            return m.group(0)
        return f"**** **** **** {digits[-4:]}"

    def mask(piece: str) -> str:
        return _CARD.sub(card, ibans(piece))

    out, at = [], 0
    for m in _NOT_BANK.finditer(text):   # identifiers are passed over whole; only the text between them is masked
        out += [mask(text[at:m.start()]), m.group(0)]
        at = m.end()
    return "".join(out) + mask(text[at:]) if at else mask(text)
