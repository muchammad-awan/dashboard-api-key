#!/usr/bin/env python3
"""Dashboard API Key - semua kuota & saldo API key dalam satu dashboard. Hanya library bawaan Python 3.8+."""
import argparse, csv, html, json, os, threading, time, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output"


class Err(Exception):
    """Pesan error aman ditampilkan (tidak pernah berisi key)."""


def load_env():
    p = ROOT / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip("\"'"))


def need_key(acc):
    k = os.environ.get(acc.get("env", ""), "")
    if not k:
        raise Err(f"Variabel {acc.get('env') or '(env belum diisi di config.json)'} kosong di .env")
    return k


def call(url, headers=None, body=None):
    h = {"User-Agent": "dashboard-api-key/1.0", **(headers or {})}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data, h), timeout=15) as r:
            code, hd, raw = r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        code, hd, raw = e.code, e.headers, e.read()
    except Exception as e:
        raise Err(f"Tidak bisa terhubung ({type(e).__name__})")
    if code in (401, 403):
        raise Err(f"Key ditolak (HTTP {code})")
    if code >= 400 and code != 429:
        raise Err(f"Layanan membalas HTTP {code}")
    try:
        js = json.loads(raw)
    except Exception:
        js = {}
    return code, hd, js


def bearer(k):
    return {"Authorization": "Bearer " + k}


def reset_txt(v):
    try:
        d = datetime.fromtimestamp(v) if isinstance(v, (int, float)) else \
            datetime.fromisoformat(v.replace("Z", "+00:00")).astimezone()
        return "reset " + d.strftime("%d/%m %H:%M")
    except Exception:
        return ""


CHECKERS = {}


def checker(name):
    def deco(f):
        CHECKERS[name] = f
        return f
    return deco


@checker("openrouter")
def _openrouter(a):
    d = call("https://openrouter.ai/api/v1/key", bearer(need_key(a)))[2].get("data", {})
    rows = []
    if d.get("limit"):
        rem, lim = d.get("limit_remaining") or 0, d["limit"]
        rows.append(dict(window="Kredit key", pct=100 * rem / lim, detail=f"sisa ${rem:.2f} dari ${lim:.2f}"))
    else:
        rows.append(dict(window="Pemakaian", pct=None, detail=f"${d.get('usage', 0):.2f} terpakai (tanpa batas)"))
    f = d.get("free_model_daily_requests")
    if isinstance(f, dict) and f.get("limit"):
        rows.append(dict(window="Model gratis harian", pct=100 * f["remaining"] / f["limit"],
                         detail=f"sisa {f['remaining']} dari {f['limit']}"))
    return rows


@checker("deepseek")
def _deepseek(a):
    b = (call("https://api.deepseek.com/user/balance", bearer(need_key(a)))[2].get("balance_infos") or [{}])[0]
    return [dict(window="Saldo", pct=None, detail=f"{b.get('total_balance', '?')} {b.get('currency', '')}".strip())]


@checker("moonshot")
def _moonshot(a):
    d = call("https://api.moonshot.ai/v1/users/me/balance", bearer(need_key(a)))[2].get("data", {})
    return [dict(window="Saldo", pct=None, detail=str(d.get("available_balance", "?")))]


def hdr_rows(hd, lim_fmt, rem_fmt):
    rows = []
    for res, label in (("requests", "Request"), ("tokens", "Token")):
        lim, rem = hd.get(lim_fmt.format(res)), hd.get(rem_fmt.format(res))
        try:
            if lim and rem and float(lim) > 0:
                rows.append(dict(window=label, pct=100 * float(rem) / float(lim), detail=f"sisa {rem} dari {lim}"))
        except ValueError:
            pass
    return rows or [dict(window="Status", pct=None, detail="Key valid (info limit tidak tersedia)")]


@checker("groq")
def _groq(a):
    body = {"model": a.get("model", "llama-3.1-8b-instant"), "max_tokens": 1,
            "messages": [{"role": "user", "content": "hi"}]}
    hd = call("https://api.groq.com/openai/v1/chat/completions", bearer(need_key(a)), body)[1]
    return hdr_rows(hd, "x-ratelimit-limit-{}", "x-ratelimit-remaining-{}")


