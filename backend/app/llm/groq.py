import asyncio
import re
import httpx
from .base import BaseLLM
from app.core.config import settings

class GroqLLM(BaseLLM):
    def __init__(self, api_key: str | None = None, model: str | None = None):
        self.api_key = api_key or settings.GROQ_API_KEY
        self.default_model = model or settings.GROQ_MODEL
        self.url = "https://api.groq.com/openai/v1/chat/completions"

    async def generate(self, prompt: str, system_prompt: str | None = None, model: str | None = None, max_tokens: int = 1000) -> str:
        if not self.api_key:
            raise ValueError(
                "Groq API key is missing. Please set GROQ_API_KEY in your .env file or environment variables. "
                "You can get a free key at https://console.groq.com/keys"
            )

        target_model = model or self.default_model
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }

        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        # Groq supported models filter
        valid_groq_models = ["openai/gpt-oss-120b", "qwen/qwen3.8-27b", "openai/gpt-oss-20b"]
        if target_model not in valid_groq_models:
            target_model = "openai/gpt-oss-120b"

        payload = {
            "model": target_model,
            "messages": messages,
            "temperature": 0.0,
            "max_tokens": max_tokens
        }

        async with httpx.AsyncClient() as client:
            last_err = None
            for attempt in range(5):
                try:
                    response = await client.post(self.url, headers=headers, json=payload, timeout=60.0)
                    if response.status_code == 200:
                        data = response.json()
                        return data["choices"][0]["message"]["content"]
                    
                    if response.status_code in (429, 503):
                        # Extract wait time if present
                        wait_sec = 2.5 * (attempt + 1)
                        if "retry-after" in response.headers:
                            try:
                                wait_sec = max(wait_sec, float(response.headers["retry-after"]) + 0.5)
                            except ValueError:
                                pass
                        else:
                            # Try parsing 'Please try again in X.XXs'
                            m = re.search(r"try again in (\d+(?:\.\d+)?)s", response.text)
                            if m:
                                wait_sec = float(m.group(1)) + 0.5
                        
                        last_err = f"Groq API {response.status_code}: {response.text[:150]}"
                        await asyncio.sleep(min(wait_sec, 15.0))
                        continue
                    else:
                        raise ValueError(f"Groq API error ({response.status_code}): {response.text}")
                except (httpx.TimeoutException, httpx.NetworkError) as net_err:
                    last_err = str(net_err)
                    await asyncio.sleep(2.0 * (attempt + 1))
            
            raise ValueError(f"Groq API exhausted retries: {last_err}")
