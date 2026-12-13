"""Sandboxed Lua execution for MediaWiki-style ``{{#invoke}}`` modules.

The runtime is provided by the optional ``lupa`` dependency (the ``lua`` extra).
When it is missing, callers receive ``LuaModuleError`` and the template engine
degrades to empty output instead of failing the request.

Only a documented subset of the Scribunto API is exposed: ``frame.args``,
``frame:getParent()``, ``frame:getTitle()``, ``frame:expandTemplate``,
``frame:callParserFunction`` and ``mw.text`` / ``mw.ustring`` / ``mw.title`` /
``mw.log`` / ``mw.site``. Modules are trusted code: only users who can edit the
Module namespace can publish them.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from django.conf import settings

from common.text_direction import RTL_LANGUAGE_CODES

logger = logging.getLogger(__name__)

MAX_LUA_MEMORY_BYTES = 64 * 1024 * 1024
MAX_LUA_INSTRUCTIONS = 5_000_000
_LUA_HOOK_INTERVAL = 1000
"""Instructions between debug-hook callbacks; must match the Lua ``sethook`` count."""

MAX_FORMAT_NUM_EXPONENT = 1000
"""Largest decimal exponent ``formatNum`` will render before passing the value through."""

MAX_FORMAT_NUM_BITS = 4096
"""Largest integer bit length ``formatNum`` will convert to text."""

MAX_FORMAT_NUM_LENGTH = 4096
"""Largest formatted string ``formatNum`` will produce."""

# ``RTL_LANGUAGE_CODES`` is shared with the browser text-direction helpers so
# ``mw.language.isRTL`` and the interface agree on the same language set.

try:  # pragma: no cover - exercised through the optional dependency
    from lupa import LuaError, LuaRuntime
except ImportError:  # pragma: no cover - the fallback path is tested explicitly
    LuaError = Exception
    LuaRuntime = None

LUPA_AVAILABLE = LuaRuntime is not None


class LuaModuleError(Exception):
    """Raised when a module cannot be loaded, called or executed."""


class LuaBudgetAbort(Exception):
    """Raised by the Python debug hook to stop a runaway module.

    The hook runs as a Python callback, so module code cannot cancel it by
    reassigning Lua globals such as ``error`` or the former deadline helper. The
    ``pcall``/``xpcall`` guard installed by the runtime re-raises this abort after a
    caught error so a module cannot swallow it and keep looping.
    """


def _table_value(table: Any, key: str) -> Any:
    """Read ``key`` from a Lua table or Python mapping, returning ``None`` when absent."""
    try:
        return table[key]
    except (KeyError, TypeError):
        return None


def _string_map(table: Any) -> dict[str, str]:
    """Convert a Lua args table into a string-keyed dictionary."""
    if table is None:
        return {}
    if isinstance(table, Mapping):
        return {str(key): str(value) for key, value in table.items()}
    keys = getattr(table, "keys", None)
    if callable(keys):
        return {str(key): str(table[key]) for key in keys()}
    return {}


def _string_list(table: Any) -> list[str]:
    """Convert a Lua sequence table into a list of strings."""
    if table is None:
        return []
    if isinstance(table, Mapping):
        return [str(value) for value in table.values()]
    try:
        return [str(table[index]) for index in range(1, len(table) + 1)]
    except (TypeError, KeyError):
        return []


@dataclass
class LuaFrame:
    """The frame a module sees: its invoke arguments and the calling template.

    ``expand`` and ``call_function`` are injected by the template engine so a
    module can transclude pages and call parser functions without importing the
    engine (which would create a cycle).
    """

    args: Any = field(default_factory=dict)
    title: str = ""
    parent: LuaFrame | None = None
    expand: Callable[[str, dict[str, str], LuaFrame | None], str] | None = None
    call_function: Callable[[str, list[str], LuaFrame | None], str] | None = None

    def getParent(self, *_args: object) -> LuaFrame | None:
        """Return the calling frame (``nil`` for a top-level invoke)."""
        return self.parent

    def getTitle(self, *_args: object) -> str:
        """Return the full title of the module or template being expanded."""
        return self.title

    def expandTemplate(self, spec: Any) -> str:
        """Expand a template requested by a module as ``{title=..., args={...}}``."""
        if self.expand is None:
            return ""
        title = _table_value(spec, "title")
        arguments = _string_map(_table_value(spec, "args"))
        if not isinstance(title, str) or not title.strip():
            return ""
        return self.expand(title.strip(), arguments, self)

    def callParserFunction(self, spec: Any, *extra: Any) -> str:
        """Call a parser function from a module.

        Accepts Scribunto's ``{name=..., args={...}}`` table and the legacy
        ``name, {args...}`` form.
        """
        if self.call_function is None:
            return ""
        if extra:
            name = spec
            arguments = _string_list(extra[0])
        else:
            name = _table_value(spec, "name")
            arguments = _string_list(_table_value(spec, "args"))
        if not isinstance(name, str) or not name.strip():
            return ""
        return self.call_function(name.strip(), arguments, self)


class LuaModuleRuntime:
    """A per-expansion Lua runtime with a cached module table and a sandbox.

    One runtime is reused for every module invoked while expanding one page, so
    modules can keep module-level state for the duration of that page render.
    """

    def __init__(
        self,
        *,
        title_api: Callable[[str, int | None], dict[str, Any] | None] | None = None,
        site_name: str = "",
        stats: Mapping[str, int] | None = None,
        deadline: float | None = None,
    ) -> None:
        """Create the runtime, apply the sandbox and install the ``mw`` table.

        ``stats`` backs ``mw.site.stats`` and is computed once per page expansion;
        ``deadline`` is a ``time.monotonic()`` value checked by the Lua debug hook
        so a runaway module cannot outlive the render budget.
        """
        if LuaRuntime is None:
            raise LuaModuleError("The optional lupa dependency is not installed")
        self._runtime = LuaRuntime(
            unpack_returned_tuples=True,
            max_memory=MAX_LUA_MEMORY_BYTES,
        )
        self._modules: dict[str, Any] = {}
        self._title_api = title_api
        self._site_name = site_name
        self._stats = stats
        self._deadline = deadline
        self._instructions = 0
        self._aborted = False
        self._index_default = self._runtime.eval(
            "function(t) return setmetatable(t, {__index = function() return '' end}) end"
        )
        self._install_hooks()
        self._sandbox()
        self._install_mw()

    def _sandbox(self) -> None:
        """Remove capabilities that could escape the wiki or the request."""
        globals_ = self._runtime.globals()
        for name in (
            "io",
            "os",
            "package",
            "debug",
            "require",
            "dofile",
            "loadfile",
            "load",
            "loadstring",
            "collectgarbage",
            "coroutine",
            "arg",
        ):
            try:
                del globals_[name]
            except (KeyError, AttributeError):
                continue
        globals_.unpack = globals_.table.unpack

    def _install_hooks(self) -> None:
        """Install an uncancellable instruction and wall-clock guard.

        The debug hook is a Lua closure, but it calls a Python callback as a captured
        upvalue. The callback owns the instruction counter and deadline and raises
        :class:`LuaBudgetAbort`, so module code cannot suppress the abort by
        reassigning Lua globals (``error``, the old deadline helper, ``pcall`` and so
        on). ``error``, ``select``, ``table.unpack``, ``pcall`` and ``xpcall`` are all
        captured as locals before any module runs; the wrappers re-raise the abort
        when Python reports it, so a caught hook error cannot keep the module alive.
        """
        globals_ = self._runtime.globals()
        globals_["__djanki_lua_hook"] = self._lua_hook
        globals_["__djanki_lua_aborted"] = self._lua_aborted
        try:
            self._runtime.execute(
                "local lua_hook = __djanki_lua_hook\n"
                "local lua_aborted = __djanki_lua_aborted\n"
                "local error_fn = error\n"
                "local select_fn = select\n"
                "local unpack_fn = table.unpack or unpack\n"
                "debug.sethook(function()\n"
                "  lua_hook()\n"
                f'end, "", {_LUA_HOOK_INTERVAL})\n'
                "local raw_pcall = pcall\n"
                "local raw_xpcall = xpcall\n"
                "local function pack(...) return {n = select_fn('#', ...), ...} end\n"
                "pcall = function(f, ...)\n"
                "  local result = pack(raw_pcall(f, ...))\n"
                "  if lua_aborted() then error_fn('module budget exceeded') end\n"
                "  return unpack_fn(result, 1, result.n)\n"
                "end\n"
                "xpcall = function(f, handler, ...)\n"
                "  local ok, err = raw_xpcall(f, handler, ...)\n"
                "  if lua_aborted() then error_fn('module budget exceeded') end\n"
                "  return ok, err\n"
                "end\n"
            )
        except (LuaError, AttributeError):  # pragma: no cover - build dependent
            logger.debug("Lua runtime does not support instruction hooks")
        finally:
            for name in ("__djanki_lua_hook", "__djanki_lua_aborted"):
                try:
                    del globals_[name]
                except (KeyError, AttributeError):  # pragma: no cover - build dependent
                    pass

    def _lua_hook(self) -> None:
        """Count instructions and abort past the wall-clock deadline or instruction cap.

        This runs inside lupa as a Python callback, so the counters live outside the
        Lua state and cannot be edited by module code.
        """
        if self._aborted:
            raise LuaBudgetAbort("module budget exceeded")
        self._instructions += _LUA_HOOK_INTERVAL
        if self._deadline is not None and time.monotonic() >= self._deadline:
            self._aborted = True
            raise LuaBudgetAbort("module CPU limit exceeded")
        if self._instructions > MAX_LUA_INSTRUCTIONS:
            self._aborted = True
            raise LuaBudgetAbort("module instruction limit exceeded")

    def _lua_aborted(self) -> bool:
        """Return whether the Python debug hook has aborted the current module run."""
        return self._aborted

    def _install_mw(self) -> None:
        """Expose the documented ``mw`` subset as real Lua tables."""
        runtime = self._runtime
        text_api = runtime.table_from(
            {
                "trim": lambda value: str(value).strip(),
                "lower": lambda value: str(value).lower(),
                "upper": lambda value: str(value).upper(),
                "len": lambda value: len(str(value)),
                "sub": _lua_text_sub,
                "ucfirst": lambda value: _ucfirst(str(value)),
                "lcfirst": lambda value: _lcfirst(str(value)),
                "split": lambda value, separator: runtime.table_from(
                    str(value).split(str(separator))
                ),
            }
        )
        ustring_api = runtime.table_from(
            {
                "len": lambda value: len(str(value)),
                "sub": _lua_text_sub,
                "lower": lambda value: str(value).lower(),
                "upper": lambda value: str(value).upper(),
            }
        )
        site_api: dict[str, Any] = {
            "siteName": self._site_name,
            "currentVersion": "Djanki",
        }
        if self._stats is not None:
            site_api["stats"] = runtime.table_from(
                {
                    "pages": int(self._stats.get("pages", 0)),
                    "articles": int(self._stats.get("articles", 0)),
                    "edits": int(self._stats.get("edits", 0)),
                    "files": int(self._stats.get("files", 0)),
                    "users": int(self._stats.get("users", 0)),
                }
            )
        mw = runtime.table_from(
            {
                "text": text_api,
                "ustring": ustring_api,
                "site": runtime.table_from(site_api),
                "log": lambda *values: logger.info("Lua: %s", " ".join(map(str, values))),
                "logObject": lambda value: logger.info("Lua: %r", value),
                "title": runtime.table_from({"new": self._title_new}),
            }
        )
        runtime.globals().mw = mw
        self._install_language(globals_=runtime.globals())

    def _install_language(self, *, globals_: Any) -> None:
        """Expose the documented ``mw.language`` subset.

        The table and language objects are built by a pure-Lua prelude; the language
        rules themselves live in Python helpers so they can share ``settings`` and
        Unicode behaviour with the rest of the server.
        """
        helpers = {
            "__djanki_content_language": _content_language_code,
            "__djanki_language_is_rtl": _language_is_rtl,
            "__djanki_language_dir": _language_dir,
            "__djanki_language_format_num": _language_format_num,
            "__djanki_language_plural": _language_plural,
            "__djanki_language_ucfirst": _language_ucfirst,
            "__djanki_language_lcfirst": _language_lcfirst,
        }
        for name, helper in helpers.items():
            globals_[name] = helper
        self._runtime.execute(_LANGUAGE_PRELUDE)

    def _title_new(self, text: Any, namespace: Any = None) -> Any:
        """Implement ``mw.title.new`` using the caller-supplied title resolver."""
        if self._title_api is None:
            return None
        try:
            namespace_id = int(namespace) if namespace is not None else None
        except (TypeError, ValueError):
            namespace_id = None
        info = self._title_api(str(text), namespace_id)
        if info is None:
            return None
        return self._runtime.table_from(info)

    def args_table(self, values: Mapping[str, str]) -> Any:
        """Return a Lua table for frame arguments with empty-string defaults.

        Positional arguments are reachable both as ``frame.args[1]`` (numeric key)
        and ``frame.args["1"]`` (string key), matching Scribunto usage.
        """
        data: dict[Any, str] = dict(values)
        for key, value in values.items():
            if key.isdigit():
                data[int(key)] = value
        return self._index_default(self._runtime.table_from(data))

    def call(
        self,
        *,
        module_name: str,
        source: str,
        function_name: str,
        frame: LuaFrame,
    ) -> str:
        """Load ``source`` as a module, call ``function_name(frame)`` and return text.

        Raises:
            LuaModuleError: If the module chunk is not a table, the function is
                missing or not callable, or Lua execution fails.
        """
        module = self._modules.get(module_name)
        if module is None:
            try:
                module = self._runtime.execute(source)
            except Exception as exc:  # noqa: BLE001 - Lua errors are opaque
                raise LuaModuleError(f"{module_name}: {exc}") from exc
            if module is None:
                raise LuaModuleError(f"{module_name} did not return a table")
            self._modules[module_name] = module
        try:
            function = module[function_name]
        except (KeyError, TypeError) as exc:
            raise LuaModuleError(f"{module_name} has no function {function_name!r}") from exc
        if function is None:
            raise LuaModuleError(f"{module_name} has no function {function_name!r}")
        try:
            result = function(frame)
        except Exception as exc:  # noqa: BLE001 - Lua errors are opaque
            raise LuaModuleError(f"{module_name}.{function_name}: {exc}") from exc
        if result is None:
            return ""
        if isinstance(result, bool):
            raise LuaModuleError(f"{module_name}.{function_name} returned a boolean")
        return str(result)


def _lua_text_sub(value: Any, start: Any, length: Any = None) -> str:
    """Implement ``mw.text.sub`` with Lua-style 1-based, possibly negative indexes."""
    text = str(value)
    try:
        first = int(start)
    except (TypeError, ValueError):
        return ""
    if first < 0:
        first = max(0, len(text) + first)
    else:
        first = max(0, first - 1)
    if length is None:
        return text[first:]
    try:
        count = int(length)
    except (TypeError, ValueError):
        return ""
    if count < 0:
        return text[first : len(text) + count]
    return text[first : first + count]


_LANGUAGE_PRELUDE = """
local contentLanguageCode = __djanki_content_language()

