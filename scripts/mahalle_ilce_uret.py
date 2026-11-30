"""mng_kargo/mahalle_ilce.json üretir: {plaka: {mahalle anahtarı: [ilçe adları]}}.

Kaynak: github.com/ubeydeozdmr/turkiye-api (MIT) — datasets/districts.json + neighborhoods.json.
Yeni mahalle/ilçe kurulunca yeniden koşturulur:  python scripts/mahalle_ilce_uret.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mng_kargo.cbs import MAHALLE_DOSYASI, mahalle_anahtar  # noqa: E402

KAYNAK = "https://raw.githubusercontent.com/ubeydeozdmr/turkiye-api/main/datasets/{}.json"


def main() -> None:
    ilceler = {d["id"]: d for d in requests.get(KAYNAK.format("districts"), timeout=60).json()}
    harita: dict[str, dict[str, list[str]]] = {}
    for m in requests.get(KAYNAK.format("neighborhoods"), timeout=120).json():
        ilce = ilceler[m["districtId"]]
        adlar = harita.setdefault(str(ilce["provinceId"]).zfill(2), {}).setdefault(mahalle_anahtar(m["name"]), [])
        if ilce["name"] not in adlar:
            adlar.append(ilce["name"])
    MAHALLE_DOSYASI.write_text(json.dumps(harita, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                               encoding="utf-8")
    print(f"{MAHALLE_DOSYASI}: {len(harita)} il, {sum(len(v) for v in harita.values())} mahalle anahtarı")


if __name__ == "__main__":
    main()
