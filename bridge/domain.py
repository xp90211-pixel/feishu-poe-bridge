from __future__ import annotations
from dataclasses import dataclass, field
import hashlib
import json
import math
from typing import Any

class BridgeError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)

@dataclass(frozen=True)
class Scope:
    app_id: str
    tenant_key: str
    user_id: str
    chat_id: str
    def key(self) -> str:
        if not all(isinstance(x, str) and 0 < len(x) <= 256 for x in self.__dict__.values()):
            raise BridgeError("INVALID_SCOPE")
        return hashlib.sha256(json.dumps(self.__dict__, sort_keys=True).encode()).hexdigest()

@dataclass(frozen=True)
class Incoming:
    scope: Scope
    message_id: str
    text: str
    kind: str = "text"
    source_kind: str | None = None
    input_error: str | None = None
    file_reference: object | None = field(default=None, repr=False)
    reply_to: str | None = None
    # Preserve platform identifiers separately: a reply tree is not a native thread.
    thread_id: str | None = None
    root_id: str | None = None
    parent_id: str | None = None
    # Daily post resources retain the real source message and ordered positions.
    # Legacy owner-only gateways continue using the single file_reference field.
    file_references: tuple = field(default=(), repr=False)

class Catalog:
    def __init__(self, entries: list[dict[str, Any]]):
        self.entries = {x["id"]: json.loads(json.dumps(x)) for x in entries}
        if not entries or len(self.entries) != len(entries):
            raise BridgeError("INVALID_CATALOG")
    def get(self, bot_id: str) -> dict[str, Any]:
        bot = self.entries.get(bot_id)
        if not bot or not bot.get("enabled"):
            raise BridgeError("BOT_UNAVAILABLE")
        # A settings flag cannot silently unlock a real executor in the starter.
        if bot.get("adapter") != "mock":
            raise BridgeError("LIVE_ADAPTER_NOT_IMPLEMENTED")
        return json.loads(json.dumps(bot))
    def default(self) -> str:
        for key in self.entries:
            try:
                self.get(key)
                return key
            except BridgeError:
                continue
        raise BridgeError("NO_ENABLED_MOCK_BOT")
    def parameter(self, bot_id: str, name: str, value: Any) -> Any:
        spec = self.get(bot_id).get("parameters", {}).get(name)
        if spec is None:
            raise BridgeError("PARAMETER_NOT_SUPPORTED")
        typ = spec.get("type")
        valid = False
        if typ == "enum":
            valid = isinstance(value, str) and value in spec["values"]
        elif typ == "boolean":
            valid = isinstance(value, bool)
        elif typ == "number":
            valid = (type(value) in (int, float) and math.isfinite(value)
                     and spec["min"] <= value <= spec["max"])
        elif typ == "text":
            valid = isinstance(value, str) and len(value) <= spec.get("max_length", 500)
        if not valid:
            raise BridgeError("INVALID_PARAMETER_VALUE")
        return value
