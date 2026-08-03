"""llm_client_gemini.py — Wrapper Google Gemini/Gemma via Google AI Studio API.

Pipeline canonique de consolidation (décision projet : Gemma via l'API Google,
palier gratuit — les wrappers Anthropic (llm_client.py, llm_client_sdk.py) de
l'ancien projet ne sont pas portés).

Avantages :
- Free tier généreux : 10 RPM / 250k TPM / 1500 RPD → suffit pour la maintenance
- Paid tier abordable : ~$0.075/M input, $0.30/M output
- Bon support du français
- API key zéro friction (pas de carte bleue pour free tier)

Usage :
    client = LLMClientGemini(api_key="...")  # ou via env GOOGLE_API_KEY
    result = client.consolidate(system_prompt, user_message)
"""

import concurrent.futures
import json
import os
import re
import time
from typing import Any

from google import genai
from google.genai import types as genai_types

# Hard timeout per API call (seconds). Forces abandon via ThreadPoolExecutor
# si le socket sous-jacent se bloque (observé : Google ferme sa moitié,
# httpx ne réagit pas, process pendu indéfiniment).
HARD_API_TIMEOUT_S = 180.0
_call_executor = concurrent.futures.ThreadPoolExecutor(max_workers=2,
                                                        thread_name_prefix="gemini-call")


def _call_with_hard_timeout(fn, *args, **kwargs):
    """Exécute fn(*args, **kwargs) avec un timeout dur. Lève TimeoutError
    si dépassement. Le thread underlying continue dans le pool (zombie acceptable
    car le pool est petit et notre process repart avec un nouveau call)."""
    future = _call_executor.submit(fn, *args, **kwargs)
    try:
        return future.result(timeout=HARD_API_TIMEOUT_S)
    except concurrent.futures.TimeoutError:
        future.cancel()  # best-effort
        raise TimeoutError(f"API call exceeded {HARD_API_TIMEOUT_S}s hard timeout")


DEFAULT_MODEL = "gemini-2.5-flash"  # rapide, pas cher, qualité solide
DEFAULT_TEMPERATURE = 0.0


def _parse_retry_delay(err_msg: str) -> float | None:
    """Extrait le retryDelay de l'erreur 429 RESOURCE_EXHAUSTED.
    Format typique : "'retryDelay': '33s'" ou "Please retry in 33.456s."
    Retourne le délai en secondes, ou None si introuvable.
    """
    msg = str(err_msg)
    # Pattern 1 : 'retryDelay': '33s' ou "retryDelay': '33.456s'"
    m = re.search(r"'retryDelay':\s*'(\d+(?:\.\d+)?)s'", msg)
    if m:
        return float(m.group(1))
    # Pattern 2 : "Please retry in 33.456s."
    m = re.search(r"[Pp]lease retry in (\d+(?:\.\d+)?)s", msg)
    if m:
        return float(m.group(1))
    return None


def _is_quota_error(exc) -> bool:
    msg = str(exc)
    return "RESOURCE_EXHAUSTED" in msg or "429" in msg or "quota" in msg.lower()


