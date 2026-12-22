"""The passes dispatcher: runs the passes a ``KIND_MAPPING`` row declares.

Before this module every declared pass was inert -- ``KIND_MAPPING`` named them
and nothing executed them. This is the thing that runs them, with nothing
format-specific in it.

THE CONTRACT IS A VOCABULARY, BOUND BY PARAMETER NAME
-----------------------------------------------------
A pass declares what it consumes by naming parameters out of
:class:`PassContext`'s fields (``pages``, ``text``, ``raw_bytes``, ``doc_id``).
Those four names ARE the contract. They are deliberately format-neutral: no
``export_text``, no ``xml_bytes``. A pass joins the vocabulary or it is refused.

NEEDS, AND THE FIFTH STATUS
---------------------------
A kind file may say a parameter of a pass receives the value of an EARLIER
pass (``needs: {parameter: id}``). The dispatcher binds it by name after the
vocabulary and the declared parameters. If the needed pass did not end
``ok`` (it was refused, unbuilt, a model pass this dispatcher does not run, or
itself skipped), the dependent pass is NOT called: there is no value to give
it and none is invented. It is recorded ``skipped`` with the cause, and the
run goes on. ``skipped`` is a document or build state, like ``refused``; a
need that names no earlier pass is a registration defect and raises.

DECLARED PARAMETERS
-------------------
A pass may have keyword parameters outside the vocabulary. A kind file sets
them with ``with`` (``doc_tools/utils/kind_files.py`` checks them at load), and
they are bound here after the vocabulary. A value is a literal. A parameter
whose name holds a reserved word (a coordinate space, a scale, a resolution, a
tolerance, the evidence crop) cannot be set by any kind: those stay mechanism
(ADR-0104 as amended 2026-12-20).

WHY CONTRACT ERRORS RAISE INSTEAD OF DEGRADING
----------------------------------------------
A contract error (a class, a non-callable, a required parameter outside the
vocabulary, ``*args``/``**kwargs``, an unresolvable or ambiguous name) is a
REGISTRATION defect, not a document problem. invincible-agent ADR-0021 halts on an unresolvable
kind rather than defaulting one; this is the same class of fault one layer in.
A mis-declared row that degrades quietly is how a kind runs zero passes while
every test stays green. A pass raising its OWN exception on a bad document
(``IdentityError``, ``DoorsParseError``) is the opposite case -- a document
problem -- and is recorded as ``"refused"``, the degrade-never-fail rule
``doc_tools/plugins/sustainment.py`` follows.

THE ONE RESOLVER
----------------
:func:`resolve_python_pass` is the only place a dotted name becomes a symbol.
``tests/test_passes_registry.py`` imports it rather than carrying a copy. Two
resolvers that agree today disagree later, and the failure is a pass that tests
as present and dispatches as missing.

The namespace segment does not name a module: ``identity`` is
``doc_tools/passes/identity.py`` but ``s1000d`` is
``doc_tools/parsers/s1000d_rdf.py``. So the candidate packages are SEARCHED and
the caller is told every hit, so it can require exactly one.
"""
from __future__ import annotations

import copy
import importlib
import inspect
from dataclasses import dataclass, fields
from typing import Mapping

from doc_tools.utils.content_kind import UNBUILT_PASSES, _lookup
from doc_tools.utils.pass_names import (  # noqa: F401
    PASS_PACKAGES, candidate_modules, reserved_word)


class PassContractError(RuntimeError):
    """A pass registration that cannot be dispatched. Never caught here."""


@dataclass(frozen=True)
class PassContext:
    """The format-neutral vocabulary a pass may consume, by parameter name."""

    pages: tuple[str, ...] = ()
    text: str = ""
    raw_bytes: bytes = b""
    doc_id: str = ""

    def bindings(self) -> Mapping[str, object]:
        """The vocabulary as a plain mapping; a new field needs no dispatcher edit."""
        return {f.name: getattr(self, f.name) for f in fields(self)}


