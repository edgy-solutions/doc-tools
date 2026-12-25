"""Recorded-response replay: prove a refactor unchanged without calling a model.

WHY
---
Moving a plugin's model call into a declared pass must not change what the
plugin extracts. A model is not deterministic, so running old code and new
code against a live model compares two samples, not two programs. This module
removes the model from the comparison: the raw text each model call returned
is recorded once, and both the old code and the new code are then run against
that recording. A difference between the two legs is a difference in code.

WHAT IT DOES
------------
* ``call_key`` names a model call by its function and its arguments, so the
  same call finds the same recorded response whichever code makes it.
* ``Recording`` holds the raw response text (or the error) of each call, in
  the order made, and reads and writes one JSON file.
* ``ReplayClient`` stands where the generated model client stands. It never
  calls a model. It returns what the generated client's own offline parser
  makes of the recorded text, so the parsing under test is the real parsing.
* ``RecordingClient`` wraps the real client and records as it calls. It is
  the only thing here that reaches a model, and only when a caller builds one.
* ``replaying`` puts a ``ReplayClient`` in place of
  ``doc_tools.baml_client.sync_client.b`` for a block.
* ``compare_legs`` runs an old-code leg and a new-code leg against one
  recording and reports whether the output and the calls made are the same.

RULES THE HARNESS KEEPS
-----------------------
* A call with no recorded response is a MISS. A miss raises, and it is also
  remembered on the client, because the plugins catch every exception around
  a model call (compliance turns one into an invented rule). A leg that had a
  miss is never reported as a clean run.
* The old-code leg must use the recording exactly: no miss, nothing left
  over. If it does not, the recording does not describe the old code and the
  comparison proves nothing, so ``compare_legs`` refuses with
  ``RecordingMismatch``.
* A difference report names WHERE two outputs differ, never the values.
  Outputs are document text.
* A recording file made from real documents holds document text. It is
  corpus data: it is never committed and never put in a packet. The
  recordings under ``tests/`` are authored, synthetic text.

LIMITS
------
* The options of a call (client registry, abort controller, collector, tags)
  are not part of its key, and on replay only the type builder (``tb``) is
  passed on, because the offline parser needs it.
* One thing a caller reads back from its own collector is replayed: the output
  token count of the call (sustainment's truncation check). A recorded call
  may carry ``output_tokens``; inside ``replaying`` the model library's
  ``Collector`` is a ``ReplayCollector``, and a call that is handed one sets
  its ``last.usage.output_tokens`` to the recorded count, or to ``None`` when
  none was recorded. A call handed any other collector is refused: one built
  outside ``replaying`` would read no count. Nothing else a collector holds is
  replayed.
* Streaming, raw-request and ``with_options`` access is refused, not faked.
"""
from __future__ import annotations

import contextlib
import dataclasses
import enum
import hashlib
import inspect
import json
import re
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

FORMAT_VERSION = 1

#: Options handed on to the offline parser. Everything else is dropped.
PASSED_TO_PARSE = ("tb",)

#: Attributes of the generated client that are not model functions.
NOT_REPLAYABLE = ("stream", "request", "stream_request", "parse", "parse_stream",
                  "with_options")

_KEY = re.compile(r"[0-9a-f]{64}")
_DIGEST = re.compile(r"[0-9a-f]{12}")


class ReplayError(Exception):
    """The harness was used in a way it cannot honour."""


class ReplayMiss(ReplayError):
    """A model call was made that the recording has no response for."""


class RecordingFormatError(ReplayError):
    """A recording file is not in the format this module writes."""


class RecordingMismatch(ReplayError):
    """The old code does not make exactly the calls in the recording."""


class ReplayedModelError(Exception):
    """The recorded call failed; the same failure is raised on replay."""


# ---------------------------------------------------------------------------
# Naming a call
# ---------------------------------------------------------------------------

