# SECURITY — Kebijakan Keamanan Sistem & Kepatuhan Data
## Platform Digital Operasional Kacang Dua Kelinci

| Item | Nilai |
|---|---|
| Versi | 0.1 (Draft) |
| Tanggal | 24 Nov 2026 |
| Status | Menunggu review stakeholder |
| Acuan | [SRS.md](SRS.md), [ARCHITECTURE.md](ARCHITECTURE.md), [DECISIONS.md](DECISIONS.md) |

---

## 1. Model Ancaman Sistem (*Threat Model STRIDE Ringkas*)

| Kategori Ancaman | Risiko Potensial | Tindakan Mitigasi yang Diterapkan |
|---|---|---|
| **Spoofing (Pemalsuan Identitas)** | Pengguna memalsukan identitas untuk menandatangani dokumen e-sign atau melihat data. | Autentikasi tunggal (SSO) wajib via Microsoft Entra ID dengan OpenID Connect dan PKCE. |
| **Tampering (Manipulasi Data)** | Perubahan angka omzet pada transaksi atau modifikasi berkas PDF yang sudah disetujui. | Hash dokumen SHA-256 tersimpan terpisah di database; audit trail append-only; proteksi write-once MinIO. |
| **Repudiation (Penyangkalan)** | Penandatangan menyangkal telah menyetujui transaksi pengadaan barang. | Perekaman jejak audit lengkap (User ID SSO, timestamp NTP tersinkronisasi, IP address, user-agent). |
| **Information Disclosure (Kebocoran Data)** | Manajer cabang melihat data omzet atau formula produksi cabang lain. | Penerapan Row-Level Security (RLS) di database PostgreSQL berdasarkan `app.user_scope`. |
| **Denial of Service (DoS)** | Lonjakan lalu lintas sensor atau query laporan berat melumpuhkan database analitik. | Partisi tabel bulanan, rate limiting API, pemisahan database analitik dari database operasional. |
| **Elevation of Privilege (Eskalasi Hak)** | Salesman memodifikasi batasan wilayah kunjungan untuk memalsukan kehadiran. | Otorisasi berbasis peran (RBAC) di sisi server API; token claims divalidasi setiap request. |

---

## 2. Matriks Otorisasi Berbasis Peran (*RBAC Matrix*)

| Peran (*Role*) | Akses Dashboard | Ingest / ETL | Persetujuan e-Sign | Modul Gudang | Modul HR | Modul Rute | IoT Pabrik |
|---|:---:|:---:|:---:|:---:|:---:|:---:|:---:|
| `admin` | Penuh | Penuh | Kelola Semua | Penuh | Penuh | Penuh | Penuh |
| `it_ops` | Read | Penuh | Audit Only | Read | Read | Read | Monitoring |
| `head_sales` | Nasional | Read Only | Approver | Read Only | Read Tim | Monitoring | Read Only |
| `head_region` | Wilayah Sendiri | - | Approver | Read Depo | Read Tim | Monitoring | - |
| `brand_manager` | Brand Sendiri | - | Approver | - | - | - | - |
| `branch_manager`| Cabang Sendiri | - | Approver | Pengawasan | Read Tim | Pengawasan | - |
| `warehouse` | - | - | - | Transaksi | - | - | - |
| `hr` | - | - | - | - | Kelola HR | - | - |
| `salesman` | - | - | - | - | Presensi | Input Rute | - |
| `factory_supervisor` | - | - | - | - | Presensi | - | Kelola IoT |

---

## 3. Segmentasi Jaringan On-Premise & Kendali Egress

```mermaid
graph TD
  subgraph DMZ_Proxy ["Zona Proxy Keluar (Terkontrol)"]
    FW[Firewall Egress]
  end

  subgraph Factory_OT ["Jaringan OT Pabrik (VLAN Terisolasi)"]
    SENSORS[Sensor IoT] -->|MQTT TLS| GW[Edge IoT Gateway]
  end

  subgraph Internal_DC ["Data Center On-Premise"]
    GW -->|Port 8883 TLS| EMQX[EMQX Broker]
    K8S[Kubernetes Cluster App & API]
    DB[(PostgreSQL & TimescaleDB)]
    GPU[Server vLLM GPU]
  end

  K8S -->|Hanya ke Entra ID & Teams| FW --> M365[Microsoft 365 Cloud]
  GPU -.->|Tidak Boleh Akses Internet| FW
  DB -.->|Tidak Boleh Akses Internet| FW
```

- **Aturan Egress:** Seluruh server komputasi, database, dan AI dilarang mengakses internet umum. Akses keluar hanya diizinkan untuk endpoint resmi Microsoft 365 (`login.microsoftonline.com`, `graph.microsoft.com`) melalui forward proxy korporat.

---

## 4. Kepatuhan Pelindungan Data Pribadi (UU No. 27/2022 - UU PDP)
1. **Minimisasi Data:** Data presensi karyawan hanya menyimpan foto wajah saat check-in dan titik koordinat radius kerja, tanpa merekam riwayat pelacakan lokasi kontinu 24 jam.
2. **Larangan PII pada AI:** Data yang dikirimkan ke model vLLM hanya berupa angka agregat bisnis. Nama karyawan, NIK, nomor telepon, dan data pribadi lainnya dilarang masuk ke prompt model bahasa.
3. **Enkripsi Data:** Data saat transit wajib menggunakan TLS 1.2+ atau TLS 1.3. Seluruh volume penyimpanan database dan dokumen MinIO dienkripsi pada media penyimpanan (*AES-256 at-rest*).

