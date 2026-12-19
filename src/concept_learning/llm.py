import hashlib
import io
import json
import os
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
from dotenv import dotenv_values
from google import genai
from google.genai import errors, types

from concept_learning.utils import OUTPUTS, PROJECT_ROOT

CACHE = OUTPUTS / "llm_cache"
USAGE = CACHE / "usage.json"
MAX_ATTEMPTS = 5

_client = None
_last_request = 0.0


class DailyQuotaReached(Exception):
    pass


def client():
    global _client
    if _client is None:
        key = os.environ.get("GEMINI_API_KEY") or dotenv_values(PROJECT_ROOT / "keys.env").get("GEMINI_API_KEY")
        if not key:
            raise RuntimeError("Set GEMINI_API_KEY or put it in keys.env")
        _client = genai.Client(api_key=key)
    return _client


def wait_for_slot(config):
    global _last_request
    today = datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
    usage = json.loads(USAGE.read_text()) if USAGE.exists() else {}
    if usage.get("date") != today:
        usage = {"date": today, "count": 0}
    if usage["count"] >= config["llm_rpd"]:
        raise DailyQuotaReached(f"{usage['count']} requests sent today, limit is {config['llm_rpd']}")
    time.sleep(max(0.0, _last_request + 60 / config["llm_rpm"] - time.time()))
    _last_request = time.time()
    usage["count"] += 1
    USAGE.write_text(json.dumps(usage))


def cached_call(config, key_parts, request):
    CACHE.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    for part in key_parts:
        digest.update(part if isinstance(part, bytes) else str(part).encode())
    path = CACHE / f"{digest.hexdigest()}.json"
    if path.exists():
        return json.loads(path.read_text())

    for attempt in range(MAX_ATTEMPTS):
        wait_for_slot(config)
        try:
            result = request()
            break
        except errors.APIError as error:
            if error.code == 429 and "PerDay" in str(error):
                raise DailyQuotaReached(str(error)) from error
            if (error.code != 429 and error.code < 500) or attempt == MAX_ATTEMPTS - 1:
                raise
            time.sleep(5 * 2**attempt)
    path.write_text(json.dumps(result))
    return result


def jpeg_bytes(image):
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG")
    return buffer.getvalue()


def generate_json(parts, schema, system, config):
    contents = [jpeg_bytes(p) if not isinstance(p, str) else p for p in parts]

    def request():
        response = client().models.generate_content(
            model=config["llm_model"],
            contents=[types.Part.from_bytes(data=p, mime_type="image/jpeg") if isinstance(p, bytes) else p for p in contents],
            config=types.GenerateContentConfig(
                system_instruction=system,
                temperature=0,
                response_mime_type="application/json",
                response_schema=schema,
            ),
        )
        return json.loads(response.text)

    return cached_call(config, [config["llm_model"], system, *contents], request)


def embed(texts, config, batch_size=100):
    model = config["llm_embedding_model"]
    vectors = []
    for start in range(0, len(texts), batch_size):
        batch = texts[start:start + batch_size]

        def request():
            response = client().models.embed_content(
                model=model, contents=batch, config=types.EmbedContentConfig(task_type="SEMANTIC_SIMILARITY")
            )
            return [e.values for e in response.embeddings]

        vectors += cached_call(config, [model, *batch], request)
    return np.array(vectors)
