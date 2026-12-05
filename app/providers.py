"""
Model providers: Ollama (local), Claude (Anthropic API / CLI subscription),
Gemini (Google API / CLI subscription), and ChatGPT (OpenAI API / Codex subscription).

The app keeps every conversation in one neutral format and each provider translates it:

    {"role": "user", "content": str, "images": [base64-jpeg, ...]}
    {"role": "assistant", "content": str, "tool_calls": [{"id", "name", "args"}],
     "raw": {"provider": "anthropic", "content": [...]}}   # exact blocks, replayed unchanged
    {"role": "tool", "tool_call_id": str, "name": str, "content": str, "is_error": bool}

stream() yields neutral events:
    ("thinking", text) ("text", text) ("tool_call", {...}) ("done", {...})
"""
import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

OLLAMA_URL = "http://127.0.0.1:11434"
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"

# Models that support Anthropic's server-side refusal fallback ("default" routing).
CLAUDE_FALLBACK_MODELS = {"claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}
CLAUDE_DEFAULT = "claude-opus-5-5"
GEMINI_DEFAULT = "gemini-2.5-pro"


class ProviderError(Exception):
    pass


class Cancelled(Exception):
    pass


def split_model(model_ref):
    """'anthropic:claude-opus-5-5' -> ('anthropic', 'claude-opus-5-5'); bare names are Ollama models."""
    if ":" in model_ref and model_ref.split(":", 1)[0] in ("ollama", "anthropic", "gemini", "openai", "e213"):
        return tuple(model_ref.split(":", 1))
    return "ollama", model_ref


def _new_id():
    return "call_" + uuid.uuid4().hex[:16]


def _abort_http_response(resp):
    try:
        resp.fp.raw._sock.shutdown(socket.SHUT_RDWR)
    except Exception:
        pass
    try:
        resp.close()
    except Exception:
        pass


def _norm_ollama_name(name):
    s = str(name or "").strip()
    if s and ":" not in s:
        return s + ":latest"
    return s


# ====================================================================== Ollama
class Ollama:
    name = "ollama"

    def __init__(self):
        self._caps = {}

    def _json(self, path, body=None, timeout=30):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(OLLAMA_URL + path, data=data, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    def capabilities(self, model):
        if model not in self._caps:
            try:
                self._caps[model] = self._json("/api/show", {"model": model}).get("capabilities", [])
            except Exception:
                return []
        return self._caps[model]

    def models(self):
        tags = self._json("/api/tags").get("models", [])
        return [{"id": m["name"], "size": m.get("size", 0), "caps": self.capabilities(m["name"])} for m in tags]

    def running_models(self, timeout=3):
        try:
            items = self._json("/api/ps", timeout=timeout).get("models") or []
            return [m.get("name") or m.get("model") or "" for m in items if (m.get("name") or m.get("model"))]
        except Exception:
            return []

    def is_loaded(self, model, timeout=3):
        target = _norm_ollama_name(model)
        if not target:
            return False
        return any(_norm_ollama_name(m) == target for m in self.running_models(timeout=timeout))

    def preload(self, model, num_ctx=16384, cancel=None, on_abort=None):
        """Load a local Ollama model into memory with the configured num_ctx."""
        payload = {
            "model": model,
            "messages": [],
            "stream": False,
            "options": {"num_ctx": int(num_ctx)},
        }
        req = urllib.request.Request(
            OLLAMA_URL + "/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        try:
            resp = urllib.request.urlopen(req, timeout=600)
        except urllib.error.HTTPError as e:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            raise ProviderError(f"Ollama load error {e.code}: {e.read().decode('utf-8', 'replace')}")
        except urllib.error.URLError as e:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            raise ProviderError(f"Ollama is not running ({e.reason}). Start the Ollama app.")

        if on_abort:
            on_abort(lambda: _abort_http_response(resp))
        try:
            if cancel is not None and cancel.is_set():
                _abort_http_response(resp)
                raise Cancelled()
            raw = resp.read().decode("utf-8", "replace")
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            data = json.loads(raw) if raw.strip() else {}
            if isinstance(data, dict) and data.get("error"):
                raise ProviderError(str(data["error"]))
            return data
        except (OSError, ValueError) as e:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            raise ProviderError(f"Model load failed: {e}")
        finally:
            if on_abort:
                on_abort(None)
            try:
                resp.close()
            except Exception:
                pass

    def unload_all(self):
        try:
            for m in self._json("/api/ps", timeout=5).get("models", []):
                self._json("/api/generate", {"model": m["name"], "keep_alive": 0}, timeout=10)
        except Exception:
            pass

    def _convert(self, system, messages):
        out = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "user":
                msg = {"role": "user", "content": m.get("content", "")}
                if m.get("images"):
                    msg["images"] = m["images"]
                out.append(msg)
            elif m["role"] == "assistant":
                msg = {"role": "assistant", "content": m.get("content", "")}
                if m.get("tool_calls"):
                    msg["tool_calls"] = [{"function": {"name": c["name"], "arguments": c["args"]}} for c in m["tool_calls"]]
                out.append(msg)
            elif m["role"] == "tool":
                out.append({"role": "tool", "tool_name": m["name"], "content": m["content"]})
        return out

    def stream(self, model, system, messages, tools, opts, cancel, on_abort):
        caps = self.capabilities(model)
        payload = {
            "model": model,
            "messages": self._convert(system, messages),
            "stream": True,
            "options": {"num_ctx": int(opts.get("num_ctx", 16384))},
        }
        if tools and "tools" in caps:
            payload["tools"] = [{"type": "function", "function": t} for t in tools]
        if "thinking" in caps:
            payload["think"] = bool(opts.get("think", True))
        if opts.get("keep_alive") is not None:
            payload["keep_alive"] = opts["keep_alive"]
        req = urllib.request.Request(OLLAMA_URL + "/api/chat", data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            resp = urllib.request.urlopen(req, timeout=900)
        except urllib.error.HTTPError as e:
            raise ProviderError(f"Ollama error {e.code}: {e.read().decode('utf-8', 'replace')}")
        except urllib.error.URLError as e:
            raise ProviderError(f"Ollama is not running ({e.reason}). Start the Ollama app.")

        def abort():
            try:
                import socket
                resp.fp.raw._sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                resp.close()
            except Exception:
                pass

        on_abort(abort)
        stats = {}
        try:
            for line in resp:
                if cancel.is_set():
                    break
                line = line.strip()
                if not line:
                    continue
                ch = json.loads(line)
                if ch.get("error"):
                    raise ProviderError(ch["error"])
                m = ch.get("message", {})
                if m.get("thinking"):
                    yield "thinking", m["thinking"]
                if m.get("content"):
                    yield "text", m["content"]
                for c in m.get("tool_calls") or []:
                    fn = c.get("function", {})
                    args = fn.get("arguments") or {}
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except ValueError:
                            args = {"_invalid_json": args}
                    yield "tool_call", {"id": _new_id(), "name": fn.get("name", ""), "args": args}
                if ch.get("done") and ch.get("eval_duration"):
                    stats = {"tokens": ch.get("eval_count", 0), "prompt_tokens": ch.get("prompt_eval_count", 0),
                             "tps": round(ch.get("eval_count", 0) / (ch["eval_duration"] / 1e9), 1)}
        except (OSError, ValueError):
            if not cancel.is_set():
                raise
        finally:
            on_abort(None)
            try:
                resp.close()
            except Exception:
                pass
        if cancel.is_set():
            raise Cancelled()
        yield "done", stats


# ====================================================================== Claude
class Claude:
    """Claude through the official Anthropic SDK (API key from the Claude Console)."""

    name = "anthropic"

    def __init__(self, key_getter):
        self._key = key_getter

    def _client(self):
        try:
            import anthropic
        except ImportError:
            raise ProviderError("The 'anthropic' package is missing. Run: pip install -r requirements.txt")
        key = self._key()
        if not key:
            raise ProviderError("Claude is not connected. Open Accounts and add your Claude API key.")
        return anthropic.Anthropic(api_key=key)

    def models(self):
        ids = [m.id for m in self._client().models.list()]
        ids.sort(key=lambda i: (i != CLAUDE_DEFAULT, i))
        return [{"id": i, "caps": ["tools", "vision", "thinking"]} for i in ids]

    def _convert(self, messages):
        out = []
        for m in messages:
            if m["role"] == "user":
                blocks = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b}}
                          for b in m.get("images") or []]
                blocks.append({"type": "text", "text": m.get("content") or "(see the attached images)"})
                out.append({"role": "user", "content": blocks})
            elif m["role"] == "assistant":
                raw = m.get("raw") or {}
                if raw.get("provider") == "anthropic" and raw.get("content"):
                    blocks = raw["content"]  # replay unchanged (keeps thinking signatures valid)
                else:
                    blocks = []
                    if m.get("content"):
                        blocks.append({"type": "text", "text": m["content"]})
                    for c in m.get("tool_calls") or []:
                        blocks.append({"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["args"]})
                    if not blocks:
                        blocks = [{"type": "text", "text": "(no reply)"}]
                out.append({"role": "assistant", "content": blocks})
            elif m["role"] == "tool":
                res = {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]}
                if m.get("is_error"):
                    res["is_error"] = True
                prev = out[-1] if out else None
                if prev and prev["role"] == "user" and all(b.get("type") == "tool_result" for b in prev["content"]):
                    prev["content"].append(res)  # all results of one turn go in one user message
                else:
                    out.append({"role": "user", "content": [res]})
        return out

    def stream(self, model, system, messages, tools, opts, cancel, on_abort):
        import anthropic

        client = self._client()
        kwargs = {
            "model": model,
            "max_tokens": 64000,
            "system": system,
            "messages": self._convert(messages),
            "thinking": {"type": "adaptive", "display": "summarized"},
            "output_config": {"effort": "high" if opts.get("think", True) else "low"},
        }
        if tools:
            kwargs["tools"] = [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"],
                                "eager_input_streaming": True} for t in tools]
        use_fallback = model in CLAUDE_FALLBACK_MODELS
        start = time.time()
        for attempt in range(3):
            try:
                if use_fallback:
                    ctx = client.beta.messages.stream(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
                else:
                    ctx = client.messages.stream(**kwargs)
                with ctx as stream:
                    on_abort(stream.close)
                    for ev in stream:
                        if cancel.is_set():
                            break
                        if ev.type == "content_block_delta":
                            d = ev.delta
                            if d.type == "thinking_delta" and d.thinking:
                                yield "thinking", d.thinking
                            elif d.type == "text_delta" and d.text:
                                yield "text", d.text
                    if cancel.is_set():
                        raise Cancelled()
                    final = stream.get_final_message()
                break
            except Cancelled:
                raise
            except ValueError:
                # Tool input JSON the SDK could not parse at all: re-issue the turn (bounded).
                if cancel.is_set():
                    raise Cancelled()
                if attempt == 2:
                    raise ProviderError("Claude sent unreadable tool input three times in a row.")
                continue
            except anthropic.BadRequestError as e:
                msg = str(getattr(e, "message", e))
                # Older Claude models don't accept adaptive thinking / effort / fallbacks: retry plainly once.
                if attempt == 0 and any(k in msg for k in ("thinking", "effort", "output_config", "fallback")):
                    kwargs.pop("thinking", None)
                    kwargs.pop("output_config", None)
                    use_fallback = False
                    continue
                raise ProviderError(f"Claude rejected the request: {msg}")
            except anthropic.AuthenticationError:
                raise ProviderError("Your Claude API key was rejected. Check it under Accounts.")
            except anthropic.RateLimitError:
                raise ProviderError("Claude rate limit reached. Wait a moment and try again.")
            except anthropic.APIStatusError as e:
                raise ProviderError(f"Claude API error {e.status_code}: {getattr(e, 'message', e)}")
            except anthropic.APIConnectionError:
                if cancel.is_set():
                    raise Cancelled()
                raise ProviderError("Could not reach the Claude API. Check your internet connection.")
            finally:
                on_abort(None)

        if final.stop_reason == "refusal":
            yield "text", "\n\n_(Claude declined this request.)_"
        tool_uses = [b for b in final.content if b.type == "tool_use"]
        if tool_uses and final.stop_reason == "max_tokens":
            raise ProviderError("Claude's tool call was cut off (output limit). Ask it to work in smaller steps.")
        if final.stop_reason != "refusal":
            for b in tool_uses:
                args = b.input if isinstance(b.input, dict) else {"_invalid_json": str(b.input)}
                yield "tool_call", {"id": b.id, "name": b.name, "args": args}
        out_tokens = getattr(final.usage, "output_tokens", 0) or 0
        yield "done", {
            "tokens": out_tokens,
            "prompt_tokens": getattr(final.usage, "input_tokens", 0) or 0,
            "tps": round(out_tokens / max(0.001, time.time() - start), 1),
            "raw": {"provider": "anthropic", "content": [b.model_dump(mode="json", exclude_none=True) for b in final.content]},
        }


# ====================================================================== ChatGPT
class ChatGPT:
    """OpenAI models through the official OpenAI SDK (API key from platform.openai.com)."""

    name = "openai"
    SKIP = ("audio", "realtime", "tts", "transcribe", "image", "embedding", "search", "moderation", "dall-e", "whisper", "babbage", "davinci", "instruct")

    def __init__(self, key_getter):
        self._key = key_getter

    def _client(self):
        try:
            import openai
        except ImportError:
            raise ProviderError("The 'openai' package is missing. Run: pip install -r requirements.txt")
        key = self._key()
        if not key:
            raise ProviderError("ChatGPT is not connected. Open Accounts and add your OpenAI API key.")
        return openai.OpenAI(api_key=key)

    def models(self):
        ids = [m.id for m in self._client().models.list()]
        ids = [i for i in ids if (i.startswith("gpt") or i.startswith("o") or i.startswith("chatgpt"))
               and not any(s in i for s in self.SKIP)]
        ids.sort(reverse=True)
        return [{"id": i, "caps": ["tools", "vision"]} for i in ids]

    def _convert(self, system, messages):
        out = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "user":
                if m.get("images"):
                    parts = [{"type": "text", "text": m.get("content") or "(see the attached images)"}]
                    parts += [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b}} for b in m["images"]]
                    out.append({"role": "user", "content": parts})
                else:
                    out.append({"role": "user", "content": m.get("content", "")})
            elif m["role"] == "assistant":
                msg = {"role": "assistant", "content": m.get("content") or None}
                if m.get("tool_calls"):
                    msg["tool_calls"] = [{"id": c["id"], "type": "function",
                                          "function": {"name": c["name"], "arguments": json.dumps(c["args"])}}
                                         for c in m["tool_calls"]]
                out.append(msg)
            elif m["role"] == "tool":
                out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]})
        return out

    def stream(self, model, system, messages, tools, opts, cancel, on_abort):
        import openai

        client = self._client()
        kwargs = {"model": model, "messages": self._convert(system, messages), "stream": True,
                  "stream_options": {"include_usage": True}}
        if tools:
            kwargs["tools"] = [{"type": "function", "function": t} for t in tools]
        start, calls, usage = time.time(), {}, None
        try:
            stream = client.chat.completions.create(**kwargs)
            on_abort(stream.close)
            for chunk in stream:
                if cancel.is_set():
                    break
                if chunk.usage:
                    usage = chunk.usage
                if not chunk.choices:
                    continue
                d = chunk.choices[0].delta
                if d.content:
                    yield "text", d.content
                for tc in d.tool_calls or []:
                    c = calls.setdefault(tc.index, {"id": "", "name": "", "args": ""})
                    if tc.id:
                        c["id"] = tc.id
                    if tc.function and tc.function.name:
                        c["name"] += tc.function.name
                    if tc.function and tc.function.arguments:
                        c["args"] += tc.function.arguments
        except openai.AuthenticationError:
            raise ProviderError("Your OpenAI API key was rejected. Check it under Accounts.")
        except openai.RateLimitError:
            raise ProviderError("OpenAI rate limit or quota reached.")
        except openai.APIStatusError as e:
            raise ProviderError(f"OpenAI API error {e.status_code}: {e.message}")
        except openai.APIConnectionError:
            if cancel.is_set():
                raise Cancelled()
            raise ProviderError("Could not reach the OpenAI API. Check your internet connection.")
        finally:
            on_abort(None)
        if cancel.is_set():
            raise Cancelled()
        for _, c in sorted(calls.items()):
            try:
                args = json.loads(c["args"] or "{}")
            except ValueError:
                args = {"_invalid_json": c["args"]}
            yield "tool_call", {"id": c["id"] or _new_id(), "name": c["name"], "args": args}
        out_tokens = getattr(usage, "completion_tokens", 0) or 0
        yield "done", {"tokens": out_tokens, "prompt_tokens": getattr(usage, "prompt_tokens", 0) or 0,
                       "tps": round(out_tokens / max(0.001, time.time() - start), 1)}


