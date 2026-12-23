"""Running a model pass: a pass named ``<file>.baml::<Function>``.

Until now the dispatcher never called one: ``run_pass`` answered ``baml`` and
the plugin made the model call itself. This module is the one calling
mechanism that lets the dispatcher make it, through the generated BAML client,
so a plugin can shrink to the part that is genuinely its own (ADR-0104, steps 3
to 5). It is opt-in: ``run_pass(..., model=...)`` and
``run_passes_for_kind(..., model=...)``. Without ``model`` nothing here runs
and the behaviour is exactly as before.

WHO SUPPLIES WHAT
-----------------
The caller supplies ``model``, a callable ``model(function_name) -> ModelCallSetup``.
It owns the prompt (loaded and passed as an argument such as
``system_instructions``) and the type builder (passed as a call option such as
``tb``). The dispatcher never loads a prompt and never builds a type builder:
prompt and schema layout stay mechanism (ADR-0173), not declaration. A kind
file says WHICH function runs and what feeds it, and nothing about either.

BINDING
-------
Each parameter of the generated function, other than ``baml_options``, is bound
from exactly one source: the setup's ``arguments``, a ``needs`` input (the value
of an earlier pass), or the document vocabulary (``text``, ``pages``,
``raw_bytes``, ``doc_id``, and ``elements`` for a kind that supplies it). A
parameter two sources offer, a required parameter none offers, and a supplied
name the function does not have are registration defects and raise
``PassContractError``, as for a rule pass.

OUTCOMES
--------
``ok`` with the parsed value. Any exception from the CALL (a model error, a
parse failure, a replay miss) is a document-level failure and is recorded
``refused``. ``error`` is ``reason_phrase(exc)``: a code and a sentence, never
the exception's text, which can carry a model's reply. The exception itself is
on ``PassResult.cause`` for an in-process caller that must re-raise it. An exception from
the ``model`` callable itself is NOT: a missing prompt is a configuration
failure, not a per-document one (see ``PromptUnavailableError`` in
``doc_tools/plugins/base.py``), so it propagates.

The client is looked up on ``doc_tools.baml_client.sync_client`` at call time,
so ``model_replay.replaying`` substitutes it. The signature is read from the
generated class, because a replay client's methods take ``*args, **kwargs``.
"""
from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from typing import Callable, Mapping

from doc_tools.passes.dispatch import PassContractError, PassResult
from doc_tools.utils.pass_failure import reason_phrase


@dataclass(frozen=True)
class ModelCallSetup:
    """What the caller supplies for one model call."""

    #: Arguments of the generated function the mechanism supplies, by name
    #: (for example the prompt text as ``system_instructions``).
    arguments: Mapping[str, object] = field(default_factory=dict)
    #: Passed as ``baml_options`` (for example ``{"tb": <type builder>}``).
    options: Mapping[str, object] = field(default_factory=dict)


#: The caller's runner: function name in, setup out.
ModelRunner = Callable[[str], ModelCallSetup]


def _function_parameters(function: str) -> Mapping[str, inspect.Parameter]:
    from doc_tools.baml_client import sync_client
    method = getattr(sync_client.BamlSyncClient, function, None)
    if method is None or not callable(method):
        raise PassContractError(
            f"the generated client has no function {function!r}")
    parameters = dict(inspect.signature(method).parameters)
    parameters.pop("self", None)
    return parameters


def call_model_pass(dotted: str, vocabulary: Mapping[str, object],
                    inputs: Mapping[str, object], setup: ModelCallSetup, *,
                    id: str = "") -> PassResult:
    """Call the generated function a model pass names, binding it by name."""
    from doc_tools.baml_client import sync_client
    id = id or dotted
    function = dotted.rpartition("::")[2]
    signature = _function_parameters(function)
    arguments, inputs = dict(setup.arguments), dict(inputs)

    for kind, names in (("the model setup", arguments), ("another pass", inputs)):
        for pname in names:
            if pname == "baml_options" or pname not in signature:
                raise PassContractError(
                    f"pass {dotted!r}: {pname!r} comes from {kind} but the "
                    f"function has no such parameter")
    kwargs: dict[str, object] = {}
    for pname, param in signature.items():
        if pname == "baml_options":
            continue
        sources = [label for label, found in (
            ("the model setup", pname in arguments),
            ("another pass", pname in inputs),
            ("the document", pname in vocabulary)) if found]
        if len(sources) > 1:
            raise PassContractError(
                f"pass {dotted!r}: parameter {pname!r} is offered by "
                f"{' and '.join(sources)}")
        if pname in arguments:
            kwargs[pname] = arguments[pname]
        elif pname in inputs:
            kwargs[pname] = inputs[pname]
        elif pname in vocabulary:
            kwargs[pname] = vocabulary[pname]
        elif param.default is param.empty:
            raise PassContractError(
                f"pass {dotted!r} has required parameter {pname!r} that no "
                f"source supplies")
    if setup.options:
        kwargs["baml_options"] = dict(setup.options)
    try:
        value = getattr(sync_client.b, function)(**kwargs)
    except Exception as exc:  # a document-level failure, as for a rule pass
        return PassResult(name=dotted, id=id, status="refused",
                          error=reason_phrase(exc), cause=exc)
    return PassResult(name=dotted, id=id, status="ok", value=value)
