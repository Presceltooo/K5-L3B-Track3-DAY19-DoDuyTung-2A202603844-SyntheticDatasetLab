"""Minimal Gemini generateContent client using the Python standard library."""

import json
import os
from pathlib import Path
import shlex
import time
from urllib import error, parse, request

_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models"
_RETRYABLE_CODES = {429, 503}


def load_api_key(env_path: Path | None = None) -> str:
    if key := os.environ.get("GEMINI_API_KEY", "").strip():
        return key

    path = env_path if env_path is not None else Path(__file__).resolve().parents[1] / ".env"
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        content = ""
    except (OSError, UnicodeError):
        raise RuntimeError("Could not read Gemini credentials file.") from None

    for line in content.splitlines():
        name, separator, value = line.strip().removeprefix("export ").partition("=")
        if not separator or name.strip() != "GEMINI_API_KEY":
            continue
        try:
            fields = shlex.split(value, comments=True)
        except ValueError:
            raise RuntimeError("Invalid GEMINI_API_KEY assignment.") from None
        if len(fields) == 1 and fields[0].strip():
            return fields[0].strip()
        if fields:
            raise RuntimeError("Invalid GEMINI_API_KEY assignment.")
    raise RuntimeError("GEMINI_API_KEY is missing.")


def generate_content(
    prompt: str, model: str, temperature: float, api_key: str, max_retries: int = 4
) -> str:
    if max_retries < 0:
        raise ValueError("max_retries must be nonnegative.")
    if any(char in api_key for char in "\r\n"):
        raise RuntimeError("Invalid GEMINI_API_KEY header value.")

    model_name = parse.quote(model.removeprefix("models/"), safe="")
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": temperature},
    }
    req = request.Request(
        f"{_ENDPOINT}/{model_name}:generateContent",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    req.add_unredirected_header("X-goog-api-key", api_key)

    for attempt in range(max_retries + 1):
        try:
            with request.urlopen(req, timeout=60) as response:
                payload = json.load(response)
        except error.HTTPError as exc:
            code = exc.code
            exc.close()
            if code not in _RETRYABLE_CODES or attempt == max_retries:
                raise RuntimeError(f"Gemini request failed (HTTP {code}).") from None
            time.sleep(2 ** attempt)
        except (OSError, ValueError):
            raise RuntimeError("Gemini request failed or returned invalid JSON.") from None
        else:
            try:
                candidates = payload.get("candidates", [])
                if not candidates:
                    return ""
                parts = candidates[0].get("content", {}).get("parts", [])
                return "".join(part.get("text", "") for part in parts if not part.get("thought"))
            except (AttributeError, KeyError, TypeError, IndexError):
                raise RuntimeError("Gemini returned an invalid response.") from None