@dataclass(frozen=True)
class PassResult:
    name: str          # the dotted name as declared
    status: str        # "ok" | "refused" | "unbuilt" | "baml" | "skipped"
    value: object = None
    error: str = ""
    #: What the kind calls this use of the pass (its ``id`` in the kind file).
    #: A caller finds its result by this, never by matching the pass's name.
    id: str = ""


# ---------------------------------------------------------------------------
# The one resolver
# ---------------------------------------------------------------------------

def resolve_python_pass(dotted: str) -> list[tuple[str, object]] | None:
    """Every ``(module, symbol)`` a Python pass name resolves to, or None.

    ALL hits are returned rather than the first, so a caller can require
    uniqueness. Import errors are deliberately NOT caught: every candidate here
    came from a glob, so the file exists, and a module that fails to import is a
    defect in code that DOES exist -- swallowing it would let a pass with a
    syntax error or a missing dependency pass for one that was never built.
    """
    namespace, _, symbol = dotted.rpartition(".")
    assert namespace and symbol, f"pass name {dotted!r} is not <namespace>.<symbol>"
    hits: list[tuple[str, object]] = []
    for modname in candidate_modules(namespace):
        module = importlib.import_module(modname)
        target = getattr(module, symbol, None)
        if target is not None:
            hits.append((modname, target))
    return hits or None


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------

def _bind(dotted: str, modname: str, fn, vocab: Mapping[str, object],
          params: Mapping[str, object] | None = None,
          inputs: Mapping[str, object] | None = None) -> dict:
    """Build the keyword arguments for ``fn``: the vocabulary, then the
    parameters the kind file set, then the values of the passes it needs.

    The kind-file loader has already checked ``params`` against the pass's
    source. It is checked again here against the imported function, because
    this is the only place the real signature is known, and a parameter that
    is silently dropped runs the pass with a default the kind did not ask for.
    """
    params = dict(params or {})
    inputs = dict(inputs or {})
    signature = inspect.signature(fn).parameters
    for pname in inputs:
        if pname in vocab:
            raise PassContractError(
                f"pass {dotted!r} (module {modname}): parameter {pname!r} comes "
                f"from the document, not from another pass")
        if pname in params:
            raise PassContractError(
                f"pass {dotted!r} (module {modname}): parameter {pname!r} is both "
                f"set and taken from another pass")
        if pname not in signature or signature[pname].kind in (
                inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.VAR_POSITIONAL,
                inspect.Parameter.VAR_KEYWORD):
            raise PassContractError(
                f"pass {dotted!r} (module {modname}) has no parameter {pname!r}")
    for pname in params:
        if pname in vocab:
            raise PassContractError(
                f"pass {dotted!r} (module {modname}): parameter {pname!r} comes "
                f"from the document and cannot be set")
        word = reserved_word(pname)
        if word is not None:
            raise PassContractError(
                f"pass {dotted!r} (module {modname}): parameter {pname!r} is "
                f"reserved ({word!r}); geometry, tolerances and the evidence "
                f"crop are not parameters")
        if pname not in signature or signature[pname].kind in (
                inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.VAR_POSITIONAL,
                inspect.Parameter.VAR_KEYWORD):
            raise PassContractError(
                f"pass {dotted!r} (module {modname}) has no parameter {pname!r}")
    kwargs: dict[str, object] = {}
    for pname, param in signature.items():
        if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            raise PassContractError(
                f"pass {dotted!r} (module {modname}) declares "
                f"{'*' if param.kind is param.VAR_POSITIONAL else '**'}{pname}; "
                f"a pass must declare what it consumes, and a catch-all makes a "
                f"typo'd vocabulary key look like an accepted one")
        if pname in vocab:
            kwargs[pname] = vocab[pname]
        elif pname in params:
            kwargs[pname] = params[pname]
        elif pname in inputs:
            kwargs[pname] = inputs[pname]
        elif param.default is param.empty:
            raise PassContractError(
                f"pass {dotted!r} (module {modname}) has required parameter "
                f"{pname!r} outside the vocabulary {sorted(vocab)}")
        # else: has a default and is not in the vocabulary -> leave it alone
    return kwargs