def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical(value: Any) -> Any:
    """``value`` as plain JSON data that is the same on every run.

    Refuses a type it does not know. Falling back to ``repr`` would put a
    memory address in the key, and every call would then be a miss.
    """
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (bytes, bytearray)):
        return {"$bytes": hashlib.sha256(bytes(value)).hexdigest()}
    if isinstance(value, enum.Enum):
        return canonical(value.value)
    if isinstance(value, dict):
        for key in value:
            if not isinstance(key, str):
                raise ReplayError(
                    f"a mapping key must be text to be part of a call key, got "
                    f"{type(key).__name__}")
        return {key: canonical(value[key]) for key in sorted(value)}
    if isinstance(value, (list, tuple)):
        return [canonical(item) for item in value]
    if callable(getattr(value, "is_url", None)) and callable(getattr(value, "as_base64", None)):
        # A model-library image. Named by its content, never held in the key.
        if value.is_url():
            return {"$image_url": _sha(str(value.as_url()))}
        data, media = value.as_base64()
        return {"$image": _sha(f"{media}\n{data}")}
    if callable(getattr(value, "model_dump", None)):
        return canonical(value.model_dump(mode="json"))
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return canonical(dataclasses.asdict(value))
    raise ReplayError(
        f"cannot make a stable call key from a {type(value).__name__}")


def _dump(data: Any) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def call_key(function: str, arguments: Dict[str, Any]) -> str:
    """The name of one model call: its function and its arguments, hashed."""
    return _sha(_dump({"function": function, "arguments": canonical(arguments)}))


def argument_digests(arguments: Dict[str, Any]) -> Dict[str, str]:
    """A short hash per argument, so a miss can say WHICH argument changed."""
    return {name: _sha(_dump(canonical(arguments[name])))[:12] for name in sorted(arguments)}


# ---------------------------------------------------------------------------
# The recording
# ---------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class RecordedCall:
    key: str
    function: str
    arguments: Tuple[Tuple[str, str], ...]   # (name, short hash), never a value
    response: Optional[str] = None
    error: Optional[str] = None
    #: The call's output token count, when one was recorded. Written only when
    #: present, so a recording without it is byte-unchanged.
    output_tokens: Optional[int] = None

    def as_json(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"key": self.key, "function": self.function,
                               "arguments": dict(self.arguments)}
        if self.error is not None:
            out["error"] = self.error
        else:
            out["response"] = self.response
        if self.output_tokens is not None:
            out["output_tokens"] = self.output_tokens
        return out


def _valid_tokens(value: Any) -> bool:
    return type(value) is int and value >= 0


def _recorded_call(entry: Any, where: str) -> RecordedCall:
    if not isinstance(entry, dict):
        raise RecordingFormatError(f"{where}: a call must be a mapping")
    unknown = sorted(set(entry) - {"key", "function", "arguments", "response", "error",
                                   "output_tokens"})
    if unknown:
        raise RecordingFormatError(f"{where}: unknown field {unknown[0]!r}")
    key = entry.get("key")
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise RecordingFormatError(f"{where}: 'key' must be 64 lowercase hex characters")
    function = entry.get("function")
    if not isinstance(function, str) or not function:
        raise RecordingFormatError(f"{where}: 'function' must be a non-empty text")
    arguments = entry.get("arguments")
    if not isinstance(arguments, dict) or not all(
            isinstance(name, str) and isinstance(digest, str) and _DIGEST.fullmatch(digest)
            for name, digest in arguments.items()):
        raise RecordingFormatError(
            f"{where}: 'arguments' must map each argument name to a 12-character hash")
    has_response, has_error = "response" in entry, "error" in entry
    if has_response == has_error:
        raise RecordingFormatError(
            f"{where}: a call carries exactly one of 'response' and 'error'")
    field = "response" if has_response else "error"
    if not isinstance(entry[field], str):
        raise RecordingFormatError(f"{where}: {field!r} must be text")
    if "output_tokens" in entry:
        if has_error:
            raise RecordingFormatError(
                f"{where}: 'output_tokens' belongs to a call that answered, not to an error")
        if not _valid_tokens(entry["output_tokens"]):
            raise RecordingFormatError(
                f"{where}: 'output_tokens' must be a whole number, zero or more")
    return RecordedCall(key=key, function=function,
                        arguments=tuple(sorted(arguments.items())),
                        response=entry.get("response"), error=entry.get("error"),
                        output_tokens=entry.get("output_tokens"))


