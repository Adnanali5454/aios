"""Local Ollama calls only (qwen3.6:35b-a3b-32k). JSON mode, thinking off, deterministic."""
from __future__ import annotations
import json, re, urllib.request
from . import config


def _chat(system: str, user: str, schema, num_ctx: int, temperature: float, json_mode: bool) -> str:
    l = config.cfg()["llm"]
    body = {"model": l["model"], "stream": False, "think": False,
            "options": {"temperature": temperature, "num_ctx": num_ctx},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    if json_mode:
        body["format"] = schema or "json"
    req = urllib.request.Request(l["ollama"] + "/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=l["timeout_s"]) as r:
        return json.loads(r.read().decode())["message"]["content"].strip()


def json_values(txt: str) -> list:
    """Every top-level JSON value in a model reply. strict=False: the model sometimes puts raw newlines inside
    strings; several values: it sometimes writes the items one after another instead of the wrapper it was asked for."""
    txt = re.sub(r"^```(?:json)?|```$", "", txt, flags=re.M).strip()
    dec, out, i = json.JSONDecoder(strict=False), [], 0
    while i < len(txt):
        while i < len(txt) and txt[i] in " \t\r\n,":
            i += 1
        if i >= len(txt):
            break
        try:
            v, i = dec.raw_decode(txt, i)
        except ValueError:
            break
        out.append(v)
    if not out:
        raise ValueError("no JSON in model reply")
    return out


def _fit(vals: list, schema) -> dict:
    """Return the object the schema asked for. When the reply is bare items (or a bare list) and the schema is a
    wrapper with one array property ({"items": [...]}), put them back into that wrapper instead of losing all but one."""
    first = vals[0]
    props = (schema or {}).get("properties") or {} if isinstance(schema, dict) else {}
    arrays = [k for k, v in props.items() if isinstance(v, dict) and v.get("type") == "array"]
    if len(arrays) == 1:
        key = arrays[0]
        if isinstance(first, list):
            return {key: first}
        if isinstance(first, dict) and not set(first) & set(props):
            items = []
            for v in vals:
                items += v if isinstance(v, list) else [v]
            return {key: items}
    return first if isinstance(first, dict) else {"value": first}


def chat_json(system: str, user: str, schema: dict | None = None, num_ctx: int = 32768) -> dict:
    return _fit(json_values(_chat(system, user, schema, num_ctx, 0.1, True)), schema)


def chat_json_all(system: str, user: str, schema: dict | None = None, num_ctx: int = 32768) -> list:
    """Every top-level JSON value in the reply, unfitted (for callers that handle several shapes themselves)."""
    return json_values(_chat(system, user, schema, num_ctx, 0.1, True))


def chat_text(system: str, user: str, num_ctx: int = 32768) -> str:
    return _chat(system, user, None, num_ctx, 0.3, False)


def loaded_models() -> list[str]:
    try:
        with urllib.request.urlopen(config.cfg()["llm"]["ollama"] + "/api/ps", timeout=5) as r:
            return [m["name"] for m in json.loads(r.read().decode()).get("models", [])]
    except Exception:
        return []
