# Dashboard API Key

Semua kuota, saldo, dan status API key dalam **satu dashboard**. Satu skrip Python tanpa dependensi (hanya library bawaan), jalan di Windows, macOS, dan Linux.

*English: one dashboard for all your AI API keys' quota/balance. Single stdlib-only Python script, config-driven.*

## Provider yang didukung

| Provider (`provider`) | Yang ditampilkan | Sumber |
|---|---|---|
| `openrouter` | Sisa kredit key, kuota model gratis harian | API resmi |
| `groq` | Sisa request & token (rate limit) | Header resmi |
| `anthropic` | Sisa request & token (Claude API key) | Header resmi (`count_tokens`, gratis) |
| `deepseek` | Saldo | API resmi |
| `moonshot` | Saldo (Kimi) | API resmi |
| `claude_code` | Sisa sesi 5 jam & mingguan (langganan) | ⚠️ Tidak resmi |
| `codex` | Sisa kuota 5 jam & mingguan (ChatGPT) | ⚠️ Tidak resmi |
| `openai`, `gemini`, `xai`, `mistral` | Hanya cek key masih valid | API resmi (tidak ada API kuota) |

⚠️ Endpoint "tidak resmi" bisa berubah atau berhenti bekerja kapan saja.

## Mulai cepat

```bash
git clone https://github.com/awan-vibecoder/dashboard-api-key.git
cd dashboard-api-key

cp .env.example .env              # Windows: copy .env.example .env
cp config.example.json config.json
# isi key di .env, hapus akun yang tidak dipakai dari config.json

python dashboard.py               # hasil: output/index.html (buka di browser)
python dashboard.py --serve       # web server + auto-update, buka http://localhost:8765
```

`claude_code` dan `codex` tidak butuh key di `.env`; keduanya membaca login CLI yang sudah ada (`~/.claude/.credentials.json` dan `~/.codex/auth.json`). Di macOS, login Claude Code disimpan di Keychain sehingga `claude_code` belum bisa dibaca.

## Format `config.json`

```json
{ "refresh_minutes": 30,
  "accounts": [
    { "provider": "openrouter", "name": "OpenRouter kerja", "env": "OPENROUTER_API_KEY" },
    { "provider": "openrouter", "name": "OpenRouter pribadi", "env": "OPENROUTER_API_KEY_2" }
  ] }
```

Satu provider boleh dipakai berkali-kali (beberapa key/akun). `env` = nama variabel di `.env`. Opsional: `model` (groq/anthropic), `path` (lokasi file login codex/claude_code).

## Jalan otomatis

- **Windows**: `schtasks /Create /SC MINUTE /MO 30 /TN "Dashboard API Key" /TR "python C:\path\dashboard.py"`
- **Linux/macOS**: `*/30 * * * * python3 /path/dashboard.py` (crontab)
- Atau biarkan `--serve` berjalan; ia memperbarui sendiri tiap `refresh_minutes`.

## Buka dari HP

`python dashboard.py --serve --host 0.0.0.0` lalu buka `http://IP-PC:8765` dari HP di WiFi yang sama. Jangan dipakai di WiFi publik; dashboard tidak punya login.

## Keamanan

- Key hanya dibaca dari `.env` / login CLI lokal dan hanya dikirim ke provider masing-masing. Key **tidak pernah** ditulis ke HTML maupun riwayat.
- `.env`, `config.json`, dan `output/` sudah masuk `.gitignore`. Cek `git status` sebelum push.
- Kalau key pernah ter-commit, anggap bocor: cabut dan buat ulang di dashboard provider.

## Menambah provider

Tambahkan fungsi dengan dekorator `@checker("nama")` di `dashboard.py` yang mengembalikan daftar `dict(window=..., pct=0-100 atau None, detail=...)`. Pull request diterima.

## Lisensi

MIT
