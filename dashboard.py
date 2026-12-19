#!/usr/bin/env python3
"""Dashboard API Key - semua kuota & saldo API key dalam satu dashboard. Hanya library bawaan Python 3.8+."""
import argparse, base64, csv, html, json, mimetypes, os, random, re, threading, time, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from functools import partial
from urllib.parse import urlparse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output"


class Err(Exception):
    """Pesan error aman ditampilkan (tidak pernah berisi key)."""

    def __init__(self, message, *, status=None):
        super().__init__(message)
        self.status = status


def load_env():
    env = {}
    p = ROOT / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env.setdefault(k.strip(), v.strip().strip("\"'"))
    env.update(os.environ)
    return env


def need_key(acc):
    k = acc.get("_api_key", os.environ.get(acc.get("env", ""), "").strip())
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
        raise Err(f"Key ditolak (HTTP {code})", status=code)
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
    model = a.get("model") or "openai/gpt-oss-20b"
    body = {"model": model, "max_completion_tokens": 1,
            "messages": [{"role": "user", "content": "hi"}]}
    if model in ("openai/gpt-oss-20b", "openai/gpt-oss-120b"):
        body.update(reasoning_effort="low", max_completion_tokens=16)
    key = need_key(a)
    try:
        code, hd, _ = call("https://api.groq.com/openai/v1/chat/completions", bearer(key), body)
    except Err as e:
        if e.status == 401:
            env = a.get("env") or "GROQ_API_KEY"
            source = "environment server" if env in os.environ else ".env"
            raise Err(f"Key Groq ditolak (HTTP 401). Periksa {env} di {source}.") from None
        if e.status == 403:
            raise Err("Akses Groq ditolak (HTTP 403). Periksa izin proyek dan model di Groq Console.") from None
        raise
    rows = hdr_rows(hd, "x-ratelimit-limit-{}", "x-ratelimit-remaining-{}")
    if code == 429 and rows[0]["pct"] is None:
        return [dict(window="Status", pct=None, detail="Rate limit tercapai (HTTP 429)")]
    return rows


@checker("anthropic")
def _anthropic(a):  # count_tokens gratis, tetap mengembalikan header rate limit
    body = {"model": a.get("model", "claude-haiku-5-5"), "messages": [{"role": "user", "content": "hi"}]}
    h = {"x-api-key": need_key(a), "anthropic-version": "2023-06-01"}
    hd = call("https://api.anthropic.com/v1/messages/count_tokens", h, body)[1]
    return hdr_rows(hd, "anthropic-ratelimit-{}-limit", "anthropic-ratelimit-{}-remaining")


def cli_path(a):
    if a.get("path"):
        return Path(a["path"])
    if a["provider"] == "claude_code":
        return Path.home() / ".claude" / ".credentials.json"
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "auth.json"


@checker("claude_code")  # EKSPERIMENTAL: endpoint tidak resmi
def _claude_code(a):
    try:
        tok = json.loads(cli_path(a).read_text(encoding="utf-8"))["claudeAiOauth"]["accessToken"]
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
    try:
        t = json.loads(cli_path(a).read_text(encoding="utf-8"))["tokens"]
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


@checker("nvidia")
def _nvidia(a):
    rpm = a.get("rpm")
    if rpm is not None and (type(rpm) is not int or rpm < 1):
        raise Err("Isi rpm NVIDIA di config.json dengan bilangan bulat positif.")
    code, _, _ = call("https://integrate.api.nvidia.com/v1/models", bearer(need_key(a)))
    detail = "Rate limit tercapai (HTTP 429)" if code == 429 else "Katalog tersedia, key belum terverifikasi"
    rows = [dict(window="Status", pct=None, detail=detail)]
    if rpm is not None:
        rows.insert(1 if code == 429 else 0, dict(window="Batas request", pct=None, detail=f"{rpm} RPM (manual)"))
    return rows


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


def hub_image(cfg):
    """Gambar opsional untuk bagian tengah peta (config: "hub_image": "logo.png"). Dikembalikan sebagai data URI."""
    p = cfg.get("hub_image")
    if not p:
        return ""
    try:
        f = Path(p)
        f = f if f.is_absolute() else ROOT / f
        raw = f.read_bytes()
        mt = mimetypes.guess_type(f.name)[0] or ""
        if len(raw) > 2_000_000 or not mt.startswith("image/"):
            return ""
        return f"data:{mt};base64," + base64.b64encode(raw).decode()
    except Exception:
        return ""


_NAMES_LOCK = threading.Lock()


def load_names():
    """Nama tampilan kustom: {nama_asli_di_config: nama_baru}. Disimpan di output/names.json agar config.json & riwayat tidak berubah."""
    try:
        d = json.loads((OUT / "names.json").read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in d.items() if isinstance(v, str) and v.strip()} if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_name(key, name):
    with _NAMES_LOCK:
        d = load_names()
        if name:
            d[key] = name
        else:
            d.pop(key, None)
        OUT.mkdir(exist_ok=True)
        tmp = OUT / "names.json.tmp"
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, OUT / "names.json")


