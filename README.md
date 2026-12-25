# editpdf

Ganti kalimat di PDF yang sudah jadi, dengan font yang sama dan baris disusun ulang.

## Contoh hasil

Atas sebelum, bawah sesudah: "Senin sampai Sabtu" diganti "Selasa sampai Minggu", lalu barisnya disusun ulang.

![Sebelum dan sesudah](docs/contoh.png)

## Pakai

```sh
pip install -r requirements.txt
python pdfedit.py masuk.pdf keluar.pdf edits.json folder_font
```

Contoh `edits.json`:

```json
[{"old": "Senin sampai Sabtu", "new": "Selasa sampai Minggu", "left": true}]
```

- `folder_font` berisi berkas TTF dengan nama yang cocok dengan nama font di PDF.
- Kunci tambahan: `lines`, `center`, `left`, `page_contains`, `page_lacks`. Untuk menukar: `{"swap": ..., "with": ..., "line_re": ...}`.

Lisensi: AGPL-3.0, mengikuti PyMuPDF.