class LLMClientGemini:
    def __init__(self, api_key: str | None = None, model: str = DEFAULT_MODEL):
        api_key = api_key or os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY")
        if not api_key:
            raise RuntimeError(
                "GOOGLE_API_KEY (ou GEMINI_API_KEY) non défini. "
                "Crée une clé gratuite sur https://aistudio.google.com/app/apikey"
            )
        # Timeout HTTP : 120s (anti-freeze sur sockets bloqués — les appels
        # normaux durent 3-30s, donc 120s est largement suffisant).
        http_options = genai_types.HttpOptions(timeout=120_000)  # ms
        self.client = genai.Client(api_key=api_key, http_options=http_options)
        self.model = model

    def consolidate(self, system_prompt: str, user_message: str,
                    max_retries: int = 5,
                    backoff_base: float = 2.0) -> dict[str, Any]:
        """Appelle Gemini, parse la réponse JSON, retourne un dict.

        Gemma ne supporte pas system_instruction séparé → on concatène
        en un prompt unique. Détection auto via le nom du modèle.
        """
        is_gemma = "gemma" in self.model.lower()
        last_err = None
        for attempt in range(max_retries):
            try:
                # response_mime_type aussi indispo sur Gemma
                if is_gemma:
                    config = genai_types.GenerateContentConfig(
                        temperature=DEFAULT_TEMPERATURE,
                        max_output_tokens=1000,
                    )
                    full_prompt = f"{system_prompt}\n\n─── REQUÊTE ───\n{user_message}"
                    contents = full_prompt
                else:
                    config = genai_types.GenerateContentConfig(
                        system_instruction=system_prompt,
                        temperature=DEFAULT_TEMPERATURE,
                        response_mime_type="application/json",
                        max_output_tokens=1000,
                    )
                    contents = user_message

                resp = _call_with_hard_timeout(
                    self.client.models.generate_content,
                    model=self.model,
                    contents=contents,
                    config=config,
                )

                response_text = resp.text or ""

                if not response_text.strip():
                    raise RuntimeError(f"Empty response (attempt {attempt+1})")

                parsed = self._parse_json(response_text)
                # Métadonnées usage si dispo
                usage = getattr(resp, "usage_metadata", None)
                if usage:
                    parsed["_usage"] = {
                        "input_tokens": getattr(usage, "prompt_token_count", 0),
                        "output_tokens": getattr(usage, "candidates_token_count", 0),
                        "cached_tokens": getattr(usage, "cached_content_token_count", 0) or 0,
                        "total_tokens": getattr(usage, "total_token_count", 0),
                    }
                parsed["_raw_response"] = response_text
                return parsed

            except json.JSONDecodeError as e:
                return {
                    "text": None,
                    "language": None,
                    "confidence": 0.0,
                    "reason": f"json_decode_error: {e}",
                    "is_pepite": False,
                    "tags": [],
                    "person_mentions": [],
                    "needs_review": True,
                    "_error": "json_decode",
                    "_raw_response": response_text,
                }
            except Exception as e:
                last_err = e
                # Si quota error, respecter le retryDelay de l'API
                if _is_quota_error(e):
                    delay = _parse_retry_delay(str(e))
                    if delay is None:
                        delay = 60.0  # fallback safe
                    wait = delay + 2.0  # marge de sécurité
                    print(f"  [llm-gemini] quota error attempt {attempt+1}: respect retryDelay={wait:.1f}s (API said {delay}s)")
                else:
                    wait = backoff_base ** attempt
                    print(f"  [llm-gemini] error attempt {attempt+1}: {type(e).__name__}: {str(e)[:200]}. Retry in {wait:.1f}s")
                time.sleep(wait)

        raise RuntimeError(f"Gemini failed after {max_retries} attempts: {last_err}")

    @staticmethod
    def _parse_json(text: str) -> dict[str, Any]:
        """Parse JSON, tolère markdown blocks et extra text."""
        text = text.strip()
        m = re.search(r"```(?:json)?\s*\n(.*?)\n```", text, re.DOTALL)
        if m:
            text = m.group(1).strip()
        else:
            start = text.find("{")
            end = text.rfind("}")
            if start != -1 and end != -1 and end > start:
                text = text[start:end+1]
        return json.loads(text)

    def consolidate_multi(self, system_prompt: str, user_message: str,
                           expected_n: int,
                           max_retries: int = 5,
                           backoff_base: float = 2.0) -> dict[str, Any]:
        """Appelle Gemini pour un chunk de N segments.

        Retourne {"segments": [{idx, text, ...}, ...], "_usage": {...}, "_raw": ...}
        avec EXACTEMENT expected_n entrées dans segments. Si désalignement
        détecté, retourne {"_error": "misalignment", "_raw": ...} pour fallback
        single-segment.
        """
        is_gemma = "gemma" in self.model.lower()
        last_err = None
        for attempt in range(max_retries):
            try:
                if is_gemma:
                    config = genai_types.GenerateContentConfig(
                        temperature=DEFAULT_TEMPERATURE,
                        max_output_tokens=8000,  # large pour chunks 15-20 segments
                    )
                    full_prompt = f"{system_prompt}\n\n─── REQUÊTE ───\n{user_message}"
                    contents = full_prompt
                else:
                    config = genai_types.GenerateContentConfig(
                        system_instruction=system_prompt,
                        temperature=DEFAULT_TEMPERATURE,
                        response_mime_type="application/json",
                        max_output_tokens=8000,
                    )
                    contents = user_message

                resp = _call_with_hard_timeout(
                    self.client.models.generate_content,
                    model=self.model,
                    contents=contents,
                    config=config,
                )

                response_text = resp.text or ""
                if not response_text.strip():
                    raise RuntimeError(f"Empty multi-response (attempt {attempt+1})")

                parsed = self._parse_json(response_text)

                # Validation : doit avoir une clé "segments" qui est une liste
                if "segments" not in parsed or not isinstance(parsed["segments"], list):
                    return {
                        "_error": "missing_segments_key",
                        "_raw": response_text[:2000],
                        "expected_n": expected_n,
                        "got_keys": list(parsed.keys()),
                    }

                segs = parsed["segments"]
                # Validation alignement
                if len(segs) != expected_n:
                    return {
                        "_error": "misalignment",
                        "_raw": response_text[:2000],
                        "expected_n": expected_n,
                        "got_n": len(segs),
                        "segments_partial": segs,
                    }
                # Validation index 0..N-1 présents
                indices = [s.get("idx") for s in segs]
                if sorted(indices) != list(range(expected_n)):
                    return {
                        "_error": "bad_indices",
                        "_raw": response_text[:2000],
                        "expected_n": expected_n,
                        "got_indices": indices,
                    }

                usage = getattr(resp, "usage_metadata", None)
                if usage:
                    parsed["_usage"] = {
                        "input_tokens": getattr(usage, "prompt_token_count", 0),
                        "output_tokens": getattr(usage, "candidates_token_count", 0),
                        "cached_tokens": getattr(usage, "cached_content_token_count", 0) or 0,
                        "total_tokens": getattr(usage, "total_token_count", 0),
                    }
                parsed["_raw"] = response_text
                return parsed

            except json.JSONDecodeError as e:
                return {
                    "_error": f"json_decode: {e}",
                    "_raw": response_text[:2000] if response_text else "",
                    "expected_n": expected_n,
                }
            except Exception as e:
                last_err = e
                if _is_quota_error(e):
                    delay = _parse_retry_delay(str(e))
                    if delay is None:
                        delay = 60.0
                    wait = delay + 2.0
                    print(f"  [llm-gemini-multi] quota error attempt {attempt+1}: respect retryDelay={wait:.1f}s")
                else:
                    wait = backoff_base ** attempt
                    print(f"  [llm-gemini-multi] attempt {attempt+1}: {type(e).__name__}: {str(e)[:200]}. Retry in {wait:.1f}s")
                time.sleep(wait)

        return {
            "_error": f"max_retries: {last_err}",
            "expected_n": expected_n,
        }


# ─── Test rapide CLI ─────────────────────────────────────────────────

if __name__ == "__main__":
    test_system = (
        "Tu es un consolidateur de transcriptions. "
        "Tu réponds UNIQUEMENT par un JSON parsable: "
        '{"text": "...", "language": "fr|en|null", "confidence": 0.0-1.0}'
    )
    test_user = (
        "GLADIA: «Bonjour tout le monde, on est en route pour Aglou.»\n"
        "WHISPER: «Bonjour tout le monde, on est en route pour Aglou.»\n"
        "Réponds par le JSON."
    )

    print("[test-gemini] Appel Gemini 2.5 Flash...")
    client = LLMClientGemini()
    result = client.consolidate(test_system, test_user)
    print(f"[test-gemini] Résultat : {result}")