def run_pass(dotted: str, ctx: PassContext, *,
             params: Mapping[str, object] | None = None,
             inputs: Mapping[str, object] | None = None,
             id: str = "") -> PassResult:
    """Run one declared pass. Contract defects raise; document defects record.

    ``params`` are the parameters the kind file set for this use of the pass;
    ``inputs`` are the values of the earlier passes it needs, by parameter
    name; ``id`` is what the kind calls it, and defaults to the pass's name.
    """
    id = id or dotted
    # Not run: never resolved and never called. Parameters or inputs given to
    # a pass that is not run are a registration defect: they would be dropped
    # unseen.
    if dotted in UNBUILT_PASSES or "::" in dotted:
        if params or inputs:
            raise PassContractError(
                f"pass {dotted!r} is not run by this dispatcher, so the "
                f"parameters {sorted({**(params or {}), **(inputs or {})})} "
                f"set for it would be dropped")
        # BAML: this dispatcher calls no model
        return PassResult(name=dotted, id=id,
                          status="unbuilt" if dotted in UNBUILT_PASSES else "baml")

    if not (dotted.rpartition(".")[0] and dotted.rpartition(".")[2]):
        raise PassContractError(
            f"pass {dotted!r} is not <namespace>.<symbol>")
    hits = resolve_python_pass(dotted)
    if not hits:
        raise PassContractError(
            f"pass {dotted!r} resolves to nothing in "
            f"{[p for p, _ in PASS_PACKAGES]}")
    if len(hits) > 1:
        raise PassContractError(
            f"pass {dotted!r} resolves to {len(hits)} symbols "
            f"({[m for m, _ in hits]}); a name must identify one implementation")
    modname, fn = hits[0]
    if inspect.isclass(fn):
        raise PassContractError(
            f"pass {dotted!r} (module {modname}) is a class; constructing is "
            f"not processing -- it would build an empty object, parse nothing "
            f"and return successfully. Declare a function entry point")
    if not callable(fn):
        raise PassContractError(
            f"pass {dotted!r} (module {modname}) is not callable")

    kwargs = _bind(dotted, modname, fn, ctx.bindings(), params, inputs)
    try:
        value = fn(**kwargs)
    except PassContractError:
        raise
    except Exception as exc:  # the pass's own refusal: a document problem
        return PassResult(name=dotted, id=id, status="refused", error=str(exc))
    return PassResult(name=dotted, id=id, status="ok", value=value)


def run_passes_for_kind(kind: str, ctx: PassContext) -> tuple[PassResult, ...]:
    """Run every pass the kind's row declares, in declared order.

    The row documents its order as meaningful, so it is preserved. An unknown
    kind raises: no default is invented (invincible-agent ADR-0021).
    """
    entry = _lookup(kind)
    if entry is None:
        raise PassContractError(f"unknown content kind {kind!r}; no default is invented")
    done: dict[str, PassResult] = {}
    for step in entry.pass_steps():
        inputs: dict[str, object] = {}
        missing = ""
        for pname, source in step.needs:
            if source not in done:
                raise PassContractError(
                    f"pass {step.uses!r} of kind {kind!r} needs {source!r}, which "
                    f"is not the id of an earlier pass")
            if done[source].status != "ok":
                missing = missing or (
                    f"needs {source!r}, which was {done[source].status}")
            inputs[pname] = done[source].value
        if step.id in done:
            raise PassContractError(
                f"kind {kind!r} gives two passes the id {step.id!r}")
        if missing:
            # The needed value does not exist, so the pass is not called with
            # a stand-in. The run goes on: a later pass may need nothing.
            done[step.id] = PassResult(name=step.uses, id=step.id,
                                       status="skipped", error=missing)
        else:
            done[step.id] = run_pass(step.uses, ctx, params=copy.deepcopy(dict(step.params)),
                                     inputs=inputs, id=step.id)
    return tuple(done.values())