local language = {}

local function makeLanguage(code)
  local object = {code = code or contentLanguageCode}
  function object:getCode() return self.code end
  function object:isRTL() return __djanki_language_is_rtl(self.code) end
  function object:getDir() return __djanki_language_dir(self.code) end
  function object:formatNum(value, nocommafy)
    return __djanki_language_format_num(self.code, value, nocommafy)
  end
  function object:plural(number, ...)
    return __djanki_language_plural(self.code, number, ...)
  end
  function object:ucfirst(value) return __djanki_language_ucfirst(self.code, value) end
  function object:lcfirst(value) return __djanki_language_lcfirst(self.code, value) end
  return object
end

language.getContentLanguage = function() return makeLanguage(contentLanguageCode) end
language.new = function(code) return makeLanguage(code) end
language.getLanguage = function(code) return makeLanguage(code) end
language.isRTL = function(code)
  return __djanki_language_is_rtl(code or contentLanguageCode)
end
language.getDir = function(code)
  return __djanki_language_dir(code or contentLanguageCode)
end
language.formatNum = function(value, nocommafy)
  return __djanki_language_format_num(contentLanguageCode, value, nocommafy)
end
language.plural = function(number, ...)
  return __djanki_language_plural(contentLanguageCode, number, ...)
end
language.ucfirst = function(value)
  return __djanki_language_ucfirst(contentLanguageCode, value)