class E213Cloud(ChatGPT):
    """evening213 cloud: the paid evening213 service, reached through its OpenAI-compatible API."""

    name = "e213"

    def __init__(self, key_getter, url_getter):
        super().__init__(key_getter)
        self._url = url_getter

    def _client(self):
        try:
            import openai
        except ImportError:
            raise ProviderError("The 'openai' package is missing. Run: pip install -r requirements.txt")
        url, key = self._url(), self._key()
        if not url:
            raise ProviderError("evening213 cloud is not available yet.")
        if not key:
            raise ProviderError("evening213 cloud is not connected. Open Accounts and add your evening213 key.")
        return openai.OpenAI(api_key=key, base_url=url)

    def models(self):
        return [{"id": m.id, "caps": ["tools", "vision"]} for m in self._client().models.list()]


# ====================================================================== Tool Tag Parser (Subscription CLIs)
TOOL_OPEN_TAG = "<e213_tool_call>"
TOOL_CLOSE_TAG = "</e213_tool_call>"


def _parse_tool_tag_json(raw):
    text = str(raw or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2 and lines[-1].strip().startswith("```"):
            text = "\n".join(lines[1:-1]).strip()
    obj = None
    try:
        obj = json.loads(text)
    except ValueError:
        s, e = text.find("{"), text.rfind("}")
        if s >= 0 and e > s:
            try:
                obj = json.loads(text[s:e + 1])
            except ValueError:
                obj = None
    if not isinstance(obj, dict):
        import re
        m = re.search(r'"name"\s*:\s*"([^"]+)"', text)
        return {"id": _new_id(), "name": m.group(1) if m else "", "args": {"_invalid_json": text}}
    name = str(obj.get("name") or "").strip()
    args = obj.get("arguments") if "arguments" in obj else obj.get("args", {})
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            args = {"_invalid_json": args}
    if not isinstance(args, dict):
        args = {"_invalid_json": str(args)}
    return {"id": _new_id(), "name": name, "args": args}


class ToolTagParser:
    """
    Incremental streaming parser for <e213_tool_call>{...}</e213_tool_call> tags.
    Holds back partial opening tag prefixes at chunk boundaries so raw tags never leak into chat text.
    """

    def __init__(self):
        self._buf = ""
        self._in_tag = False

    def feed(self, chunk):
        if not chunk:
            return []
        self._buf += chunk
        events = []
        while self._buf:
            if not self._in_tag:
                idx = self._buf.find(TOOL_OPEN_TAG)
                if idx >= 0:
                    if idx > 0:
                        events.append(("text", self._buf[:idx]))
                    self._buf = self._buf[idx + len(TOOL_OPEN_TAG):]
                    self._in_tag = True
                    continue
                # Hold back only a trailing prefix that could start TOOL_OPEN_TAG
                hold = 0
                max_k = min(len(self._buf), len(TOOL_OPEN_TAG) - 1)
                for k in range(max_k, 0, -1):
                    if TOOL_OPEN_TAG.startswith(self._buf[-k:]):
                        hold = k
                        break
                emit_len = len(self._buf) - hold
                if emit_len > 0:
                    events.append(("text", self._buf[:emit_len]))
                    self._buf = self._buf[emit_len:]
                break
            else:
                idx = self._buf.find(TOOL_CLOSE_TAG)
                if idx >= 0:
                    raw = self._buf[:idx]
                    self._buf = self._buf[idx + len(TOOL_CLOSE_TAG):]
                    self._in_tag = False
                    events.append(("tool_call", _parse_tool_tag_json(raw)))
                    continue
                break
        return events

    def flush(self):
        events = []
        if self._buf:
            if self._in_tag and "{" in self._buf and '"name"' in self._buf:
                events.append(("tool_call", _parse_tool_tag_json(self._buf)))
            else:
                prefix = TOOL_OPEN_TAG if self._in_tag else ""
                events.append(("text", prefix + self._buf))
        self._buf = ""
        self._in_tag = False
        return events


def build_tool_prompt(tools):
    if not tools:
        return ""
    schemas = [
        {"name": t["name"], "description": t.get("description", ""), "parameters": t.get("parameters", {})}
        for t in tools
    ]
    return (
        "\n\n## evening213 local Tool Protocol\n"
        "Built-in CLI tools are disabled. To run any evening213 local tool, output one or more blocks in this exact format:\n"
        f"{TOOL_OPEN_TAG}" + '{"name": "tool_name", "arguments": {...}}' + f"{TOOL_CLOSE_TAG}\n"
        "Rules:\n"
        "- The content inside the tags MUST be valid JSON with keys \"name\" and \"arguments\" (an object).\n"
        "- Emit only tools listed below. After emitting tool call block(s), stop immediately and wait for the tool results.\n"
        "- Never invent or simulate tool results.\n"
        "Available tools:\n" + json.dumps(schemas, ensure_ascii=False)
    )


def messages_to_openai_with_tools(system, messages, tools):
    """Translate neutral conversation messages into OpenAI /v1/chat/completions format with tag-based tools."""
    full_sys = (system or "") + build_tool_prompt(tools)
    out = [{"role": "system", "content": full_sys}]
    for m in messages:
        role = m["role"]
        if role == "user":
            if m.get("images"):
                parts = [{"type": "text", "text": m.get("content") or "(see attached images)"}]
                parts += [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b}} for b in m["images"]]
                out.append({"role": "user", "content": parts})
            else:
                out.append({"role": "user", "content": m.get("content", "")})
        elif role == "assistant":
            parts = []
            if m.get("content"):
                parts.append(m["content"])
            for c in m.get("tool_calls") or []:
                payload = json.dumps({"name": c["name"], "arguments": c.get("args") or {}}, ensure_ascii=False)
                parts.append(f"{TOOL_OPEN_TAG}{payload}{TOOL_CLOSE_TAG}")
            out.append({"role": "assistant", "content": "\n".join(parts) or "(no reply)"})
        elif role == "tool":
            status = "error" if m.get("is_error") else "ok"
            out.append({
                "role": "tool",
                "name": m.get("name", "tool"),
                "content": f"[status={status}]\n{m.get('content', '')}",
            })
    return out


