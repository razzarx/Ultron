# Ported from Mark 58 by FatihMakes (CC BY-NC 4.0) and changed for Ultron; see NOTICE.md.
"""core/tasks/brain.py — one round of a tool-calling model.

The engine drives the loop; this answers one question: given the conversation
so far and the tools on offer, what does the model say or call next?

It walks the same Gemini ladder and cooldowns as core/gemini.py, without the
Live rung: that one passes no tools, so a turn landing on it would come back as
prose describing a call.

Turns are stored vendor-neutral, so a task that began on one model can continue on
another, and survives a restart:

    {"role": "user",  "text"}
    {"role": "model", "text", "calls": [{id, name, args, sig}]}
    {"role": "tool",  "results": [{id, name, result}]}

Gemini 3 attaches a thought signature to every function call and rejects the
next request without it, so signatures are kept with the history; a model that
rejects another model's signatures after a fallback is asked again without them.
"""
from __future__ import annotations

import base64
import time


class NoModel(RuntimeError):
    """Nothing answered. `transient` means waiting is likely to help: quota,
    an overloaded model, a dropped connection — as opposed to no key at all."""

    def __init__(self, message: str, transient: bool):
        super().__init__(message)
        self.transient = transient


_NETWORK_HINTS = ("connecterror", "connection", "timed out", "timeout", "getaddrinfo",
                  "temporarily", "network", "unreachable", "reset by peer")


def _is_network(msg: str) -> bool:
    low = msg.lower()
    return any(h in low for h in _NETWORK_HINTS)


def to_gemini(turns: list, signatures: bool = True) -> list:
    from google.genai import types

    out = []
    for t in turns:
        if t["role"] == "user":
            out.append(types.Content(role="user", parts=[types.Part(text=t.get("text") or "")]))
        elif t["role"] == "model":
            parts = [types.Part(text=t["text"])] if t.get("text") else []
            for c in t.get("calls") or []:
                kw = {"function_call": types.FunctionCall(name=c["name"], args=c.get("args") or {})}
                if signatures and c.get("sig"):
                    kw["thought_signature"] = base64.b64decode(c["sig"])
                parts.append(types.Part(**kw))
            if parts:
                out.append(types.Content(role="model", parts=parts))
        elif t["role"] == "tool":
            out.append(types.Content(role="user", parts=[
                types.Part.from_function_response(name=r["name"], response={"result": r["result"]})
                for r in t["results"]]))
    return out


def _ask_gemini(model: str, system: str, turns: list, decls) -> dict:
    from google.genai import types

    from core import gemini

    cfg = {"system_instruction": system,
           "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True)}
    if decls:
        cfg["tools"] = [{"function_declarations": decls}]
    client = gemini.client(timeout_ms=120_000)
    try:
        resp = client.models.generate_content(model=model, contents=to_gemini(turns),
                                              config=types.GenerateContentConfig(**cfg))
    except Exception as e:
        if "signature" not in str(e).lower():
            raise
        resp = client.models.generate_content(model=model, contents=to_gemini(turns, signatures=False),
                                              config=types.GenerateContentConfig(**cfg))
    cand = (resp.candidates or [None])[0]
    text, calls = [], []
    for part in (getattr(getattr(cand, "content", None), "parts", None) or []):
        if getattr(part, "thought", False):
            continue
        fc = getattr(part, "function_call", None)
        if fc is not None and fc.name:
            sig = getattr(part, "thought_signature", None)
            calls.append({"id": fc.id or f"call_{len(calls)}_{int(time.time() * 1000)}",
                          "name": fc.name, "args": dict(fc.args or {}),
                          "sig": base64.b64encode(sig).decode("ascii") if sig else ""})
        elif getattr(part, "text", None):
            text.append(part.text)
    if not text and not calls:
        raise RuntimeError(f"empty answer ({getattr(cand, 'finish_reason', 'no candidate')})")
    return {"text": "".join(text).strip(), "calls": calls}


def ask(system: str, turns: list, decls: list | None) -> dict:
    """One model turn: {"text": str, "calls": [...]}. Raises NoModel."""
    from core import gemini

    if not gemini.api_key():
        raise NoModel("background work needs a Gemini key, and none is configured", transient=False)
    ladder = [m for m in gemini._LADDERS[gemini.SMART] if m != gemini.LIVE]
    rungs = [m for m in ladder if not gemini._cooling(m)]
    if not rungs:
        raise NoModel("every model is resting after running out of quota", transient=True)

    errors, transient = [], False
    for model in rungs:
        try:
            return _ask_gemini(model, system, turns, decls)
        except Exception as e:
            msg = str(e)
            errors.append(f"{model}: {msg[:120]}")
            if gemini.is_quota_error(msg):
                gemini._cool(model)
                transient = True
            elif gemini.is_gone_error(msg):
                gemini._cool(model, gemini._GONE_SECONDS)
            elif gemini.is_unavailable_error(msg):
                gemini._cool(model, gemini._UNAVAILABLE_SECONDS)
                transient = True
            elif _is_network(msg):
                transient = True
            print(f"[Tasks] {model} failed: {msg[:160]}")
    raise NoModel("no model answered — " + "; ".join(errors[-3:]), transient=transient)
