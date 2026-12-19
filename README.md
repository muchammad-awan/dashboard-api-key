# Dashboard API Key

Semua kuota, saldo, dan status API key dalam **satu dashboard**. Satu skrip Python tanpa dependensi (hanya library bawaan), jalan di Windows, macOS, dan Linux.

*English: one dashboard for all your AI API keys' quota/balance. Single stdlib-only Python script, config-driven.*

<p align="center"><img src="docs/orbit-gelap.png" alt="Dashboard API Key - tema gelap" width="49%"> <img src="docs/orbit-terang.png" alt="Dashboard API Key - tema terang" width="49%"></p>

## Tampilan

Tema gelap bergaya HUD dengan tombol di bawah ringkasan:

- **Orbit** (bawaan): peta dengan satu node per akun, jalur data berkedip, hub di tengah yang berubah warna sesuai kondisi. Di layar HP peta diganti dua gaya: **Tangga** atau **Bagan** (pohon).
- **Kartu**: satu kartu per limit (cincin persen, status, hitung mundur reset, dan bagan mini), dikelompokkan per provider. Bisa diatur **rentang** bagan (24 jam / 7 hari / 30 hari), **filter** provider, dan **urutan** (paling sedikit / paling banyak).
- **Modal detail**: klik node atau kartu mana pun. Isinya satu panel per limit: persen, status, waktu reset + hitung mundur, nilai sekarang / terendah / rata-rata, dan bagan besar yang bisa di-hover. Pindah antar akun dengan tombol panah, panah keyboard, atau geser di HP.
- Panel **Reset berikutnya** (timeline hitung mundur) dan **Status akun** di bagian bawah. Pilihan tampilan diingat di browser.
- **Ganti nama akun**: buka kartu, klik ikon ✎ di samping nama, ketik nama baru, Enter. Kosongkan lalu simpan untuk kembali ke nama asli. Dengan `--serve` nama tersimpan di `output/names.json` (`config.json` dan riwayat grafik tidak berubah). Tanpa `--serve` (file dibuka langsung) nama hanya tersimpan di browser itu. Catatan: dengan `--host 0.0.0.0`, siapa pun di WiFi yang sama bisa mengganti nama.
- Tema **Gelap** (bawaan) dan **Terang**: tombolnya ada di baris tombol, pilihannya diingat di browser.
- **Refresh** langsung mengecek ulang akun saat dashboard dijalankan dengan `--serve`. Kalau halaman HTML dibuka langsung, tombol memuat ulang hasil yang sudah dibuat.

Bagan memakai `output/history.csv`, yang bertambah satu baris per limit setiap dashboard diperbarui (30 hari terakhir ditampilkan). Saat baru dipakai, bagan masih kosong dan terisi seiring update berjalan.

Warna: hijau > 50%, kuning 21-50%, merah <= 20%, biru = hanya info (saldo / key valid), merah putus-putus = gagal dicek. Mood di tengah peta: *Normal*, *Peringatan* (ada yang <= 30% atau gagal), *Kritis* (ada yang <= 10%).

Opsi tampilan di `config.json` (semuanya opsional):

```json
{ "title": "Kuota AI Saya", "hub_name": "BUDI", "hub_image": "logo.png", "accounts": [ ... ] }
```

`title` = judul halaman (kata terakhir diberi gradasi), `hub_name` = label di tengah peta, `hub_image` = gambar bulat di tengah (png/jpg/svg/webp, maks 2 MB, path relatif ke folder skrip atau absolut). `boot_intro` = `false` untuk mematikan layar pembuka "SYSTEM ONLINE" (hanya tampil sekali per tab browser, bisa diklik untuk dilewati). Pakai nama akun yang unik, karena riwayat dicocokkan lewat nama akun + nama limit.

## Provider yang didukung

| Provider (`provider`) | Yang ditampilkan | Sumber |
|---|---|---|
| `openrouter` | Sisa kredit key, kuota model gratis harian | API resmi |
| `groq` | Sisa request harian & token per menit | Header resmi dari satu permintaan inferensi kecil per cek |
| `anthropic` | Sisa request & token (Claude API key) | Header resmi (`count_tokens`, gratis) |
| `deepseek` | Saldo | API resmi |
| `moonshot` | Saldo (Kimi) | API resmi |
| `claude_code` | Sisa sesi 5 jam & mingguan (langganan) | ⚠️ Tidak resmi |
| `codex` | Sisa kuota 5 jam & mingguan (ChatGPT) | ⚠️ Tidak resmi |
| `openai`, `gemini`, `xai`, `mistral` | Status key | Daftar model melalui API resmi |
| `nvidia` | Status katalog model dan batas request jika diisi manual | API katalog publik dan `rpm` dari `config.json` |

