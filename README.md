# Rotating LLM Gateway

A self-hosted, OpenAI-compatible API gateway that sits in front of a free,
keyless LLM API ([APIsFreeLLM](https://apisfreellm.com)) and rotates outbound
traffic across a pool of proxy IPs, so the upstream per-IP rate limits are
multiplied by the number of healthy egress IPs you feed it.

> Upstream limits (per IP): 1 request/second, 2 parallel requests, 10,000
> requests or 10M tokens per day (resets 00:00 UTC). With N healthy proxy IPs
> the gateway sustains roughly N× that budget, transparently.

## Features

- **OpenAI-compatible surface** — `/v1/chat/completions` (streaming SSE and
  non-streaming), `/v1/completions`, `/v1/models`, plus a one-shot
  `GET /ask?q=...` for shell scripts.
- **Per-IP compliance engine** — enforces ≥1.05s spacing and max 2 parallel
  requests per egress IP; queues instead of hammering.
- **Smart cooldowns** — short 429 → 5s cooldown; 5xx → 3s; a 429 that reports
  the *daily* allowance → that IP rests until the next 00:00 UTC reset.
- **Self-healing pool** — 3 consecutive network errors disable an IP; a
  background health loop (60s) re-enables recovered IPs automatically.
- **Cross-proxy retries** — up to 4 attempts across *different* IPs with
  exponential backoff and jitter.
- **Admin API** — add/remove/enable/disable/test proxies, per-IP counters.
- **Key-protected** — your gateway requires its own Bearer key; the upstream
  stays keyless.
- **Payload guards** — clamps `max_tokens` to the upstream cap, enforces the
  1MB body limit, 130s timeout, normalizes the model name.
- **Tiny footprint** — FastAPI + httpx, SQLite-free, config is a JSON file.

## Quick start

```bash
curl https://api.apisfreellm.com/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"free-ai","messages":[{"role":"user","content":"Say hello"}]}'
```

(That is the raw upstream. The gateway speaks the same shape — you only change
`base_url` and add your own key.)

## Install

```bash
git clone https://github.com/arminzr/rotating-llm-gateway.git
cd rotating-llm-gateway
sudo bash install.sh          # -> /opt/rotating-llm-gateway + systemd service
```

The installer creates a venv, generates an API key into `.env`, installs and
starts the systemd unit, and prints your key. Override the directory with
`INSTALL_DIR=/srv/rlg sudo -E bash install.sh`.

## Client usage

```bash
KEY=<your GATEWAY_API_KEY>

curl http://127.0.0.1:8893/v1/chat/completions \
  -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"free-ai","messages":[{"role":"user","content":"Hi"}]}'
```

Streaming works the same with `"stream": true` — chunks pass through as
OpenAI-style SSE ending with `data: [DONE]`.

Any OpenAI SDK works:

```python
from openai import OpenAI
client = OpenAI(base_url="http://127.0.0.1:8893/v1", api_key=KEY)
client.chat.completions.create(model="free-ai",
    messages=[{"role": "user", "content": "Hello"}])
```

## Managing the proxy pool

```bash
KEY=<your GATEWAY_API_KEY>
G=http://127.0.0.1:8893

# add proxies (any socks5/http URL, auth supported)
curl -X POST $G/admin/proxies -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"urls":["socks5://user:pass@host:1080","http://host:3128"]}'

# add the server's own direct egress as one pool entry
curl -X POST $G/admin/proxies -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" -d '{"url":null}'

# inspect counters (requests, 429s, errors, cooldowns)
curl $G/admin/proxies -H "Authorization: Bearer $KEY"

# enable / disable / live-test an entry
curl -X POST $G/admin/proxies/p2/enable  -H "Authorization: Bearer $KEY"
curl -X POST $G/admin/proxies/p2/disable -H "Authorization: Bearer $KEY"
curl -X POST $G/admin/proxies/p2/test    -H "Authorization: Bearer $KEY"

# remove
curl -X DELETE $G/admin/proxies/p2 -H "Authorization: Bearer $KEY"
```

At startup the gateway auto-detects local SOCKS tunnels on ports 1089/1080 and
adds whatever `EXTRA_PROXIES` lists in `.env`, plus the direct egress. The pool
state (stats and cooldowns) survives restarts in `config/proxies.json`.

## Configuration (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `UPSTREAM_BASE` | `https://api.apisfreellm.com` | upstream root (no `/v1`) |
| `GATEWAY_API_KEY` | generated | key your clients must send |
| `LISTEN_PORT` | `8893` | uvicorn port |
| `POOL_PATH` | `config/proxies.json` | pool persistence file |
| `ENABLE_HEALTHCHECK` | `1` | background IP recovery loop |
| `ENABLE_AUTOPOOL` | `1` | auto-add direct + local tunnels |
| `EXTRA_PROXIES` | empty | comma-separated proxy URLs |

## Endpoints

| Method | Path | Auth | Description |
|---|---|---|---|
| GET | `/health` | none | gateway + pool status |
| GET | `/v1/models` | key | model list |
| POST | `/v1/chat/completions` | key | chat, stream + non-stream |
| POST | `/v1/completions` | key | plain completion |
| GET | `/ask?q=...` | key | one-shot plain-text answer |
| GET/POST/DELETE | `/admin/proxies...` | key | pool management |

## Tests

```bash
cd /opt/rotating-llm-gateway
.venv/bin/python -m pytest tests -q
```

11 tests cover pool rotation, spacing, cooldown tiers, daily-429 handling,
auth, streaming passthrough, 429 proxy-switching, admin lifecycle and payload
clamping.

## Putting it behind TLS

Run the gateway on loopback and terminate TLS with your own reverse proxy
(nginx, Caddy, Traefik). Disable proxy buffering for SSE:

```nginx
location / {
    proxy_pass http://127.0.0.1:8893;
    proxy_buffering off;
    proxy_read_timeout 600s;
}
```

## Notes & limits

- Text in, text out — the upstream has no vision/audio/embeddings endpoints.
- Upstream context window is 32K tokens; answers cap at 16K tokens.
- The upstream is stateless: send the full conversation each call.
- One healthy IP ≈ 1 rps / 2 parallel / 10K requests per day. Scale by adding
  IPs, not threads.

## License

MIT — see [LICENSE](LICENSE).


---

# راهنمای فارسی — Rotating LLM Gateway

یک گیت‌وی خودمیزبانِ سازگار با OpenAI است که جلوی یک API رایگان و بدون کلید
([APIsFreeLLM](https://apisfreellm.com)) می‌نشیند و ترافیک را بین یک استخر از
IPهای پراکسی می‌چرخاند؛ به این ترتیب محدودیت‌های per-IP سرویس بالا به نسبت
تعداد IPهای سالمِ استخر ضرب می‌شوند.

> محدودیت بالادست (هر IP): ۱ درخواست در ثانیه، ۲ درخواست موازی، ۱۰هزار درخواست
> یا ۱۰میلیون توکن در روز (ریست ساعت ۰۰:۰۰ UTC). با N عدد IP سالم، تقریباً
> N برابرِ این سهمیه را به‌صورت شفاف در اختیار داری.

## امکانات

- **سطح API سازگار با OpenAI** — مسیرهای `/v1/chat/completions` (استریم SSE و
  غیراستریم)، `/v1/completions`، `/v1/models` و یک مسیر یک‌خطی
  `GET /ask?q=...` برای اسکریپت‌ها.
- **موتور رعایت محدودیت هر IP** — فاصلهٔ حداقل ۱.۰۵ ثانیه و حداکثر ۲ درخواست
  موازی برای هر IP؛ درخواست‌ها به‌جای فشارِ بی‌روح، صف می‌شوند.
- **کول‌داون هوشمند** — 429 کوتاه ← ۵ ثانیه استراحت؛ 5xx ← ۳ ثانیه؛ 429ِ
  «اتمام سهمیهٔ روزانه» ← آن IP تا ریست بعدیِ ۰۰:۰۰ UTC کنار می‌رود.
- **استخر خودترمیم** — ۳ خطای شبکهٔ پیاپی، IP را غیرفعال می‌کند؛ یک حلقهٔ
  health در پس‌زمینه (هر ۶۰ ثانیه) IPهای به‌سربرگشته را دوباره فعال می‌کند.
- **ریترای بین پراکسی‌ها** — تا ۴ تلاش روی IPهای *مختلف* با backoff نمایی و
  کمی جیتر.
- **API مدیریت** — افزودن/حذف/فعال/غیرفعال/تست پراکسی‌ها به‌همراه شمارندهٔ هر IP.
- **محافظت با کلید** — گیت‌وی خودت کلید Bearer می‌خواهد؛ سرویس بالا‌دستی
  بدون‌کلید می‌ماند.
- **محافظ payload** — محدود کردن `max_tokens` به سقف بالا‌دستی، چک سقف ۱MB بدنه،
  تایم‌اوت ۱۳۰ ثانیه و نرمال‌سازی نام مدل.
- **حجم کم** — فقط FastAPI و httpx، بدون دیتابیس؛ پیکربندی یک فایل JSON است.

## نصب سریع

```bash
git clone https://github.com/arminzr/rotating-llm-gateway.git
cd rotating-llm-gateway
sudo bash install.sh          # نصب در /opt/rotating-llm-gateway + سرویس systemd
```

نصب‌کننده venv می‌سازد، یک کلید API در `.env` تولید می‌کند، یونیت systemd را
نصب و اجرا می‌کند و کلید را چاپ می‌کند. برای مسیر دلخواه:
`INSTALL_DIR=/srv/rlg sudo -E bash install.sh`

## استفاده از سمت کلاینت

```bash
KEY=<کلید GATEWAY_API_KEY>

curl http://127.0.0.1:8893/v1/chat/completions \
  -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"free-ai","messages":[{"role":"user","content":"سلام"}]}'
```

استریم هم همان است؛ کافی است `"stream": true` بدهی — چانک‌ها به شکل SSE
استاندارد OpenAI می‌آیند و با `data: [DONE]` تمام می‌شوند.

هر SDK سازگار با OpenAI هم کار می‌کند؛ فقط `base_url` را عوض کن و کلید خودت را
بده.

## مدیریت استخر پراکسی

```bash
KEY=<کلید>
G=http://127.0.0.1:8893

# افزودن پراکسی (socks5/http، با یا بدون احراز)
curl -X POST $G/admin/proxies -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"urls":["socks5://user:pass@host:1080","http://host:3128"]}'

# افزودن خروجی مستقیم خود سرور به‌عنوان یک عضو استخر
curl -X POST $G/admin/proxies -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" -d '{"url":null}'

# دیدن شمارنده‌ها (درخواست، 429، خطا، کول‌داون)
curl $G/admin/proxies -H "Authorization: Bearer $KEY"

# فعال/غیرفعال/تست زندهٔ یک عضو
curl -X POST $G/admin/proxies/p2/enable  -H "Authorization: Bearer $KEY"
curl -X POST $G/admin/proxies/p2/disable -H "Authorization: Bearer $KEY"
curl -X POST $G/admin/proxies/p2/test    -H "Authorization: Bearer $KEY"

# حذف
curl -X DELETE $G/admin/proxies/p2 -H "Authorization: Bearer $KEY"
```

هنگام استارت، گیت‌وی تونل‌های SOCKS محلی روی پورت‌های ۱۰۸۹/۱۰۸۰ را خودکار
پیدا می‌کند، `EXTRA_PROXIES` از `.env` را اضافه می‌کند و خروجی مستقیم را هم به
استخر می‌گذارد. وضعیت استخر (آمار و کول‌داون‌ها) در `config/proxies.json`
می‌ماند و از ری‌استارت جان سالم به‌در می‌برد.

## پیکربندی (`.env`)

| متغیر | پیش‌فرض | توضیح |
|---|---|---|
| `UPSTREAM_BASE` | `https://api.apisfreellm.com` | ریشهٔ بالا‌دستی (بدون `/v1`) |
| `GATEWAY_API_KEY` | خودکار تولید می‌شود | کلیدی که کلاینت‌ها می‌فرستند |
| `LISTEN_PORT` | `8893` | پورت uvicorn |
| `POOL_PATH` | `config/proxies.json` | فایل ذخیرهٔ استخر |
| `ENABLE_HEALTHCHECK` | `1` | حلقهٔ بازیابی IPها |
| `ENABLE_AUTOPOOL` | `1` | افزودن خودکار خروجی مستقیم و تونل‌های محلی |
| `EXTRA_PROXIES` | خالی | لیست پراکسی‌ها با کاما |

## تست‌ها

```bash
cd /opt/rotating-llm-gateway
.venv/bin/python -m pytest tests -q
```

۱۱ تست، چرخش استخر، فاصله‌گذاری، سطوح کول‌داون، مدیریت 429 روزانه، احراز،
پاس‌ترو استریم، سوئیچ پراکسی روی 429، چرخهٔ مدیریت ادمین و محدودسازی payload
را پوشش می‌دهند.

## TLS و امنیت

گیت‌وی روی loopback گوش می‌دهد؛ TLS را با nginx/Caddy/Traefik خودت.terminate
کن. برای SSE حتماً `proxy_buffering off` بگذار. کلید گیت‌وی را فقط با کلاینت‌های
خودت به اشتراک بگذار.

## نکات و محدودیت‌ها

- ورودی و خروجی فقط متن است؛ بالا‌دستی vision/صدا/embeddings ندارد.
- پنجرهٔ کانتکست بالا‌دستی ۳۲K توکن و سقف پاسخ ۱۶K توکن است.
- بالا‌دستی stateless است؛ کل مکالمه را در هر فراخوانی بفرست.
- هر IP سالم ≈ ۱ rps / ۲ موازی / ۱۰K درخواست در روز. با IP زیاد کن، نه با thread.

## مجوز

MIT — فایل [LICENSE](LICENSE).
