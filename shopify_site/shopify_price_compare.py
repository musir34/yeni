# -*- coding: utf-8 -*-
"""
Shopify ↔ Trendyol Fiyat Karşılaştırma Servisi
==============================================
Shopify variant fiyatlarını (variant.price) panel ürün tablosundaki Trendyol
satış fiyatıyla (Product.sale_price) karşılaştırır.

Eşleştirme `ShopifyMapping` üzerinden yapılır — barkod eşleşmesi orada zaten
yapılmış durumda. Burada sadece o eşleşmelerin fiyat tarafına bakıyoruz.
"""
from __future__ import annotations

import logging
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Dict, List, Optional

from .shopify_config import ShopifyConfig

logger = logging.getLogger(__name__)


class PriceCompareService:
    """Shopify ↔ Trendyol satış fiyatı karşılaştırma servisi."""

    VARIANTS_PAGE_SIZE = 250
    TRENDYOL_PAGE_SIZE = 100
    AUTO_MAX_CHANGE_RATIO = 0.3  # otomatik iş tek seferde varyantların en çok %30'unu değiştirir

    PRICE_SYNC_QUERY = """
    query GetPriceSyncVariants($ids: [ID!]!) {
      nodes(ids: $ids) {
        ... on ProductVariant {
          id
          price
          compareAtPrice
          product { id }
        }
      }
    }
    """

    PRICE_SYNC_MUTATION = """
    mutation SyncVariantPrices($productId: ID!, $variants: [ProductVariantsBulkInput!]!) {
      productVariantsBulkUpdate(productId: $productId, variants: $variants, allowPartialUpdates: false) {
        productVariants { id price }
        userErrors { field message }
      }
    }
    """

    def __init__(self):
        self.config = ShopifyConfig

    def is_configured(self) -> bool:
        return self.config.is_configured()

    # ─────────────────────────────────────────────────────────────
    # GraphQL helper (shopify_stock_service ile aynı pattern)
    # ─────────────────────────────────────────────────────────────
    def _graphql(self, query: str, variables: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        import requests

        payload = {"query": query, "variables": variables or {}}
        resp = requests.post(
            self.config.graphql_url(),
            headers=self.config.get_headers(),
            json=payload,
            timeout=self.config.TIMEOUT,
        )
        if resp.status_code == 401:
            self.config.reset_token()
            resp = requests.post(
                self.config.graphql_url(),
                headers=self.config.get_headers(),
                json=payload,
                timeout=self.config.TIMEOUT,
            )
        resp.raise_for_status()
        body = resp.json()
        if body.get("errors"):
            raise RuntimeError(f"GraphQL errors: {body['errors']}")
        return body.get("data", {})

    # ─────────────────────────────────────────────────────────────
    # Shopify variant fiyatlarını çek
    # ─────────────────────────────────────────────────────────────
    def fetch_variant_prices(self) -> Dict[str, Dict[str, Any]]:
        """variant_id (GID) → {price, compareAtPrice, currency, title, product_title} sözlüğü."""
        query = """
        query GetVariantPrices($first: Int!, $after: String) {
          productVariants(first: $first, after: $after) {
            edges {
              node {
                id
                title
                price
                compareAtPrice
                product { title }
              }
            }
            pageInfo { hasNextPage endCursor }
          }
        }
        """
        result: Dict[str, Dict[str, Any]] = {}
        after: Optional[str] = None
        page = 0

        while True:
            data = self._graphql(query, {"first": self.VARIANTS_PAGE_SIZE, "after": after})
            block = data.get("productVariants", {})
            edges = block.get("edges", [])
            for edge in edges:
                node = edge["node"]
                result[node["id"]] = {
                    "price": _to_float(node.get("price")),
                    "compare_at_price": _to_float(node.get("compareAtPrice")),
                    "title": node.get("title", ""),
                    "product_title": (node.get("product") or {}).get("title", ""),
                }
            page += 1
            page_info = block.get("pageInfo", {})
            if not page_info.get("hasNextPage"):
                break
            after = page_info.get("endCursor")

        logger.info("[PRICE-CMP] %d Shopify variant fiyatı çekildi (%d sayfa)", len(result), page)
        return result

    # ─────────────────────────────────────────────────────────────
    # Karşılaştırma
    # ─────────────────────────────────────────────────────────────
    def fetch_trendyol_prices(self, model_code: Optional[str] = None) -> Dict[str, Decimal]:
        """barkod → müşterinin Trendyol'da gördüğü fiyat (canlı; indirim açıkken satış fiyatından düşük).

        Satışta olmayan bedende indirim görünmez; aynı ilanın bedenleri sitede farklı fiyata
        düşmesin diye ilandaki satıştaki bedenlerin en düşük fiyatı ilanın tüm bedenlerine uygulanır.
        """
        import base64
        import requests
        from trendyol_api import API_KEY, API_SECRET, SUPPLIER_ID

        url = f"https://apigw.trendyol.com/integration/product/sellers/{SUPPLIER_ID}/products/approved"
        headers = {
            "Authorization": "Basic " + base64.b64encode(f"{API_KEY}:{API_SECRET}".encode()).decode(),
            "User-Agent": f"{SUPPLIER_ID} - SelfIntegration",
            "storeFrontCode": "TR",
        }
        prices: Dict[str, Decimal] = {}
        page = 0
        while True:
            params: Dict[str, Any] = {"page": page, "size": self.TRENDYOL_PAGE_SIZE}
            if model_code:
                params["productMainId"] = model_code
            resp = requests.get(url, headers=headers, params=params, timeout=self.config.TIMEOUT)
            resp.raise_for_status()
            data = resp.json()
            for content in data.get("content") or []:
                seen = {}
                for variant in content.get("variants") or []:
                    price = variant.get("price") or {}
                    amount = _to_money(price.get("priceSeenByCustomer") or price.get("salePrice"))
                    if variant.get("barcode") and amount is not None and amount > 0:
                        seen[variant["barcode"]] = (amount, bool(variant.get("onSale")))
                on_sale = [amount for amount, selling in seen.values() if selling]
                for barcode, (amount, _) in seen.items():
                    prices[barcode] = min(on_sale) if on_sale else amount
            page += 1
            if page >= (data.get("totalPages") or 1):
                return prices

    def follow_trendyol_prices(self) -> Dict[str, Any]:
        """Zamanlanmış iş: tüm modellerde site fiyatını Trendyol müşteri fiyatı − 100 TL'ye çeker.

        Koruma: tek çalışmada varyantların AUTO_MAX_CHANGE_RATIO'dan fazlası değişecekse hiçbir şey
        yazmaz (bozuk veri ya da ilk kurulum); o durumda sayfadan elle eşitlenir.
        """
        live = self.fetch_trendyol_prices()
        report = self.compare(only_differences=False, live=live)
        by_status = report["summary"]["by_status"]
        changing = by_status.get("shopify_higher", 0) + by_status.get("trendyol_higher", 0)
        result = {"success": True, "blocked": False, "changing": changing, "updated": 0, "failed": 0, "errors": []}
        if changing > report["summary"]["total"] * self.AUTO_MAX_CHANGE_RATIO:
            result.update(success=False, blocked=True)
            logger.warning("Fiyat takibi durduruldu: %s / %s varyant değişecekti; sayfadan elle eşitleyin.",
                           changing, report["summary"]["total"])
            return result
        # Fiyatı tutan varyantta üstü çizili fiyat eskimiş olabilir; her model eşitlemeden geçer.
        for model_code in report["model_codes"]:
            synced = self.sync_model_prices(model_code, live)
            result["updated"] += synced["updated"]
            result["failed"] += synced["failed"]
            result["errors"].extend(synced["errors"])
        result["success"] = result["failed"] == 0
        if result["updated"] or result["failed"]:
            logger.info("Fiyat takibi: %s varyant güncellendi, %s başarısız.", result["updated"], result["failed"])
        return result

    def compare(
        self,
        only_differences: bool = True,
        min_diff_percent: float = 0.0,
        live: Optional[Dict[str, Decimal]] = None,
    ) -> Dict[str, Any]:
        """
        Eşleşmiş varyantları model koduna (Product.product_main_id) göre grupla
        ve her grup için Shopify ↔ Trendyol satış fiyatı karşılaştırması yap.

        Args:
            only_differences: True ise içinde tek bir farklı variant bile olmayan
                              model grupları atılır.
            min_diff_percent: Bir grubun en az bir varyantında bu eşiğin üzerinde
                              fark olmalı; aksi halde grup atılır. 0 ise filtre yok.

        Dönüş:
            {
              "success": True,
              "summary": {...},
              "groups": [
                {
                  "model_code": "ABC123",
                  "product_title": "...",
                  "variant_count": 3,
                  "shopify_price_range": [..., ...],
                  "trendyol_price_range": [..., ...],
                  "max_abs_diff_percent": 12.5,
                  "status_summary": {"equal": 1, "shopify_higher": 2, ...},
                  "worst_status": "shopify_higher",
                  "variants": [ {barcode, color, size, shopify_price, trendyol_price, diff, diff_percent, status, variant_title}, ... ]
                },
                ...
              ]
            }
        """
        from models import Product, ShopifyMapping

        mappings: List[ShopifyMapping] = ShopifyMapping.query.all()
        if not mappings:
            return {
                "success": True,
                "summary": _empty_summary(),
                "groups": [],
                "model_codes": [],
            }

        # Panel ürünlerini barkoda göre çek (model_kodu, title, color, size, fiyat için)
        barcodes = [m.barcode for m in mappings]
        products = {
            p.barcode: p
            for p in Product.query.filter(Product.barcode.in_(barcodes)).all()
        }

        if live is None:
            live = self.fetch_trendyol_prices()

        # Shopify fiyatlarını canlı çek
        shopify_prices = self.fetch_variant_prices()

        summary = _empty_summary()
        groups: Dict[str, Dict[str, Any]] = {}

        for m in mappings:
            sp = shopify_prices.get(m.shopify_variant_id)
            shopify_price = sp["price"] if sp else None

            product = products.get(m.barcode)
            # Canlı müşteri fiyatı; Trendyol'dan gelmeyen barkodda paneldeki satış fiyatı.
            source = live.get(m.barcode) or (product.sale_price if product else None)
            trendyol_price = float(source) if source else None
            target = _target_price(source)
            target_price = float(target) if target is not None else None

            if shopify_price is None and trendyol_price is None:
                continue

            # Fark, Trendyol fiyatına değil hedef fiyata (Trendyol − 100 TL) göre hesaplanır.
            diff = None
            diff_percent = None
            status = "unknown"
            if shopify_price is not None and target_price is not None:
                diff = round(shopify_price - target_price, 2)
                diff_percent = round((diff / target_price) * 100, 2)
                if abs(diff) < 0.01:
                    status = "equal"
                elif diff > 0:
                    status = "shopify_higher"
                else:
                    status = "trendyol_higher"
            elif shopify_price is not None and trendyol_price is None:
                status = "only_shopify"
            elif trendyol_price is not None and shopify_price is None:
                status = "only_trendyol"

            summary["by_status"][status] = summary["by_status"].get(status, 0) + 1
            summary["total"] += 1

            model_code = (product.product_main_id if product and product.product_main_id else None) or "(model kodu yok)"

            grp = groups.get(model_code)
            if grp is None:
                grp = {
                    "model_code": model_code,
                    "product_title": (product.title if product else None)
                                      or (sp["product_title"] if sp else None)
                                      or m.shopify_product_title
                                      or "",
                    "variants": [],
                    "status_summary": {},
                }
                groups[model_code] = grp

            grp["variants"].append({
                "barcode": m.barcode,
                "color": (product.color if product else "") or "",
                "size": (product.size if product else "") or "",
                "variant_title": (sp["title"] if sp else None) or m.shopify_variant_title or "",
                "shopify_variant_id": m.shopify_variant_id,
                "shopify_price": shopify_price,
                "trendyol_price": trendyol_price,
                "target_price": target_price,
                "diff": diff,
                "diff_percent": diff_percent,
                "status": status,
            })
            grp["status_summary"][status] = grp["status_summary"].get(status, 0) + 1

        # Grup özetlerini hesapla
        STATUS_PRIORITY = ["trendyol_higher", "shopify_higher", "only_shopify", "only_trendyol", "unknown", "equal"]
        result_groups: List[Dict[str, Any]] = []

        for g in groups.values():
            sh_prices = [v["shopify_price"] for v in g["variants"] if v["shopify_price"] is not None]
            ty_prices = [v["trendyol_price"] for v in g["variants"] if v["trendyol_price"] is not None]
            tg_prices = [v["target_price"] for v in g["variants"] if v["target_price"] is not None]
            diffs = [v["diff_percent"] for v in g["variants"] if v["diff_percent"] is not None]
            max_abs = max((abs(d) for d in diffs), default=0.0)
            has_diff = any(v["status"] != "equal" for v in g["variants"])

            if only_differences and not has_diff:
                continue
            if min_diff_percent > 0 and max_abs < min_diff_percent:
                continue

            g["variant_count"] = len(g["variants"])
            g["shopify_price_range"] = [min(sh_prices), max(sh_prices)] if sh_prices else [None, None]
            g["trendyol_price_range"] = [min(ty_prices), max(ty_prices)] if ty_prices else [None, None]
            g["target_price_range"] = [min(tg_prices), max(tg_prices)] if tg_prices else [None, None]
            g["max_abs_diff_percent"] = round(max_abs, 2)
            g["worst_status"] = next((s for s in STATUS_PRIORITY if g["status_summary"].get(s)), "equal")

            # Grup içinde varyantları farkı yüksekten düşüğe sırala
            g["variants"].sort(
                key=lambda v: abs(v["diff_percent"]) if v["diff_percent"] is not None else -1,
                reverse=True,
            )
            result_groups.append(g)

        # Grupları en yüksek mutlak fark % değerine göre sırala
        result_groups.sort(key=lambda g: g["max_abs_diff_percent"], reverse=True)

        return {
            "success": True,
            "summary": summary,
            "groups": result_groups,
            "model_codes": sorted(groups),
        }

    def sync_model_prices(self, model_code: str, live: Optional[Dict[str, Decimal]] = None) -> Dict[str, Any]:
        """Bir modelin eşleşmiş Shopify varyantlarını hedef fiyata (Trendyol müşteri fiyatı − 100 TL, taban 649,90) çek.

        Site Trendyol'u izler: fiyat hedeften farklıysa (pahalı ya da ucuz) hedefe yazılır.
        """
        from models import Product, ShopifyMapping
        from sqlalchemy import or_

        query = Product.query.filter_by(product_main_id=model_code)
        if model_code == "(model kodu yok)":
            query = Product.query.filter(or_(
                Product.product_main_id == model_code,
                Product.product_main_id.is_(None),
                Product.product_main_id == "",
            ))
        products = {p.barcode: p for p in query.all()}
        mappings = ShopifyMapping.query.filter(ShopifyMapping.barcode.in_(products)).all() if products else []
        result = {"success": True, "updated": 0, "unchanged": 0, "skipped": 0, "failed": 0, "errors": []}
        if not mappings:
            result["success"] = False
            result["errors"].append("Bu model için eşleşmiş ürün bulunamadı.")
            return result

        # Fiyat istemciden alınmaz; Trendyol'dan canlı okunur, gelmeyen barkodda veritabanındaki kullanılır.
        if live is None:
            live = {} if model_code == "(model kodu yok)" else self.fetch_trendyol_prices(model_code)
        targets = {}
        compares = {}  # üstü çizili fiyat = Trendyol müşteri fiyatı; hedeften yüksek değilse boş
        for mapping in mappings:
            source = _to_money(live.get(mapping.barcode) or products[mapping.barcode].sale_price)
            price = _target_price(source)
            if price is None:
                result["skipped"] += 1
                continue
            targets[mapping.shopify_variant_id] = price
            compares[mapping.shopify_variant_id] = source if source > price else None

        variant_ids = list(targets)
        pending = {}
        for start in range(0, len(variant_ids), self.VARIANTS_PAGE_SIZE):
            ids = variant_ids[start:start + self.VARIANTS_PAGE_SIZE]
            data = self._graphql(self.PRICE_SYNC_QUERY, {"ids": ids})
            nodes = {node["id"]: node for node in data.get("nodes", []) if node and node.get("id")}
            for variant_id in ids:
                node = nodes.get(variant_id)
                product_id = ((node or {}).get("product") or {}).get("id")
                if not node or not product_id:
                    result["skipped"] += 1
                    continue
                compare = compares[variant_id]
                if _to_money(node.get("price")) == targets[variant_id] and _to_money(node.get("compareAtPrice")) == compare:
                    result["unchanged"] += 1
                    continue
                pending.setdefault(product_id, []).append({
                    "id": variant_id,
                    "price": format(targets[variant_id], ".2f"),
                    "compareAtPrice": format(compare, ".2f") if compare is not None else None,
                })

        # Shopify aynı ürüne ait varyantları kabul eder; stok gönderilmez.
        for product_id, variants in pending.items():
            for start in range(0, len(variants), self.VARIANTS_PAGE_SIZE):
                batch = variants[start:start + self.VARIANTS_PAGE_SIZE]
                try:
                    data = self._graphql(self.PRICE_SYNC_MUTATION, {"productId": product_id, "variants": batch})
                    payload = data.get("productVariantsBulkUpdate") or {}
                    errors = payload.get("userErrors") or []
                    if errors:
                        result["failed"] += len(batch)
                        result["errors"].extend(error.get("message", "Shopify fiyat güncellemesini reddetti.") for error in errors)
                        continue
                    returned = {v["id"]: _to_money(v.get("price")) for v in (payload.get("productVariants") or [])}
                    for variant in batch:
                        if returned.get(variant["id"]) == targets[variant["id"]]:
                            result["updated"] += 1
                        else:
                            result["failed"] += 1
                            result["errors"].append(f"{variant['id']}: fiyat güncellemesi doğrulanamadı.")
                except Exception as exc:
                    # Önceki başarılı grupları kaybetmeden kısmi sonucu bildir.
                    result["failed"] += len(batch)
                    result["errors"].append(str(exc))

        result["success"] = result["failed"] == 0
        return result


def _to_money(val: Any) -> Optional[Decimal]:
    try:
        amount = Decimal(str(val))
        return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if amount.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


PRICE_OFFSET = Decimal("100")    # site fiyatı = Trendyol müşteri fiyatı − 100 TL
PRICE_FLOOR = Decimal("649.90")  # site fiyatı bunun altına inmez


def _target_price(val: Any) -> Optional[Decimal]:
    """Trendyol satış fiyatından sitenin hedef fiyatı; geçersiz fiyatta None."""
    price = _to_money(val)
    if price is None or price <= 0:
        return None
    return max(price - PRICE_OFFSET, PRICE_FLOOR)


def _to_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _empty_summary() -> Dict[str, Any]:
    return {
        "total": 0,
        "by_status": {
            "equal": 0,
            "shopify_higher": 0,
            "trendyol_higher": 0,
            "only_shopify": 0,
            "only_trendyol": 0,
        },
    }


price_compare_service = PriceCompareService()