@checker("anthropic")
def _anthropic(a):  # count_tokens gratis, tetap mengembalikan header rate limit
    body = {"model": a.get("model", "claude-haiku-5-5"), "messages": [{"role": "user", "content": "hi"}]}
    h = {"x-api-key": need_key(a), "anthropic-version": "2023-06-01"}
    hd = call("https://api.anthropic.com/v1/messages/count_tokens", h, body)[1]
    return hdr_rows(hd, "anthropic-ratelimit-{}-limit", "anthropic-ratelimit-{}-remaining")


@checker("claude_code")  # EKSPERIMENTAL: endpoint tidak resmi
def _claude_code(a):
    p = Path(a.get("path") or Path.home() / ".claude" / ".credentials.json")
    try:
        tok = json.loads(p.read_text(encoding="utf-8"))["claudeAiOauth"]["accessToken"]
    except Exception:
        raise Err("Login Claude Code tidak ditemukan (jalankan `claude`, lalu /login)")
    js = call("https://api.anthropic.com/api/oauth/usage", {**bearer(tok), "anthropic-beta": "oauth-2025-04-20"})[2]
    rows = [dict(window=lb, pct=100 - float(js[k].get("utilization") or 0), detail=reset_txt(js[k].get("resets_at")))
            for k, lb in (("five_hour", "Sesi 5 jam"), ("seven_day", "Mingguan")) if js.get(k)]
    if not rows:
        raise Err("Format respons tidak dikenali")
    return rows


@checker("codex")  # EKSPERIMENTAL: endpoint tidak resmi
def _codex(a):
    p = Path(a.get("path") or Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "auth.json")
    try:
        t = json.loads(p.read_text(encoding="utf-8"))["tokens"]
        h = bearer(t["access_token"])
    except Exception:
        raise Err("Login Codex tidak ditemukan (jalankan `codex login`)")
    if t.get("account_id"):
        h["ChatGPT-Account-ID"] = t["account_id"]
    rl = call("https://chatgpt.com/backend-api/wham/usage", h)[2].get("rate_limit") or {}
    rows = []
    for w in (rl.get("primary_window"), rl.get("secondary_window")):
        if w:
            jam = round(w["limit_window_seconds"] / 3600)
            rows.append(dict(window="Mingguan" if jam == 168 else f"{jam} jam",
                             pct=100 - w["used_percent"], detail=reset_txt(w.get("reset_at"))))
    if not rows:
        raise Err("Format respons tidak dikenali")
    return rows


# Provider tanpa API kuota resmi: hanya cek key masih valid
VALIDATE = {
    "openai": ("https://api.openai.com/v1/models", bearer),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/models", lambda k: {"x-goog-api-key": k}),
    "xai": ("https://api.x.ai/v1/models", bearer),
    "mistral": ("https://api.mistral.ai/v1/models", bearer),
}


def _validator(a, url, hf):
    code = call(url, hf(need_key(a)))[0]
    return [dict(window="Status", pct=None, detail="Key valid" + (" (sedang kena rate limit)" if code == 429 else ""))]


for _n, (_u, _h) in VALIDATE.items():
    CHECKERS[_n] = partial(_validator, url=_u, hf=_h)


def check(acc):
    r = dict(name=acc.get("name") or acc.get("provider", "?"), provider=acc.get("provider", "?"), rows=[], error=None)
    try:
        f = CHECKERS.get(r["provider"])
        if not f:
            raise Err("Provider tidak dikenal: " + r["provider"])
        r["rows"] = f(acc)
    except Err as e:
        r["error"] = str(e)
    except Exception as e:
        r["error"] = f"Gagal membaca respons ({type(e).__name__})"
    return r


