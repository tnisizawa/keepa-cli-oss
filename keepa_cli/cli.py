"""Keepa API で Amazon 商品データを取得・検索・追跡する CLI。

対応コマンドでは --json で結果を JSON 形式で出力できる。

使用例:
    python -m keepa_cli B00XXXXXXX          # get 省略可
    python -m keepa_cli get B00XXXXXXX B00YYYYYYY --rating --stats 90
    python -m keepa_cli get B00XXXXXXX --offers 20   # FBA/FBM/BuyBox も取る
    python -m keepa_cli token               # トークン残量のみ（消費なし）
    python -m keepa_cli find --selection '{"rootCategory": 2127212051, "monthlySold_gte": 100}'
    python -m keepa_cli categories 2127212051 --parents
    python -m keepa_cli search "wireless mouse" --asins-only
    python -m keepa_cli search-categories camera
    python -m keepa_cli bestsellers 281052 --limit 50
    python -m keepa_cli deals --selection '{"priceTypes": [0], "deltaPercentRange": [20, 100]}'
    python -m keepa_cli lightning B00M0QVG3W
    python -m keepa_cli seller A2L77EE7U53NWQ --storefront
    python -m keepa_cli sellers --selection '{"hasFBA": true, "activeOnly": true}'
    python -m keepa_cli topsellers --limit 20
    python -m keepa_cli graph B00M0QVG3W -o chart.png --range 90
    python -m keepa_cli tracking add B00M0QVG3W --price 4999 --meta "値下げ待ち"
    python -m keepa_cli tracking list --asins-only
    python -m keepa_cli tracking notifications --since 2026-12-01
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from pathlib import Path

from .client import (
    BEST_SELLERS_RANGES,
    DEAL_PRICE_TYPES,
    DEFAULT_DOMAIN,
    DOMAINS,
    LIGHTNING_DEAL_STATES,
    KeepaAPIError,
    best_sellers,
    browsing_deals,
    category_search,
    fetch_categories,
    fetch_product_report,
    get_token_status,
    graph_image,
    lightning_deals,
    most_rated_sellers,
    product_finder,
    product_search,
    seller_finder,
    seller_info,
    tracking_add,
    tracking_get,
    tracking_list,
    tracking_list_names,
    tracking_notifications,
    tracking_remove,
    tracking_remove_all,
    tracking_set_webhook,
)

_ASIN_RE = re.compile(r"^[A-Za-z0-9]{10}$")
_SELLER_ID_RE = re.compile(r"^[A-Za-z0-9]{8,20}$")
_SUBCOMMANDS = {
    "get", "token", "find", "categories", "search", "search-categories",
    "bestsellers", "deals", "lightning", "seller", "sellers", "topsellers",
    "graph", "tracking",
}


def _asin_arg(value: str) -> str:
    if not _ASIN_RE.match(value):
        raise argparse.ArgumentTypeError(f"ASIN は半角英数字10桁: {value!r}")
    # ASIN は大文字。小文字で渡されても Keepa に届く前に揃える
    return value.upper()


def _positive_int(value: str) -> int:
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"整数を指定してください: {value!r}") from None
    if n < 1:
        raise argparse.ArgumentTypeError("1以上の整数を指定してください")
    return n


def _non_negative_int(value: str) -> int:
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"整数を指定してください: {value!r}") from None
    if n < 0:
        raise argparse.ArgumentTypeError("0以上の整数を指定してください")
    return n


def _offers_arg(value: str) -> int:
    n = _positive_int(value)
    if not 20 <= n <= 100:
        raise argparse.ArgumentTypeError(
            "offers は 20〜100 の範囲で指定してください（Keepa API の仕様）"
        )
    return n


def _per_page_arg(value: str) -> int:
    n = _positive_int(value)
    if n < 50 or n > 10000:
        raise argparse.ArgumentTypeError(
            "perPage は 50〜10000 の範囲で指定してください（Keepa API の仕様）"
        )
    return n


def _domain_arg(value: str) -> int:
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"domain は整数で指定してください: {value!r}") from None
    if n not in DOMAINS:
        raise argparse.ArgumentTypeError(
            f"domain は {', '.join(str(d) for d in sorted(DOMAINS))} のいずれか: {n}"
        )
    return n


def _selection_arg(value: str) -> dict:
    """Product Finder の条件JSON（文字列、または @ファイル / 既存ファイルのパス）"""
    text = value
    if value.startswith("@"):
        try:
            text = Path(value[1:]).read_text(encoding="utf-8")
        except OSError as e:
            raise argparse.ArgumentTypeError(f"条件ファイルを読めません: {e}") from None
    else:
        try:
            path = Path(value)
            if len(value) < 255 and path.is_file():
                text = path.read_text(encoding="utf-8")
        except OSError:
            pass
    try:
        selection = json.loads(text)
    except json.JSONDecodeError as e:
        raise argparse.ArgumentTypeError(f"条件JSONとして解釈できません: {e}") from None
    if not isinstance(selection, dict):
        raise argparse.ArgumentTypeError("条件JSONはオブジェクト（{...}）にしてください")
    return selection


def _seller_id_arg(value: str) -> str:
    if not _SELLER_ID_RE.match(value):
        raise argparse.ArgumentTypeError(f"seller ID は半角英数字8〜20桁: {value!r}")
    return value.upper()


def _limit_arg(value: str) -> int:
    """表示件数。0 は「全部」"""
    return _non_negative_int(value)


def _float_arg(value: str) -> float:
    try:
        return float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"数値を指定してください: {value!r}") from None


def _deal_price_type_arg(value: str) -> int:
    n = _non_negative_int(value)
    if n not in DEAL_PRICE_TYPES:
        raise argparse.ArgumentTypeError(
            f"price type は {', '.join(str(p) for p in DEAL_PRICE_TYPES)} のいずれか: {n}"
        )
    return n


def _json_arg(value: str):
    """JSON（文字列、@ファイル、既存ファイルのパス）を dict / list として読む"""
    text = value
    if value.startswith("@"):
        try:
            text = Path(value[1:]).read_text(encoding="utf-8")
        except OSError as e:
            raise argparse.ArgumentTypeError(f"JSONファイルを読めません: {e}") from None
    else:
        try:
            path = Path(value)
            if len(value) < 255 and path.is_file():
                text = path.read_text(encoding="utf-8")
        except OSError:
            pass
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise argparse.ArgumentTypeError(f"JSONとして解釈できません: {e}") from None
    if not isinstance(data, (dict, list)):
        raise argparse.ArgumentTypeError("JSONはオブジェクト（{...}）か配列（[...]）にしてください")
    return data


def _fmt_price(val, symbol: str = "¥") -> str:
    if val is None:
        return "-"
    if isinstance(val, float) and not val.is_integer():
        return f"{symbol}{val:,.2f}"
    return f"{symbol}{val:,.0f}"


def _fmt_num(val) -> str:
    if val is None:
        return "-"
    try:
        return f"{val:,}"
    except (TypeError, ValueError):
        return str(val)


def _fmt_date(iso) -> str:
    """ISO 8601（UTC）文字列の日付部分。日付だけを見せる"""
    if not iso:
        return "-"
    return iso[:10]


def _fmt_monthly_sold(r: dict) -> str:
    """月間販売数の行。Keepa は Amazon の「先月N点以上購入」の段階値を返す"""
    sold = r.get("monthlySold")
    if sold is None:
        return "月間販売数: なし（Amazonが公表していない商品）"
    per_seller = r.get("soldPerNewSeller")
    suffix = f"  (新品出品者1人あたり {per_seller})" if per_seller is not None else ""
    return f"月間販売数: {sold:,}以上{suffix}"


def _print_product(r: dict, symbol: str = "¥", *, stats=None, offers=None) -> None:
    print(f"=== {r.get('asin', '')} ===")
    print(f"  商品名: {r.get('title') or '-'}")
    if r.get("brand"):
        print(f"  ブランド: {r['brand']}")
    print()
    print(
        f"  降下回数: 30日={_fmt_num(r.get('drops30'))}  90日={_fmt_num(r.get('drops90'))}"
        f"  180日={_fmt_num(r.get('drops180'))}  365日={_fmt_num(r.get('drops365'))}"
    )
    print(f"  ランキング: {_fmt_num(r.get('salesRank'))}")
    print(f"  {_fmt_monthly_sold(r)}")
    print()
    print(f"  Amazon価格: {_fmt_price(r.get('amazonPrice'), symbol)}"
          f"  (出品: {'あり' if r.get('amazonSeller') else 'なし'})")
    print(f"  新品最安:   {_fmt_price(r.get('newPrice'), symbol)}")
    print(f"  FBA最安:    {_fmt_price(r.get('fbaPrice'), symbol)}")
    print(f"  FBM最安:    {_fmt_price(r.get('fbmPrice'), symbol)}")
    print(f"  Warehouse:  {_fmt_price(r.get('warehousePrice'), symbol)}")
    print(f"  BuyBox:     {_fmt_price(r.get('buyBoxPrice'), symbol)}")
    print(f"  中古最安:   {_fmt_price(r.get('usedPrice'), symbol)}")
    if offers and r.get("offersSuccessful") is not True:
        print("  ※ 出品情報の更新失敗。出品者系の現在価格は表示していません")
    elif not offers and all(r.get(k) is None for k in ("fbaPrice", "fbmPrice", "warehousePrice", "buyBoxPrice")):
        print("  ※ 出品者系の価格（FBA/FBM/Warehouse/BuyBox）は --offers で取得できます")
    print()
    print(f"  新品出品者数: {_fmt_num(r.get('countNew'))}")
    print(f"  中古出品者数: {_fmt_num(r.get('countUsed'))}")
    print()
    print(f"  レビュー数: {_fmt_num(r.get('countReviews'))}")
    if r.get("rating") is not None:
        print(f"  評価: {r['rating']} / 5")
    print(f"  出品開始: {_fmt_date(r.get('listedSinceDate'))}"
          f"  最終更新: {_fmt_date(r.get('lastUpdateDate'))}")
    print()
    for label, key in ((f"指定期間（{stats}日）", "avg"), ("30日", "avg30"), ("90日", "avg90"),
                       ("180日", "avg180"), ("365日", "avg365")):
        avg = r.get(key)
        if avg:
            print(
                f"  {label}平均 — Amazon: {_fmt_price(avg.get('amazon'), symbol)}"
                f"  新品: {_fmt_price(avg.get('new'), symbol)}"
                f"  BuyBox: {_fmt_price(avg.get('buyBox'), symbol)}"
            )
    print()


def cmd_get(args: argparse.Namespace) -> int:
    symbol = DOMAINS[args.domain]["currency"]
    report = fetch_product_report(
        args.asins, stats=args.stats, rating=args.rating,
        domain=args.domain, offers=args.offers,
    )
    accounted = {item["asin"] for item in report.items}
    accounted.update(report.invalid_asins + report.unconfirmed_asins + report.unprocessed_asins)
    missing = [a for a in dict.fromkeys(args.asins) if a not in accounted]
    errors = list(report.errors)
    if report.failure:
        errors.append(str(report.failure))
        if report.failure.details:
            errors.append(f"詳細: {report.failure.details}")
    incomplete = (errors or missing or report.invalid_asins or report.offers_failed_asins
                  or report.unconfirmed_asins or report.unprocessed_asins)
    code = 0 if not incomplete else (1 if report.items else 2)

    if args.json:
        print(json.dumps({
            "domain": args.domain,
            "stats_days": args.stats,
            "asin_count": len(args.asins),
            "returned_count": len(report.items),
            "missing_asins": missing,
            "invalid_asins": report.invalid_asins,
            "offers_failed_asins": report.offers_failed_asins,
            "unconfirmed_asins": report.unconfirmed_asins,
            "unprocessed_asins": report.unprocessed_asins,
            "errors": errors,
            "tokens_left": report.tokens_left,
            "items": report.items,
        }, ensure_ascii=False, indent=2))
    else:
        for item in report.items:
            _print_product(item, symbol, stats=args.stats, offers=args.offers)
        for label, asins in (
            ("Keepa から返らなかったASIN", missing),
            ("無効なASIN", report.invalid_asins),
            ("応答未確認（再実行で重複消費の可能性あり）", report.unconfirmed_asins),
            ("未処理のASIN", report.unprocessed_asins),
        ):
            if asins:
                print(f"※ {label}: {', '.join(asins)}")
        print(f"トークン残: {_fmt_num(report.tokens_left)}")
    for error in errors:
        print(f"Keepa API エラー: {error}", file=sys.stderr)
    return code


def cmd_token(args: argparse.Namespace) -> int:
    info = get_token_status()
    if args.json:
        print(json.dumps(
            {"tokens_left": info["tokensLeft"], "refill_rate": info["refillRate"],
             "refill_in": info["refillIn"]},
            ensure_ascii=False, indent=2,
        ))
        return 0
    print(
        f"トークン残: {info['tokensLeft']} (回復: {info['refillRate']}/min,"
        f" 次回復まで: {info['refillIn']}ms)"
    )
    return 0


def cmd_find(args: argparse.Namespace) -> int:
    selection = dict(args.selection)
    if args.per_page is not None:
        selection["perPage"] = args.per_page
    result = product_finder(selection, page=args.page, domain=args.domain)

    if args.json:
        print(json.dumps(
            {
                "domain": args.domain,
                "total_results": result["total_results"],
                "returned_count": len(result["asins"]),
                "tokens_left": result["tokens_left"],
                "asins": result["asins"],
            },
            ensure_ascii=False, indent=2,
        ))
        return 0

    total = result["total_results"]
    total_text = f"{total:,}件" if isinstance(total, int) else "不明"
    print(f"該当件数: {total_text}  このページ: {len(result['asins'])}件")
    for asin in result["asins"]:
        print(asin)
    print(f"トークン残: {result['tokens_left']}")
    return 0


def _print_categories(categories: dict) -> None:
    def sort_key(item):
        cid, cat = item
        return (-(cat.get("product_count") or 0), cid)

    for cid, cat in sorted(categories.items(), key=sort_key):
        name = cat.get("name") or "-"
        parent = cat.get("parent")
        parent_text = "-" if parent in (None, -1, 0) else str(parent)
        print(f"{cid}  {name}  (親: {parent_text}, 商品数: {_fmt_num(cat.get('product_count'))})")


def cmd_categories(args: argparse.Namespace) -> int:
    ids = args.ids or []
    if not ids and not args.root:
        print("カテゴリIDを指定するか --root を付けてください", file=sys.stderr)
        return 2
    if not ids:
        ids = [0]  # 0 は全ルートカテゴリ

    categories = fetch_categories(ids, domain=args.domain, parents=args.parents)

    if args.json:
        print(json.dumps(
            {str(cid): cat for cid, cat in categories.items()},
            ensure_ascii=False, indent=2,
        ))
        return 0

    _print_categories(categories)
    return 0


def _strip_html(text: str) -> str:
    """deal の title はまれに HTML が入ったまま返る"""
    return re.sub(r"<[^>]+>", "", text or "")


def _print_search_item(index: int, product: dict, symbol: str = "¥") -> None:
    price = product.get("newPrice")
    if price is None:
        price = product.get("amazonPrice")
    parts = [f"{index:2d}. {product.get('asin', '')}", _fmt_price(price, symbol)]
    if product.get("salesRank"):
        parts.append(f"ランキング {_fmt_num(product['salesRank'])}")
    if product.get("rating") is not None:
        parts.append(f"評価 {product['rating']}")
    if product.get("countReviews"):
        parts.append(f"レビュー {_fmt_num(product['countReviews'])}")
    print("  " + "  ".join(parts))
    if product.get("title"):
        print(f"      {product['title']}")


def cmd_search(args: argparse.Namespace) -> int:
    """Product Search（/search?type=product）"""
    symbol = DOMAINS[args.domain]["currency"]
    result = product_search(
        args.term, domain=args.domain, asins_only=args.asins_only,
        stats=args.stats, update=args.update, rating=args.rating,
    )
    products = result["products"]
    asins = result["asins"] if args.asins_only else [p["asin"] for p in products]
    limit = args.limit or None
    shown = asins[:limit] if limit else asins
    shown_products = products[:limit] if limit else products

    if args.json:
        print(json.dumps({
            "domain": args.domain,
            "term": args.term,
            "asins_only": args.asins_only,
            "returned_count": len(asins),
            "asins": shown,
            "items": shown_products,
            "tokens_left": result["tokens_left"],
            "refill_rate": result["refill_rate"],
        }, ensure_ascii=False, indent=2))
        return 0

    print(f'検索: {args.term}  結果: {len(asins)}件（最大20件）')
    if args.asins_only:
        for i, asin in enumerate(shown, 1):
            print(f"{i:2d}. {asin}")
    else:
        for i, product in enumerate(shown_products, 1):
            _print_search_item(i, product, symbol)
    if limit and len(asins) > limit:
        print(f"… 残り {len(asins) - limit}件（--limit 0 で全部）")
    print(f"トークン残: {result['tokens_left']}")
    return 0


def cmd_search_categories(args: argparse.Namespace) -> int:
    """Category Search（/search?type=category）"""
    categories = category_search(args.term, domain=args.domain)
    if args.json:
        print(json.dumps(
            {str(cid): cat for cid, cat in categories.items()},
            ensure_ascii=False, indent=2,
        ))
        return 0
    if not categories:
        print(f'カテゴリ検索: {args.term}  該当なし')
        return 0
    print(f'カテゴリ検索: {args.term}  {len(categories)}件（最大50件）')
    _print_categories(categories)
    return 0


def cmd_bestsellers(args: argparse.Namespace) -> int:
    """Best Sellers（/bestsellers）"""
    result = best_sellers(
        args.category, domain=args.domain, range_=args.rank_range,
        month=args.month, year=args.year, variations=args.variations,
        sublist=args.sublist,
    )
    asins = result["asins"]
    limit = args.limit or None
    shown = asins[:limit] if limit else asins

    if args.json:
        print(json.dumps({
            "domain": args.domain,
            "category": result["category"],
            "category_id": result["category_id"],
            "found": result["found"],
            "total_count": len(asins),
            "asins": shown,
            "last_update_date": result["last_update_date"],
            "tokens_left": result["tokens_left"],
        }, ensure_ascii=False, indent=2))
        return 0

    if not result["found"]:
        print(f"カテゴリ {result['category']} の売れ筋リストは見つかりませんでした")
        print("  （Keepa にリストが無い場合はトークンは消費されません）")
        print(f"トークン残: {result['tokens_left']}")
        return 0

    print(f"ベストセラー: カテゴリ {result['category']}  {len(asins):,}件"
          f"  最終更新: {_fmt_date(result['last_update_date'])}")
    for i, asin in enumerate(shown, 1):
        print(f"{i:4d}. {asin}")
    if limit and len(asins) > limit:
        print(f"… 残り {len(asins) - limit:,}件（--limit 0 で全部）")
    print(f"トークン残: {result['tokens_left']}")
    return 0


def cmd_deals(args: argparse.Namespace) -> int:
    """Browsing Deals（/deal）"""
    symbol = DOMAINS[args.domain]["currency"]
    result = browsing_deals(args.selection, page=args.page, domain=args.domain)
    items = result["items"]
    limit = args.limit or None
    shown = items[:limit] if limit else items

    if args.json:
        print(json.dumps({
            "domain": args.domain,
            "page": result["page"],
            "count": result["count"],
            "returned_count": len(shown),
            "items": shown,
            "categories": result["categories"],
            "tokens_left": result["tokens_left"],
        }, ensure_ascii=False, indent=2))
        return 0

    print(f"ディール: {result['count']}件（1ページ150件まで、page {result['page']}）")
    for i, deal in enumerate(shown, 1):
        percent = deal.get("delta_percent")
        percent_text = f"{percent:+.0f}%" if isinstance(percent, (int, float)) else "-"
        print(f"{i:3d}. {deal.get('asin')}  {_fmt_price(deal.get('price'), symbol)}"
              f"  {percent_text}  (平均 {_fmt_price(deal.get('avg'), symbol)})")
        if deal.get("title"):
            print(f"      {_strip_html(deal['title'])}")
    if limit and len(items) > limit:
        print(f"… 残り {len(items) - limit}件")
    if result["count"] >= 150:
        print(f"※ 150件に達しました。続きは --page {result['page'] + 1} で"
              "（page×150 が 10,000 まで）")
    print(f"トークン残: {result['tokens_left']}")
    return 0


def cmd_lightning(args: argparse.Namespace) -> int:
    """Lightning Deals（/lightningdeal）"""
    symbol = DOMAINS[args.domain]["currency"]
    if not args.asin and not args.all:
        print("ASIN を指定するか、全件なら --all --yes を付けてください", file=sys.stderr)
        return 2
    if args.asin and args.all:
        print("ASIN と --all は同時に指定できません（どちらか一方）", file=sys.stderr)
        return 2
    if args.all and not args.yes:
        print(
            "全件取得は最大 500 トークンかかります（10件以下なら10）。"
            "実行するときは --yes も付けてください",
            file=sys.stderr,
        )
        return 2

    result = lightning_deals(
        args.asin, domain=args.domain, state=args.state,
        confirm_full_list=bool(args.all and args.yes),
    )
    items = result["items"]
    limit = args.limit or None
    shown = items[:limit] if limit else items

    if args.json:
        print(json.dumps({
            "domain": args.domain,
            "asin": result["asin"],
            "count": result["count"],
            "items": shown,
            "tokens_left": result["tokens_left"],
        }, ensure_ascii=False, indent=2))
        return 0

    if not items:
        print("該当する lightning deal はありません")
    for i, deal in enumerate(shown, 1):
        percent_off = deal.get("percent_off")
        percent_text = f"{percent_off}% OFF" if percent_off is not None else "OFF率不明"
        print(f"{i:3d}. {deal.get('asin')}  {_fmt_price(deal.get('deal_price'), symbol)}"
              f"  ({percent_text}, {deal.get('deal_state')})"
              f"  終了: {_fmt_date(deal.get('end_time_iso'))}")
        if deal.get("title"):
            print(f"      {deal['title']}")
    if limit and len(items) > limit:
        print(f"… 残り {len(items) - limit}件")
    print(f"トークン残: {result['tokens_left']}")
    return 0


def _print_seller(seller: dict, symbol: str = "¥", limit=None) -> None:
    print(f"=== {seller.get('seller_name') or seller.get('seller_id')}"
          f" ({seller.get('seller_id')}) ===")
    if seller.get("business_name"):
        print(f"  事業者名: {seller['business_name']}")
    if seller.get("address"):
        print(f"  住所: {' / '.join(seller['address'])}")
    for label, key in (("代表者", "representative"), ("業種", "business_type"),
                       ("VAT ID", "vat_id"), ("電話", "phone_number"),
                       ("メール", "email")):
        if seller.get(key):
            print(f"  {label}: {seller[key]}")
    print(f"  FBA: {'あり' if seller.get('has_fba') else '不明/なし'}"
          f"  追跡開始: {_fmt_date(seller.get('tracking_since_date'))}"
          f"  最終更新: {_fmt_date(seller.get('last_update_date'))}")
    counts = seller.get("rating_count") or []
    if counts:
        labels = ("30日", "90日", "365日", "全期間")
        text = "  ".join(f"{labels[i] if i < len(labels) else i}={_fmt_num(v)}"
                         for i, v in enumerate(counts))
        print(f"  評価数: {text}")
    positives = seller.get("positive_rating") or []
    if positives:
        print(f"  肯定率: {' / '.join(str(v) + '%' for v in positives)}")
    if seller.get("storefront_asin_count") is not None:
        print(f"  出品数（storefront）: {_fmt_num(seller['storefront_asin_count'])}"
              f"  最終確認: {_fmt_date(seller.get('storefront_last_update_date'))}")
    asins = seller.get("asins") or []
    if asins:
        show = asins[:limit] if limit else asins
        print(f"  出品ASIN: {len(asins):,}件")
        for asin in show:
            print(f"    {asin}")
        if limit and len(asins) > limit:
            print(f"    … 残り {len(asins) - limit:,}件（--limit 0 で全部）")
    print()


def cmd_seller(args: argparse.Namespace) -> int:
    """Seller Information（/seller）"""
    symbol = DOMAINS[args.domain]["currency"]
    result = seller_info(args.seller_ids, domain=args.domain, storefront=args.storefront)

    if args.json:
        print(json.dumps({
            "domain": args.domain,
            "requested": result["requested"],
            "missing": result["missing"],
            "sellers": result["sellers"],
            "tokens_left": result["tokens_left"],
        }, ensure_ascii=False, indent=2))
        return 0

    for seller in result["sellers"].values():
        _print_seller(seller, symbol, limit=args.limit or None)
    if result["missing"]:
        print(f"※ 見つからなかった seller: {', '.join(result['missing'])}")
        print("  （Keepa にデータが無い場合はトークンは消費されません）")
    print(f"トークン残: {result['tokens_left']}")
    return 0


def cmd_sellers(args: argparse.Namespace) -> int:
    """Seller Finder（/sellerquery）"""
    selection = dict(args.selection)
    if args.per_page is not None:
        selection["perPage"] = args.per_page
    result = seller_finder(selection, page=args.page, domain=args.domain)
    seller_ids = result["seller_ids"]
    limit = args.limit or None
    shown = seller_ids[:limit] if limit else seller_ids

    if args.json:
        print(json.dumps({
            "domain": args.domain,
            "total_results": result["total_results"],
            "returned_count": len(seller_ids),
            "seller_ids": shown,
            "tokens_left": result["tokens_left"],
        }, ensure_ascii=False, indent=2))
        return 0

    total = result["total_results"]
    total_text = f"{total:,}件" if isinstance(total, int) else "不明"
    print(f"該当出品者: {total_text}  このページ: {len(seller_ids)}件")
    for seller_id in shown:
        print(seller_id)
    if limit and len(seller_ids) > limit:
        print(f"… 残り {len(seller_ids) - limit}件")
    print("※ 出品者情報は seller <ID> で取得できます（1回100件まで）")
    print(f"トークン残: {result['tokens_left']}")
    return 0


def cmd_topsellers(args: argparse.Namespace) -> int:
    """Most Rated Sellers（/topseller）"""
    result = most_rated_sellers(domain=args.domain)
    seller_ids = result["seller_ids"]
    limit = args.limit or None
    shown = seller_ids[:limit] if limit else seller_ids

    if args.json:
        print(json.dumps({
            "domain": args.domain,
            "count": result["count"],
            "seller_ids": shown,
            "tokens_left": result["tokens_left"],
        }, ensure_ascii=False, indent=2))
        return 0

    print(f"高評価セラー: {result['count']:,}件（評価数の多い順）")
    for i, seller_id in enumerate(shown, 1):
        print(f"{i:5d}. {seller_id}")
    if limit and len(seller_ids) > limit:
        print(f"… 残り {len(seller_ids) - limit:,}件（--limit 0 で全部）")
    print(f"トークン残: {result['tokens_left']}")
    return 0


def cmd_graph(args: argparse.Namespace) -> int:
    """Graph Image API（/graphimage）"""
    output = args.output or f"{args.asin}-graph.png"
    result = graph_image(
        args.asin, output, domain=args.domain, types=args.types,
        subranks=args.subranks, monthlysold=args.monthlysold,
        range_=args.range, yzoom=args.yzoom, width=args.width, height=args.height,
        title=args.title, legend=args.legend, lw=args.lw,
    )
    if args.json:
        print(json.dumps({"domain": args.domain, **result}, ensure_ascii=False, indent=2))
        return 0
    print(f"保存しました: {result['path']}  ({result['bytes']:,}バイト)")
    print("※ この API は画像だけを返すため、トークン残量は表示されません（1トークン/画像、"
          "90分以内の同一リクエストは0）")
    return 0


def _print_tracking(tracking: dict, symbol: str = "¥") -> None:
    print(f"=== {tracking.get('asin')} ===")
    state = "有効" if tracking.get("is_active") else "停止中"
    interval = tracking.get("update_interval")
    interval_text = f"{interval}時間ごと" if interval else "-"
    ttl = tracking.get("ttl")
    if ttl is None:
        ttl_text = "-"
    elif ttl == 0:
        ttl_text = "期限なし"
    elif ttl > 0:
        ttl_text = f"{ttl}時間"
    else:
        ttl_text = "既存の期限を維持"
    print(f"  状態: {state}  更新: {interval_text}  期限: {ttl_text}"
          f"  作成: {_fmt_date(tracking.get('create_date'))}")
    for threshold in tracking.get("threshold_values") or []:
        value = threshold.get("thresholdValue", threshold.get("thresholdValueCSV"))
        if isinstance(value, list) and value:
            value = value[-1]
        direction = "以下" if threshold.get("isDrop") else "以上"
        print(f"  希望: csvType {threshold.get('csvType')} が {_fmt_price(value, symbol)} {direction}"
              f"  (domain {threshold.get('domain')})")
    for notify_if in tracking.get("notify_if") or []:
        cause = "在庫切れ" if int(notify_if.get("notifyIfType", 0)) == 0 else "再入荷"
        print(f"  通知: {cause} (csvType {notify_if.get('csvType')}, domain {notify_if.get('domain')})")
    if tracking.get("tracking_list_name"):
        print(f"  リスト: {tracking['tracking_list_name']}")
    if tracking.get("meta_data"):
        print(f"  メモ: {tracking['meta_data']}")
    print()


def cmd_tracking(args: argparse.Namespace) -> int:
    """Tracking API（/tracking）"""
    action = args.tracking_command
    symbol = DOMAINS[args.domain]["currency"]

    if action == "add":
        if args.tracking_json is not None:
            if args.asins:
                print("ASIN と --tracking-json は同時に指定できません", file=sys.stderr)
                return 2
            trackings = args.tracking_json
        else:
            if not args.asins:
                print("追跡する ASIN を指定するか --tracking-json を渡してください", file=sys.stderr)
                return 2
            trackings = []
            for asin in args.asins:
                item = {
                    "asin": asin, "mainDomainId": args.domain,
                    "updateInterval": args.update_interval, "ttl": args.ttl,
                }
                if args.meta:
                    item["metaData"] = args.meta
                if args.price is not None:
                    item["thresholdValues"] = [{
                        "thresholdValue": args.price, "domain": args.domain,
                        "csvType": args.csv_type, "isDrop": True,
                    }]
                trackings.append(item)
        result = tracking_add(trackings, list_name=args.list_name, domain=args.domain)
        # バッチの一部失敗は error に失敗 ASIN の一覧が入る（公式仕様）
        incomplete = bool(result.get("error"))
        code = 0 if not incomplete else (1 if result["count"] else 2)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            for tracking in result["trackings"]:
                _print_tracking(tracking, symbol)
            print(f"追跡を登録しました: {result['count']}件"
                  f"（消費 {result.get('tokens_consumed') if result.get('tokens_consumed') is not None else result['count']} トークン）")
            print(f"トークン残: {result['tokens_left']}")
        if incomplete:
            print(f"※ 一部の追跡を登録できませんでした: {result['error']}", file=sys.stderr)
        return code

    if action == "list":
        result = tracking_list(
            asins_only=args.asins_only, page=args.page,
            per_page=args.per_page, list_name=args.list_name,
        )
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.asins_only:
            print(f"追跡中: {result['count']:,}件")
            for asin in result["asins"]:
                print(asin)
            return 0
        print(f"追跡中: {result['count']:,}件")
        for tracking in result["trackings"]:
            _print_tracking(tracking, symbol)
        return 0

    if action == "get":
        result = tracking_get(args.asin, list_name=args.list_name)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if not result["trackings"]:
            print(f"{args.asin} の追跡はありません")
            return 0
        for tracking in result["trackings"]:
            _print_tracking(tracking, symbol)
        return 0

    if action == "remove":
        result = tracking_remove(args.asin, list_name=args.list_name)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        print(f"追跡を削除しました: {result['asin']}")
        print(f"トークン残: {result['tokens_left']}")
        return 0

    if action == "remove-all":
        if not args.yes:
            print("追跡を全部削除します。実行するときは --yes も付けてください", file=sys.stderr)
            return 2
        result = tracking_remove_all(list_name=args.list_name)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        target = f"リスト {args.list_name}" if args.list_name else "追跡リスト全体"
        print(f"{target} を削除しました")
        print(f"トークン残: {result['tokens_left']}")
        return 0

    if action == "notifications":
        result = tracking_notifications(
            since=args.since, revise=args.revise, all_=args.all,
            read_only=args.read_only, list_name=args.list_name,
        )
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        print(f"通知: {result['count']:,}件（since: {args.since}）")
        for i, notification in enumerate(result["notifications"], 1):
            print(f"{i:3d}. {notification.get('asin')}  {_fmt_date(notification.get('create_date'))}"
                  f"  csvType={notification.get('csv_type')}"
                  f"  原因={notification.get('cause')}")
            if notification.get("title"):
                print(f"      {notification['title']}")
        if result["count"] >= 2000 and not args.all:
            print("※ 2,000件で打ち切られています（--all で全部）")
        return 0

    if action == "lists":
        result = tracking_list_names()
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        print(f"named list: {result['count']}件")
        for name in result["names"]:
            print(f"  {name}")
        return 0

    if action == "webhook":
        result = tracking_set_webhook(args.url)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        print(f"webhook を設定しました: {result['url']}")
        print(f"トークン残: {result['tokens_left']}")
        return 0

    print(f"不明な tracking 操作: {action}", file=sys.stderr)
    return 2


def _common_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--domain", type=_domain_arg, default=DEFAULT_DOMAIN,
        metavar="{1,2,3,4,5,6,8,9,10,11,12}",
        help="Amazonロケール（既定: 5=co.jp）",
    )
    common.add_argument("-v", "--verbose", action="store_true", help="進行ログを表示")
    return common


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    # ASIN を直接渡された場合は get サブコマンドとして扱う（オプション始まりは除く）
    if argv and not argv[0].startswith("-") and argv[0] not in _SUBCOMMANDS:
        argv = ["get", *argv]

    common = _common_parser()
    parser = argparse.ArgumentParser(
        prog="keepa", description="Keepa API で ASIN の統計データを取得する"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("get", parents=[common], help="ASIN の統計データを取得")
    sp.add_argument(
        "asins", nargs="+", type=_asin_arg,
        help="取得対象のASIN（スペース区切りで複数指定可、半角英数字10桁）",
    )
    sp.add_argument(
        "--rating", action="store_true",
        help="レビュー数・評価も取得する（+最大1トークン/ASIN）",
    )
    sp.add_argument(
        "--stats", type=_positive_int, default=365,
        help="統計期間（日数、デフォルト: 365）",
    )
    sp.add_argument(
        "--offers", type=_offers_arg, default=None, metavar="20-100",
        help="出品者ページを取得してFBA/FBM/Warehouse/BuyBoxも出す"
             "（1 ASINあたり6トークン/出品者ページ、基本の1トークンはかからない）",
    )
    sp.add_argument("--json", action="store_true", help="JSON で出力")
    sp.set_defaults(func=cmd_get)

    tp = sub.add_parser("token", parents=[common], help="トークン残量を確認（消費なし）")
    tp.add_argument("--json", action="store_true", help="JSON で出力")
    tp.set_defaults(func=cmd_token)

    fp = sub.add_parser(
        "find", parents=[common],
        help="Product Finder（条件に合うASINを探す）",
    )
    fp.add_argument(
        "--selection", type=_selection_arg, required=True, metavar="JSON",
        help='条件JSON（例: \'{"rootCategory": 2127212051, "monthlySold_gte": 100}\'）。'
             "@ファイル でも可",
    )
    fp.add_argument("--page", type=_non_negative_int, default=None,
                    help="ページ番号（0始まり、page×perPage は10000以下）")
    fp.add_argument("--per-page", type=_per_page_arg, default=None, metavar="N",
                    help="1ページの件数（50〜10000、既定1000）")
    fp.add_argument("--json", action="store_true", help="JSON で出力")
    fp.set_defaults(func=cmd_find)

    cp = sub.add_parser(
        "categories", parents=[common],
        help="カテゴリIDの名前・親・子・商品数を調べる（--root で全ルート）",
    )
    cp.add_argument("ids", nargs="*", type=_non_negative_int,
                    help="カテゴリID（スペース区切りで最大10件/リクエスト）")
    cp.add_argument("--root", action="store_true", help="全ルートカテゴリを一覧する")
    cp.add_argument("--parents", action="store_true",
                    help="祖先カテゴリも一緒に取得する（parents=1）")
    cp.add_argument("--json", action="store_true", help="JSON で出力")
    cp.set_defaults(func=cmd_categories)

    # --- 商品・カテゴリ検索 -------------------------------------------------
    srp = sub.add_parser(
        "search", parents=[common],
        help="キーワードで商品を検索（Product Search、10トークン）",
    )
    srp.add_argument("term", help="検索キーワード")
    srp.add_argument("--asins-only", action="store_true",
                     help="product オブジェクトではなく ASIN の一覧だけを返す")
    srp.add_argument("--stats", type=_positive_int, default=365,
                     help="価格統計の期間（日数、既定365。追加トークンなし）")
    srp.add_argument("--update", type=_non_negative_int, default=None, metavar="HOURS",
                     help="指定時間より古い商品だけ更新（0で常に最新、+最大20トークン）")
    srp.add_argument("--rating", action="store_true",
                     help="評価・レビュー数も入れる（最大+5トークン）")
    srp.add_argument("--limit", type=_limit_arg, default=20, metavar="N",
                     help="表示件数（0で全部）")
    srp.add_argument("--json", action="store_true", help="JSON で出力")
    srp.set_defaults(func=cmd_search)

    scp = sub.add_parser(
        "search-categories", parents=[common],
        help="カテゴリ名で検索（Category Search、1トークン）",
    )
    scp.add_argument("term", help="検索キーワード（各3文字以上、スペース区切りはAND）")
    scp.add_argument("--json", action="store_true", help="JSON で出力")
    scp.set_defaults(func=cmd_search_categories)

    # --- リスト系 ---------------------------------------------------------
    bp = sub.add_parser(
        "bestsellers", parents=[common],
        help="カテゴリ別の売れ筋ランキング（Best Sellers、50トークン）",
    )
    bp.add_argument("category", help="カテゴリID または 商品グループ名（例: 281052 / Beauty）")
    bp.add_argument("--range", dest="rank_range", type=int,
                    choices=list(BEST_SELLERS_RANGES), default=None,
                    help="ランキングの基準（0=現在 / 30 / 90 / 180日平均）")
    bp.add_argument("--month", type=_positive_int, default=None,
                    help="過去36ヶ月の月別リスト（--year とセット）")
    bp.add_argument("--year", type=int, default=None, help="--month とセットの西暦")
    bp.add_argument("--variations", type=int, choices=[0, 1], default=None,
                    help="1 でバリエーションを全部返す（既定は親ごとに1つ）")
    bp.add_argument("--sublist", action="store_true",
                    help="サブカテゴリのランキング基準（--range/--month とは併用不可）")
    bp.add_argument("--limit", type=_limit_arg, default=100, metavar="N",
                    help="表示件数（0で全部）")
    bp.add_argument("--json", action="store_true", help="JSON で出力")
    bp.set_defaults(func=cmd_bestsellers)

    dp = sub.add_parser(
        "deals", parents=[common],
        help="値下げ・ディール検索（Browsing Deals、5トークン）",
    )
    dp.add_argument(
        "--selection", type=_selection_arg, required=True, metavar="JSON",
        help='条件JSON（例: \'{"priceTypes": [0], "deltaPercentRange": [20, 100], '
             '"isRangeEnabled": true}\'）。priceTypes は必須。@ファイルも可',
    )
    dp.add_argument("--page", type=_non_negative_int, default=None,
                    help="ページ（1ページ150件、0始まり。省略時は selection の page）")
    dp.add_argument("--limit", type=_limit_arg, default=0, metavar="N",
                    help="表示件数（0で全部）")
    dp.add_argument("--json", action="store_true", help="JSON で出力")
    dp.set_defaults(func=cmd_deals)

    lp = sub.add_parser(
        "lightning", parents=[common],
        help="タイムセール（Lightning Deals。ASIN指定1トークン / 全件500トークン）",
    )
    lp.add_argument("asin", nargs="?", type=_asin_arg, default=None,
                    help="ASIN（省略時は --all で全件）")
    lp.add_argument("--all", action="store_true",
                    help="全件（過去4日分）を取得。最大500トークン（10件以下なら10）")
    lp.add_argument("--yes", action="store_true", help="--all の高コストを確認した")
    lp.add_argument("--state", choices=list(LIGHTNING_DEAL_STATES), default=None,
                    help="状態で絞る")
    lp.add_argument("--limit", type=_limit_arg, default=0, metavar="N",
                    help="表示件数（0で全部）")
    lp.add_argument("--json", action="store_true", help="JSON で出力")
    lp.set_defaults(func=cmd_lightning)

    # --- 出品者 -----------------------------------------------------------
    sep = sub.add_parser(
        "seller", parents=[common],
        help="出品者情報（Seller Information、1件1トークン）",
    )
    sep.add_argument("seller_ids", nargs="+", type=_seller_id_arg,
                     help="seller ID（スペース区切りで最大100件）")
    sep.add_argument("--storefront", action="store_true",
                     help="出品中のASIN一覧も取得（+9トークン、1件のみ）")
    sep.add_argument("--limit", type=_limit_arg, default=100, metavar="N",
                     help="表示するASIN数（0で全部）")
    sep.add_argument("--json", action="store_true", help="JSON で出力")
    sep.set_defaults(func=cmd_seller)

    sfp = sub.add_parser(
        "sellers", parents=[common],
        help="条件で出品者を探す（Seller Finder、10 + 1/100件）",
    )
    sfp.add_argument(
        "--selection", type=_selection_arg, required=True, metavar="JSON",
        help='条件JSON（フィルターが1つ以上必要。例: \'{"addressCountry": ["cn"], '
             '"currentRatingCount_gte": 1000}\'）。@ファイルも可',
    )
    sfp.add_argument("--page", type=_non_negative_int, default=None,
                     help="ページ番号（0始まり、page×perPage は10000まで）")
    sfp.add_argument("--per-page", type=_per_page_arg, default=None, metavar="N",
                     help="1ページの件数（50〜10000、既定50）")
    sfp.add_argument("--limit", type=_limit_arg, default=0, metavar="N",
                     help="表示件数（0で全部）")
    sfp.add_argument("--json", action="store_true", help="JSON で出力")
    sfp.set_defaults(func=cmd_sellers)

    tsp = sub.add_parser(
        "topsellers", parents=[common],
        help="高評価セラーの一覧（Most Rated Sellers、50トークン）",
    )
    tsp.add_argument("--limit", type=_limit_arg, default=100, metavar="N",
                     help="表示件数（0で全部）")
    tsp.add_argument("--json", action="store_true", help="JSON で出力")
    tsp.set_defaults(func=cmd_topsellers)

    # --- グラフ画像 -------------------------------------------------------
    gp = sub.add_parser(
        "graph", parents=[common],
        help="価格推移グラフをPNGで保存（Graph Image、1トークン/画像）",
    )
    gp.add_argument("asin", type=_asin_arg, help="ASIN")
    gp.add_argument("-o", "--output", default=None,
                    help="保存先（既定: <ASIN>-graph.png）")
    gp.add_argument("--range", type=_positive_int, default=None, metavar="DAYS",
                    help="表示日数（例: 31 / 90 / 365。既定90）")
    gp.add_argument("--types", default=None, metavar="TYPES",
                    help="描く系列（csv type。例: 16,17 / 11:8888dd,12）")
    gp.add_argument("--subranks", type=int, choices=[0, 1], default=None,
                    help="カテゴリ別ランキングと月間販売のグラフ（--types とは併用不可）")
    gp.add_argument("--monthlysold", action="store_true",
                    help="月間販売数も描く（--subranks と併用可）")
    gp.add_argument("--width", type=_positive_int, default=None, metavar="PX",
                    help="幅（300〜1800、既定500）")
    gp.add_argument("--height", type=_positive_int, default=None, metavar="PX",
                    help="高さ（150〜1800、既定200）")
    gp.add_argument("--yzoom", action=argparse.BooleanOptionalAction, default=None,
                    help="y軸の拡大表示（--no-yzoom で解除）")
    gp.add_argument("--title", action=argparse.BooleanOptionalAction, default=None,
                    help="商品名を入れる（--no-title で外す）")
    gp.add_argument("--legend", action=argparse.BooleanOptionalAction, default=None,
                    help="凡例を入れる（--no-legend で外す）")
    gp.add_argument("--lw", type=_float_arg, default=None, metavar="W",
                    help="線の太さ（0.5〜3.0）")
    gp.add_argument("--json", action="store_true", help="JSON で出力")
    gp.set_defaults(func=cmd_graph)

    # --- Tracking ---------------------------------------------------------
    trp = sub.add_parser(
        "tracking",
        help="Tracking API（追跡の追加・取得・削除・通知。追加のみ1件1トークン）",
    )
    trsub = trp.add_subparsers(dest="tracking_command", required=True)

    ta = trsub.add_parser("add", parents=[common], help="追跡を追加（1件1トークン）")
    ta.add_argument("asins", nargs="*", type=_asin_arg, help="追跡するASIN（複数可）")
    ta.add_argument("--price", type=_non_negative_int, default=None,
                    help="希望価格（最小通貨単位。日本なら円）")
    ta.add_argument("--csv-type", type=_non_negative_int, default=0,
                    help="--price を比べる価格種別（既定 0=Amazon）")
    ta.add_argument("--update-interval", type=_positive_int, default=1,
                    help="更新間隔（1〜24時間、既定1）")
    ta.add_argument("--ttl", type=int, default=0,
                    help="有効期間（時間。0=無期限、既定0）")
    ta.add_argument("--meta", default=None, help="メモ（500文字まで）")
    ta.add_argument("--tracking-json", type=_json_arg, default=None, metavar="JSON",
                    help="Tracking Creation Object（dict か配列）。@ファイルも可")
    ta.add_argument("--list", dest="list_name", default=None,
                    help="named list 名（64文字まで）")
    ta.add_argument("--json", action="store_true", help="JSON で出力")
    ta.set_defaults(func=cmd_tracking)

    tl = trsub.add_parser("list", parents=[common], help="追跡リストを取得（0トークン）")
    tl.add_argument("--asins-only", action="store_true", help="ASIN の一覧だけを返す")
    tl.add_argument("--page", type=_non_negative_int, default=None)
    tl.add_argument("--per-page", type=_positive_int, default=None, metavar="N",
                    help="1ページの件数（1〜100000）")
    tl.add_argument("--list", dest="list_name", default=None)
    tl.add_argument("--json", action="store_true", help="JSON で出力")
    tl.set_defaults(func=cmd_tracking)

    tg = trsub.add_parser("get", parents=[common], help="1件の追跡内容（0トークン）")
    tg.add_argument("asin", type=_asin_arg)
    tg.add_argument("--list", dest="list_name", default=None)
    tg.add_argument("--json", action="store_true", help="JSON で出力")
    tg.set_defaults(func=cmd_tracking)

    trm = trsub.add_parser("remove", parents=[common], help="追跡を1件削除（0トークン）")
    trm.add_argument("asin", type=_asin_arg)
    trm.add_argument("--list", dest="list_name", default=None)
    trm.add_argument("--json", action="store_true", help="JSON で出力")
    trm.set_defaults(func=cmd_tracking)

    tra = trsub.add_parser("remove-all", parents=[common],
                           help="追跡を全部削除（0トークン）")
    tra.add_argument("--yes", action="store_true", help="削除を確認した")
    tra.add_argument("--list", dest="list_name", default=None)
    tra.add_argument("--json", action="store_true", help="JSON で出力")
    tra.set_defaults(func=cmd_tracking)

    tn = trsub.add_parser("notifications", parents=[common], help="通知を取得（0トークン）")
    tn.add_argument("--since", required=True,
                    help="この日時以降（2026-12-01 / ISO8601 / Keepa Time minutes）")
    tn.add_argument("--revise", action="store_true", help="既読の通知も含める")
    tn.add_argument("--all", action="store_true", help="2,000件の上限を外す")
    tn.add_argument("--read-only", action="store_true", help="既読にせず確認だけする")
    tn.add_argument("--list", dest="list_name", default=None)
    tn.add_argument("--json", action="store_true", help="JSON で出力")
    tn.set_defaults(func=cmd_tracking)

    tln = trsub.add_parser("lists", parents=[common], help="named list の一覧（0トークン）")
    tln.add_argument("--json", action="store_true", help="JSON で出力")
    tln.set_defaults(func=cmd_tracking)

    tw = trsub.add_parser("webhook", parents=[common],
                          help="通知の webhook URL を設定（0トークン）")
    tw.add_argument("url", help="http(s):// で始まる URL")
    tw.add_argument("--json", action="store_true", help="JSON で出力")
    tw.set_defaults(func=cmd_tracking)

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if getattr(args, "verbose", False) else logging.WARNING,
        format="%(message)s",
    )
    try:
        return args.func(args)
    except KeepaAPIError as e:
        print(f"Keepa API エラー: {e}", file=sys.stderr)
        if e.details:
            print(f"  詳細: {e.details}", file=sys.stderr)
        if e.tokens_left is not None:
            print(f"  トークン残: {e.tokens_left}", file=sys.stderr)
        return 2
    except (ValueError, RuntimeError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