# ====================================================================== Gemini (Google API key)
def _clean_gemini_schema(schema):
    if not isinstance(schema, dict):
        return {"type": "object"}
    out = {}
    for k in ("type", "description", "enum", "required"):
        if k in schema:
            out[k] = schema[k]
    if "properties" in schema and isinstance(schema["properties"], dict):
        out["properties"] = {pk: _clean_gemini_schema(pv) for pk, pv in schema["properties"].items()}
    if "items" in schema and isinstance(schema["items"], dict):
        out["items"] = _clean_gemini_schema(schema["items"])
    return out


class Gemini:
    """Gemini models through the official Google Generative Language REST API (API key from AI Studio)."""

    name = "gemini"
    SKIP = ("embedding", "aqa", "imagen", "veo", "tts", "audio", "robotics", "computer-use")

    def __init__(self, key_getter):
        self._key = key_getter

    def _require_key(self):
        key = self._key()
        if not key:
            raise ProviderError("Gemini is not connected. Open Accounts to sign in with Google or add a Gemini API key.")
        return key

    def models(self):
        key = self._require_key()
        req = urllib.request.Request(
            f"{GEMINI_API_BASE}/models?pageSize=100",
            headers={"x-goog-api-key": key},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            if e.code in (400, 401, 403):
                raise ProviderError("Your Gemini API key was rejected. Check it under Accounts.")
            raise ProviderError(f"Gemini API error {e.code}: {body[:240]}")
        except urllib.error.URLError as e:
            raise ProviderError(f"Could not reach Gemini API ({e.reason}).")

        ids = []
        for m in data.get("models") or []:
            methods = m.get("supportedGenerationMethods") or []
            if "generateContent" not in methods:
                continue
            mid = str(m.get("name") or "").removeprefix("models/")
            if not mid.startswith("gemini"):
                continue
            if any(s in mid.lower() for s in self.SKIP):
                continue
            ids.append(mid)
        ids.sort(key=lambda i: (i != GEMINI_DEFAULT, i))
        return [{"id": i, "caps": ["tools", "vision", "thinking"]} for i in ids]

    def _convert(self, messages):
        contents = []
        for m in messages:
            role = m["role"]
            if role == "user":
                parts = []
                for b in m.get("images") or []:
                    parts.append({"inlineData": {"mimeType": "image/jpeg", "data": b}})
                parts.append({"text": m.get("content") or "(see attached images)"})
                contents.append({"role": "user", "parts": parts})
            elif role == "assistant":
                parts = []
                if m.get("content"):
                    parts.append({"text": m["content"]})
                for c in m.get("tool_calls") or []:
                    parts.append({"functionCall": {"name": c["name"], "args": c.get("args") or {}}})
                if not parts:
                    parts.append({"text": "(no reply)"})
                contents.append({"role": "model", "parts": parts})
            elif role == "tool":
                part = {
                    "functionResponse": {
                        "name": m.get("name", "tool"),
                        "response": {"output": m.get("content", ""), "is_error": bool(m.get("is_error"))},
                    }
                }
                if contents and contents[-1]["role"] == "user" and all("functionResponse" in p for p in contents[-1]["parts"]):
                    contents[-1]["parts"].append(part)
                else:
                    contents.append({"role": "user", "parts": [part]})
        return contents

    def stream(self, model, system, messages, tools, opts, cancel, on_abort):
        key = self._require_key()
        payload = {
            "systemInstruction": {"parts": [{"text": system or "You are a helpful assistant."}]},
            "contents": self._convert(messages),
        }
        if tools:
            payload["tools"] = [{
                "functionDeclarations": [
                    {
                        "name": t["name"],
                        "description": t.get("description", ""),
                        "parameters": _clean_gemini_schema(t.get("parameters") or {"type": "object"}),
                    }
                    for t in tools
                ]
            }]
        if opts.get("think", True):
            payload["generationConfig"] = {"thinkingConfig": {"includeThoughts": True}}

        url = f"{GEMINI_API_BASE}/models/{urllib.parse.quote(model, safe='')}:streamGenerateContent?alt=sse"
        start = time.time()
        resp = None
        for attempt in range(2):
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", "x-goog-api-key": key},
            )
            try:
                resp = urllib.request.urlopen(req, timeout=300)
                break
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "replace")
                if attempt == 0 and e.code == 400 and "thinking" in body.lower() and "generationConfig" in payload:
                    payload.pop("generationConfig", None)
                    continue
                if e.code in (401, 403):
                    raise ProviderError("Your Gemini API key was rejected. Check it under Accounts.")
                if e.code == 429:
                    raise ProviderError("Gemini rate limit or quota reached. Wait a moment and try again.")
                raise ProviderError(f"Gemini API error {e.code}: {body[:260]}")
            except urllib.error.URLError as e:
                if cancel.is_set():
                    raise Cancelled()
                raise ProviderError(f"Could not reach Gemini API ({e.reason}).")

        on_abort(lambda: _abort_http_response(resp))
        usage = {}
        try:
            for raw in resp:
                if cancel.is_set():
                    break
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if not data_str or data_str == "[DONE]":
                    continue
                try:
                    chunk = json.loads(data_str)
                except ValueError:
                    continue
                if chunk.get("usageMetadata"):
                    usage = chunk["usageMetadata"]
                for cand in chunk.get("candidates") or []:
                    for part in (cand.get("content") or {}).get("parts") or []:
                        if part.get("thought") and part.get("text"):
                            yield "thinking", part["text"]
                        elif part.get("text"):
                            yield "text", part["text"]
                        elif part.get("functionCall"):
                            fc = part["functionCall"]
                            args = fc.get("args") or {}
                            if not isinstance(args, dict):
                                args = {"_invalid_json": str(args)}
                            yield "tool_call", {"id": _new_id(), "name": fc.get("name", ""), "args": args}
        except (OSError, ValueError):
            if not cancel.is_set():
                raise
        finally:
            on_abort(None)
            try:
                resp.close()
            except Exception:
                pass
        if cancel.is_set():
            raise Cancelled()
        out_tokens = int(usage.get("candidatesTokenCount") or 0)
        yield "done", {
            "tokens": out_tokens,
            "prompt_tokens": int(usage.get("promptTokenCount") or 0),
            "tps": round(out_tokens / max(0.001, time.time() - start), 1),
        }