CSS = """:root{--bg:#f5f6f8;--card:#fff;--tx:#1b1f24;--mu:#6b7280;--ln:#e5e7eb;--ok:#16a34a;--warn:#d97706;--bad:#dc2626;--na:#94a3b8}
@media(prefers-color-scheme:dark){:root{--bg:#0f1216;--card:#181c22;--tx:#e8eaed;--mu:#9aa3af;--ln:#2a313a}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--tx);font:15px/1.45 system-ui,sans-serif;padding:20px}
main{max-width:1100px;margin:auto}h1{margin:0 0 4px;font-size:22px}.sub{color:var(--mu);margin:0 0 18px;font-size:13px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(270px,1fr));gap:14px}
.card{background:var(--card);border:1px solid var(--ln);border-radius:12px;padding:14px 16px}
h2{margin:0 0 10px;font-size:16px;display:flex;align-items:center;gap:8px}h2 em{margin-left:auto;font-size:11px;color:var(--mu);font-style:normal}
.dot{width:9px;height:9px;border-radius:50%;background:var(--ok)}.dot.bad{background:var(--bad)}
.row{margin-top:10px}.top{display:flex;justify-content:space-between;font-size:13px}.bar{height:7px;background:var(--ln);border-radius:9px;margin:5px 0;overflow:hidden}
.bar i{display:block;height:100%}.ok{background:var(--ok)}.warn{background:var(--warn)}.bad{background:var(--bad)}.na{background:var(--na)}
small{color:var(--mu)}.err{color:var(--bad);margin:0;font-size:13px}"""


def level(p):
    return "na" if p is None else "bad" if p <= 10 else "warn" if p <= 30 else "ok"


def render(results, refresh):
    e, cards = html.escape, []
    for r in results:
        body = f'<p class="err">{e(r["error"])}</p>' if r["error"] else ""
        for w in r["rows"]:
            p = w["pct"]
            bar = f'<div class="bar"><i class="{level(p)}" style="width:{max(0, min(100, p)):.0f}%"></i></div>' if p is not None else ""
            body += (f'<div class="row"><div class="top"><span>{e(w["window"])}</span><b>{"•" if p is None else f"{p:.0f}%"}</b></div>'
                     f'{bar}<small>{e(w["detail"])}</small></div>')
        cards.append(f'<section class="card"><h2><i class="dot {"bad" if r["error"] else ""}"></i>{e(r["name"])}'
                     f'<em>{e(r["provider"])}</em></h2>{body}</section>')
    low = sum(1 for r in results if r["error"] or any(w["pct"] is not None and w["pct"] <= 30 for w in r["rows"]))
    now = datetime.now().strftime("%d/%m/%Y %H:%M")
    return (f'<!doctype html><html lang="id"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<meta http-equiv="refresh" content="{refresh * 60}"><title>Dashboard API Key</title><style>{CSS}</style></head><body><main>'
            f'<h1>Dashboard API Key</h1><p class="sub">Diperbarui {now} · {len(results)} akun · {low} perlu perhatian</p>'
            f'<div class="grid">{"".join(cards)}</div></main></body></html>')


def generate(cfg_path):
    cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
    accounts = cfg.get("accounts", [])
    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(check, accounts))
    OUT.mkdir(exist_ok=True)
    refresh = int(cfg.get("refresh_minutes", 30))
    (OUT / "index.html").write_text(render(results, refresh), encoding="utf-8")
    new = not (OUT / "history.csv").exists()
    with open(OUT / "history.csv", "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["waktu", "akun", "jendela", "sisa_persen"])
        now = datetime.now().isoformat(timespec="seconds")
        for r in results:
            for x in r["rows"]:
                w.writerow([now, r["name"], x["window"], "" if x["pct"] is None else round(x["pct"], 1)])
    return refresh, results


def main():
    ap = argparse.ArgumentParser(description="Dashboard API Key")
    ap.add_argument("--config", default=str(ROOT / "config.json"))
    ap.add_argument("--serve", action="store_true", help="jalankan web server + perbarui otomatis")
    ap.add_argument("--host", default="127.0.0.1", help="pakai 0.0.0.0 agar bisa dibuka dari HP (satu WiFi)")
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()
    if not Path(a.config).exists():
        raise SystemExit("config.json belum ada. Salin config.example.json menjadi config.json lalu edit.")
    load_env()
    refresh, _ = generate(a.config)
    print("Dashboard dibuat:", OUT / "index.html")
    if not a.serve:
        return

    def loop():
        while True:
            time.sleep(refresh * 60)
            try:
                generate(a.config)
            except Exception as ex:
                print("Gagal memperbarui:", ex)
    threading.Thread(target=loop, daemon=True).start()

    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *x):
            pass
    print(f"Buka http://{'localhost' if a.host == '127.0.0.1' else a.host}:{a.port}/  (Ctrl+C untuk berhenti)")
    ThreadingHTTPServer((a.host, a.port), partial(Quiet, directory=str(OUT))).serve_forever()


if __name__ == "__main__":
    main()
