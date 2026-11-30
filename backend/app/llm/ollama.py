import logging
import httpx
from .base import BaseLLM
from app.core.config import settings

logger = logging.getLogger(__name__)


class OllamaLLM(BaseLLM):
    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
        temperature: float = 0.0,
        seed: int | None = None,
        num_ctx: int = 8192,
    ):
        self.base_url = base_url or settings.OLLAMA_BASE_URL
        self.default_model = model or "llama3.1"
        self.temperature = temperature
        self.seed = seed
        self.num_ctx = num_ctx
        self.last_usage: dict | None = None

    async def generate(self, prompt: str, system_prompt: str | None = None, model: str | None = None, **kwargs) -> str:
        target_model = model or self.default_model
        url = f"{self.base_url}/api/generate"

        temperature = kwargs.get("temperature")
        if temperature is None:
            temperature = self.temperature

        seed = kwargs.get("seed")
        if seed is None:
            seed = self.seed

        num_ctx = kwargs.get("num_ctx")
        if num_ctx is None:
            num_ctx = self.num_ctx

        max_tokens = kwargs.get("max_tokens")

        options: dict = {
            "temperature": temperature,
            "num_ctx": num_ctx,
        }
        if seed is not None:
            options["seed"] = seed
        if max_tokens:
            options["num_predict"] = max_tokens

        payload: dict = {
            "model": target_model,
            "prompt": prompt,
            "stream": False,
            "options": options,
        }
        if system_prompt:
            payload["system"] = system_prompt

        prompt_chars = len(prompt or "")
        system_chars = len(system_prompt or "")
        logger.info(
            "Ollama request model=%s prompt_chars=%d system_chars=%d num_ctx=%d max_tokens=%s temp=%s seed=%s",
            target_model,
            prompt_chars,
            system_chars,
            num_ctx,
            max_tokens,
            temperature,
            seed,
        )

        async with httpx.AsyncClient() as client:
            try:
                response = await client.post(url, json=payload, timeout=180.0)
            except httpx.ConnectError:
                raise ValueError(
                    f"Could not connect to Ollama at {self.base_url}. Please ensure Ollama is running ('ollama serve')."
                )

            if response.status_code == 404:
                raise ValueError(
                    f"Ollama model '{target_model}' not found (404). Run 'ollama pull {target_model}' first."
                )

            if response.status_code != 200:
                raise ValueError(f"Ollama error ({response.status_code}): {response.text}")

            data = response.json()
            prompt_tokens = data.get("prompt_eval_count")
            completion_tokens = data.get("eval_count")
            done_reason = data.get("done_reason")
            truncated_ctx = isinstance(prompt_tokens, int) and prompt_tokens >= num_ctx
            truncated_gen = (
                done_reason == "length"
                or (isinstance(completion_tokens, int) and isinstance(max_tokens, int) and max_tokens > 0 and completion_tokens >= max_tokens)
            )
            if truncated_ctx or truncated_gen:
                logger.warning(
                    "Ollama truncation detected model=%s prompt_tokens=%s/%d completion_tokens=%s/%s done_reason=%s",
                    target_model,
                    prompt_tokens,
                    num_ctx,
                    completion_tokens,
                    max_tokens,
                    done_reason,
                )

            self.last_usage = {
                "model": target_model,
                "prompt_chars": prompt_chars,
                "system_chars": system_chars,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": (
                    (prompt_tokens or 0) + (completion_tokens or 0)
                    if (prompt_tokens is not None or completion_tokens is not None)
                    else None
                ),
                "done_reason": done_reason,
                "num_ctx": num_ctx,
                "max_tokens": max_tokens,
                "truncated_ctx": truncated_ctx,
                "truncated_gen": truncated_gen,
            }
            return data.get("response", "")