Cek Gemini dan NVIDIA membaca daftar model tanpa memakai token inferensi. Kuota Gemini berlaku per proyek dan dapat dilihat di [Google AI Studio](https://aistudio.google.com/rate-limit). Endpoint daftar model Gemini dan NVIDIA tidak memberikan angka sisa kuota ke dashboard.

Model bawaan untuk mengecek Groq adalah `openai/gpt-oss-20b`. Kalau `config.json` masih menetapkan `"model": "llama-3.1-8b-instant"` di akun Groq, hapus opsi itu untuk memakai bawaan atau isi dengan model chat yang tersedia di akunmu.

Kalau Groq mengembalikan **HTTP 401**, periksa apakah `env` akun Groq di `config.json` menunjuk ke variabel yang berisi key aktif dari [Groq Console](https://console.groq.com/keys). Dengan konfigurasi contoh, variabelnya `GROQ_API_KEY`. Kalau nilai lama sudah disetel di environment terminal, nilai itu didahulukan dari `.env`. Untuk memakai nilai dari `.env` di PowerShell, jalankan `Remove-Item Env:GROQ_API_KEY -ErrorAction SilentlyContinue` di terminal tempat kamu akan menjalankan ulang server.

Untuk NVIDIA Build, penyedia menyatakan bahwa batas trial berbeda per model dan batas maksimum akun bisa dilihat di menu akun kanan atas. Endpoint katalog yang dicek dashboard tidak mengembalikan angka sisa limit inferensi. [Penjelasan NVIDIA](https://forums.developer.nvidia.com/t/request-more-4-000-credits-option-on-build-nvidia-com/344567)

⚠️ Endpoint "tidak resmi" bisa berubah atau berhenti bekerja kapan saja.

## Persiapan: pasang Python dan Git

Butuh **Python 3.8+** (tanpa library tambahan) dan Git. Cek dulu: `python --version` dan `git --version`.

**Windows** (PowerShell):

```powershell
winget install -e --id Python.Python.3.12
winget install -e --id Git.Git
```

Setelah itu **tutup dan buka lagi PowerShell**. Kalau `python` masih tidak dikenali, matikan alias Microsoft Store di *Settings → Apps → Advanced app settings → App execution aliases* (matikan `python.exe` dan `python3.exe`). Alternatif tanpa winget: unduh dari [python.org/downloads](https://www.python.org/downloads/) dan centang **Add python.exe to PATH** saat memasang.

**macOS**: `brew install python git`. **Debian/Ubuntu**: `sudo apt install python3 git`, lalu pakai `python3` sebagai ganti `python`.

## Mulai cepat

```bash
git clone https://github.com/muchammad-awan/dashboard-api-key.git
cd dashboard-api-key

cp .env.example .env              # Windows: copy .env.example .env
cp config.example.json config.json
# isi key di .env. Akun dengan key kosong otomatis disembunyikan

python dashboard.py               # hasil: output/index.html (buka di browser)
python dashboard.py --serve       # web server + auto-update, buka http://localhost:8765
```

## Coba tampilan tanpa API key (mode demo)

```bash
python dashboard.py --demo           # hasil: output/demo/index.html
python dashboard.py --demo --serve   # buka http://localhost:8765
```

Lalu buka **http://localhost:8765**. Yang bisa dicoba: tombol Orbit/Kartu, Gelap/Terang, klik node untuk detail dan grafik, ✎ untuk ganti nama, dan perkecil jendela untuk tampilan HP.

<p align="center"><img src="docs/detail-gelap.png" alt="Detail akun" width="60%"> <img src="docs/hp-gelap.png" alt="Tampilan HP" width="22%"></p>

Mode demo memakai data palsu: tidak butuh `.env`, `config.json`, maupun internet. Hasilnya ditulis ke `output/demo/`, terpisah dari output dan `history.csv` asli.

`claude_code` dan `codex` membaca file login CLI (`~/.claude/.credentials.json` dan `~/.codex/auth.json`) dan tampil jika file itu tersedia. Di macOS, login Claude Code disimpan di Keychain sehingga `claude_code` belum bisa dibaca.

## Format `config.json`

```json
{ "refresh_minutes": 30,
  "accounts": [
    { "provider": "openrouter", "name": "OpenRouter kerja", "env": "OPENROUTER_API_KEY" },
    { "provider": "openrouter", "name": "OpenRouter pribadi", "env": "OPENROUTER_API_KEY_2" },
    { "provider": "nvidia", "name": "NVIDIA", "env": "NVIDIA_API_KEY", "rpm": 40 }
  ] }
```

Satu provider boleh dipakai berkali-kali (beberapa key/akun). `env` = nama variabel di `.env`. Opsional: `model` (groq/anthropic), `path` (lokasi file login codex/claude_code).

Untuk NVIDIA, isi `rpm` dengan batas request per menit yang tertera di akunmu. Angka `40` di atas hanya contoh. Gunakan bilangan bulat positif, atau hilangkan `rpm` maupun isi `null` jika belum tahu batasnya. Dashboard menampilkan angka itu sebagai **batas manual** tanpa persentase sisa. Simpan `config.json` lalu klik **Refresh** jika memakai `--serve`, atau jalankan ulang `python dashboard.py` jika memakai server statis.

## Jalan otomatis

- **Windows**: `schtasks /Create /SC MINUTE /MO 30 /TN "Dashboard API Key" /TR "python C:\path\dashboard.py"`
- **Linux/macOS**: `*/30 * * * * python3 /path/dashboard.py` (crontab)
- Atau biarkan `--serve` berjalan; ia memperbarui sendiri tiap `refresh_minutes`.

## Hosting lokal

Jalankan perintah dari folder proyek setelah mengisi `.env` dan menyiapkan `config.json`. Kedua cara di bawah memakai Python bawaan tanpa paket tambahan.

### Server bawaan dashboard

```powershell
python dashboard.py --serve
```

Buka [http://localhost:8765](http://localhost:8765). Tombol **Refresh** langsung mengecek ulang akun. Server juga memperbarui data otomatis sesuai `refresh_minutes` di `config.json`. Kalau port 8765 sudah dipakai, tambahkan `--port 8080` dan buka [http://localhost:8080](http://localhost:8080). Jalankan `python dashboard.py --help` untuk melihat opsi lainnya.

### Server HTML statis

```powershell
python dashboard.py
python -m http.server 8000 --bind 127.0.0.1 --directory output
```

Buka [http://localhost:8000](http://localhost:8000). Kalau port 8000 sudah dipakai, ganti dengan `8080` lalu buka [http://localhost:8080](http://localhost:8080). Untuk mengambil data baru, jalankan lagi `python dashboard.py` di terminal lain dari folder proyek, lalu klik **Refresh** atau muat ulang halaman. Server HTML bisa tetap berjalan.

Tekan **Ctrl+C** di terminal tempat server berjalan untuk menghentikannya. Di macOS dan Linux, gunakan `python3` jika perintah `python` tidak tersedia.

### Buka dari HP di WiFi yang sama

1. Sambungkan laptop dan HP ke WiFi yang sama. Cari alamat IP lokal laptop:
   - **Windows** — buka PowerShell, jalankan `ipconfig`, lalu cari **IPv4 Address** di bagian **Wireless LAN adapter Wi-Fi**. Kalau laptop memakai kabel LAN, lihat bagian **Ethernet adapter** yang aktif.
   - **macOS** — buka **System Settings → Wi-Fi → Details → TCP/IP**, lalu lihat **IP Address**.
   - **Linux** — jalankan `ip -4 addr`, lalu cari alamat setelah `inet` pada antarmuka WiFi atau Ethernet yang aktif. Abaikan antarmuka `lo` (`127.0.0.1`).
2. Jika server sudah berjalan, hentikan dulu dengan **Ctrl+C**. Jalankan kembali dengan salah satu perintah berikut:

   **Server bawaan dashboard**

   ```powershell
   python dashboard.py --serve --host 0.0.0.0
   ```

   **Server HTML statis**

   ```powershell
   python dashboard.py
   python -m http.server 8000 --bind 0.0.0.0 --directory output
   ```

3. Di browser HP, pakai IP laptop dan port server. Kalau IP laptop `192.168.1.23`, buka [http://192.168.1.23:8765](http://192.168.1.23:8765) untuk server dashboard atau [http://192.168.1.23:8000](http://192.168.1.23:8000) untuk server HTML statis.

Gunakan WiFi pribadi karena dashboard tidak punya login.

## Keamanan

- Key hanya dibaca dari `.env` / login CLI lokal dan hanya dikirim ke provider masing-masing. Key **tidak pernah** ditulis ke HTML maupun riwayat.
- `.env`, `config.json`, dan `output/` sudah masuk `.gitignore`. Cek `git status` sebelum push.
- Kalau key pernah ter-commit, anggap bocor: cabut dan buat ulang di dashboard provider.

## Menambah provider

Tambahkan fungsi dengan dekorator `@checker("nama")` di `dashboard.py` yang mengembalikan daftar `dict(window=..., pct=0-100 atau None, detail=...)`. Pull request diterima.

## Lisensi

MIT
