import os
import sys
import httpx
from dotenv import load_dotenv

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
load_dotenv(os.path.join(BACKEND_DIR, ".env"))

api_key = os.getenv("GROQ_API_KEY")
url = "https://api.groq.com/openai/v1/chat/completions"

models_to_test = [
    "openai/gpt-oss-120b",
    "qwen/qwen3.8-27b",
    "openai/gpt-oss-20b",
    "llama-3.3-70b-versatile",
    "llama-3.1-70b-versatile",
    "llama-3.1-8b-instant",
    "qwen-2.5-32b",
    "gemma2-9b-it",
    "mixtral-8x7b-32768"
]

print("=" * 80)
print("GROQ SINGLE-CALL MODEL TEST")
print("=" * 80)
print(f"API Key present: {bool(api_key)} (ends in ...{api_key[-6:] if api_key else 'NONE'})\n")

results = []

with httpx.Client(timeout=30.0) as client:
    for model in models_to_test:
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": "Return 'OK' and nothing else."}],
            "max_tokens": 10,
            "temperature": 0.0
        }
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json"
        }
        
        try:
            resp = client.post(url, headers=headers, json=payload)
            rate_headers = {k: v for k, v in resp.headers.items() if "ratelimit" in k.lower()}
            
            if resp.status_code == 200:
                body = resp.json()
                content = body["choices"][0]["message"]["content"].strip()
                status_str = f"SUCCESS (HTTP 200) -> Response: {content!r}"
                results.append((model, True, resp.status_code, status_str, rate_headers))
            else:
                err_text = resp.text
                status_str = f"FAILED (HTTP {resp.status_code}) -> Body: {err_text}"
                results.append((model, False, resp.status_code, status_str, rate_headers))
        except Exception as e:
            results.append((model, False, 0, f"EXCEPTION: {type(e).__name__}: {e}", {}))

for model, success, code, msg, r_headers in results:
    print(f"Model: {model}")
    print(f"  Result: {msg}")
    if r_headers:
        print("  Rate Limit Headers:")
        for rk, rv in r_headers.items():
            print(f"    {rk}: {rv}")
    print("-" * 80)