# ====================================================================== Subscription Client & Hybrid Provider
class SubscriptionClient:
    """Streams from the local OpenAI-compatible SubscriptionBridge on 127.0.0.1 with ToolTagParser."""

    def __init__(self, provider_name, bridge):
        self.name = provider_name
        self._bridge = bridge

    def _headers(self):
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._bridge.token}",
            "X-Token": self._bridge.token,
        }

    def models(self):
        base = self._bridge.start()
        req = urllib.request.Request(
            f"{base}/v1/models?provider={urllib.parse.quote(self.name)}",
            headers=self._headers(),
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.loads(r.read().decode("utf-8"))
        except Exception as e:
            raise ProviderError(f"Local subscription server error: {e}")
        out = []
        for it in data.get("data") or []:
            mid = it.get("model") or str(it.get("id") or "").split(":", 1)[-1]
            if mid:
                m = {"id": mid, "caps": it.get("caps") or ["tools", "thinking"]}
                if it.get("label"):
                    m["label"] = it["label"]
                out.append(m)
        return out

    def stream(self, model, system, messages, tools, opts, cancel, on_abort):
        base = self._bridge.start()
        payload = {
            "model": f"{self.name}:{model}",
            "messages": messages_to_openai_with_tools(system, messages, tools),
            "stream": True,
            "think": bool(opts.get("think", True)),
            "reasoning_effort": "high" if opts.get("think", True) else "low",
        }
        req = urllib.request.Request(
            f"{base}/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers=self._headers(),
        )
        try:
            resp = urllib.request.urlopen(req, timeout=900)
        except urllib.error.HTTPError as e:
            raise ProviderError(f"Subscription error {e.code}: {e.read().decode('utf-8', 'replace')[:240]}")
        except urllib.error.URLError as e:
            raise ProviderError(f"Could not reach local subscription bridge ({e.reason}).")

        on_abort(lambda: _abort_http_response(resp))
        parser = ToolTagParser() if tools else None
        start = time.time()
        usage = {}
        try:
            for raw in resp:
                if cancel.is_set():
                    break
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if not data_str or data_str == "[DONE]":
                    continue
                try:
                    chunk = json.loads(data_str)
                except ValueError:
                    continue
                if chunk.get("error"):
                    err = chunk["error"]
                    msg = err.get("message") if isinstance(err, dict) else str(err)
                    raise ProviderError(msg or "Subscription CLI error.")
                if chunk.get("usage"):
                    usage = chunk["usage"]
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                if delta.get("reasoning_content"):
                    yield "thinking", delta["reasoning_content"]
                if delta.get("content"):
                    if parser is not None:
                        for ev in parser.feed(delta["content"]):
                            yield ev
                    else:
                        yield "text", delta["content"]
            if not cancel.is_set() and parser is not None:
                for ev in parser.flush():
                    yield ev
        except (OSError, ValueError):
            if not cancel.is_set():
                raise
        finally:
            on_abort(None)
            try:
                resp.close()
            except Exception:
                pass
        if cancel.is_set():
            raise Cancelled()
        out_tokens = int(usage.get("completion_tokens") or 0)
        yield "done", {
            "tokens": out_tokens,
            "prompt_tokens": int(usage.get("prompt_tokens") or 0),
            "tps": round(out_tokens / max(0.001, time.time() - start), 1),
        }


class HybridProvider:
    """
    Routes a cloud provider between its local CLI Subscription and its direct API key backend
    according to the user's Accounts setting (auto / subscription / api_key).
    """

    def __init__(self, name, api_provider, sub_client, mode_getter, bridge, has_key_getter):
        self.name = name
        self.api = api_provider
        self.sub = sub_client
        self._mode = mode_getter
        self._bridge = bridge
        self._has_key = has_key_getter

    def active_backend(self):
        mode = self._mode()
        sub_ok = bool(self._bridge.status(self.name).get("logged_in"))
        key_ok = bool(self._has_key())
        if mode == "subscription":
            return "subscription" if sub_ok else ""
        if mode == "api_key":
            return "api_key" if key_ok else ""
        # auto: prefer active subscription, fallback to API key
        if sub_ok:
            return "subscription"
        if key_ok:
            return "api_key"
        return ""

    def models(self):
        backend = self.active_backend()
        if backend == "subscription":
            return self.sub.models()
        if backend == "api_key":
            return self.api.models()
        return []

    def stream(self, model, system, messages, tools, opts, cancel, on_abort):
        backend = self.active_backend()
        if backend == "subscription":
            yield from self.sub.stream(model, system, messages, tools, opts, cancel, on_abort)
            return
        if backend == "api_key":
            yield from self.api.stream(model, system, messages, tools, opts, cancel, on_abort)
            return
        mode = self._mode()
        who = {"anthropic": "Claude", "gemini": "Gemini", "openai": "ChatGPT"}.get(self.name, self.name)
        if mode == "subscription":
            raise ProviderError(f"{who} subscription is not signed in. Open Accounts and click Sign in.")
        if mode == "api_key":
            raise ProviderError(f"{who} API key is not set. Open Accounts and add your API key.")
        raise ProviderError(f"{who} is not connected. Open Accounts to sign in with your subscription or add an API key.")