def load_history(days=30, cap=500):
    """Baca history.csv -> {"akun|jendela": [[epoch_ms, persen], ...]} untuk bagan. Maks `cap` titik per seri."""
    p = OUT / "history.csv"
    out = {}
    if not p.exists():
        return out
    cut = datetime.now() - timedelta(days=days)
    with open(p, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            try:
                if row["sisa_persen"] == "":
                    continue
                t = datetime.fromisoformat(row["waktu"])
                if t >= cut:
                    out.setdefault(f'{row["akun"]}|{row["jendela"]}', []).append([int(t.timestamp() * 1000), float(row["sisa_persen"])])
            except (KeyError, ValueError, TypeError):
                continue
    for k, v in out.items():
        if len(v) > cap:
            step = len(v) / cap
            out[k] = [v[int(i * step)] for i in range(cap - 1)] + [v[-1]]
    return out


TEMPLATE = r"""<!doctype html>
<html lang="id"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#0b0c12">
<title>__TITLE__</title>
<style>
:root{--ok:#22e58b;--warn:#ffc233;--bad:#ff4d67;--info:#3b9eff;--hud:#5ab0ff;--tx:#eef0ff;--mu:#8c93b3;
--s1:#161824;--s2:#1f2233;--ln:#262a3d;--trk:#2a2e42;--nbg:#181a24;--nbg2:#222534;--wad:#0f1017;--hub1:#1d2236;--hub2:#10131c;--k1:#1a1d2c;--k2:#12141f;
--mu2:#9aa0bd;--mu3:#aab0cc;--mu4:#c9cde4;--tipbg:#eef0ff;--tipfg:#1d2440;--garis:#eef0ff55;--sep:#ffffff26;--hitb:#241f4a;--hitf:#b9acff;
--hudl:#5ab0ffb3;--kb:#5ab0ff73;--shadow:#00000066;
--mono:ui-monospace,"Cascadia Mono","SFMono-Regular",Consolas,monospace}
body{--mood:var(--ok)}
body.terang{--ok:#0fa968;--warn:#d98e00;--bad:#e0314f;--info:#2a7de1;--hud:#2f6fe0;--tx:#1d2440;--mu:#69718f;
--s1:#ffffff;--s2:#eef1fb;--ln:#d9deef;--trk:#e3e7f5;--nbg:#ffffff;--nbg2:#f1f3fc;--wad:#f9faff;--hub1:#ffffff;--hub2:#e9ecff;--k1:#ffffff;--k2:#f6f7fd;
--mu2:#69718f;--mu3:#4b5578;--mu4:#3a4262;--tipbg:#1d2440;--tipfg:#ffffff;--garis:#1d244055;--sep:#1d24401f;--hitb:#eef0ff;--hitf:#4a2fc4;
--hudl:#2f6fe0cc;--kb:#2f6fe08c;--shadow:#3b3f7a22}
body.terang{background:linear-gradient(#2f6fe00d 1px,transparent 1px) 0 0/40px 40px,linear-gradient(90deg,#2f6fe00d 1px,transparent 1px) 0 0/40px 40px,
radial-gradient(700px 420px at 5% 0,#e3defc 0,transparent 65%),radial-gradient(700px 420px at 100% 0,#d7f0fa 0,transparent 60%),
radial-gradient(700px 500px at 60% 100%,#fbeadf 0,transparent 60%),#f3f5fc}
body.terang .node,body.terang .kc,body.terang .kt{box-shadow:0 4px 14px color-mix(in srgb,var(--w) 22%,transparent)}
body.terang .hub{box-shadow:0 0 18px color-mix(in srgb,var(--mood) 40%,transparent)}
body.terang .orbit-wadah{background:radial-gradient(#2f6fe01f 1px,transparent 1px) 0 0/28px 28px,var(--wad)}
body.terang dialog#detail{box-shadow:0 30px 80px #1d244055}
body.terang .gd .gline{filter:none}
#tema{margin-left:auto}body.hp #tema{margin-left:0}
body[data-mood=waspada]{--mood:var(--warn)}body[data-mood=kritis]{--mood:var(--bad)}
*{box-sizing:border-box}html{color-scheme:dark}
body{margin:0;min-height:100vh;padding:28px 16px 48px;color:var(--tx);font:15px/1.45 "Segoe UI Variable","Segoe UI",system-ui,sans-serif;
background:linear-gradient(#5ab0ff0a 1px,transparent 1px) 0 0/40px 40px,linear-gradient(90deg,#5ab0ff0a 1px,transparent 1px) 0 0/40px 40px,
radial-gradient(700px 420px at 5% 0,#1d1742 0,transparent 65%),radial-gradient(700px 420px at 100% 0,#0a2a38 0,transparent 60%),
radial-gradient(700px 500px at 60% 100%,#2a1c12 0,transparent 60%),#0b0c12}
main{max-width:1060px;margin:auto}
button{font:inherit;color:inherit;text-align:left;cursor:pointer;border:0;background:none;padding:0}
.sub{color:var(--mu);font-size:13px}
.unit{display:flex;align-items:center;gap:8px;font:600 11px/1 var(--mono);letter-spacing:.18em;text-transform:uppercase;color:var(--hud)}
.unit .sep{width:22px;height:1px;background:currentColor;opacity:.5}
.led{display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--mood);box-shadow:0 0 10px var(--mood);animation:kedip 1.6s ease-in-out infinite}
h1{margin:8px 0 0;font-size:38px;line-height:1.02;font-weight:900;letter-spacing:.04em;text-transform:uppercase;transform:skewX(-9deg);transform-origin:left bottom}
.h1a{margin-right:.32em;font-weight:700}
.h1b{background:linear-gradient(90deg,#2f6fe0,#6a3df0 55%,#e63b57);-webkit-background-clip:text;background-clip:text;color:transparent;filter:drop-shadow(0 0 14px #5ab0ff66)}
.h1garis{width:min(300px,70%);height:4px;margin:10px 0 8px;background:repeating-linear-gradient(90deg,var(--hud) 0 16px,transparent 16px 20px);clip-path:polygon(0 0,100% 0,calc(100% - 8px) 100%,0 100%)}
.kotak{position:relative;background:linear-gradient(160deg,var(--k1),var(--k2));border:1px solid var(--kb);padding:16px 20px;
clip-path:polygon(0 0,calc(100% - 14px) 0,100% 14px,100% 100%,14px 100%,0 calc(100% - 14px))}
.kotak:before,.kotak:after{content:"";position:absolute;width:12px;height:12px;border:2px solid var(--hud);pointer-events:none}
.kotak:before{left:6px;top:6px;border-right:0;border-bottom:0}.kotak:after{right:6px;bottom:6px;border-left:0;border-top:0}
.ringkas{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:14px;margin-top:18px}
.ringkas .besar{font-size:21px;font-weight:750;overflow-wrap:anywhere;margin:2px 0}
.ringkas .sub:first-child{font:600 10px/1.2 var(--mono);letter-spacing:.16em;text-transform:uppercase;color:var(--hud)}
.alat{display:flex;gap:10px;flex-wrap:wrap;margin-top:18px}
.pil{display:flex;gap:4px;padding:4px;background:var(--s1);border:1px solid var(--ln);border-radius:6px;flex-wrap:wrap}
.pil button{padding:6px 14px;border-radius:4px;text-transform:uppercase;letter-spacing:.06em;font-size:12px;font-weight:600;color:var(--mu);text-align:center}
.pil button:hover{background:var(--s2)}.pil button.on{background:linear-gradient(90deg,#2f6fe0,#6a3df0);color:#fff}
.pil button:disabled{opacity:.65;cursor:wait}
#refreshStatus:empty{display:none}
#gaya{display:none}body.hp.om #gaya{display:flex}
body.om #rentang,body.om #urut,body.hp.om #saring{display:none}
.ikon{display:inline-grid;place-items:center;width:18px;height:18px;margin-right:6px;border-radius:5px;font:800 9px/1 var(--mono);color:#fff;vertical-align:-3px}
.bar{height:4px;margin-top:6px;border-radius:2px;background:var(--trk);overflow:hidden;-webkit-mask:repeating-linear-gradient(90deg,#000 0 6px,transparent 6px 8px);mask:repeating-linear-gradient(90deg,#000 0 6px,transparent 6px 8px)}
.bar i{display:block;height:100%;background:var(--w)}
.orbit-wadah{position:relative;margin-top:18px;overflow-x:auto;border:1px solid #5ab0ff33;border-radius:8px;background:radial-gradient(#5ab0ff22 1px,transparent 1px) 0 0/28px 28px,var(--wad);box-shadow:0 18px 40px var(--shadow)}
body.hp .orbit-wadah{overflow:hidden}
.orbit{position:relative;min-width:720px;height:740px}
.orbit>svg{position:absolute;inset:0;width:100%;height:100%}
.orbit .radar{stroke:var(--hud);stroke-opacity:.22;stroke-width:1;animation:alir 9s linear infinite}
.alir{stroke-dasharray:10 7;animation:alir .9s linear infinite}
.hudl{position:absolute;z-index:2;pointer-events:none;font:600 10px/1 var(--mono);letter-spacing:.2em;text-transform:uppercase;color:var(--hudl)}
.hudl:before{content:"\25C6  ";opacity:.7}
.hudl.ha{left:18px;top:16px}.hudl.hb{right:18px;top:16px;text-align:right}
.hudl.hc{left:18px;bottom:16px}.hudl.hd{right:18px;bottom:16px;text-align:right;color:var(--mood)}
.node{position:absolute;transform:translate(-50%,-50%);width:158px;padding:8px 10px 9px;border-radius:6px;background:var(--nbg);border:1px solid var(--w);
box-shadow:0 0 14px color-mix(in srgb,var(--w) 50%,transparent);font-size:12px;line-height:1.35;z-index:1}
.node:hover{background:var(--nbg2)}
.node:before{content:"";position:absolute;left:12px;right:12px;top:-5px;height:4px;background:repeating-linear-gradient(90deg,var(--w) 0 6px,transparent 6px 9px);opacity:.75;clip-path:polygon(0 100%,4px 0,calc(100% - 4px) 0,100% 100%)}
.node:after{content:"";position:absolute;right:10px;bottom:-5px;width:44px;height:4px;background:var(--w);opacity:.6;clip-path:polygon(0 0,100% 0,calc(100% - 4px) 100%,4px 100%)}
.node .nm{display:block;overflow-wrap:anywhere;font-size:11.5px}
.node .br{display:flex;align-items:baseline;gap:6px;margin-top:3px}
.node strong{font-size:19px;line-height:1;color:var(--w);font-variant-numeric:tabular-nums}
.node strong.tx{font-size:13px;line-height:1.25}
.node small{color:var(--mu2);font-weight:600}
.node.salah small,.node.pasif small.st{color:var(--w)}
.node .errtxt{margin-top:3px;color:var(--mu2);font-size:10.5px;overflow-wrap:anywhere}
.jw{display:grid;gap:7px;margin-top:6px}
.jb+.jb{padding-top:7px;border-top:1px dashed var(--sep)}
.jb1{display:flex;justify-content:space-between;align-items:baseline;gap:6px}
.jl{min-width:0;overflow-wrap:anywhere;color:var(--mu4);font-size:11px}
.jb1 strong{font-size:15px;color:var(--w);font-variant-numeric:tabular-nums}.jd{color:var(--mu2);font-size:11px;text-align:right}
.jb .bar{margin-top:3px}
.pusat{position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);text-align:center;font-weight:800;letter-spacing:2px;z-index:1}
.potret{display:block;position:relative;width:fit-content;margin:0 auto}
.pusat .potret:before,.pusat .potret:after{content:"";position:absolute;left:50%;top:66px;border-radius:50%;pointer-events:none}
.pusat .potret:before{width:166px;height:166px;margin:-83px 0 0 -83px;border:1px dashed color-mix(in srgb,var(--mood) 60%,transparent);animation:putar 22s linear infinite}
.pusat .potret:after{width:192px;height:192px;margin:-96px 0 0 -96px;border:2px solid transparent;border-top-color:var(--mood);border-bottom-color:var(--mood);opacity:.55;animation:putar 8s linear infinite reverse}
.hub{display:flex;align-items:center;justify-content:center;width:132px;height:132px;border-radius:50%;overflow:hidden;background:radial-gradient(circle at 50% 35%,#fff 0,#e9ecff 100%);
border:3px solid var(--mood);box-shadow:0 0 26px color-mix(in srgb,var(--mood) 55%,transparent)}
.hub.def{background:radial-gradient(circle at 50% 35%,var(--hub1) 0,var(--hub2) 100%);color:var(--mood)}
.hub.def svg{width:44%;height:44%;flex:none}
.hub img{width:100%;height:100%;object-fit:contain;padding:12%}
body[data-mood=normal] .hub{animation:napas 4.5s ease-in-out infinite}
body[data-mood=kritis] .hub{animation:gemetar .45s linear infinite}
.alarm{position:absolute;top:-8px;right:-8px;min-width:22px;height:22px;padding:0 5px;border-radius:4px;background:var(--mood);color:#10131c;font:900 13px/22px var(--mono);text-align:center;box-shadow:0 0 12px var(--mood);animation:kedip .8s steps(2) infinite;z-index:2}
.lbl{display:inline-block;margin-top:10px;padding:3px 14px;border-radius:99px;background:var(--s1);border:1px solid var(--ln);font-size:11px;letter-spacing:3px;text-transform:uppercase}
.mood{display:block;margin-top:7px;font:600 10px/1 var(--mono);letter-spacing:.22em;text-transform:uppercase;color:var(--mood)}
.mood:before{content:"\25AE  "}
/* gaya HP: tangga & bagan */
.legenda{display:flex;gap:14px;justify-content:center;flex-wrap:wrap;padding:12px 8px 0;font-size:12px;color:var(--mu3)}
.legenda i{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:5px;background:var(--w);box-shadow:0 0 8px var(--w)}
.tangga,.pohon{padding:14px 12px 12px}
.akar2{display:flex;flex-direction:column;align-items:center;gap:8px;margin-bottom:12px}
.akar2 .hub{width:72px;height:72px}.akar2 .mood{margin-top:0}.akar2 .lbl{margin-top:0}
.akar{display:flex;align-items:center;gap:14px;margin-bottom:12px}
.akar .hub{width:64px;height:64px}.akar .potret{margin:0;flex:none}
.akt b{display:block;font-size:17px;letter-spacing:3px;text-transform:uppercase}.akt small{color:var(--mu)}.akt small .mood{display:inline}
.baris{position:relative;display:grid;grid-template-columns:1fr 1fr;gap:0 32px;margin-bottom:12px}
.baris:before{content:"";position:absolute;left:50%;margin-left:-1.5px;top:-12px;bottom:-12px;width:3px;border-radius:3px;background:repeating-linear-gradient(to bottom,var(--w) 0 9px,transparent 9px 15px);background-size:3px 15px;filter:drop-shadow(0 0 4px var(--w));animation:turun .8s linear infinite}
.baris.akhir:before{bottom:50%}.baris.salah:before{animation:none;opacity:.7}
.kc{position:relative;display:block;width:100%;min-width:0;padding:10px 12px;border-radius:8px;background:var(--s1);border:1px solid var(--w);box-shadow:0 0 14px color-mix(in srgb,var(--w) 40%,transparent);font-size:11px}
.kc.kiri:after,.kc.kanan:before{content:"";position:absolute;top:50%;width:17px;height:3px;margin-top:-1px;background:repeating-linear-gradient(to right,var(--w) 0 9px,transparent 9px 15px);background-size:15px 3px;filter:drop-shadow(0 0 4px var(--w))}
.kc.kiri:after{right:-17px;animation:kiri .8s linear infinite}.kc.kanan:before{left:-17px;animation:kanan .8s linear infinite}
.kc.salah:after,.kc.salah:before{animation:none;opacity:.7}
.kc1{display:flex;align-items:center;font-weight:700;font-size:12px;overflow-wrap:anywhere}
.kc2{display:flex;justify-content:space-between;align-items:baseline;gap:6px;margin-top:6px}
.kc2 strong{font-size:26px;line-height:1;color:var(--w);font-variant-numeric:tabular-nums}
.kc2 .st,.kt1 .st,.kt2 .st{color:var(--w);font-weight:700}
.kc.pasif .st,.pasif .kt1 .st{color:var(--mu);font-weight:600}
.kc small{display:block;margin-top:4px;color:var(--mu2)}
.cabang{position:relative;margin:0 0 12px 60px}
.cabang:before{content:"";position:absolute;left:-29px;top:-12px;bottom:-12px;width:3px;border-radius:3px;background:repeating-linear-gradient(to bottom,var(--w) 0 9px,transparent 9px 15px);background-size:3px 15px;filter:drop-shadow(0 0 4px var(--w));animation:turun .8s linear infinite}
.cabang:after{content:"";position:absolute;left:-28px;top:50%;width:28px;height:3px;margin-top:-1px;background:repeating-linear-gradient(to right,var(--w) 0 9px,transparent 9px 15px);background-size:15px 3px;filter:drop-shadow(0 0 4px var(--w));animation:kanan .8s linear infinite}
.cabang.akhir:before{bottom:50%}.cabang.salah:before,.cabang.salah:after{animation:none;opacity:.7}
.kt{display:block;width:100%;padding:10px 14px;border-radius:8px;background:var(--s1);border:1px solid var(--w);box-shadow:0 0 14px color-mix(in srgb,var(--w) 40%,transparent);font-size:12px}
.kt1{display:flex;justify-content:space-between;align-items:center;gap:8px}
.kt1 b{font-size:14px;display:flex;align-items:center;min-width:0;overflow-wrap:anywhere}
.kt1 strong{font-size:26px;line-height:1;color:var(--w);font-variant-numeric:tabular-nums}
.kt2{display:flex;justify-content:space-between;gap:8px;margin-top:4px;color:var(--mu2)}.kt2 .st{white-space:nowrap}
/* mode kartu */
h2{display:flex;align-items:center;margin:30px 0 12px;font:600 13px/1.3 var(--mono);text-transform:uppercase;letter-spacing:.16em;color:var(--mu3)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:16px}
.card{padding:18px;min-width:0;overflow:hidden;cursor:pointer;transition:transform .18s}
.card:hover,.card:focus-visible{transform:translateY(-4px);outline:none}
.card.kotak:before{left:0;top:0;right:0;width:auto;height:5px;border:0;background:var(--w);-webkit-mask:repeating-linear-gradient(90deg,#000 0 12px,transparent 12px 15px);mask:repeating-linear-gradient(90deg,#000 0 12px,transparent 12px 15px)}
.atas{display:flex;gap:16px;align-items:center}.teks{min-width:0}
.nama{font-weight:700;overflow-wrap:anywhere}
.cincin{position:relative;width:88px;height:88px;flex:none;border-radius:50%;background:conic-gradient(var(--w) calc(var(--v)*1%),var(--trk) 0);display:grid;place-items:center}
.cincin:before{content:"";position:absolute;inset:-6px;border-radius:50%;background:repeating-conic-gradient(#5ab0ff80 0 1.2deg,transparent 1.2deg 7.5deg);-webkit-mask:radial-gradient(circle closest-side,transparent calc(100% - 5px),#000 calc(100% - 4px));mask:radial-gradient(circle closest-side,transparent calc(100% - 5px),#000 calc(100% - 4px));pointer-events:none}
.cincin span{width:70px;height:70px;border-radius:50%;background:var(--s1);display:grid;place-items:center;font-size:21px;font-weight:800;font-variant-numeric:tabular-nums}
.lencana{display:inline-block;margin-top:6px;padding:2px 10px;border-radius:3px;font-size:11px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;color:var(--w);background:color-mix(in srgb,var(--w) 20%,var(--s1))}
.hitung{display:table;margin-top:8px;padding:4px 10px;border-radius:3px;background:var(--hitb);color:var(--hitf);font:700 12px var(--mono);font-variant-numeric:tabular-nums}
.bingkai{position:relative;margin-top:14px}
.bingkai svg{width:100%;height:96px;display:block}
.bingkai line{stroke:var(--trk)}
.tip{position:absolute;top:-6px;transform:translateX(-50%);background:var(--tipbg);color:var(--tipfg);font-size:12px;padding:3px 9px;border-radius:3px;white-space:nowrap;pointer-events:none;display:none;z-index:3}
.garis{position:absolute;top:0;bottom:0;width:1px;background:var(--garis);pointer-events:none;display:none}
.sumbu{display:flex;justify-content:space-between;font-size:11px;color:var(--mu)}
.anim .card,.anim .ringkas>div{animation:muncul .45s ease both}
/* panel bawah */
.panel{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:14px;margin-top:14px;align-items:start}
.kp{min-width:0}
.kp h3{margin:0 0 4px;font:600 12px/1.3 var(--mono);text-transform:uppercase;letter-spacing:.16em;color:var(--mu3)}
.kp h3:before{content:"\25A0  ";color:var(--hud);font-size:9px}
.kp .sub{font-size:12px;margin-bottom:12px}
.tl{position:relative;display:grid;gap:14px;padding-left:4px;margin-top:12px}
.tl:before{content:"";position:absolute;left:10px;top:8px;bottom:8px;width:2px;background:var(--trk)}
.tl-row{position:relative;display:grid;grid-template-columns:14px 1fr auto;gap:12px;align-items:center}
.tl-dot{width:12px;height:12px;border-radius:50%;background:var(--w);box-shadow:0 0 0 3px color-mix(in srgb,var(--w) 22%,transparent);justify-self:center}
.tl-isi{min-width:0}.tl-isi b,.tl-waktu b{display:block;font-size:13px}
.tl-isi small,.tl-waktu small{display:block;color:var(--mu2);font-size:11.5px;overflow-wrap:anywhere}
.tl-waktu{text-align:right;font-variant-numeric:tabular-nums}
.tl-row.next .tl-isi b,.tl-row.next .tl-waktu b{color:var(--w)}
.st-row{display:grid;grid-template-columns:12px 1fr auto;gap:10px;align-items:center;padding:8px 0;border-top:1px solid var(--ln)}
.st-row:first-of-type{border-top:0}
.st-row i{width:10px;height:10px;border-radius:50%;background:var(--w);box-shadow:0 0 8px var(--w)}
.st-row b{display:block;font-size:13px;overflow-wrap:anywhere}.st-row small{display:block;color:var(--mu2);font-size:11.5px;overflow-wrap:anywhere}
.st-row span{font-size:12px;font-weight:700;color:var(--w);text-align:right}
.kosong{color:var(--mu);font-size:13px;padding:8px 0}
/* modal detail */
dialog#detail{width:min(980px,94vw);max-height:92vh;overflow:auto;padding:20px 22px;border:1px solid #5ab0ff99;border-radius:8px;background:var(--s1);color:var(--tx);box-shadow:0 30px 80px #000000aa;--dlg-bg:var(--s1)}
dialog#detail.satu{width:min(560px,94vw)}
dialog::backdrop{background:#000a;backdrop-filter:blur(4px)}
dialog[open]{animation:muncul .3s ease both}
.dlg-tag{display:flex;align-items:center;gap:8px;margin-bottom:10px;font:600 10px/1 var(--mono);letter-spacing:.2em;text-transform:uppercase;color:var(--hud)}
.dlg-c{margin-left:auto}
.dlg-nav{display:flex;align-items:center;gap:10px}
.dlg-nav .besar{flex:1;min-width:0;text-align:center;font-size:21px;font-weight:750;overflow-wrap:anywhere}
.nv{flex:none;width:36px;height:36px;border:1px solid #5ab0ff80;border-radius:6px;color:var(--hud);font-size:22px;line-height:1;text-align:center}
.nv:hover{background:var(--s2)}
.dlg-r{margin-top:12px}.dlg-r .pil button{padding:5px 12px;font-size:11px}
.dw-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(330px,1fr));gap:14px;margin-top:14px}
.dw{position:relative;min-width:0;padding:14px 16px 12px;border:1px solid color-mix(in srgb,var(--w) 45%,transparent);border-left:3px solid var(--w);background:color-mix(in srgb,var(--w) 7%,var(--dlg-bg));
clip-path:polygon(0 0,calc(100% - 14px) 0,100% 14px,100% 100%,14px 100%,0 calc(100% - 14px))}
.dw-h{display:flex;justify-content:space-between;align-items:center;gap:10px}
.dw-k{display:grid;gap:6px;justify-items:start}
.dw-n{font:700 12px/1 var(--mono);letter-spacing:.16em;text-transform:uppercase;overflow-wrap:anywhere}
.dw-n:before{content:"\25B8  ";color:var(--w)}
.dw .lencana{margin-top:0}
.dw-p{font-size:34px;line-height:1;color:var(--w);font-variant-numeric:tabular-nums}
.dw-p.tx{font-size:15px;text-align:right;line-height:1.25}
.dw-r{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px 12px;margin-top:12px;padding:8px 10px;border-top:1px dashed color-mix(in srgb,var(--w) 40%,transparent);border-bottom:1px dashed color-mix(in srgb,var(--w) 40%,transparent);color:var(--mu4);font-size:12px}
.dw-rt small{display:block;margin-bottom:3px;font:600 9px/1 var(--mono);letter-spacing:.2em;color:var(--mu2)}
.dw-rt b{font:700 13px/1.2 var(--mono)}
.dw-r .hitung{margin:0}
.stat{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin:12px 0 0}
.stat div{padding:7px 10px;background:var(--s2);border-radius:4px;border-left:3px solid var(--hud)}
.stat b{display:block;font-size:18px;font-variant-numeric:tabular-nums}.stat .sub{font-size:12px}
.dw-gj{margin-top:14px;font:600 10px/1 var(--mono);letter-spacing:.14em;text-transform:uppercase;color:var(--mu2)}
.gd{margin-top:8px;padding:8px 8px 8px 34px;border:1px solid color-mix(in srgb,var(--w) 30%,transparent);background:color-mix(in srgb,var(--w) 5%,var(--dlg-bg))}
dialog .gd svg{height:160px;overflow:visible}
.bingkai.gd line.gl{stroke:#5ab0ff8c;stroke-width:1}.bingkai.gd line.gl.min{stroke-dasharray:2 4;stroke-opacity:.55}
.gd .gline{filter:drop-shadow(0 0 3px var(--w))}
.gy{position:absolute;left:6px;top:8px;bottom:8px;display:flex;flex-direction:column;justify-content:space-between;font:600 9px/1 var(--mono);color:var(--mu2)}
.gkosong{position:absolute;inset:0;display:grid;place-items:center;padding:0 10px;text-align:center;font:500 11px var(--mono);color:var(--mu4);text-shadow:0 0 4px var(--dlg-bg),0 0 4px var(--dlg-bg),0 0 8px var(--dlg-bg)}
.gdw .sumbu{padding-left:34px;margin-top:4px}
.dlg-x{display:block;margin:14px 0 0 auto;padding:6px 18px;border-radius:4px;background:linear-gradient(90deg,#2f6fe0,#6a3df0);color:#fff;font-size:12px;font-weight:600;text-transform:uppercase;letter-spacing:.06em}
@keyframes alir{to{stroke-dashoffset:-34}}@keyframes putar{to{transform:rotate(360deg)}}
@keyframes kedip{50%{opacity:.35}}@keyframes napas{50%{transform:scale(1.035)}}
@keyframes gemetar{25%{transform:translateX(-1.5px)}75%{transform:translateX(1.5px)}}
@keyframes muncul{from{opacity:0;transform:translateY(12px)}}
@keyframes turun{to{background-position:0 15px}}@keyframes kanan{to{background-position:15px 0}}@keyframes kiri{to{background-position:-15px 0}}
body.hp{padding:16px 12px 32px}body.hp h1{font-size:28px}body.hp .ringkas{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
body.hp .kotak{padding:12px 14px}body.hp .ringkas .besar{font-size:17px}
body.hp .alat{gap:8px;margin-top:14px}body.hp .pil{max-width:100%}body.hp .pil button{padding:6px 11px;font-size:11.5px}
body.hp .grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
body.hp .card{padding:12px 11px}body.hp .card .atas{flex-direction:column;align-items:flex-start;gap:8px}body.hp .card .teks{width:100%}
body.hp .cincin{width:64px;height:64px}body.hp .cincin span{width:51px;height:51px;font-size:16px}
body.hp .card .nama{font-size:13px}body.hp .card .sub{font-size:11px}
body.hp .card .hitung{display:block;width:fit-content;max-width:100%;font-size:10.5px;padding:3px 8px;overflow-wrap:anywhere}
body.hp .card .bingkai{margin-top:10px}body.hp .card .bingkai svg{height:60px}body.hp .card .sumbu{font-size:10px}
body.hp dialog#detail{padding:16px 14px}body.hp .dw-grid{grid-template-columns:1fr}
#boot{position:fixed;inset:0;z-index:999;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:14px;background:#0b0c12;color:#eef0ff;font-family:var(--mono);transition:opacity .45s ease,visibility .45s}
body.terang #boot{background:#f3f5fc;color:#1d2440}
#boot.pergi{opacity:0;visibility:hidden;pointer-events:none}
#boot .bk{width:64px;height:64px;color:var(--hud);animation:bootp 1.2s ease-in-out infinite}
#boot .bt{font-size:18px;letter-spacing:.32em;font-weight:700}
#boot .bs{font-size:11.5px;letter-spacing:.12em;color:var(--mu);min-height:1.4em}
#boot .bb{width:min(240px,60vw);height:3px;border-radius:3px;background:var(--trk);overflow:hidden}
#boot .bb i{display:block;height:100%;width:0;background:var(--ok);box-shadow:0 0 10px var(--ok);animation:bootb 1.5s ease-out forwards}
@keyframes bootp{0%,100%{opacity:.55;transform:scale(.96)}50%{opacity:1;transform:scale(1.04)}}
@keyframes bootb{to{width:100%}}
.ed{display:inline-flex;align-items:center;justify-content:center;width:26px;height:26px;margin-left:8px;vertical-align:middle;border:1px solid var(--kb);border-radius:6px;color:var(--hud);font-size:14px;line-height:1}
.ed:hover{background:var(--s2)}
.ednm{display:flex;gap:6px;align-items:center;justify-content:center;flex-wrap:wrap}
.ednm input{flex:1 1 180px;min-width:0;max-width:340px;padding:7px 10px;border:1px solid var(--kb);border-radius:6px;background:var(--s2);color:var(--tx);font:600 15px var(--mono);text-align:center}
.ednm input:focus{outline:2px solid var(--hud);outline-offset:1px}
.ednm button{padding:7px 12px;border:1px solid var(--kb);border-radius:6px;color:var(--hud);font:600 12px var(--mono)}
.ednm button.go{background:var(--hud);color:var(--s1)}
.catn{margin-top:8px;text-align:center}
@media(prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
</style></head><body>
<main>
<header><div class="unit"><i class="led"></i><span>MONITOR-01</span><span class="sep"></span><span id="moodTeks"></span></div>
<h1 id="h1"></h1><div class="h1garis"></div><div class="sub" id="update"></div></header>
<div class="ringkas" id="ringkas"></div>
<div class="alat"><div class="pil" id="tampil"></div><div class="pil" id="gaya"></div><div class="pil" id="rentang"></div><div class="pil" id="saring"></div><div class="pil" id="urut"></div><div class="pil" id="tema"></div><div class="pil"><button type="button" id="refresh" class="on">Refresh</button></div></div>
<p class="sub" id="refreshStatus" role="status"></p>
<div id="isi"></div>
</main>
<dialog id="detail"></dialog>
<div id="boot" hidden></div>
<script>
const CFG=__CFG__, DATA=__DATA__, HIST=__HIST__;
const NS="http://www.w3.org/2000/svg";
const PAL={gelap:{OK:"#22e58b",WARN:"#ffc233",BAD:"#ff4d67",INFO:"#3b9eff",FILL:"#0f1017",BG:"#0b0c12"},terang:{OK:"#0fa968",WARN:"#d98e00",BAD:"#e0314f",INFO:"#2a7de1",FILL:"#f9faff",BG:"#f3f5fc"}};
let OK,WARN,BAD,INFO,FILL;
const $=id=>document.getElementById(id);
const el=(t,c,x)=>{const e=document.createElement(t);if(c)e.className=c;if(x!==undefined)e.textContent=x;return e};
const svg=(t,a)=>{const e=document.createElementNS(NS,t);for(const k in a)e.setAttribute(k,a[k]);return e};
const p2=n=>String(n).padStart(2,"0");
const warna=v=>v>50?OK:v>20?WARN:BAD;
const status=v=>v>50?"Aman":v>20?"Menipis":v>0?"Hampir habis":"Habis";
const PROV={openrouter:["OpenRouter","OR","#6366f1"],groq:["Groq","GQ","#f55036"],deepseek:["DeepSeek","DS","#4d6bfe"],
anthropic:["Claude API","AN","#d97757"],claude_code:["Claude Code","CC","#d97757"],codex:["Codex","CX","#6a3df0"],gemini:["Gemini","GM","#3b82f6"],
openai:["OpenAI","OA","#10a37f"],xai:["xAI","XA","#6b7280"],mistral:["Mistral","MI","#fa5310"],moonshot:["Moonshot","MS","#16a1ff"],nvidia:["NVIDIA","NV","#76b900"]};
const prov=p=>PROV[p]||[p,String(p||"?").slice(0,2).toUpperCase(),"#64748b"];
const ikon=p=>{const s=el("span","ikon",prov(p)[1]);s.style.background=prov(p)[2];return s};
const MOOD_TEKS={normal:"Normal",waspada:"Peringatan",kritis:"Kritis"};
const KUNCI='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="15" r="4"/><path d="M10.8 12.2 20 3M16 7l3 3M13.5 9.5l2 2"/></svg>';
const atur={jam:24,saring:"Semua",urut:"Bawaan",tampil:"Orbit",gaya:"Tangga",tema:"gelap"};
try{Object.assign(atur,JSON.parse(localStorage.getItem("dashapikey")||"{}"))}catch(e){}
let nomor=0,curNode=null,modalJam=0;
function terapkanTema(){
  const t=atur.tema==="terang"?"terang":"gelap",p=PAL[t];({OK,WARN,BAD,INFO,FILL}=p);
  document.body.classList.toggle("terang",t==="terang");document.documentElement.style.colorScheme=t==="terang"?"light":"dark";
  const m=document.querySelector("meta[name=theme-color]");if(m)m.content=p.BG;
}
terapkanTema();

const nodes=DATA.map(a=>{
  const rows=a.rows||[],pr=rows.filter(r=>r.pct!=null);
  return {nama:a.alias||a.name,key:a.name,asli:a.alias||a.name,prov:a.provider,rows,err:a.error,min:pr.length?Math.min(...pr.map(r=>r.pct)):null,pasif:!a.error&&!pr.length};
});
let alias={},catatanNama="";
try{alias=JSON.parse(localStorage.getItem("dashnama")||"{}")||{}}catch(e){}
const terapNama=()=>nodes.forEach(n=>{n.nama=alias[n.key]||n.asli});
terapNama();
async function simpanNama(n,baru){
  baru=baru.trim().slice(0,60);let ok=false;
  try{const r=await fetch("rename",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({key:n.key,name:baru})});ok=r.ok}catch(e){}
  if(ok){n.asli=baru||n.key;delete alias[n.key]}
  else if(baru&&baru!==n.key)alias[n.key]=baru;else delete alias[n.key];
  try{localStorage.setItem("dashnama",JSON.stringify(alias))}catch(e){}
  terapNama();
  catatanNama=ok?"":"Nama disimpan di browser ini saja. Jalankan dengan --serve agar tersimpan permanen.";
}
const warnaN=n=>n.err?BAD:n.pasif?INFO:warna(n.min);
const nilai=nodes.filter(n=>n.min!==null).map(n=>n.min),galat=nodes.filter(n=>n.err).length,minAll=nilai.length?Math.min(...nilai):100;
const mood=(nodes.length&&galat===nodes.length)||minAll<=10?"kritis":(minAll<=30||galat)?"waspada":"normal";
document.body.dataset.mood=mood;
if(!nodes.some(n=>n.prov===atur.saring))atur.saring="Semua";
const modeHP=()=>innerWidth<700;
const simpan=()=>{try{localStorage.setItem("dashapikey",JSON.stringify(atur))}catch(e){}};

/* ---------- util waktu & data ---------- */
const jamTeks=ms=>{const d=new Date(ms);return p2(d.getDate())+"/"+p2(d.getMonth()+1)+" "+p2(d.getHours())+":"+p2(d.getMinutes())};
function parseReset(ket){
  const m=/reset (\d+)\/(\d+) (\d+)[:.](\d+)/.exec(ket||"");if(!m)return null;
  const dasar=new Date(CFG.genTs);let t=new Date(dasar.getFullYear(),m[2]-1,m[1],m[3],m[4]);
  if(t<dasar-864e5)t.setFullYear(t.getFullYear()+1);return t;
}
function teksSingkat(t){const s=Math.floor((t-Date.now())/1000);if(s<=0)return "menunggu data";const d=Math.floor(s/86400);
  return (d?d+" hari ":"")+p2(Math.floor(s%86400/3600))+":"+p2(Math.floor(s%3600/60))+":"+p2(s%60)}
function tglTeks(t){const n=new Date(),hm=p2(t.getHours())+":"+p2(t.getMinutes()),b=new Date(n.getFullYear(),n.getMonth(),n.getDate()+1);
  if(t.toDateString()===n.toDateString())return "Hari ini "+hm;if(t.toDateString()===b.toDateString())return "Besok "+hm;
  return p2(t.getDate())+"/"+p2(t.getMonth()+1)+" "+hm}
const seri=(n,r)=>(HIST[n.key+"|"+r.window]||[]).map(a=>({t:a[0],v:a[1]}));
const dalam=(t,jam)=>{const m=CFG.genTs-jam*36e5;return t.filter(a=>a.t>=m)};
const rentangTeks=jam=>jam===24?"24 jam":jam/24+" hari";
const jamAuto=r=>/mingguan|week/i.test(r.window)?168:24;
function bar(v){const b=el("div","bar"),i=el("i");i.style.width=Math.max(0,Math.min(100,v))+"%";b.append(i);return b}
function hitungEl(t){const d=el("div","hitung",teksSingkat(t));d.dataset.reset=t.getTime();return d}

/* ---------- bagan ---------- */
function pasang(bingkai,s,p,W,tip,garis,ref){
  bingkai.onpointermove=e=>{
    if(!p.length)return;const k=s.getBoundingClientRect(),g0=bingkai.getBoundingClientRect(),x=(e.clientX-k.left)/k.width*W;
    const a=p.reduce((m,n)=>Math.abs(n.x-x)<Math.abs(m.x-x)?n:m),px=k.left-g0.left+a.x/W*k.width;
    tip.textContent=jamTeks(a.a.t)+" \u00b7 "+Math.round(a.a.v)+"%";tip.style.display=garis.style.display="block";
    garis.style.left=px+"px";tip.style.left=Math.min(Math.max(px,55),g0.width-55)+"px";
  };
  bingkai.onpointerleave=()=>{tip.style.display=garis.style.display="none"};
}
function grafik(titik,w,jam){
  const bingkai=el("div","bingkai"),s=svg("svg",{viewBox:"0 0 300 96",preserveAspectRatio:"none"}),id="g"+(nomor++);
  const grad=svg("linearGradient",{id:id,x1:0,y1:0,x2:0,y2:1});
  grad.append(svg("stop",{offset:0,"stop-color":w,"stop-opacity":.3}),svg("stop",{offset:1,"stop-color":w,"stop-opacity":0}));
  const def=svg("defs",{});def.append(grad);s.append(def);
  for(const y of [6,48,90])s.append(svg("line",{x1:0,x2:300,y1:y,y2:y,"vector-effect":"non-scaling-stroke"}));
  const mulai=CFG.genTs-jam*36e5,p=dalam(titik,jam).map(a=>({x:(a.t-mulai)/(jam*36e5)*294+3,y:90-a.v*.84,a:a}));
  if(p.length>1){
    const g=p.map(a=>a.x+","+a.y).join(" L");
    s.append(svg("path",{d:"M"+p[0].x+",90 L"+g+" L"+p[p.length-1].x+",90Z",fill:"url(#"+id+")"}));
    s.append(svg("path",{d:"M"+g,fill:"none",stroke:w,"stroke-width":2.5,"stroke-linejoin":"round","vector-effect":"non-scaling-stroke"}));
  }
  if(p.length){const a=p[p.length-1];s.append(svg("path",{d:"M"+a.x+","+a.y+"h0",stroke:w,"stroke-width":9,"stroke-linecap":"round","vector-effect":"non-scaling-stroke"}))}
  const tip=el("div","tip"),garis=el("div","garis");bingkai.append(s,garis,tip);pasang(bingkai,s,p,300,tip,garis);return bingkai;
}
function sumbu(jam){const d=el("div","sumbu");d.append(el("span","",rentangTeks(jam)+" lalu"),el("span","","sekarang"));return d}
function grafikDetail(titik,w,jam){
  const W=300,pts=dalam(titik,jam),t1=CFG.genTs,span=pts.length?Math.max(t1-pts[0].t,36e5):jam*36e5,t0=t1-span;
  const X=x=>(x-t0)/span*W,Y=v=>100-v;
  const gd=el("div","bingkai gd"),s=svg("svg",{viewBox:"0 0 "+W+" 100",preserveAspectRatio:"none"}),id="gd"+(nomor++);
  const grad=svg("linearGradient",{id:id,x1:0,y1:0,x2:0,y2:1});
  grad.append(svg("stop",{offset:0,"stop-color":w,"stop-opacity":.5}),svg("stop",{offset:1,"stop-color":w,"stop-opacity":.04}));
  const def=svg("defs",{});def.append(grad);s.append(def);
  for(const v of [0,25,50,75,100])s.append(svg("line",{x1:0,x2:W,y1:Y(v),y2:Y(v),class:"gl"+(v%50?" min":""),"vector-effect":"non-scaling-stroke"}));
  for(let i=1;i<6;i++)s.append(svg("line",{x1:W*i/6,x2:W*i/6,y1:0,y2:100,class:"gl min","vector-effect":"non-scaling-stroke"}));
  const p=pts.map(a=>({x:X(a.t),y:Y(a.v),a:a}));
  if(p.length>1){
    const g=p.map(a=>a.x+","+a.y).join(" L");
    s.append(svg("path",{d:"M"+p[0].x+",100 L"+g+" L"+p[p.length-1].x+",100Z",fill:"url(#"+id+")"}));
    s.append(svg("path",{d:"M"+g,fill:"none",stroke:w,"stroke-width":3,"stroke-linejoin":"round","stroke-linecap":"round","vector-effect":"non-scaling-stroke",class:"gline"}));
  }
  if(p.length<=48)for(const a of p)s.append(svg("path",{d:"M"+a.x+","+a.y+"h0",stroke:w,"stroke-width":6,"stroke-linecap":"round","vector-effect":"non-scaling-stroke"}));
  if(p.length){const a=p[p.length-1];s.append(svg("path",{d:"M"+a.x+","+a.y+"h0",stroke:w,"stroke-width":12,"stroke-linecap":"round","stroke-opacity":.35,"vector-effect":"non-scaling-stroke"}),svg("path",{d:"M"+a.x+","+a.y+"h0",stroke:"#fff","stroke-width":4,"stroke-linecap":"round","vector-effect":"non-scaling-stroke"}))}
  if(p.length<2)gd.append(el("div","gkosong",p.length?"Riwayat terkumpul tiap update":"Belum ada data di rentang ini"));
  const gy=el("div","gy");gy.append(el("span","","100"),el("span","","50"),el("span","","0"));
  const tip=el("div","tip"),garis=el("div","garis");gd.append(s,gy,garis,tip);pasang(gd,s,p,W,tip,garis);
  const wrap=el("div","gdw"),ax=el("div","sumbu");ax.append(el("span","",jamTeks(t0)),el("span","","sekarang"));wrap.append(gd,ax);return wrap;
}

/* ---------- node (dipakai orbit, tangga, bagan) ---------- */
function jendelaBaris(n){
  const jw=el("div","jw");
  for(const r of n.rows){
    const b=el("div","jb"),a=el("div","jb1");b.style.setProperty("--w",r.pct!=null?warna(r.pct):INFO);
    a.append(el("span","jl",r.window),r.pct!=null?el("strong","",Math.round(r.pct)+"%"):el("span","jd",r.detail||"-"));
    b.append(a);if(r.pct!=null)b.append(bar(r.pct));b.title=[r.window,r.detail].filter(Boolean).join(" \u00b7 ");jw.append(b);
  }
  return jw;
}
const judulNode=n=>n.err?n.nama+" - "+n.err:n.rows.map(r=>r.window+(r.pct!=null?" "+Math.round(r.pct)+"%":"")+(r.detail?" \u00b7 "+r.detail:"")).join("\n");
function nodeEl(n){
  const c=el("button","node"+(n.pasif?" pasif":"")+(n.err?" salah":""));c.type="button";c.style.setProperty("--w",warnaN(n));
  const nm=el("b","nm");nm.append(ikon(n.prov),document.createTextNode(n.nama));c.append(nm);
  if(n.err){const br=el("div","br");br.append(el("small","","Gagal dicek"));c.append(br,el("div","errtxt",n.err))}
  else if(n.rows.length===1){
    const r=n.rows[0],br=el("div","br");
    if(r.pct!=null){br.append(el("strong","",Math.round(r.pct)+"%"),el("small","",r.window));c.append(br,bar(r.pct))}
    else{br.append(el("strong","tx",r.detail||"-"),el("small","st",r.window));c.append(br)}
  }else if(n.rows.length)c.append(jendelaBaris(n));
  c.title=judulNode(n);c.onclick=()=>bukaDetail(n);return c;
}
function rutePCB(x0,y0,x1,y1){
  const dx=x1-x0,dy=y1-y0,ax=Math.abs(dx),ay=Math.abs(dy),sx=dx<0?-1:1,sy=dy<0?-1:1,dg=Math.min(ax,ay);
  if(dg<6)return {d:"M"+x0+","+y0+" L"+x1+","+y1,via:[]};
  let p1,p2;
  if(ax>=ay){const a=(ax-dg)*.4;p1=[x0+sx*a,y0];p2=[p1[0]+sx*dg,y0+sy*dg]}
  else{const a=(ay-dg)*.4;p1=[x0,y0+sy*a];p2=[x0+sx*dg,p1[1]+sy*dg]}
  return {d:"M"+x0+","+y0+" L"+p1[0]+","+p1[1]+" L"+p2[0]+","+p2[1]+" L"+x1+","+y1,via:[p1,p2]};
}
function potret(){
  const pt=el("span","potret"),hub=el("span","hub");
  if(CFG.hubImg){const im=document.createElement("img");im.src=CFG.hubImg;im.alt="";hub.append(im)}else{hub.classList.add("def");hub.innerHTML=KUNCI}
  pt.append(hub);if(mood!=="normal")pt.append(el("span","alarm",mood==="kritis"?"!!":"!"));return pt;
}
const labelMood=()=>el("span","mood",MOOD_TEKS[mood]);
const namaPendek=n=>n.nama;
function tangga(daftar){
  const p=el("div","tangga"),ak=el("div","akar2"),nilaiN=n=>n.pasif?101:n.err?-1:n.min;
  ak.append(potret(),el("span","lbl",CFG.hub),labelMood());p.append(ak);
  const baris=Math.ceil(daftar.length/2);
  for(let r=0;r<baris;r++){
    const isi=daftar.slice(r*2,r*2+2),terendah=isi.reduce((m,n)=>nilaiN(n)<nilaiN(m)?n:m);
    const b=el("div","baris"+(r===baris-1?" akhir":"")+(isi.every(n=>n.err)?" salah":""));b.style.setProperty("--w",warnaN(terendah));
    isi.forEach((n,j)=>{
      const c=el("button","kc "+(j?"kanan":"kiri")+(n.pasif?" pasif":n.err?" salah":""));c.type="button";c.style.setProperty("--w",warnaN(n));
      const t=el("div","kc1");t.append(ikon(n.prov),document.createTextNode(namaPendek(n)));c.append(t);
      if(n.err){const d=el("div","kc2");d.append(el("span","st","Gagal dicek"));c.append(d,el("small","",n.err))}
      else if(n.rows.length>1)c.append(jendelaBaris(n));
      else if(n.rows[0]&&n.rows[0].pct!=null){const r0=n.rows[0],d=el("div","kc2");d.append(el("strong","",Math.round(r0.pct)+"%"),el("span","st",status(r0.pct)));c.append(d,el("small","",[r0.window,r0.detail].filter(Boolean).join(" \u00b7 ")),bar(r0.pct))}
      else{const d=el("div","kc2");d.append(el("span","st",(n.rows[0]&&(n.rows[0].detail||n.rows[0].window))||"Info"));c.append(d)}
      c.onclick=()=>bukaDetail(n);b.append(c);
    });
    p.append(b);
  }
  return p;
}
function pohon(daftar){
  const p=el("div","pohon"),ak=el("div","akar"),t=el("div","akt");
  t.append(el("b","",CFG.hub),el("small","",daftar.length+" akun \u00b7 "+MOOD_TEKS[mood]));ak.append(potret(),t);p.append(ak);
  daftar.forEach((n,i)=>{
    const c=el("div","cabang"+(n.err?" salah":"")+(n.pasif?" pasif":"")+(i===daftar.length-1?" akhir":""));c.style.setProperty("--w",warnaN(n));
    const k=el("button","kt"),a=el("div","kt1"),nm=el("b");k.type="button";
    nm.append(ikon(n.prov),document.createTextNode(namaPendek(n)));
    const r0=n.rows[0],tunggal=!n.err&&n.rows.length===1&&r0.pct!=null;
    a.append(nm,n.err?el("span","st","Gagal dicek"):tunggal?el("strong","",Math.round(r0.pct)+"%"):n.rows.length>1?el("span"):el("span","st",(r0&&(r0.detail||r0.window))||"Info"));k.append(a);
    if(n.err)k.append(el("div","kt2",n.err));
    else if(n.rows.length>1)k.append(jendelaBaris(n));
    else if(tunggal){const b2=el("div","kt2");b2.append(el("span","",[r0.window,r0.detail].filter(Boolean).join(" \u00b7 ")),el("span","st",status(r0.pct)));k.append(b2,bar(r0.pct))}
    k.onclick=()=>bukaDetail(n);c.append(k);p.append(c);
  });
  return p;
}
function buatOrbit(daftar){
  const hp=modeHP(),wadah=el("div","orbit-wadah");
  if(hp){
    const c3={};for(const n of daftar){const w=warnaN(n);c3[w]=(c3[w]||0)+1}
    const lg=el("div","legenda");
    for(const [w,t] of [[OK,"aman"],[WARN,"menipis"],[BAD,"kritis"],[INFO,"info"]]){if(!c3[w])continue;const sp=el("span","",c3[w]+" "+t);sp.style.setProperty("--w",w);sp.prepend(el("i"));lg.append(sp)}
    wadah.append(lg,(atur.gaya==="Pohon"?pohon:tangga)(daftar));return wadah;
  }
  const o=el("div","orbit"),W=1000,H=740,cx=W/2,cy=H/2,rx=390,ry=280;
  const s=svg("svg",{viewBox:"0 0 "+W+" "+H,preserveAspectRatio:"none"}),radar=[],jalur=[];o.append(s);
  for(const [f,da] of [[1,"2 8"],[.64,"1 6"],[.32,"4 6"]]){
    const e=svg("ellipse",{cx:cx,cy:cy,rx:rx*f,ry:ry*f,fill:"none","vector-effect":"non-scaling-stroke",class:"radar","stroke-dasharray":da});e._f=f;s.append(e);radar.push(e);
  }
  daftar.forEach((n,i)=>{
    const a=-Math.PI/2+i*2*Math.PI/daftar.length,x=cx+rx*Math.cos(a),y=cy+ry*Math.sin(a),w=warnaN(n);
    const dasar={fill:"none",stroke:w,"vector-effect":"non-scaling-stroke"};
    const pg=svg("path",{...dasar,"stroke-width":9,opacity:.18}),pu=svg("path",{...dasar,"stroke-width":2.5,...(n.err?{"stroke-dasharray":"3 7"}:{class:"alir"})});
    const vs=[0,1].map(()=>svg("circle",{r:4.5,fill:FILL,stroke:w,"stroke-width":1.6,"vector-effect":"non-scaling-stroke"}));
    s.append(pg,pu,...vs);jalur.push({ex:x,ey:y,pg:pg,pu:pu,vs:vs});
    const c=nodeEl(n);c.style.left=x/W*100+"%";c.style.top=y/H*100+"%";o.append(c);
  });
  const p=el("div","pusat");p.append(potret(),el("span","lbl",CFG.hub),labelMood());o.append(p);wadah.append(o);
  const susun=wpx=>{
    const k=wpx/W;s.setAttribute("viewBox","0 0 "+wpx+" "+H);
    for(const e of radar){e.setAttribute("cx",cx*k);e.setAttribute("rx",rx*e._f*k)}
    for(const j of jalur){
      const r=rutePCB(cx*k,cy,j.ex*k,j.ey);j.pg.setAttribute("d",r.d);j.pu.setAttribute("d",r.d);
      j.vs.forEach((v,i)=>{const b=r.via[i];if(b){v.setAttribute("cx",b[0]);v.setAttribute("cy",b[1]);v.style.display=""}else v.style.display="none"});
    }
  };
  susun(W);
  if(window.ResizeObserver){if(window.__roOrbit)window.__roOrbit.disconnect();window.__roOrbit=new ResizeObserver(()=>{if(o.clientWidth)susun(o.clientWidth)});window.__roOrbit.observe(o)}
  const hl=(k,t)=>el("div","hudl "+k,t);
  wadah.append(hl("ha","SYS.MAP // ORBIT-01"),hl("hb","LINK "+daftar.length+" NODE"),hl("hc","SYNC "+CFG.gen),hl("hd","STATUS "+MOOD_TEKS[mood]));
  return wadah;
}

/* ---------- mode kartu ---------- */
function kartu(n,r,i){
  const v=Math.round(r.pct),w=warna(r.pct),c=el("div","card kotak");
  c.style.setProperty("--w",w);c.style.setProperty("--v",v);c.style.animationDelay=i*40+"ms";c.tabIndex=0;c.title="Klik untuk detail";
  const a=el("div","atas"),cin=el("div","cincin"),tk=el("div","teks"),nm=el("div","nama");cin.append(el("span","",v+"%"));
  nm.append(ikon(n.prov),document.createTextNode(n.nama));
  tk.append(nm,el("div","sub",[r.window,r.detail].filter(Boolean).join(" \u00b7 ")),el("div","lencana",status(r.pct)));
  const tr=parseReset(r.detail);if(tr)tk.append(hitungEl(tr));
  a.append(cin,tk);c.append(a,grafik(seri(n,r),w,atur.jam),sumbu(atur.jam));
  c.onclick=()=>bukaDetail(n);c.onkeydown=e=>{if(e.key==="Enter")bukaDetail(n)};return c;
}
function kartuInfo(n){
  const c=el("div","card kotak"),w=warnaN(n);c.style.setProperty("--w",w);c.tabIndex=0;c.title="Klik untuk detail";
  const nm=el("div","nama");nm.append(ikon(n.prov),document.createTextNode(n.nama));c.append(nm);
  if(n.err)c.append(el("div","sub",n.err),el("div","lencana","Gagal dicek"));
  else for(const r of n.rows)c.append(el("div","sub",r.window+(r.detail?" \u00b7 "+r.detail:"")));
  if(!n.err)c.append(el("div","lencana","Info"));
  c.onclick=()=>bukaDetail(n);c.onkeydown=e=>{if(e.key==="Enter")bukaDetail(n)};return c;
}
function buatKartu(daftar){
  const out=[],urutan=[];let i=0;
  for(const n of daftar)if(!urutan.includes(n.prov))urutan.push(n.prov);
  for(const pv of urutan){
    let cs=[];
    for(const n of daftar)if(n.prov===pv&&!n.err)for(const r of n.rows)if(r.pct!=null)cs.push([n,r]);
    if(atur.urut!=="Bawaan")cs.sort((a,b)=>(a[1].pct-b[1].pct)*(atur.urut==="Paling sedikit"?1:-1));
    if(!cs.length)continue;
    const g=el("div","grid");for(const [n,r] of cs)g.append(kartu(n,r,i++));
    const h=el("h2");h.append(ikon(pv),document.createTextNode(prov(pv)[0]));out.push(h,g);
  }
  const info=daftar.filter(n=>n.pasif),salah=daftar.filter(n=>n.err);
  if(info.length){const g=el("div","grid");for(const n of info)g.append(kartuInfo(n));out.push(el("h2","","Hanya info (tanpa data kuota)"),g)}
  if(salah.length){const g=el("div","grid");for(const n of salah)g.append(kartuInfo(n));out.push(el("h2","","Gagal dicek"),g)}
  return out;
}

/* ---------- panel bawah ---------- */
function panelReset(){
  const k=el("section","kp kotak"),grup=new Map();
  k.append(el("h3","","Reset berikutnya"),el("div","sub","Urut dari yang paling dekat"));
  for(const n of nodes)for(const r of n.rows){
    const t=r.pct!=null&&parseReset(r.detail);if(!t)continue;
    const key=n.prov+"|"+r.window+"|"+t.getTime();
    if(!grup.has(key))grup.set(key,{t:t,prov:n.prov,window:r.window,nama:[],min:r.pct});
    const g=grup.get(key);g.nama.push(n.nama);g.min=Math.min(g.min,r.pct);
  }
  const list=[...grup.values()].sort((a,b)=>a.t-b.t);
  if(!list.length){k.append(el("div","kosong","Belum ada jadwal reset yang terbaca."));return k}
  const tl=el("div","tl");
  list.forEach((g,i)=>{
    const row=el("div","tl-row"+(i?"":" next")),isi=el("div","tl-isi"),w=el("div","tl-waktu"),cd=el("b","",teksSingkat(g.t));
    row.style.setProperty("--w",warna(g.min));cd.dataset.reset=g.t.getTime();
    isi.append(el("b","",prov(g.prov)[0]+" \u00b7 "+g.window),el("small","",g.nama.join(", ")));
    w.append(cd,el("small","",tglTeks(g.t)));row.append(el("i","tl-dot"),isi,w);tl.append(row);
  });
  k.append(tl);return k;
}
function panelStatus(){
  const k=el("section","kp kotak");k.append(el("h3","","Status akun"),el("div","sub","Yang paling perlu perhatian di atas"));
  const urut=nodes.slice().sort((a,b)=>(a.err?-1:a.min===null?101:a.min)-(b.err?-1:b.min===null?101:b.min));
  for(const n of urut){
    const r=el("div","st-row"),m=el("div");r.style.setProperty("--w",warnaN(n));
    m.append(el("b","",n.nama),el("small","",n.err?n.err:n.pasif?(n.rows[0]?n.rows[0].detail||n.rows[0].window:"-"):prov(n.prov)[0]));
    r.append(el("i"),m,el("span","",n.err?"Gagal":n.pasif?"Info":Math.round(n.min)+"% \u00b7 "+status(n.min)));k.append(r);
  }
  return k;
}
const panelBawah=()=>{const w=el("div","panel");w.append(panelReset(),panelStatus());return w};

/* ---------- modal detail ---------- */
const dlg=$("detail");
const daftarNav=()=>nodes.filter(n=>atur.saring==="Semua"||atur.saring===n.prov);
function navDetail(arah){
  const l=daftarNav();if(l.length<2)return;
  let i=l.indexOf(curNode);if(i<0)i=0;bukaDetail(l[(i+arah+l.length)%l.length],arah);
}
function statBox(vs,sekarang){
  const st=el("div","stat");
  for(const [j,x] of [["Sekarang",Math.round(sekarang)],["Terendah",vs.length?Math.round(Math.min(...vs)):"-"],["Rata-rata",vs.length?Math.round(vs.reduce((a,b)=>a+b,0)/vs.length):"-"]]){
    const k=el("div");k.append(el("span","sub",j),el("b","",x+"%"));st.append(k)}
  return st;
}
function bukaDetail(n,arah){
  curNode=n;dlg.textContent="";dlg.className=n.rows.length>1?"":"satu";
  const dl=daftarNav(),ix=dl.indexOf(n),nav=dl.length>1&&ix>=0,led=el("i","led");
  const tag=el("div","dlg-tag");
  const limit=n.rows.filter(r=>r.pct!=null).length;
  tag.append(led,document.createTextNode("LINK // "+prov(n.prov)[0].toUpperCase()+" // "+(n.err?"ERROR":limit?limit+" LIMIT":"INFO")));
  if(nav)tag.append(el("span","dlg-c",p2(ix+1)+"/"+p2(dl.length)));
  const jb=el("div","besar");jb.append(ikon(n.prov),document.createTextNode(n.nama));
  const ed=el("button","ed","\u270e");ed.type="button";ed.title="Ganti nama";ed.setAttribute("aria-label","Ganti nama akun");
  ed.onclick=()=>{
    jb.textContent="";const f=el("div","ednm"),inp=el("input");inp.value=n.nama;inp.maxLength=60;inp.setAttribute("aria-label","Nama akun");
    const go=el("button","go","Simpan"),batal=el("button","","Batal");go.type=batal.type="button";
    const selesai=async ok=>{if(ok){await simpanNama(n,inp.value);gambar()}bukaDetail(n)};
    go.onclick=()=>selesai(true);batal.onclick=()=>selesai(false);
    inp.onkeydown=e=>{e.stopPropagation();if(e.key==="Enter"){e.preventDefault();selesai(true)}else if(e.key==="Escape"){e.preventDefault();selesai(false)}};
    f.append(inp,go,batal);jb.append(f);inp.focus();inp.select();
  };
  jb.append(ed);
  const bn=el("div","dlg-nav");
  if(nav){const a=el("button","nv","\u2039");a.type="button";a.onclick=()=>navDetail(-1);a.setAttribute("aria-label","Akun sebelumnya");bn.append(a)}
  bn.append(jb);
  if(nav){const a=el("button","nv","\u203a");a.type="button";a.onclick=()=>navDetail(1);a.setAttribute("aria-label","Akun berikutnya");bn.append(a)}
  dlg.append(tag,bn);
  if(catatanNama){dlg.append(el("div","sub catn",catatanNama));catatanNama=""}
  if(n.rows.some(r=>r.pct!=null)){
    const rr=el("div","dlg-r"),pl=el("div","pil");
    for(const [lb,j] of [["Auto",0],["24 jam",24],["7 hari",168],["30 hari",720]]){
      const b=el("button",modalJam===j?"on":"",lb);b.type="button";b.onclick=()=>{modalJam=j;bukaDetail(n)};pl.append(b)}
    rr.append(pl);dlg.append(rr);
  }
  const gr=el("div","dw-grid");
  if(n.err){
    const s=el("section","dw");s.style.setProperty("--w",BAD);const h=el("div","dw-h"),k=el("div","dw-k");
    k.append(el("span","dw-n","Gagal dicek"),el("div","lencana","Error"));h.append(k);s.append(h,el("div","dw-r",n.err));gr.append(s);
  }
  for(const r of n.rows){
    const s=el("section","dw"),h=el("div","dw-h"),k=el("div","dw-k");
    if(r.pct==null){
      s.style.setProperty("--w",INFO);k.append(el("span","dw-n",r.window),el("div","lencana","Info"));
      h.append(k,el("strong","dw-p tx",r.detail||"-"));s.append(h);gr.append(s);continue;
    }
    const v=Math.round(r.pct),w=warna(r.pct),jam=modalJam||jamAuto(r);s.style.setProperty("--w",w);
    k.append(el("span","dw-n",r.window),el("div","lencana",status(r.pct)));h.append(k,el("strong","dw-p",v+"%"));s.append(h);
    const rd=el("div","dw-r"),tr=parseReset(r.detail);
    if(tr){const a=el("div","dw-rt");a.append(el("small","","RESET"),el("b","",tglTeks(tr)));rd.append(a,hitungEl(tr))}else rd.append(el("span","",r.detail||"-"));
    const t=seri(n,r),vs=dalam(t,jam).map(x=>x.v);
    s.append(rd,statBox(vs,r.pct),el("div","dw-gj","Grafik "+rentangTeks(jam)+" terakhir"),grafikDetail(t,w,jam));gr.append(s);
  }
  if(!n.err&&!n.rows.length){const s=el("section","dw");s.style.setProperty("--w",INFO);s.append(el("div","dw-r","Tidak ada data."));gr.append(s)}
  const tutup=el("button","dlg-x","Tutup");tutup.type="button";tutup.onclick=()=>dlg.close();dlg.append(gr,tutup);dlg.scrollTop=0;
  if(!dlg.open&&dlg.showModal)dlg.showModal();
}
(function(){
  let x0=null,y0=0;
  dlg.addEventListener("pointerdown",e=>{x0=e.clientX;y0=e.clientY});
  dlg.addEventListener("pointercancel",()=>{x0=null});
  dlg.addEventListener("pointerup",e=>{if(x0===null)return;const dx=e.clientX-x0,dy=e.clientY-y0;x0=null;
    if(Math.abs(dx)>60&&Math.abs(dx)>Math.abs(dy)*1.6)navDetail(dx<0?1:-1)});
  document.addEventListener("keydown",e=>{if(!dlg.open||/^(INPUT|TEXTAREA)$/.test((e.target||{}).tagName))return;if(e.key==="ArrowLeft")navDetail(-1);else if(e.key==="ArrowRight")navDetail(1)});
  dlg.addEventListener("click",e=>{const k=dlg.getBoundingClientRect();if(e.clientX<k.left||e.clientX>k.right||e.clientY<k.top||e.clientY>k.bottom)dlg.close()});
})();

/* ---------- halaman ---------- */
function tile(judul,besar,ket){const d=el("div","kotak");d.append(el("div","sub",judul),el("div","besar",besar),el("div","sub",ket));return d}
function isiHeader(){
  const kata=CFG.title.trim().split(/\s+/),h=$("h1"),akhir=kata.pop();
  if(kata.length)h.append(el("span","h1a",kata.join(" ")));h.append(el("span","h1b",akhir));
  $("moodTeks").textContent=MOOD_TEKS[mood];
  const perlu=nodes.filter(n=>n.err||(n.min!==null&&n.min<=30)).length;
  $("update").textContent="Diperbarui "+CFG.gen+" \u00b7 "+nodes.length+" akun \u00b7 "+perlu+" perlu perhatian \u00b7 klik untuk detail";
  const r=$("ringkas");
  if(!nilai.length){r.append(tile("Kuota terbaca","-","belum ada data kuota"))}
  else{
    const terisi=nodes.filter(n=>n.min!==null).sort((a,b)=>b.min-a.min),atas=terisi[0],bawah=terisi[terisi.length-1];
    const rr=bawah.rows.filter(x=>x.pct!=null).sort((a,b)=>a.pct-b.pct)[0];
    r.append(tile("Paling longgar",atas.nama,"sisa "+Math.round(atas.min)+"%"),
      tile("Rata-rata sisa",Math.round(nilai.reduce((a,b)=>a+b,0)/nilai.length)+"%",nilai.length+" akun terbaca"),
      tile("Paling kritis",bawah.nama,rr.window+": sisa "+Math.round(rr.pct)+"%"));
  }
  if(galat)r.append(tile("Gagal dicek",galat+" akun","lihat panel status di bawah"));
}
function gambar(){
  const hp=modeHP(),isi=$("isi");document.body.classList.toggle("hp",hp);document.body.classList.toggle("om",atur.tampil==="Orbit");
  isi.textContent="";
  if(!nodes.length){isi.append(el("p","kosong","Belum ada akun aktif. Isi API key di .env atau login lewat CLI."));return}
  const daftar=nodes.filter(n=>atur.saring==="Semua"||atur.saring===n.prov);
  if(atur.tampil==="Orbit")isi.append(buatOrbit(daftar),panelBawah());else isi.append(...buatKartu(daftar),panelBawah());
}
function tombol(id,kunci,pilihan){
  const w=$(id);
  for(const [label,nilaiP] of pilihan){
    const b=el("button",atur[kunci]===nilaiP?"on":"",label);b.type="button";
    b.onclick=()=>{atur[kunci]=nilaiP;simpan();w.querySelectorAll("button").forEach(x=>x.className="");b.className="on";if(kunci==="tema")terapkanTema();gambar()};
    w.append(b);
  }
}
isiHeader();
tombol("tampil","tampil",[["Orbit","Orbit"],["Kartu","Kartu"]]);
tombol("gaya","gaya",[["Tangga","Tangga"],["Bagan","Pohon"]]);
tombol("rentang","jam",[["24 jam",24],["7 hari",168],["30 hari",720]]);
const provAda=[];for(const n of nodes)if(!provAda.includes(n.prov))provAda.push(n.prov);
if(!provAda.includes(atur.saring))atur.saring="Semua";
tombol("saring","saring",[["Semua","Semua"],...provAda.map(p=>[prov(p)[0],p])]);
tombol("tema","tema",[["Gelap","gelap"],["Terang","terang"]]);
tombol("urut","urut",[["Urutan biasa","Bawaan"],["Paling sedikit","Paling sedikit"],["Paling banyak","Paling banyak"]]);
document.body.classList.add("anim");setTimeout(()=>document.body.classList.remove("anim"),1200);
gambar();
if(location.protocol!=="file:")fetch("names.json",{cache:"no-store"}).then(r=>r.ok?r.json():null).then(j=>{
  if(!j||typeof j!=="object"||dlg.open)return;let b=false;
  nodes.forEach(n=>{const v=typeof j[n.key]==="string"&&j[n.key].trim()?j[n.key]:n.key;if(v!==n.asli){n.asli=v;b=true}});
  if(b){terapNama();gambar()}}).catch(()=>{});
onresize=()=>{if(document.body.classList.contains("hp")!==modeHP())gambar()};
setInterval(()=>{document.querySelectorAll("[data-reset]").forEach(e=>{e.textContent=teksSingkat(+e.dataset.reset)})},1000);
(function(){
  const b=$("boot");if(!b)return;
  let sudah=false;try{sudah=sessionStorage.getItem("dashboot")==="1"}catch(e){}
  if(CFG.boot===false||sudah||matchMedia("(prefers-reduced-motion:reduce)").matches){b.remove();return}
  try{sessionStorage.setItem("dashboot","1")}catch(e){}
  b.hidden=false;
  const ik=el("div","bk");ik.innerHTML=KUNCI;b.append(ik,el("div","bt","SYSTEM ONLINE"));
  const st=el("div","bs",""),bar=el("div","bb");bar.append(el("i"));b.append(st,bar);
  const langkah=["MEMUAT KONFIGURASI","MEMERIKSA "+DATA.length+" AKUN","SINKRONISASI RIWAYAT","SIAP"];
  langkah.forEach((t,i)=>setTimeout(()=>{st.textContent=t},i*420));
  const tutup=()=>{b.classList.add("pergi");setTimeout(()=>b.remove(),600)};
  setTimeout(tutup,1700);b.onclick=tutup;
})();
const refreshButton=$("refresh"), refreshStatus=$("refreshStatus");
refreshButton.onclick=async()=>{
  if(!CFG.served||location.protocol==="file:"){location.reload();return}
  refreshButton.disabled=true;
  refreshStatus.textContent="Memeriksa akun…";
  try{
    const r=await fetch("refresh",{method:"POST",headers:{"Content-Type":"application/json"}});
    if(r.status===409){refreshStatus.textContent="Pembaruan sedang berjalan. Coba lagi sebentar.";return}
    if(!r.ok)throw new Error();
    const url=new URL(location.href);
    url.searchParams.set("refresh",Date.now());
    location.replace(url);
  }catch(e){
    refreshStatus.textContent="Gagal memperbarui dashboard. Coba lagi.";
  }finally{
    refreshButton.disabled=false;
  }
};
setInterval(()=>{if(!dlg.open&&!refreshButton.disabled)location.reload()},Math.max(1,CFG.refresh)*60000+15000);
</script></body></html>
"""


def render(results, refresh, cfg=None, hist=None, names=None, served=False):
    cfg = cfg or {}
    names = names or {}
    data = [dict(name=r["name"], alias=names.get(r["name"], ""), provider=r["provider"], error=r["error"],
                 rows=[dict(window=w["window"], pct=w["pct"], detail=w["detail"]) for w in r["rows"]]) for r in results]
    title = str(cfg.get("title") or "Dashboard API Key")
    meta = dict(title=title, hub=str(cfg.get("hub_name") or "API KEY"), hubImg=hub_image(cfg), refresh=refresh, boot=cfg.get("boot_intro", True) is not False,
                gen=datetime.now().strftime("%d/%m %H:%M"), genTs=int(time.time() * 1000), served=served)

    def js(o):  # aman ditanam di <script>: "<" di-escape agar "</script>" tidak bisa muncul dari data
        return json.dumps(o, ensure_ascii=True, separators=(",", ":")).replace("<", "\\u003c")

    vals = dict(TITLE=html.escape(title), CFG=js(meta), DATA=js(data), HIST=js(hist or {}))
    return re.sub(r"__(TITLE|CFG|DATA|HIST)__", lambda m: vals[m.group(1)], TEMPLATE)


def generate(cfg_path, *, demo=False, served=False):
    cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
    refresh = max(1, int(cfg.get("refresh_minutes", 30)))
    accounts = []
    env = {} if demo else load_env()
    for acc in cfg.get("accounts", []):
        provider = acc.get("provider")
        if demo or provider not in CHECKERS:
            accounts.append(acc)
        elif provider in ("claude_code", "codex"):
            if cli_path(acc).is_file():
                accounts.append(acc)
        else:
            key = env.get(acc.get("env"), "").strip()
            if key:
                accounts.append(dict(acc, _api_key=key))
    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(check, accounts))
    OUT.mkdir(exist_ok=True)
    new = not (OUT / "history.csv").exists()
    with open(OUT / "history.csv", "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["waktu", "akun", "jendela", "sisa_persen"])
        now = datetime.now().isoformat(timespec="seconds")
        for r in results:
            for x in r["rows"]:
                w.writerow([now, r["name"], x["window"], "" if x["pct"] is None else round(x["pct"], 1)])
    history = load_history()
    visible = {f'{r["name"]}|{w["window"]}' for r in results for w in r["rows"]}
    tmp = OUT / "index.html.tmp"
    tmp.write_text(render(results, refresh, cfg, {k: v for k, v in history.items() if k in visible},
                          load_names(), served=served), encoding="utf-8")
    os.replace(tmp, OUT / "index.html")
    return refresh, results


def _demo_reset(hours):
    return "reset " + (datetime.now() + timedelta(hours=hours)).strftime("%d/%m %H:%M")


def _demo_history(accounts, fake):
    """Riwayat 30 hari palsu (pola gigi gergaji: pakai -> reset) supaya bagan terisi. Ditulis ke history.csv demo."""
    rnd, now = random.Random(7), datetime.now()
    with open(OUT / "history.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["waktu", "akun", "jendela", "sisa_persen"])
        for a in accounts:
            if a.get("demo_error"):
                continue
            for row in fake[a["provider"]]:
                if row["pct"] is None:
                    continue
                period = 168 if "Mingguan" in row["window"] else 5 if "5 jam" in row["window"] else 24
                for h in range(30 * 24, 0, -1):
                    if row["window"] == "Kredit key":  # kredit menyusut pelan, tanpa reset
                        v = min(100, row["pct"] + h / 720 * 12)
                    else:
                        v = 100 - 100 * (((100 - row["pct"]) / 100 - h / period) % 1.0)
                    v = max(0, min(100, v + rnd.uniform(-1.5, 1.5)))
                    w.writerow([(now - timedelta(hours=h)).isoformat(timespec="seconds"), a["name"], row["window"], round(v, 1)])


def setup_demo():
    """Mode demo: data palsu, tanpa API key, tanpa internet. Hasil ditulis ke output/demo/."""
    global OUT
    fake = {
        "openrouter": [dict(window="Kredit key", pct=72, detail="sisa $7.20 dari $10.00"),
                       dict(window="Model gratis harian", pct=28, detail="sisa 14 dari 50")],
        "groq": [dict(window="Request", pct=88, detail="sisa 13200 dari 15000"),
                 dict(window="Token", pct=41, detail="sisa 2460 dari 6000")],
        "deepseek": [dict(window="Saldo", pct=None, detail="12.45 USD")],
        "anthropic": [dict(window="Request", pct=95, detail="sisa 4750 dari 5000"),
                      dict(window="Token", pct=6, detail="sisa 27000 dari 450000")],
        "claude_code": [dict(window="Sesi 5 jam", pct=58, detail=_demo_reset(2)),
                        dict(window="Mingguan", pct=19, detail=_demo_reset(71))],
        "codex": [dict(window="5 jam", pct=100, detail=_demo_reset(5)),
                  dict(window="Mingguan", pct=64, detail=_demo_reset(120))],
        "gemini": [dict(window="Status", pct=None, detail="Key valid")],
        "nvidia": [dict(window="Batas request", pct=None, detail="40 RPM (manual)"),
                   dict(window="Status", pct=None, detail="Katalog tersedia, key belum terverifikasi")],
        "openai": [dict(window="Status", pct=None, detail="Key valid (sedang kena rate limit)")],
    }

    def fake_checker(acc):
        if acc.get("demo_error"):
            raise Err(acc["demo_error"])
        return fake[acc["provider"]]

    for p in fake:
        CHECKERS[p] = fake_checker
    accounts = [dict(provider=p, name=n + " (demo)") for p, n in (
        ("openrouter", "OpenRouter"), ("groq", "Groq"), ("deepseek", "DeepSeek"), ("anthropic", "Claude API"),
        ("claude_code", "Claude Code"), ("codex", "Codex"), ("gemini", "Gemini"), ("nvidia", "NVIDIA"),
        ("openai", "OpenAI API"))]
    accounts.append(dict(provider="groq", name="Groq akun 2 (demo error)", demo_error="Key ditolak (HTTP 401)"))
    OUT = ROOT / "output" / "demo"  # terpisah dari output asli, history.csv asli tidak tersentuh
    OUT.mkdir(parents=True, exist_ok=True)
    _demo_history(accounts, fake)
    cfg = OUT / "config.demo.json"
    cfg.write_text(json.dumps({"refresh_minutes": 30, "hub_name": "DEMO", "accounts": accounts}), encoding="utf-8")
    return str(cfg)


def main():
    ap = argparse.ArgumentParser(description="Dashboard API Key")
    ap.add_argument("--config", default=str(ROOT / "config.json"))
    ap.add_argument("--serve", action="store_true", help="jalankan web server + perbarui otomatis")
    ap.add_argument("--demo", action="store_true", help="data palsu untuk melihat tampilan (tanpa API key)")
    ap.add_argument("--host", default="127.0.0.1", help="pakai 0.0.0.0 agar bisa dibuka dari HP (satu WiFi)")
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()
    if a.demo:
        a.config = setup_demo()
    elif not Path(a.config).exists():
        raise SystemExit("config.json belum ada. Salin config.example.json menjadi config.json lalu edit.")
    update = partial(generate, a.config, demo=a.demo, served=a.serve)
    refresh, _ = update()
    print("Dashboard dibuat:", OUT / "index.html")
    if not a.serve:
        return

    update_lock = threading.Lock()

    def loop():
        while True:
            time.sleep(refresh * 60)
            if not update_lock.acquire(blocking=False):
                continue
            try:
                update()
            except Exception as ex:
                print("Gagal memperbarui:", ex)
            finally:
                update_lock.release()
    threading.Thread(target=loop, daemon=True).start()

    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *x):
            pass

        def end_json(self, code, obj):
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b)

        def do_POST(self):
            path = self.path.split("?")[0]
            if path not in ("/rename", "/refresh"):
                return self.end_json(404, {"ok": False})
            org = self.headers.get("Origin")
            if org and urlparse(org).netloc != self.headers.get("Host"):
                return self.end_json(403, {"ok": False, "error": "origin"})
            if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
                return self.end_json(415, {"ok": False})
            if path == "/refresh":
                if not update_lock.acquire(blocking=False):
                    return self.end_json(409, {"ok": False})
                try:
                    update()
                except Exception as ex:
                    print("Gagal memperbarui:", ex)
                    return self.end_json(500, {"ok": False})
                finally:
                    update_lock.release()
                return self.end_json(200, {"ok": True})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if not 0 < n <= 4096:
                    return self.end_json(413, {"ok": False})
                body = json.loads(self.rfile.read(n))
                key = body["key"]
                name = re.sub(r"[\x00-\x1f\x7f]", "", str(body.get("name", ""))).strip()[:60]
                akun = {x.get("name") for x in json.loads(Path(a.config).read_text(encoding="utf-8")).get("accounts", [])}
                if not isinstance(key, str) or key not in akun:
                    return self.end_json(404, {"ok": False, "error": "akun tidak ada"})
                save_name(key, "" if name == key else name)
            except (ValueError, KeyError, TypeError, OSError):
                return self.end_json(400, {"ok": False})
            self.end_json(200, {"ok": True, "name": name or key})
    print(f"Buka http://{'localhost' if a.host == '127.0.0.1' else a.host}:{a.port}/  (Ctrl+C untuk berhenti)")
    ThreadingHTTPServer((a.host, a.port), partial(Quiet, directory=str(OUT))).serve_forever()


if __name__ == "__main__":
    main()