---

## 5. Kontrol Keamanan API yang Sudah Diimplementasikan (30 Nov 2026)

Status implementasi sementara sebelum SSO Entra ID terpasang. Kode: `backend/app/security.py` dan `backend/app/hardening.py`.

| Kontrol | Implementasi | Catatan |
|---|---|---|
| Autentikasi | Token Bearer bertanda tangan HMAC-SHA256 (`AUTH_TOKEN_SECRET`, TTL `AUTH_TOKEN_TTL_HOURS`). Header `X-User-Email` tidak dipercaya lagi. | Ganti ke OIDC/Entra ID (US-21). Password login masih satu untuk semua (`AUTH_LOGIN_PASSWORD`). |
| Otorisasi (RBAC) | `require_roles(...)` di setiap endpoint; `admin` selalu diizinkan. | Matriks peran: §2. |
| Anti-IDOR | Kepemilikan objek dicek di server, bukan dipercaya dari body/query. | Lihat §5.1. |
| Idempotency | Header `Idempotency-Key` generik + operasi kritis idempoten secara alami. | Lihat §5.2. |
| Audit trail | Tabel `audit_log` append-only (trigger menolak UPDATE/DELETE), semua request non-GET + login sukses/gagal. | US-31. |
| Rate limit login | Maks. 5 gagal per (IP, email) per 15 menit → `429` + `Retry-After`. | In-memory: per proses, reset saat restart. |
| Header keamanan | `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, `Cache-Control: no-store` untuk `/api/`, HSTS bila HTTPS. | |
| Link e-sign email | Parameter `sig` HMAC atas (doc_id, email, aksi), berlaku 7 hari. | |
| Perangkat IoT | Header `X-Device-Key` dibandingkan constant-time dengan `IOT_INGEST_KEY`. | Rencana: mTLS MQTT. |
| IP penandatangan | Endpoint sign mencatat IP klien asli (sebelumnya hardcode `127.0.0.1`). | Di belakang proxy, set `--proxy-headers`. |

### 5.1 Anti-IDOR (Insecure Direct Object Reference)
Prinsip: **identitas selalu diambil dari token**, dan setiap akses ke objek ber-ID dicek kepemilikan/scope-nya. Objek milik orang lain dijawab `404` (bukan `403`) agar keberadaan ID tidak bocor.

| Endpoint | Aturan |
|---|---|
| `GET /ops/visits` | Peran `salesman` dipaksa ke email sendiri; parameter `salesman_email` diabaikan. Manajer melihat semua. |
| `POST /ops/visits/check-in` | `salesman_email`/`salesman_name` dari body ditimpa dengan identitas token. |
| `POST /ops/visits/{id}/complete` | Salesman hanya bisa menyelesaikan kunjungan miliknya → selain itu `404`. |
| `POST /esign/documents/{id}/sign` | Hanya signer terdaftar dengan status `CURRENT` (giliran berurutan). |
| `POST /hr/leave/requests/{id}/decision` | Hanya manajer dalam scope peran/wilayah; tidak boleh menyetujui cuti sendiri. |
| `GET /hr/attendance/me`, `/hr/leave/requests` | Selalu data milik pemegang token. |

### 5.2 Idempotency
1. **Header `Idempotency-Key`** (opsional, maks. 128 karakter) pada `POST/PUT/PATCH/DELETE /api/v1/*`:
   - Disimpan di tabel `idempotency_keys` per (aktor, method, path, key) selama 24 jam — key milik user lain tidak saling memengaruhi.
   - Retry dengan key + body sama → respons tersimpan dikembalikan tanpa eksekusi ulang, header `Idempotent-Replayed: true`.
   - Key sama dengan body berbeda → `422`. Request pertama masih berjalan → `409`.
   - Respons `5xx` tidak disimpan sehingga klien boleh retry.
   - Klien sebaiknya membuat satu UUID per aksi pengguna (bukan per percobaan) dan memakainya ulang saat retry.
2. **Idempoten secara alami** pada operasi yang memutasi stok atau status:
   - `POST /ops/transfers/{no}/receive`: `UPDATE ... WHERE status != 'RECEIVED'` (kunci optimistik); panggilan ulang mengembalikan `already_received: true` tanpa memutasi `fact_stock` dua kali. Transfer tidak ada → `404`.
   - `POST /ops/visits/{id}/complete`: kunjungan yang sudah `COMPLETED` tidak ditimpa (`already_completed: true`).
   - Presensi HR: unik per (email, tanggal); keputusan cuti hanya dari status `PENDING`; e-sign hanya dari status `CURRENT`.

### 5.3 Risiko yang masih terbuka
- Password login bersama → wajib diganti SSO sebelum produksi.
- Rate limiter dan penjadwal in-process → jalankan satu worker, atau pindahkan state ke Redis.
- GPS presensi dan kunjungan masih bisa dipalsukan dari perangkat (mitigasi: foto + audit, deteksi anomali).
- Skrip lama (`frontend/public/index.html`, `scripts/test_api.py`, `scripts/test_all_modules.py`) masih memakai `X-User-Email` dan akan ditolak.
