"""
Ollama HTTP client — free, local LLM runner.

Ollama exposes a REST API on localhost:11434.
Default model: codellama:13b (good for code tasks, ~7GB RAM)
Alternatives:  deepseek-coder:6.7b (~4GB), starcoder2:7b (~4GB)

Install Ollama: https://ollama.com (MIT license, free)
Pull model:     ollama pull codellama:13b
"""
from __future__ import annotations

import json
import logging
import time
from typing import Optional

import requests

logger = logging.getLogger(__name__)

_DEFAULT_BASE_URL = "http://localhost:11434"
_DEFAULT_MODEL = "codellama:13b"
_TIMEOUT_SECS = 300   # Large models can be slow on CPU


class OllamaClient:
    """
    Minimal HTTP client for the Ollama local LLM server.
    No API keys, no internet required — fully local and free.
    """

    def __init__(
        self,
        base_url: str = _DEFAULT_BASE_URL,
        model: str = _DEFAULT_MODEL,
        timeout: int = _TIMEOUT_SECS,
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self._available: Optional[bool] = None

    def is_available(self) -> bool:
        """Check if Ollama server is running and the model is available."""
        if self._available is not None:
            return self._available
        try:
            resp = requests.get(f"{self.base_url}/api/tags", timeout=5)
            resp.raise_for_status()
            models = [m["name"] for m in resp.json().get("models", [])]
            # Match on model family prefix (e.g. "codellama:13b" matches "codellama:13b-instruct")
            base_name = self.model.split(":")[0].lower()
            self._available = any(base_name in m.lower() for m in models)
            if not self._available:
                logger.warning(
                    "Ollama is running but model '%s' is not pulled. "
                    "Run: ollama pull %s",
                    self.model,
                    self.model,
                )
            return self._available
        except requests.exceptions.ConnectionError:
            logger.warning(
                "Ollama not running at %s. LLM layer disabled. "
                "Install from https://ollama.com and run: ollama serve",
                self.base_url,
            )
            self._available = False
            return False
        except Exception as e:
            logger.warning("Ollama availability check failed: %s", e)
            self._available = False
            return False

    def generate(
        self,
        prompt: str,
        temperature: float = 0.0,
        max_tokens: int = 2048,
        system: Optional[str] = None,
    ) -> str:
        """
        Send a prompt to Ollama and return the generated text.

        Args:
            prompt:       The user prompt
            temperature:  0.0 for deterministic output (recommended for code)
            max_tokens:   Maximum tokens to generate
            system:       Optional system prompt

        Returns:
            Generated text string, or empty string on failure.
        """
        if not self.is_available():
            return ""

        payload = {
            "model": self.model,
            "prompt": prompt,
            "stream": False,
            "options": {
                "temperature": temperature,
                "num_predict": max_tokens,
                "stop": ["```", "---END---"],
            },
        }
        if system:
            payload["system"] = system

        try:
            start = time.time()
            resp = requests.post(
                f"{self.base_url}/api/generate",
                json=payload,
                timeout=self.timeout,
            )
            resp.raise_for_status()
            result = resp.json().get("response", "").strip()
            elapsed = time.time() - start
            logger.debug(
                "Ollama generation: %d chars in %.1fs (model=%s)",
                len(result),
                elapsed,
                self.model,
            )
            return result
        except requests.exceptions.Timeout:
            logger.error("Ollama generation timed out after %ds", self.timeout)
            return ""
        except Exception as e:
            logger.error("Ollama generation failed: %s", e)
            return ""

    def list_models(self) -> list[str]:
        """Return list of locally available model names."""
        try:
            resp = requests.get(f"{self.base_url}/api/tags", timeout=5)
            resp.raise_for_status()
            return [m["name"] for m in resp.json().get("models", [])]
        except Exception:
            return []