end
language.lcfirst = function(value)
  return __djanki_language_lcfirst(contentLanguageCode, value)
end

mw.language = language
"""
"""Pure-Lua table for ``mw.language``; Python helpers implement the rules."""


def _content_language_code() -> str:
    """Return ``settings.LANGUAGE_CODE`` or ``en`` outside a configured project."""
    try:
        code = getattr(settings, "LANGUAGE_CODE", "") or "en"
    except Exception:  # noqa: BLE001 - settings may be unconfigured in isolated tests
        code = "en"
    return str(code)


def _base_language_code(code: Any) -> str:
    """Return the primary subtag of a language code, lower-cased (``zh-hans`` → ``zh``)."""
    value = str(code or "").strip().lower().replace("_", "-")
    return value.split("-")[0]


def _language_is_rtl(code: Any) -> bool:
    """Return whether ``code`` is a right-to-left language."""
    return _base_language_code(code) in RTL_LANGUAGE_CODES


def _language_dir(code: Any) -> str:
    """Return ``rtl`` or ``ltr`` for ``code``."""
    return "rtl" if _language_is_rtl(code) else "ltr"


def _ucfirst(value: str) -> str:
    """Upper-case the first character without touching the rest."""
    return value[:1].upper() + value[1:]


def _lcfirst(value: str) -> str:
    """Lower-case the first character without touching the rest."""
    return value[:1].lower() + value[1:]


def _bounded_integer_text(value: int) -> str:
    """Return a bounded scientific representation for an oversized Python integer."""
    magnitude = abs(value)
    exponent = int(magnitude.bit_length() * 0.3010299956639812)
    shift = max(0, magnitude.bit_length() - 4)
    leading = magnitude >> shift
    return f"{'-' if value < 0 else ''}{leading}e{exponent}"


def _language_format_num(code: Any, value: Any, nocommafy: Any = False) -> str:
    """Group the integer part of a genuine Lua number with thousands separators.

    ``nocommafy`` suppresses grouping, matching Scribunto's ``formatNum``. The
    language code is accepted for API compatibility; all supported languages use
    Western digits and comma grouping.

    Only finite Lua numbers are converted. Strings, tables and other values are
    returned unchanged, because ``formatNum("1e500000")`` previously drove
    unbounded ``Decimal`` → ``int`` → ``str`` work (and multi-gigabyte output)
    inside a Python callback the debug hook cannot interrupt. Oversized numbers
    fall back to their plain string form instead of being expanded in full.
    """
    del code
    if isinstance(value, bool):
        value = int(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return str(value)
    elif isinstance(value, int):
        if value.bit_length() > MAX_FORMAT_NUM_BITS:
            return _bounded_integer_text(value)
    else:
        return str(value)
    try:
        number = Decimal(str(value)) if isinstance(value, float) else Decimal(value)
    except (InvalidOperation, ValueError):
        return str(value)
    if number != 0 and number.adjusted() > MAX_FORMAT_NUM_EXPONENT:
        return str(value)
    if nocommafy in (True, 1, "1", "true", "yes"):
        text = format(number, "f")
    elif number == number.to_integral_value():
        text = f"{int(number):,}"
    else:
        text = format(number, ",f")
    if len(text) > MAX_FORMAT_NUM_LENGTH:
        return str(value)
    return text


def _language_plural(code: Any, number: Any, *forms: Any) -> str:
    """Choose a plural form for English, Chinese and simple one-form languages.

    Forms are positional: ``plural(n, "one", "other")``. A single table argument is
    also accepted. Chinese, Japanese, Korean, Vietnamese, Thai, Indonesian, Malay
    and Turkish always use the first form; other languages use the first form when
    ``n == 1`` and the second otherwise.
    """
    if len(forms) == 1 and not isinstance(forms[0], (str, bytes)):
        forms = tuple(_string_list(forms[0]))
    choices = [str(form) for form in forms]
    if not choices:
        return ""
    try:
        count = float(number)
    except (TypeError, ValueError):
        count = 0.0
    if _base_language_code(code) in {"zh", "ja", "ko", "vi", "th", "id", "ms", "tr"}:
        return choices[0]
    if count == 1 or len(choices) == 1:
        return choices[0]
    return choices[1]


def _language_ucfirst(code: Any, value: Any) -> str:
    """Upper-case the first character of ``value``."""
    del code
    return _ucfirst(str(value))


def _language_lcfirst(code: Any, value: Any) -> str:
    """Lower-case the first character of ``value``."""
    del code
    return _lcfirst(str(value))