class Recording:
    """The model calls of one run, in the order they were made."""

    def __init__(self, calls: Optional[List[RecordedCall]] = None):
        self.calls: List[RecordedCall] = list(calls or [])

    def add(self, function: str, arguments: Dict[str, Any], *,
            response: Optional[str] = None, error: Optional[str] = None,
            output_tokens: Optional[int] = None) -> RecordedCall:
        if (response is None) == (error is None):
            raise ReplayError("a recorded call carries exactly one of a response and an error")
        if output_tokens is not None and (error is not None or not _valid_tokens(output_tokens)):
            raise ReplayError(
                "output_tokens is a whole number, zero or more, of a call that answered")
        call = RecordedCall(key=call_key(function, arguments), function=function,
                            arguments=tuple(argument_digests(arguments).items()),
                            response=response, error=error, output_tokens=output_tokens)
        self.calls.append(call)
        return call

    def to_json(self) -> Dict[str, Any]:
        return {"version": FORMAT_VERSION, "calls": [call.as_json() for call in self.calls]}

    @classmethod
    def from_json(cls, data: Any, where: str = "recording") -> "Recording":
        if not isinstance(data, dict):
            raise RecordingFormatError(f"{where}: must be a mapping")
        unknown = sorted(set(data) - {"version", "calls"})
        if unknown:
            raise RecordingFormatError(f"{where}: unknown field {unknown[0]!r}")
        if data.get("version") != FORMAT_VERSION or isinstance(data.get("version"), bool):
            raise RecordingFormatError(
                f"{where}: version must be {FORMAT_VERSION}, got {data.get('version')!r}")
        calls = data.get("calls")
        if not isinstance(calls, list):
            raise RecordingFormatError(f"{where}: 'calls' must be a list")
        return cls([_recorded_call(entry, f"{where}: call {index + 1}")
                    for index, entry in enumerate(calls)])

    def save(self, path: Path) -> None:
        Path(path).write_bytes(
            (json.dumps(self.to_json(), indent=2, sort_keys=True, ensure_ascii=True) + "\n")
            .encode("utf-8"))

    @classmethod
    def load(cls, path: Path) -> "Recording":
        try:
            data = json.loads(Path(path).read_bytes().decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise RecordingFormatError(f"{path}: not readable as JSON: {exc}") from None
        return cls.from_json(data, str(path))


# ---------------------------------------------------------------------------
# The clients
# ---------------------------------------------------------------------------

def _real_client() -> Any:
    from doc_tools.baml_client import sync_client
    return sync_client.b


def _model_function(real: Any, name: str) -> Callable[..., Any]:
    if name.startswith("__") and name.endswith("__"):
        # ``hasattr(client, "__wrapped__")`` and the like must answer False,
        # not raise: introspection asks for these, a plugin never does.
        raise AttributeError(name)
    if name.startswith("_") or name in NOT_REPLAYABLE:
        raise ReplayError(
            f"{name!r} is not a model function this harness can stand in for")
    function = getattr(real, name, None)
    if not callable(function):
        raise AttributeError(f"the model client has no function {name!r}")
    return function


def _split_call(function: Callable[..., Any], name: str, args: tuple,
                kwargs: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """(arguments, options) of a call, with positional arguments given their names."""
    try:
        bound = inspect.signature(function).bind(*args, **kwargs)
    except TypeError as exc:
        raise TypeError(f"{name}: {exc}") from None
    arguments = dict(bound.arguments)
    options = arguments.pop("baml_options", None) or {}
    if not isinstance(options, dict):
        raise ReplayError(f"{name}: baml_options must be a mapping")
    return arguments, dict(options)


@dataclasses.dataclass(frozen=True)
class _ReplayUsage:
    output_tokens: Optional[int]


@dataclasses.dataclass(frozen=True)
class _ReplayLog:
    usage: _ReplayUsage


class ReplayCollector:
    """Stands where the model library's ``Collector`` stands, inside ``replaying``.

    It holds one thing: ``last.usage.output_tokens`` of the last call it was
    handed to, as recorded. ``last`` is ``None`` until a call answers.
    """

    def __init__(self, name: Optional[str] = None, *args: Any, **kwargs: Any):
        self.name = name
        self.last: Optional[_ReplayLog] = None


def _collectors(options: Dict[str, Any]) -> List[Any]:
    given = options.get("collector")
    if given is None:
        return []
    return list(given) if isinstance(given, (list, tuple)) else [given]


class ReplayClient:
    """Stands in for the model client and answers from a recording only."""

    def __init__(self, recording: Recording, *, real: Any = None):
        self._real = real if real is not None else _real_client()
        self._by_key: Dict[str, List[RecordedCall]] = {}
        for call in recording.calls:
            self._by_key.setdefault(call.key, []).append(call)
        self._served: Dict[str, int] = {}
        self._recording = recording
        #: (function, key) of every call made, in order, hit or miss.
        self.calls: List[Tuple[str, str]] = []
        #: The message of every miss. A caller may have swallowed the exception.
        self.misses: List[str] = []

    def __getattr__(self, name: str) -> Callable[..., Any]:
        function = _model_function(self._real, name)

        def replayed(*args: Any, **kwargs: Any) -> Any:
            arguments, options = _split_call(function, name, args, kwargs)
            key = call_key(name, arguments)
            self.calls.append((name, key))
            foreign = [c for c in _collectors(options) if not isinstance(c, ReplayCollector)]
            if foreign:
                # Refused, not skipped: a collector built outside ``replaying`` would
                # read no token count, and a caller's truncation check would read
                # "not truncated". Nothing is served, so a caller that swallows this
                # still leaves the recorded call unused.
                message = (f"{name} was handed a collector that is not a ReplayCollector "
                           f"({type(foreign[0]).__name__}); it was built outside "
                           f"replaying(), so its token count cannot be replayed")
                self.misses.append(message)
                raise ReplayError(message)
            recorded = self._by_key.get(key, [])
            served = self._served.get(key, 0)
            if served >= len(recorded):
                message = self._miss(name, arguments, len(recorded))
                self.misses.append(message)
                raise ReplayMiss(message)
            self._served[key] = served + 1
            call = recorded[served]
            if call.error is not None:
                raise ReplayedModelError(call.error)
            for collector in _collectors(options):
                collector.last = _ReplayLog(_ReplayUsage(call.output_tokens))
            passed = {option: options[option] for option in PASSED_TO_PARSE if option in options}
            return getattr(self._real.parse, name)(call.response, baml_options=passed)

        return replayed

    def _miss(self, name: str, arguments: Dict[str, Any], recorded: int) -> str:
        if recorded:
            return (f"{name} was called more often than it was recorded with these "
                    f"arguments ({recorded} recorded)")
        same_function = [call for call in self._recording.calls if call.function == name]
        if not same_function:
            return f"{name} was called but the recording holds no call of {name}"
        mine = argument_digests(arguments)
        closest = min(
            (sorted(n for n in set(mine) | set(dict(call.arguments))
                    if mine.get(n) != dict(call.arguments).get(n))
             for call in same_function), key=len)
        return (f"{name} was called with arguments the recording does not hold; "
                f"against the nearest recorded call these differ: {', '.join(closest)}")

    def unused(self) -> List[RecordedCall]:
        """Recorded calls that were never asked for."""
        left: List[RecordedCall] = []
        for key, recorded in self._by_key.items():
            left.extend(recorded[self._served.get(key, 0):])
        return left


def _default_collector() -> Any:
    from baml_py import Collector
    return Collector(name="model_replay")


class RecordingClient:
    """Wraps the real model client and records every call it passes on.

    This calls a model. Nothing in this module builds one; a caller does, and
    only where a model call has been allowed.
    """

    def __init__(self, real: Any, recording: Recording, *,
                 collector_factory: Callable[[], Any] = _default_collector):
        self._real = real
        self._recording = recording
        self._collector_factory = collector_factory

    def __getattr__(self, name: str) -> Callable[..., Any]:
        function = _model_function(self._real, name)

        def recorded(*args: Any, **kwargs: Any) -> Any:
            arguments, options = _split_call(function, name, args, kwargs)
            mine = self._collector_factory()
            theirs = options.get("collector")
            if theirs is None:
                options["collector"] = mine
            elif isinstance(theirs, list):
                options["collector"] = [*theirs, mine]
            else:
                options["collector"] = [theirs, mine]
            try:
                result = function(**arguments, baml_options=options)
            except Exception as exc:
                self._recording.add(name, arguments, error=f"{type(exc).__name__}: {exc}")
                raise
            last = getattr(mine, "last", None)
            raw = getattr(last, "raw_llm_response", None)
            if not isinstance(raw, str):
                raise ReplayError(
                    f"{name} returned but its raw response text was not captured, so "
                    f"the call cannot be recorded")
            tokens = getattr(getattr(last, "usage", None), "output_tokens", None)
            self._recording.add(name, arguments, response=raw,
                                output_tokens=tokens if _valid_tokens(tokens) else None)
            return result

        return recorded


@contextlib.contextmanager
def replaying(recording: Recording, *, real: Any = None) -> Iterator[ReplayClient]:
    """Put a ``ReplayClient`` where the plugins find the model client.

    For the same block the model library's ``Collector`` is a
    ``ReplayCollector``, so a caller that builds its own collector (``from
    baml_py import Collector`` at call time) is handed one the replay can fill.
    """
    import baml_py
    from doc_tools.baml_client import sync_client
    original, original_collector = sync_client.b, baml_py.Collector
    client = ReplayClient(recording, real=real if real is not None else original)
    sync_client.b = client
    baml_py.Collector = ReplayCollector
    try:
        yield client
    finally:
        sync_client.b = original
        baml_py.Collector = original_collector


# ---------------------------------------------------------------------------
# Two legs, one recording
# ---------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class Leg:
    output: Any                              # canonical JSON data
    calls: Tuple[Tuple[str, str], ...]
    misses: Tuple[str, ...]
    unused: Tuple[RecordedCall, ...]


def run_leg(recording: Recording, leg: Callable[[], Any], *, real: Any = None) -> Leg:
    """Run ``leg`` against ``recording`` and keep what it returned and asked for."""
    with replaying(recording, real=real) as client:
        output = leg()
    return Leg(output=canonical(output), calls=tuple(client.calls),
               misses=tuple(client.misses), unused=tuple(client.unused()))


def differing_paths(old: Any, new: Any, path: str = "$") -> List[str]:
    """Where two canonical outputs differ. Paths only, never a value."""
    if isinstance(old, dict) and isinstance(new, dict):
        out: List[str] = []
        for key in sorted(set(old) | set(new)):
            if key not in old:
                out.append(f"{path}.{key} (only in new)")
            elif key not in new:
                out.append(f"{path}.{key} (only in old)")
            else:
                out.extend(differing_paths(old[key], new[key], f"{path}.{key}"))
        return out
    if isinstance(old, list) and isinstance(new, list):
        out = []
        if len(old) != len(new):
            out.append(f"{path} (length {len(old)} in old, {len(new)} in new)")
        for index, (a, b) in enumerate(zip(old, new)):
            out.extend(differing_paths(a, b, f"{path}[{index}]"))
        return out
    if type(old) is not type(new) or old != new:
        return [path]
    return []


@dataclasses.dataclass(frozen=True)
class Comparison:
    old: Leg
    new: Leg

    @property
    def same_output(self) -> bool:
        # NOT ``==``: Python calls 1, 1.0 and True equal, and a count that
        # became a ratio is a change. One rule decides both this and the paths
        # ``differences()`` lists, so the two cannot disagree.
        return not differing_paths(self.old.output, self.new.output)

    @property
    def same_calls(self) -> bool:
        return self.old.calls == self.new.calls

    @property
    def unchanged(self) -> bool:
        # A miss needs no clause of its own: the old leg used the recording
        # exactly, so a new leg with a miss cannot have made the same calls.
        return self.same_output and self.same_calls

    def differences(self) -> List[str]:
        """What changed, in words that carry no document text."""
        out = [f"new code: {miss}" for miss in self.new.misses]
        if not self.same_calls:
            out.append(f"calls made: {len(self.old.calls)} by old code, "
                       f"{len(self.new.calls)} by new code, or in a different order")
        for call in self.new.unused:
            out.append(f"new code never made a recorded call of {call.function}")
        out.extend(f"output differs at {path}"
                   for path in differing_paths(self.old.output, self.new.output))
        return out


def compare_legs(recording: Recording, old: Callable[[], Any], new: Callable[[], Any],
                 *, real: Any = None) -> Comparison:
    """Run old code and new code against one recording.

    Refuses with ``RecordingMismatch`` when the OLD code does not use the
    recording exactly, because then the recording is not a record of the old
    code and a clean comparison would mean nothing.
    """
    old_leg = run_leg(recording, old, real=real)
    if old_leg.misses:
        raise RecordingMismatch(
            f"the old code made {len(old_leg.misses)} call(s) the recording does not "
            f"hold; first: {old_leg.misses[0]}")
    if old_leg.unused:
        raise RecordingMismatch(
            f"the recording holds {len(old_leg.unused)} call(s) the old code never "
            f"made; first: {old_leg.unused[0].function}")
    return Comparison(old=old_leg, new=run_leg(recording, new, real=real))
