"""Keepa API クライアント。

公式仕様: https://keepa.com/api-docs/

- Product Request `/product`: 1回に最大100 ASIN。基本 1トークン/ASIN
- Product Finder `/query`: 10トークン + 100 ASINごとに1トークン
- Category Lookup `/category`: 1回に最大10カテゴリ・1トークン（`parents` は必須）
- Token `/token`: 残量確認のみ（トークン消費なし）
"""
import gzip
import http.client
import json
import logging
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

# keepa-cli 直下の .env を明示ロード（環境変数が既にあればそちらが優先）
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

logger = logging.getLogger(__name__)

KEEPA_API_URL = "https://api.keepa.com"
KEEPA_TIMEOUT = 60  # 秒。offers 指定時はレスポンスに最大20秒ほどかかる

# Amazon ロケール（domain）ごとの通貨記号と、Keepa が返す価格の最小単位の除数。
# Keepa の価格は「そのロケールの最小通貨単位」の整数（例: 米ドルはセント、円は円）。
# https://keepa.com/api-docs/product-object.html
DOMAINS = {
    1: {"locale": "com", "currency": "$", "divisor": 100},
    2: {"locale": "co.uk", "currency": "£", "divisor": 100},
    3: {"locale": "de", "currency": "€", "divisor": 100},
    4: {"locale": "fr", "currency": "€", "divisor": 100},
    5: {"locale": "co.jp", "currency": "¥", "divisor": 1},  # 円に補助単位はない
    6: {"locale": "ca", "currency": "CA$", "divisor": 100},
    8: {"locale": "it", "currency": "€", "divisor": 100},
    9: {"locale": "es", "currency": "€", "divisor": 100},
    10: {"locale": "in", "currency": "₹", "divisor": 100},
    11: {"locale": "com.mx", "currency": "MX$", "divisor": 100},
    12: {"locale": "com.br", "currency": "R$", "divisor": 100},
}
DEFAULT_DOMAIN = 5  # Japan
KEEPA_DOMAIN = DEFAULT_DOMAIN  # 後方互換（旧名）

KEEPA_BATCH_SIZE = 20  # API の上限は 100。失敗時の影響とURL長を抑えて20件ずつ
MAX_TOKEN_WAIT = 300  # 1バッチの初回待機と429再試行の合計秒数
KEEPA_FINDER_PER_PAGE = 1000  # /query の既定 perPage（下限50・page 0 なら上限10000）
KEEPA_FINDER_MIN_PER_PAGE = 50
KEEPA_FINDER_MAX_RESULTS = 10000  # page と perPage の組み合わせ上限
KEEPA_CATEGORY_BATCH_SIZE = 10  # /category の上限

# Keepa Time minutes → Unix 時間への変換オフセット（分）
# https://keepa.com/api-docs/product-object.html#keepa-time-minutes
KEEPA_TIME_OFFSET_MINUTES = 21_564_000

# stats.current / avg* のインデックス定義（Price Type インデックス）。
# https://keepa.com/api-docs/product-object.html の csv 配列の表と同じ並び。
STAT_AMAZON_PRICE = 0  # AMAZON
STAT_NEW_PRICE = 1  # NEW
STAT_USED_PRICE = 2  # USED
STAT_SALES_RANK = 3  # SALES
STAT_COUNT_NEW = 11  # COUNT_NEW
STAT_COUNT_USED = 12  # COUNT_USED
STAT_RATING = 16  # RATING（0〜50 の整数。45 = 4.5）
STAT_COUNT_REVIEWS = 17  # COUNT_REVIEWS
STAT_BUY_BOX_PRICE = 18  # BUY_BOX_SHIPPING（送料込み）
# 以下は offers / buybox パラメータを指定したときだけ値が入る
STAT_FBM_PRICE = 7  # NEW_FBM_SHIPPING（送料込み）
STAT_WAREHOUSE_PRICE = 9  # WAREHOUSE
STAT_FBA_PRICE = 10  # NEW_FBA


class KeepaAPIError(RuntimeError):
    """Keepa API がエラーを返したときの例外。

    HTTP ステータスと、Keepa の `error` オブジェクト（type / message / details）、
    その時点のトークン残量を保持する。
    """

    def __init__(self, message, *, status=None, error_type=None, details=None,
                 tokens_left=None, refill_in=None):
        super().__init__(message)
        self.status = status
        self.error_type = error_type
        self.details = details
        self.tokens_left = tokens_left
        self.refill_in = refill_in
        self.rejected = False  # 消費せずに拒否されたことが分かる場合のみ True

    @classmethod
    def from_body(cls, body, *, endpoint, status=None):
        err = body.get("error") or {}
        if not isinstance(err, dict):
            err = {"message": str(err)}
        message = err.get("message") or f"{endpoint} がエラーを返しました"
        if status is not None:
            message = f"HTTP {status}: {message}"
        return cls(
            message,
            status=status,
            error_type=err.get("type"),
            details=err.get("details"),
            tokens_left=body.get("tokensLeft"),
            refill_in=body.get("refillIn"),
        )


def _get_api_key() -> str:
    key = os.getenv("KEEPA_API_KEY", "")
    if not key:
        raise RuntimeError("KEEPA_API_KEY が .env に設定されていません")
    return key


def domain_info(domain: int) -> dict:
    try:
        return DOMAINS[domain]
    except KeyError:
        raise ValueError(
            f"domain は {sorted(DOMAINS)} のいずれか: {domain!r}"
        ) from None


def _decompress(raw: bytes, encoding: str) -> bytes:
    encoding = (encoding or "").lower()
    try:
        if "gzip" in encoding:
            return gzip.decompress(raw)
        if "deflate" in encoding:
            return zlib.decompress(raw)
    except (OSError, EOFError, zlib.error) as e:
        raise KeepaAPIError(f"Keepa API の応答を伸張できませんでした: {e}") from None
    return raw


def _decode_response(raw: bytes, headers) -> dict:
    """レスポンス本体を JSON にデコードする（Content-Encoding を見て伸張）。"""
    encoding = headers.get("Content-Encoding", "") if headers is not None else ""
    try:
        body = json.loads(_decompress(raw, encoding).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise KeepaAPIError("Keepa API の応答が正しい UTF-8 JSON ではありません") from None
    if not isinstance(body, dict):
        raise KeepaAPIError("Keepa API の応答がオブジェクトではありません")
    return body


def _redact_error(value, key: str):
    """Remove the request key from diagnostics, including nested error details."""
    if not key:
        return value
    if isinstance(value, str):
        for form in (urllib.parse.quote_plus(key), urllib.parse.quote(key, safe=""), key):
            value = value.replace(form, "[REDACTED]")
    elif isinstance(value, dict):
        return {_redact_error(name, key): _redact_error(item, key)
                for name, item in value.items()}
    elif isinstance(value, list):
        return [_redact_error(item, key) for item in value]
    return value


def _redact_response_error(body: dict, key: str) -> dict:
    if "error" in body:
        body["error"] = _redact_error(body["error"], key)
    return body


# エラー応答でも payload が付いて返ることがあるキー（バッチの一部失敗など）
_PAYLOAD_KEYS = (
    "products", "asinList", "categories", "deals", "bestSellersList",
    "sellers", "sellerIdList", "lightningDeals", "trackings",
    "notifications", "trackingListNames",
)


def _looks_like_connect_failure(reason) -> bool:
    """接続自体が確立できなかった（送信前に失敗した）と判断できるエラーか。

    トークン消費のある API なので、送信後のタイムアウト／切断は「処理されたかもしれない」
    として自動再送しない（Astra レビューの指摘 #1 と同じ方針）。
    """
    text = str(reason or "").lower()
    markers = (
        "connection refused", "name or service not known", "nodename nor servname",
        "temporary failure in name resolution", "no route to host",
        "network is unreachable",
    )
    return any(marker in text for marker in markers)


def _api_request(endpoint: str, params: dict, *, safe: str = "", retries: int = 2,
                 tokens_needed: int = 1, wait_budget: float = MAX_TOKEN_WAIT,
                 post_body=None) -> dict:
    """Keepa API にリクエストを送信する。

    `safe` は urlencode でエスケープしない文字。`asin` / `category` のカンマ区切りは
    `%2C` にすると 405 になるため `safe=","` を渡す（`selection` の JSON は必ずエスケープする）。

    `post_body` を渡すと、そのオブジェクトを JSON にして POST する（Browsing Deals /
    Seller Finder / Add Tracking のように大きな JSON を取るエンドポイント用）。

    消費を伴うリクエストの自動再送は、明示的な残量不足（HTTP 429 で未消費と分かるもの）と、
    接続拒否・名前解決失敗など送信前に失敗したと分かるものに限る。読み取りタイムアウトや
    切断は処理済みの可能性があるため再送しない（トークンの二重消費を防ぐ）。

    送信 URL には API キーが入るため、ログや例外メッセージには URL を出さない。
    """
    url = f"{KEEPA_API_URL}/{endpoint}?{urllib.parse.urlencode(params, safe=safe)}"
    key = params.get("key", "")
    body: dict = {}
    payload = None
    if post_body is not None:
        payload = json.dumps(post_body).encode("utf-8")
    for attempt in range(retries + 1):
        headers = {"Accept-Encoding": "gzip"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            url, data=payload, headers=headers,
            method="POST" if payload is not None else "GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=KEEPA_TIMEOUT) as resp:
                body = _redact_response_error(_decode_response(resp.read(), resp.headers), key)
            break
        except urllib.error.HTTPError as e:
            try:
                with e:
                    body = _redact_response_error(_decode_response(e.read(), e.headers), key)
            except (KeepaAPIError, OSError, EOFError, http.client.HTTPException):
                raise KeepaAPIError(f"HTTP {e.code}: エラー応答を読めません", status=e.code) from None
            error = KeepaAPIError.from_body(body, endpoint=endpoint, status=e.code)
            if endpoint == "product" and body.get("products"):
                # 取得済みの商品とエラーが同居する場合は部分成功として返す。
                # 内訳は fetch_product_report が items と errors に振り分ける。
                break
            error.rejected = (e.code == 429 and not body.get("tokensConsumed")
                              and not any(body.get(key) for key in _PAYLOAD_KEYS))
            if (endpoint == "token" and e.code in (500, 502, 503)
                    and attempt < retries):
                # 残量照会は消費を伴わないので、5xx も再試行してよい。
                logger.warning("Keepa API が HTTP %d。2秒後に再試行します", e.code)
                time.sleep(2)
                continue
            if not error.rejected or endpoint == "token" or attempt >= retries:
                raise error from None
            # 残量照会自体の429は再帰せず停止する。
            try:
                wait_budget = _wait_for_tokens(body, needed=tokens_needed, budget=wait_budget,
                                               force_check=True)
            except KeepaAPIError as wait_error:
                # リクエストは拒否済みで未消費。残量の再確認に失敗しても未処理と分かる。
                wait_error.rejected = True
                raise
        except urllib.error.URLError as e:
            # 接続拒否・名前解決失敗などは、送信前に失敗したと分かるので再送してよい。
            reason = _redact_error(str(e.reason), key)
            if _looks_like_connect_failure(e.reason) and attempt < retries:
                logger.warning("接続失敗（%s）。2秒後に再試行します", reason)
                time.sleep(2)
                continue
            if endpoint == "token" and attempt < retries:
                time.sleep(2)
                continue
            raise KeepaAPIError(
                f"Keepa API に接続できません: {reason}"
                "（リクエストが処理された可能性があるため自動再送しません。"
                "再実行前に token で残量を確認してください）"
            ) from None
        except (OSError, EOFError, http.client.HTTPException) as e:
            # 読み取りタイムアウトなど。応答受信前でもサーバーで処理済みの可能性がある。
            if endpoint == "token" and attempt < retries:
                time.sleep(2)
                continue
            raise KeepaAPIError(
                f"Keepa API との通信が途中で失敗しました: {_redact_error(str(e), key)}"
                "（リクエストが処理された可能性があるため自動再送しません。"
                "再実行前に token で残量を確認してください）"
            ) from None

    # Keepa の error は「リクエスト全体の失敗」を意味しない（バッチの一部失敗など）。
    # payload が一緒に返っている場合は成功分を残し、payload が無いときだけ例外にする。
    if body.get("error"):
        if not any(body.get(key) for key in _PAYLOAD_KEYS):
            raise KeepaAPIError.from_body(body, endpoint=endpoint)
        if endpoint != "product":
            # product は fetch_product_report が errors に載せる。それ以外はここで知らせる。
            logger.warning("Keepa API から警告: %s", body["error"])
    return body


def get_token_status() -> dict:
    """残りトークン数とリフィルレートを取得（トークン消費なし）"""
    body = _api_request("token", {"key": _get_api_key()})
    if type(body.get("tokensLeft")) is not int:
        raise KeepaAPIError("トークン残量を確認できません")
    return {
        "tokensLeft": body["tokensLeft"],
        "refillRate": body.get("refillRate", 0),
        "refillIn": body.get("refillIn", 0),
    }


def get_token_status_values() -> tuple[int, float]:
    """従来の呼び出し向けに (tokensLeft, refillRate) を返す。"""
    status = get_token_status()
    return status["tokensLeft"], status["refillRate"]


def _wait_for_tokens(status: dict, *, needed: int, budget: float = MAX_TOKEN_WAIT,
                     force_check: bool = False) -> float:
    """残量を確認し、残った待機秒数を返す。推定だけでは送信しない。"""
    while True:
        left = status.get("tokensLeft", 0)
        rate = status.get("refillRate", 0)
        refill = status.get("refillIn", 0)
        if (type(left) is not int or type(refill) is not int or type(rate) not in (int, float)
                or not math.isfinite(rate)):
            raise KeepaAPIError("トークン情報の形式が不正です")
        if not force_check and left >= needed:
            return budget
        if budget <= 0:
            raise KeepaAPIError(f"待機上限に到達しました（残量 {left} / 必要 {needed}）",
                                tokens_left=left)
        # 次回の補充までの時間と、さらに必要な補充回数（毎分）を合算する。
        cycles = max(1, math.ceil((needed - left) / rate)) if rate > 0 else 1
        delay = (refill / 1000 if refill > 0 else 60) + (cycles - 1) * 60
        delay = min(budget, delay + 1)
        logger.info("トークン残 %d / 必要 %d — %.0f秒後に再確認", left, needed, delay)
        time.sleep(delay)
        budget -= delay
        status = get_token_status()
        force_check = False


def _token_budget(needed: int, *, budget: float = MAX_TOKEN_WAIT) -> float:
    """必要量に足るまで待ち、`_api_request` に渡す残り待機秒数を返す。

    残量を再確認しても足りなければ `KeepaAPIError`（送信しない）。
    """
    return _wait_for_tokens(get_token_status(), needed=needed, budget=budget)


def keepa_time_to_datetime(keepa_minutes):
    """Keepa Time minutes を UTC の datetime に変換する。

    Keepa の時刻は「2011-01-01 00:00 UTC からの分」から 21564000 を引いた値。
    https://keepa.com/api-docs/product-object.html#keepa-time-minutes
    """
    # listedSince などは「不明」を 0 や -1 で返すことがある
    if keepa_minutes is None or keepa_minutes <= 0:
        return None
    return datetime.fromtimestamp(
        (keepa_minutes + KEEPA_TIME_OFFSET_MINUTES) * 60, tz=timezone.utc
    )


def keepa_time_to_iso(keepa_minutes):
    """Keepa Time minutes を ISO 8601（UTC）文字列にする。値なしは None。"""
    dt = keepa_time_to_datetime(keepa_minutes)
    return dt.isoformat() if dt else None


def _parse_stat_value(val):
    """Keepa の特殊値を処理: -1（データなし）/ -2（不明・対象外）は None"""
    if val is None or val == -1 or val == -2:
        return None
    return val


def _parse_price(val, divisor: int = 1):
    """Keepa の価格値をパースする。

    Keepa はロケールの最小通貨単位の整数を返す。円（domain 5）は 1=1円、
    ドル・ユーロなどは 1=1セントなので 100 で割る。
    """
    parsed = _parse_stat_value(val)
    if parsed is None:
        return None
    if divisor == 1:
        return int(parsed)
    return round(parsed / divisor, 2)


def _parse_rating(val):
    """評価値をパースする。Keepa は 0〜50 の整数（45 = 4.5）で返す。"""
    parsed = _parse_stat_value(val)
    if parsed is None:
        return None
    return round(parsed / 10, 1)


@dataclass
class ProductReport:
    """取得済みの商品と、再実行の判断に必要な情報。"""
    items: list[dict] = field(default_factory=list)
    tokens_left: int | None = None
    invalid_asins: list[str] = field(default_factory=list)
    offers_failed_asins: list[str] = field(default_factory=list)
    unconfirmed_asins: list[str] = field(default_factory=list)
    unprocessed_asins: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    failure: KeepaAPIError | None = None


def fetch_products(asins: list[str], *, stats: int = 365, rating: bool = False,
                   domain: int = DEFAULT_DOMAIN, offers: int | None = None) -> list[dict]:
    """従来のリスト形式。部分取得の詳細は fetch_product_report を使う。"""
    report = fetch_product_report(asins, stats=stats, rating=rating, domain=domain, offers=offers)
    if report.failure:
        raise report.failure
    for message in report.errors:
        logger.warning("Keepa API: %s", message)
    return report.items


def fetch_product_report(asins: list[str], *, stats: int = 365, rating: bool = False,
                         domain: int = DEFAULT_DOMAIN, offers: int | None = None) -> ProductReport:
    info = domain_info(domain)
    report = ProductReport()
    unique = list(dict.fromkeys(a.upper() for a in asins))
    if not unique:
        return report

    api_key = _get_api_key()
    # offers 指定時は基本の1/ASINがかからないが、rating の最大+1/ASIN は別に加算される。
    per_product = (6 * math.ceil(offers / 10) if offers else 1) + int(rating)
    status = None
    for i in range(0, len(unique), KEEPA_BATCH_SIZE):
        batch = unique[i:i + KEEPA_BATCH_SIZE]
        needed = len(batch) * per_product
        params = {
            "key": api_key,
            "domain": domain,
            "asin": ",".join(batch),
            "stats": str(stats),
            "history": "0",
            "rating": "1" if rating else "0",
        }
        if offers:
            params["offers"] = str(offers)

        sent = False
        try:
            if status is None or "tokensLeft" not in status:
                status = get_token_status()
            budget = _wait_for_tokens(status, needed=needed)
            logger.info("Keepa API: %d件リクエスト", len(batch))
            sent = True
            # asin の区切り文字は %2C にせず送る。
            status = _api_request("product", params, safe=",", tokens_needed=needed,
                                  wait_budget=budget)
            report.tokens_left = status.get("tokensLeft")
            products = status.get("products")
            if not isinstance(products, list):
                raise KeepaAPIError("商品一覧の形式が不正です")
        except KeepaAPIError as error:
            report.failure = error
            report.tokens_left = error.tokens_left
            if sent and not error.rejected:
                report.unconfirmed_asins.extend(batch)
                report.unprocessed_asins = unique[i + len(batch):]
            else:
                report.unprocessed_asins = unique[i:]
            break

        if status.get("error"):
            report.errors.append(str(KeepaAPIError.from_body(status, endpoint="product")))
        for product in products:
            if not isinstance(product, dict) or product.get("asin") not in batch:
                report.errors.append("要求と一致しない商品を受信しました")
                continue
            asin = product["asin"]
            if product.get("productType") == 4:
                report.invalid_asins.append(asin)
                continue
            try:
                item = _parse_product(product, divisor=info["divisor"])
            except (TypeError, ValueError, KeyError, AttributeError, OverflowError, OSError):
                report.errors.append(f"{asin}: 商品データの形式が不正です")
                report.unconfirmed_asins.append(asin)
                continue
            if offers and product.get("offersSuccessful") is not True:
                report.offers_failed_asins.append(asin)
                for key in ("fbaPrice", "fbmPrice", "warehousePrice", "buyBoxPrice"):
                    item[key] = None
            report.items.append(item)
    return report


def fetch_categories(category_ids: list[int], *, domain: int = DEFAULT_DOMAIN,
                     parents: bool = False) -> dict[int, dict]:
    """カテゴリID群の名前・親・子・商品数を返す。キーは int のカテゴリID。

    `/category` は1回に `KEEPA_CATEGORY_BATCH_SIZE`（10）ID まで・1トークン。
    `parents` は API の必須パラメータ（0/1）。True にすると祖先カテゴリ
    （`categoryParents`）も同じ dict にマージして返すので、親を辿って名前を引ける。

    category_ids に [0] を渡すとそのロケールの全ルートカテゴリが返る。
    """
    api_key = _get_api_key()
    found: dict[int, dict] = {}
    unique = [str(i) for i in dict.fromkeys(int(c) for c in category_ids)]
    if not unique:
        return found
    status = get_token_status()
    for i in range(0, len(unique), KEEPA_CATEGORY_BATCH_SIZE):
        batch = unique[i:i + KEEPA_CATEGORY_BATCH_SIZE]
        budget = _wait_for_tokens(status, needed=1)
        body = _api_request(
            "category",
            {"key": api_key, "domain": domain,
             "category": ",".join(batch), "parents": "1" if parents else "0"},
            safe=",", wait_budget=budget,
        )
        status = body
        sources = ("categories", "categoryParents") if parents else ("categories",)
        for source in sources:
            categories = body.get(source) or {}
            if not isinstance(categories, dict):
                raise KeepaAPIError("カテゴリ一覧の形式が不正です")
            for cid, cat in categories.items():
                if not isinstance(cat, dict):
                    raise KeepaAPIError("カテゴリ情報の形式が不正です")
                # 祖先（categoryParents）は要約されていることがあるので、
                # 直接取得した categories を上書きしない
                entry = _parse_category(cat)
                if source == "categories":
                    found[int(cid)] = entry
                else:
                    found.setdefault(int(cid), entry)
    return found


def product_finder(selection: dict, *, page: int | None = None,
                   domain: int = DEFAULT_DOMAIN) -> dict:
    """Keepa Product Finder（/query）。条件に合う ASIN 一覧を返す。

    `selection` は Keepa の条件JSONそのまま。よく使うキー:

    - `rootCategory`: トップレベルカテゴリID（子IDは0件になる）
    - `categories_include` / `categories_exclude`: サブカテゴリIDの配列（子孫カテゴリも含む）
    - `monthlySold_gte`: 月間販売数の下限（Amazon の段階値で、10以上/50以上/100以上…）
    - `current_SALES_gte: 1`: 順位のある商品だけ（省略すると順位なしが混ざる）
    - `current_NEW_gte` / `current_NEW_lte`: 新品価格の帯（最小通貨単位。日本は円）
    - `sort`: `[["monthlySold", "desc"], ["current_SALES", "asc"]]` など（2段目は同点の並び）

    `perPage` の既定は `KEEPA_FINDER_PER_PAGE`（1000）。API の下限は 50、page 0 の
    上限は 10000 で、page を進めるときは page × perPage は 10000 以下。
    消費トークンは 10 + 返却件数÷100 切り上げ。
    返り値は `{"asins": [...], "total_results": int | None, "tokens_left": int, "refill_rate": float}`。
    `total_results` は条件に合う全件数（Keepa の `totalResults`。ページ分けの終わりの判定に使う）。
    返りに無いときは None。
    """
    sel = dict(selection)
    sel.setdefault("perPage", KEEPA_FINDER_PER_PAGE)
    if page is not None:
        sel["page"] = page

    per_page = sel["perPage"]
    page_no = sel.get("page", 0)
    if type(per_page) is not int or type(page_no) is not int:
        raise ValueError("perPage と page は整数で指定してください")
    if per_page < KEEPA_FINDER_MIN_PER_PAGE or per_page > KEEPA_FINDER_MAX_RESULTS:
        raise ValueError(
            f"perPage は {KEEPA_FINDER_MIN_PER_PAGE}〜{KEEPA_FINDER_MAX_RESULTS} にしてください"
            "（Keepa API の仕様）"
        )
    if page_no < 0:
        raise ValueError("page は 0 以上にしてください")
    if page_no * per_page > KEEPA_FINDER_MAX_RESULTS:
        raise ValueError(
            f"page × perPage は {KEEPA_FINDER_MAX_RESULTS} 以下にしてください"
        )

    needed = 10 + math.ceil(per_page / 100)
    budget = _wait_for_tokens(get_token_status(), needed=needed)
    body = _api_request(
        "query",
        {"key": _get_api_key(), "domain": domain, "selection": json.dumps(sel)},
        tokens_needed=needed, wait_budget=budget,
    )
    asins = body.get("asinList", [])
    if not isinstance(asins, list) or not all(isinstance(a, str) for a in asins):
        raise KeepaAPIError("検索結果の形式が不正です")
    return {
        "asins": asins,
        "total_results": body.get("totalResults"),
        "tokens_left": body.get("tokensLeft", 0),
        "refill_rate": body.get("refillRate", 0),
    }


def _parse_product(product: dict, *, divisor: int = 1) -> dict:
    """product オブジェクトから必要なデータを抽出する（価格は divisor で割る）"""
    stats = product.get("stats", {}) or {}
    current = stats.get("current") or []
    if not isinstance(current, list):
        raise ValueError("stats.current は配列である必要があります")

    def cur(idx):
        return current[idx] if idx < len(current) else None

    amazon_raw = _parse_stat_value(cur(STAT_AMAZON_PRICE))
    monthly_sold = _parse_monthly_sold(product.get("monthlySold"))
    count_new = _parse_stat_value(cur(STAT_COUNT_NEW))

    return {
        "asin": product.get("asin", ""),
        "productType": product.get("productType"),
        # ランキング降下回数
        "drops30": stats.get("salesRankDrops30"),
        "drops90": stats.get("salesRankDrops90"),
        "drops180": stats.get("salesRankDrops180"),
        "drops365": stats.get("salesRankDrops365"),
        # 価格
        "amazonPrice": _parse_price(cur(STAT_AMAZON_PRICE), divisor),
        "newPrice": _parse_price(cur(STAT_NEW_PRICE), divisor),
        "usedPrice": _parse_price(cur(STAT_USED_PRICE), divisor),
        # 以下は offers（または buybox）指定時のみ値が入る
        "fbaPrice": _parse_price(cur(STAT_FBA_PRICE), divisor),
        "fbmPrice": _parse_price(cur(STAT_FBM_PRICE), divisor),
        "warehousePrice": _parse_price(cur(STAT_WAREHOUSE_PRICE), divisor),
        "buyBoxPrice": _parse_price(cur(STAT_BUY_BOX_PRICE), divisor),
        # 月間販売数（Amazon の「先月N点以上購入」）と、新品出品者1人あたり
        "monthlySold": monthly_sold,
        "soldPerNewSeller": _sold_per_seller(monthly_sold, count_new),
        # ランキング・出品者数
        "salesRank": _parse_stat_value(cur(STAT_SALES_RANK)),
        "countNew": count_new,
        "countUsed": _parse_stat_value(cur(STAT_COUNT_USED)),
        "countReviews": _parse_stat_value(cur(STAT_COUNT_REVIEWS)),
        # Amazon出品（Amazon価格があれば出品ありとみなす）
        "amazonSeller": amazon_raw is not None and amazon_raw > 0,
        # レビュー評価（4.5 のような5点満点）
        "rating": _parse_rating(cur(STAT_RATING)),
        # 商品基本情報
        "title": product.get("title") or "",
        "brand": product.get("brand") or "",
        "listedSince": product.get("listedSince"),
        "listedSinceDate": keepa_time_to_iso(product.get("listedSince")),
        "lastUpdate": product.get("lastUpdate"),
        "lastUpdateDate": keepa_time_to_iso(product.get("lastUpdate")),
        "offersSuccessful": product.get("offersSuccessful"),
        # 平均価格（stats 期間）
        "avg": _parse_avg(stats.get("avg"), divisor),
        "avg30": _parse_avg(stats.get("avg30"), divisor),
        "avg90": _parse_avg(stats.get("avg90"), divisor),
        "avg180": _parse_avg(stats.get("avg180"), divisor),
        "avg365": _parse_avg(stats.get("avg365"), divisor),
    }


def _parse_monthly_sold(val):
    """月間販売数。Keepa は Amazon の「先月N点以上購入」の段階値（100+ など）を返し、
    値がない商品は未設定（None / 0）。0 や負の値は「データなし」として扱う。"""
    if val is None or val <= 0:
        return None
    return val


def _sold_per_seller(monthly_sold, count_new):
    """月間販売数 ÷ 新品出品者数（小数1桁）。どちらかが無い・出品者0人なら None"""
    if monthly_sold is None or count_new is None or count_new <= 0:
        return None
    return round(monthly_sold / count_new, 1)


def _parse_avg(avg_array, divisor: int = 1):
    """平均価格配列から主要なものを抽出（current と同じ Price Type インデックス）"""
    if not avg_array or not isinstance(avg_array, list):
        return None
    return {
        "amazon": _parse_price(avg_array[STAT_AMAZON_PRICE], divisor)
        if len(avg_array) > STAT_AMAZON_PRICE else None,
        "new": _parse_price(avg_array[STAT_NEW_PRICE], divisor)
        if len(avg_array) > STAT_NEW_PRICE else None,
        "buyBox": _parse_price(avg_array[STAT_BUY_BOX_PRICE], divisor)
        if len(avg_array) > STAT_BUY_BOX_PRICE else None,
    }


# ---------------------------------------------------------------------------
# 追加エンドポイント（公式仕様: https://keepa.com/api-docs/）
#
# Product Search / Category Search / Best Sellers / Browsing Deals /
# Lightning Deals / Seller Information / Seller Finder / Most Rated Sellers /
# Graph Image / Tracking
# ---------------------------------------------------------------------------

LIGHTNING_DEAL_STATES = (
    "AVAILABLE", "WAITLIST", "SOLDOUT", "WAITLISTFULL", "EXPIRED", "SUPPRESSED",
)
# Browsing Deals の priceTypes に指定できる値（Deal Object の価格インデックス）
DEAL_PRICE_TYPES = (0, 1, 2, 3, 5, 6, 7, 8, 9, 10, 18, 19, 20, 21, 22, 27, 32, 33)
DEAL_DATE_RANGES = (0, 1, 2, 3)  # 0=24時間 / 1=7日 / 2=31日 / 3=90日
DEAL_PAGE_SIZE = 150  # /deal は1ページ150件まで
DEAL_MAX_PAGE = 66  # 150件 × 66ページ = 9,900件（上限の10,000件以内）
BEST_SELLERS_RANGES = (0, 30, 90, 180)
SELLER_BATCH_SIZE = 100  # /seller は1回に100 seller まで
TRACKING_LIST_NAME_MAX = 64
TRACKING_NOTIFICATION_CHANNELS = 7  # NotificationType enum の長さ（API のみ = index 5）
TRACKING_API_CHANNEL = [False, False, False, False, False, True, False]
TRACKING_MAX_BATCH = 3000

# Graph Image で描ける csv type（グラフ1: 価格 / グラフ3: 件数・評価）
GRAPH_PRICE_TYPES = frozenset({
    0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 15, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27,
    28, 29, 30, 32, 33,
})
GRAPH_COUNT_TYPES = frozenset({11, 12, 13, 14, 16, 17, 34, 35})


def datetime_to_keepa_time(dt: datetime) -> int:
    """datetime を Keepa Time minutes に変換する（naive は UTC とみなす）。"""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() // 60) - KEEPA_TIME_OFFSET_MINUTES


def iso_to_keepa_time(text: str) -> int:
    """ISO 8601（例: 2026-12-01 / 2026-12-01T09:00:00Z）を Keepa Time minutes にする。

    すでに Keepa Time minutes（整数）で渡された場合はそのまま返す。
    """
    text = (text or "").strip()
    if not text:
        raise ValueError("日時を指定してください")
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(
            f"日時として解釈できません: {text!r}（例: 2026-12-01 / 2026-12-01T09:00:00Z / "
            "Keepa Time minutes の整数）"
        ) from None
    return datetime_to_keepa_time(dt)


def _parse_category(cat: dict) -> dict:
    """category オブジェクトをこちらの形にそろえる（/category と /search?type=category 共通）"""
    return {
        "name": cat.get("name"),
        "parent": cat.get("parent"),
        "children": cat.get("children") or [],
        "product_count": cat.get("productCount"),
        "is_browse_node": cat.get("isBrowseNode"),
    }


def _api_request_bytes(endpoint: str, params: dict, *, retries: int = 2,
                       wait_budget: float = MAX_TOKEN_WAIT) -> bytes:
    """PNG などのバイナリ応答を受け取る（Graph Image 用）。

    エラー時は JSON 本文が返るので `KeepaAPIError` に変換する。
    再送は `_api_request` と同じ方針（429 と送信前の接続失敗のみ）。
    """
    # types / colors のカンマ区切りを %2C にすると 405 になるため safe="," で送る。
    query = urllib.parse.urlencode(params, safe=",")
    url = f"{KEEPA_API_URL}/{endpoint}?{query}"
    key = params.get("key", "")
    data = b""
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers={"Accept-Encoding": "gzip"})
        try:
            with urllib.request.urlopen(req, timeout=KEEPA_TIMEOUT) as resp:
                raw = resp.read()
                headers = resp.headers
            encoding = headers.get("Content-Encoding", "") if headers is not None else ""
            content_type = headers.get("Content-Type", "") if headers is not None else ""
            data = _decompress(raw, encoding)
            break
        except urllib.error.HTTPError as e:
            try:
                with e:
                    body = _redact_response_error(_decode_response(e.read(), e.headers), key)
                error = KeepaAPIError.from_body(body, endpoint=endpoint, status=e.code)
            except KeepaAPIError as decode_error:
                body = {}
                error = decode_error
            except (OSError, EOFError, http.client.HTTPException):
                raise KeepaAPIError(f"HTTP {e.code}: エラー応答を読めません", status=e.code) from None
            rejected = e.code == 429 and not body.get("tokensConsumed")
            if rejected and attempt < retries:
                try:
                    wait_budget = _wait_for_tokens(body, needed=1, budget=wait_budget,
                                                   force_check=True)
                except KeepaAPIError:
                    raise error from None
                continue
            raise error from None
        except urllib.error.URLError as e:
            reason = _redact_error(str(e.reason), key)
            if _looks_like_connect_failure(e.reason) and attempt < retries:
                logger.warning("接続失敗（%s）。2秒後に再試行します", reason)
                time.sleep(2)
                continue
            raise KeepaAPIError(f"Keepa API に接続できません: {reason}") from None
        except (OSError, http.client.HTTPException) as e:
            # 画像は1トークンだが、読み取り途中の失敗は再送しない（二重の課金を避ける）
            raise KeepaAPIError(
                f"Keepa API との通信が途中で失敗しました: {_redact_error(str(e), key)}"
            ) from None

    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return data
    if "json" in (content_type or "").lower() or data[:1] == b"{":
        try:
            body = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise KeepaAPIError(f"{endpoint} の応答を解釈できませんでした") from None
        raise KeepaAPIError.from_body(_redact_response_error(body, key), endpoint=endpoint)
    raise KeepaAPIError(
        f"{endpoint} が PNG を返しませんでした（Content-Type: {content_type or '不明'}、"
        f"{len(data)} バイト）"
    )


def product_search(term: str, *, domain: int = DEFAULT_DOMAIN, asins_only: bool = False,
                   stats: int | None = 365, update: int | None = None,
                   history: str | None = "0", rating: bool = False) -> dict:
    """Product Search（`/search?type=product`）。キーワードで商品を最大20件探す。

    https://keepa.com/api-docs/product-search.html

    - 消費トークン: 10（`rating=True` で最大+5）
    - `stats` を付けると product に価格統計が入る（追加トークンなし。既定365日）
    - `history="0"` で csv（価格履歴）を省き、応答を軽くする（追加トークンなし）
    - `asins_only=True` なら product オブジェクトではなく ASIN の配列だけを返す

    返り値: `{"asins": [...], "products": [...], "tokens_left": int, "refill_rate": float}`
    """
    if not term or not term.strip():
        raise ValueError("検索キーワード（term）を指定してください")
    params = {"key": _get_api_key(), "domain": domain, "type": "product", "term": term}
    if asins_only:
        params["asins-only"] = 1
    if stats:
        params["stats"] = int(stats)
    if update is not None:
        params["update"] = int(update)
    if history is not None:
        params["history"] = str(history)
    if rating:
        params["rating"] = 1

    # rating は最大5トークン加算される（1件あたり1、1リクエスト最大5）
    needed = 10 + (5 if rating else 0)
    budget = _token_budget(needed)
    body = _api_request("search", params, tokens_needed=needed, wait_budget=budget)
    info = domain_info(domain)
    return {
        "asins": body.get("asinList") or [],
        "products": [
            _parse_product(p, divisor=info["divisor"])
            for p in (body.get("products") or [])
        ],
        "tokens_left": body.get("tokensLeft", 0),
        "refill_rate": body.get("refillRate", 0),
    }


def category_search(term: str, *, domain: int = DEFAULT_DOMAIN) -> dict[int, dict]:
    """Category Search（`/search?type=category`）。カテゴリ名で最大50件探す。

    https://keepa.com/api-docs/category-search.html

    - 消費トークン: 1
    - キーワードは各3文字以上（Keepa API の仕様）。スペース区切りはすべて含む条件（AND）

    返り値: `fetch_categories` と同じ形（int のカテゴリID → 名前・親・子・商品数）。
    """
    if not term or not term.strip():
        raise ValueError("検索キーワード（term）を指定してください")
    short = [word for word in term.split() if len(word) < 3]
    if short:
        raise ValueError(
            "カテゴリ検索のキーワードは3文字以上にしてください（Keepa API の仕様）: "
            + ", ".join(short)
        )
    budget = _token_budget(1)
    body = _api_request(
        "search",
        {"key": _get_api_key(), "domain": domain, "type": "category", "term": term},
        tokens_needed=1, wait_budget=budget,
    )
    return {
        int(cid): _parse_category(cat)
        for cid, cat in (body.get("categories") or {}).items()
    }


def best_sellers(category, *, domain: int = DEFAULT_DOMAIN, range_=None, month=None,
                 year=None, variations=None, sublist: bool = False) -> dict:
    """Best Sellers（`/bestsellers`）。カテゴリ別の売れ筋 ASIN 一覧（売れ筋順）。

    https://keepa.com/api-docs/best-sellers.html

    - 消費トークン: 50（該当リスト自体が存在しない場合は0）
    - `category` はカテゴリID、または商品グループ名（例: `Beauty`。product の
      `websiteDisplayGroupName`）
    - `range_` は 0（現在）/30/90/180 日の平均ランキング
    - `month` と `year` は両方指定（過去36ヶ月の月別リスト）。`range_` とは併用不可
    - `sublist=True` はサブカテゴリのランキング基準。`range_`/`month`/`year` とは併用不可
    - `variations=1` でバリエーションをすべて返す（既定は親ごとに1つ）

    返り値: `{"asins": [...], "category_id": int|None, "last_update_date": iso,
    "total_count": int, "found": bool, "tokens_left": int}`
    """
    if isinstance(category, str):
        text = category.strip()
        if not text:
            raise ValueError("category を指定してください（カテゴリID または 商品グループ名）")
        category_param = text
        category_id = int(text) if text.isdigit() else None
    else:
        category_id = int(category)
        category_param = str(category_id)

    if range_ is not None and int(range_) not in BEST_SELLERS_RANGES:
        raise ValueError(f"range は {BEST_SELLERS_RANGES} のいずれか: {range_!r}")
    if (month is None) != (year is None):
        raise ValueError("month と year は両方指定してください（Keepa API の仕様）")
    if month is not None:
        if not 1 <= int(month) <= 12:
            raise ValueError("month は 1〜12 で指定してください")
        if not 1900 <= int(year) <= 9999:
            raise ValueError("year は4桁の西暦で指定してください")
        if range_ is not None:
            raise ValueError("month/year と range は同時に指定できません（Keepa API の仕様）")
    if sublist and (range_ is not None or month is not None):
        raise ValueError("sublist は range / month / year と同時に指定できません")
    if variations is not None and int(variations) not in (0, 1):
        raise ValueError("variations は 0 または 1 で指定してください")

    params = {"key": _get_api_key(), "domain": domain, "category": category_param}
    if range_ is not None:
        params["range"] = int(range_)
    if month is not None:
        params["month"] = int(month)
        params["year"] = int(year)
    if variations is not None:
        params["variations"] = int(variations)
    if sublist:
        params["sublist"] = 1

    budget = _token_budget(50)
    body = _api_request("bestsellers", params, tokens_needed=50, wait_budget=budget)
    best = body.get("bestSellersList") or {}
    asins = best.get("asinList") or []
    return {
        "category": category_param,
        "category_id": best.get("categoryId", category_id),
        "asins": asins,
        "total_count": len(asins),
        "found": bool(best),
        "last_update": best.get("lastUpdate"),
        "last_update_date": keepa_time_to_iso(best.get("lastUpdate")),
        "tokens_left": body.get("tokensLeft", 0),
        "tokens_consumed": body.get("tokensConsumed"),
    }


def browsing_deals(selection: dict, *, page=0, domain: int = DEFAULT_DOMAIN,
                   use_post: bool = False) -> dict:
    """Browsing Deals（`/deal`）。値下げ・ディールを検索する。

    https://keepa.com/api-docs/deals.html

    - 消費トークン: 5 / リクエスト（1回150件まで。`page` を進めて最大10,000件）
    - `selection` は Keepa の queryJSON そのまま。`domainId` と `priceTypes`（1つだけ）は
      必須なので、省略時は `domainId` を `domain` で埋める
    - 条件が長いときは自動で POST にする（`use_post=True` で強制）

    返り値: `{"items": [...], "count": int, "page": int, "categories": [...],
    "tokens_left": int}`
    """
    sel = dict(selection)
    sel.setdefault("domainId", domain)
    price_types = sel.get("priceTypes")
    if not price_types:
        raise ValueError('selection に priceTypes を1つ指定してください（例: {"priceTypes": [0]}）')
    if not isinstance(price_types, (list, tuple)) or len(price_types) != 1:
        raise ValueError("priceTypes は1つだけ指定できます（Keepa API の仕様）")
    price_type = int(price_types[0])
    if price_type not in DEAL_PRICE_TYPES:
        raise ValueError(f"priceTypes は {DEAL_PRICE_TYPES} のいずれか: {price_type}")
    sel["priceTypes"] = [price_type]

    page_no = int(sel.get("page", 0) if page is None else page)
    if page_no < 0:
        raise ValueError("page は 0 以上にしてください")
    if page_no > DEAL_MAX_PAGE:
        raise ValueError(
            f"page は 0〜{DEAL_MAX_PAGE} にしてください（1ページ {DEAL_PAGE_SIZE}件、"
            "合計10,000件までという Keepa API の仕様）"
        )
    sel["page"] = page_no
    date_range = int(sel.get("dateRange", 0))
    if date_range not in DEAL_DATE_RANGES:
        raise ValueError(f"dateRange は {DEAL_DATE_RANGES} のいずれか: {date_range}")
    sel["dateRange"] = date_range
    if "domainId" in sel:
        domain_info(int(sel["domainId"]))

    encoded = json.dumps(sel)
    post_body = sel if (use_post or len(encoded) > 1400) else None
    # POST のときは selection を URLに載せない（長い条件でのURL長を避ける）
    params = {"key": _get_api_key(), "selection": encoded} if post_body is None \
        else {"key": _get_api_key()}
    budget = _token_budget(5)
    body = _api_request("deal", params, tokens_needed=5, wait_budget=budget,
                        post_body=post_body)

    deals_body = body.get("deals") or {}
    category_ids = deals_body.get("categoryIds") or []
    category_names = deals_body.get("categoryNames") or []
    category_counts = deals_body.get("categoryCount") or []
    info = domain_info(int(sel["domainId"]))
    items = [
        _parse_deal(d, price_type=price_type, date_range=date_range,
                    divisor=info["divisor"], category_ids=category_ids,
                    category_names=category_names)
        for d in (deals_body.get("dr") or [])
    ]
    return {
        "items": items,
        "count": len(items),
        "page": page_no,
        "categories": [
            {"id": cid,
             "name": category_names[i] if i < len(category_names) else None,
             "count": category_counts[i] if i < len(category_counts) else None}
            for i, cid in enumerate(category_ids)
        ],
        "tokens_left": body.get("tokensLeft", 0),
        "tokens_consumed": body.get("tokensConsumed"),
    }


def _parse_deal(deal: dict, *, price_type: int, date_range: int, divisor: int = 1,
                category_ids=(), category_names=()) -> dict:
    """deal オブジェクトを平らにする（価格は price_type のインデックスを使う）。"""
    def at(arr, idx):
        if not isinstance(arr, list) or idx >= len(arr):
            return None
        return _parse_stat_value(arr[idx])

    def at2(arr, idx, idx2):
        if not isinstance(arr, list) or idx >= len(arr) or not isinstance(arr[idx], list):
            return None
        row = arr[idx]
        if idx2 >= len(row):
            return None
        return _parse_stat_value(row[idx2])

    is_rank = price_type == 3  # SALES はランキングなので通貨換算しない

    def value(val):
        if val is None:
            return None
        return int(val) if is_rank else _parse_price(val, divisor)

    root = deal.get("rootCat")
    root_name = None
    if root in tuple(category_ids):
        index = list(category_ids).index(root)
        root_name = category_names[index] if index < len(category_names) else None

    return {
        "asin": deal.get("asin"),
        "parent_asin": deal.get("parentAsin"),
        "title": deal.get("title") or "",
        "root_category": root,
        "root_category_name": root_name,
        "categories": deal.get("categories") or [],
        "price_type": price_type,
        "price": value(at(deal.get("current"), price_type)),
        "delta_last": value(at(deal.get("deltaLast"), price_type)),
        "delta": value(at2(deal.get("delta"), date_range, price_type)),
        "delta_percent": at2(deal.get("deltaPercent"), date_range, price_type),
        "avg": value(at2(deal.get("avg"), date_range, price_type)),
        "creation_date": deal.get("creationDate"),
        "creation_date_iso": keepa_time_to_iso(deal.get("creationDate")),
        "last_update": deal.get("lastUpdate"),
        "last_update_date": keepa_time_to_iso(deal.get("lastUpdate")),
        "lightning_end_date": keepa_time_to_iso(deal.get("lightningEnd")),
        "warehouse_condition": deal.get("warehouseCondition"),
        "warehouse_condition_comment": deal.get("warehouseConditionComment"),
    }


def lightning_deals(asin: str | None = None, *, domain: int = DEFAULT_DOMAIN,
                    state: str | None = None,
                    confirm_full_list: bool = False) -> dict:
    """Lightning Deals（`/lightningdeal`）。タイムセールを取得する。

    https://keepa.com/api-docs/lightning-deals.html

    - `asin` を指定: 1トークン
    - 指定しない（全件・過去4日分）: 500トークン（10件以下なら10）。高コストなので
      `confirm_full_list=True` が必須
    - `state` は AVAILABLE / WAITLIST / SOLDOUT / WAITLISTFULL / EXPIRED / SUPPRESSED
    """
    if state is not None and state not in LIGHTNING_DEAL_STATES:
        raise ValueError(f"state は {LIGHTNING_DEAL_STATES} のいずれか: {state!r}")
    asin_text = (asin or "").strip().upper()
    if asin is not None and not asin_text:
        raise ValueError("ASIN が空です（全件取得は asin を省略してください）")
    if asin_text:
        needed = 1
    else:
        if not confirm_full_list:
            raise ValueError(
                "lightning deal の全件取得は 500 トークン（10件以下なら10）かかります。"
                "全件を取得するときは confirm_full_list=True を明示してください"
            )
        needed = 500
    params = {"key": _get_api_key(), "domain": domain}
    if asin_text:
        params["asin"] = asin_text
    if state:
        params["state"] = state

    budget = MAX_TOKEN_WAIT
    if asin_text:
        budget = _token_budget(1)
    else:
        status = get_token_status()
        left = status.get("tokensLeft", 0)
        if left < needed:
            logger.warning(
                "トークン残 %s は全件取得の最大 %d トークンに足りません"
                "（API は残高が負になっても実行されるため注意）", left, needed,
            )

    body = _api_request("lightningdeal", params, tokens_needed=needed, wait_budget=budget)
    info = domain_info(domain)
    items = [
        _parse_lightning_deal(d, divisor=info["divisor"])
        for d in (body.get("lightningDeals") or [])
    ]
    return {
        "items": items,
        "count": len(items),
        "asin": asin_text or None,
        "tokens_left": body.get("tokensLeft", 0),
        "tokens_consumed": body.get("tokensConsumed"),
    }


def _parse_lightning_deal(deal: dict, *, divisor: int = 1) -> dict:
    variations = [
        {"dimension": v.get("dimension"), "value": v.get("value")}
        for v in (deal.get("variation") or [])
        if isinstance(v, dict)
    ]
    return {
        "asin": deal.get("asin"),
        "title": deal.get("title") or "",
        "deal_price": _parse_price(deal.get("dealPrice"), divisor),
        "current_price": _parse_price(deal.get("currentPrice"), divisor),
        "percent_off": _parse_stat_value(deal.get("percentOff")),
        "percent_claimed": _parse_stat_value(deal.get("percentClaimed")),
        "deal_state": deal.get("dealState"),
        "start_time": deal.get("startTime"),
        "start_time_iso": keepa_time_to_iso(deal.get("startTime")),
        "end_time": deal.get("endTime"),
        "end_time_iso": keepa_time_to_iso(deal.get("endTime")),
        "seller_id": deal.get("sellerId"),
        "seller_name": deal.get("sellerName"),
        "rating": _parse_rating(deal.get("rating")),
        "total_reviews": _parse_stat_value(deal.get("totalReviews")),
        "is_prime_eligible": deal.get("isPrimeEligible"),
        "is_fba": deal.get("isFulfilledByAmazon"),
        "variation": variations,
        "last_update_date": keepa_time_to_iso(deal.get("lastUpdate")),
    }


def seller_info(seller_ids, *, domain: int = DEFAULT_DOMAIN,
                storefront: bool = False) -> dict:
    """Seller Information（`/seller`）。出品者情報を取得する。

    https://keepa.com/api-docs/seller.html

    - 消費トークン: 1 / seller（`storefront=True` は +9。データが無ければ加算なし）
    - 1回に100 seller まで。`storefront` は1件ずつ（バッチ不可・API の仕様）
    - `storefront=True` で出品中の ASIN 一覧（最大100,000件）が付く

    返り値: `{"sellers": {sellerId: {...}}, "missing": [...], "tokens_left": int}`
    """
    ids = [seller_ids] if isinstance(seller_ids, str) else list(seller_ids)
    unique: list[str] = []
    for sid in ids:
        text = str(sid).strip().upper()
        if text and text not in unique:
            unique.append(text)
    if not unique:
        raise ValueError("seller ID を1つ以上指定してください")
    if len(unique) > SELLER_BATCH_SIZE:
        raise ValueError(f"seller は1回に {SELLER_BATCH_SIZE} 件までです（Keepa API の仕様）")
    if storefront and len(unique) > 1:
        raise ValueError("storefront は1件ずつしか取得できません（Keepa API の仕様）")

    needed = len(unique) + (9 if storefront else 0)
    params = {"key": _get_api_key(), "domain": domain, "seller": ",".join(unique)}
    if storefront:
        params["storefront"] = 1
    budget = _token_budget(needed)
    body = _api_request("seller", params, safe=",", tokens_needed=needed, wait_budget=budget)
    found = {
        sid: _parse_seller(seller)
        for sid, seller in (body.get("sellers") or {}).items()
    }
    return {
        "sellers": found,
        "requested": unique,
        "missing": [sid for sid in unique if sid not in found],
        "tokens_left": body.get("tokensLeft", 0),
        "tokens_consumed": body.get("tokensConsumed"),
    }


def _parse_seller(seller: dict) -> dict:
    def array(key):
        value = seller.get(key)
        return value if isinstance(value, list) else []

    address = array("address")
    storefront_total = seller.get("totalStorefrontAsins")
    has_storefront_meta = isinstance(storefront_total, list) and len(storefront_total) > 0
    return {
        "seller_id": seller.get("sellerId"),
        "seller_name": seller.get("sellerName"),
        "business_name": seller.get("businessName"),
        "address": address,
        "country": address[-1] if address else None,
        "trade_number": seller.get("tradeNumber"),
        "vat_id": seller.get("vatID"),
        "phone_number": seller.get("phoneNumber"),
        "email": seller.get("email"),
        "business_type": seller.get("businessType"),
        "representative": seller.get("representative"),
        "has_fba": seller.get("hasFBA"),
        "tracking_since_date": keepa_time_to_iso(seller.get("trackingSince")),
        "last_update_date": keepa_time_to_iso(seller.get("lastUpdate")),
        "last_rating_update_date": keepa_time_to_iso(seller.get("lastRatingUpdate")),
        # それぞれ [30日, 90日, 365日, 全期間]
        "rating_count": array("ratingCount"),
        "positive_rating": array("positiveRating"),
        "negative_rating": array("negativeRating"),
        "neutral_rating": array("neutralRating"),
        "storefront_asin_count": (
            storefront_total[1]
            if isinstance(storefront_total, list) and len(storefront_total) > 1 else None
        ),
        "storefront_last_update_date": (
            keepa_time_to_iso(storefront_total[0]) if has_storefront_meta else None
        ),
        "asins": seller.get("asinList") or [],
        "asins_last_seen": seller.get("asinListLastSeen") or [],
    }


_SELLER_FINDER_NON_FILTER_KEYS = {"page", "perPage", "sort", "minMatch"}


def seller_finder(selection: dict, *, page=None, domain: int = DEFAULT_DOMAIN) -> dict:
    """Seller Finder（`/sellerquery`）。条件で出品者を探す（Product Finder の出品者版）。

    https://keepa.com/api-docs/seller-finder.html

    - 消費トークン: 10 + 結果件数÷100（切り上げ）
    - 条件（フィルター）が1つ以上必要。無いと API が 400 で拒否する
    - `perPage` の下限は50。page×perPage は 10,000 以下
    - `sort` は最大3件（例: `[["currentRatingCount", "desc"]]`）

    返り値: `{"seller_ids": [...], "total_results": int|None, "tokens_left": int}`
    """
    sel = dict(selection)
    if not sel:
        raise ValueError("sellerquery は条件を1つ以上指定してください")
    if not any(key not in _SELLER_FINDER_NON_FILTER_KEYS for key in sel):
        raise ValueError(
            "sellerquery は条件（フィルター）を1つ以上指定してください"
            "（page / perPage / sort だけでは API が拒否します）"
        )
    if page is not None:
        sel["page"] = int(page)
    page_no = int(sel.get("page") or 0)
    if page_no < 0:
        raise ValueError("page は 0 以上にしてください")

    per_page = sel.get("perPage")
    if per_page is not None:
        per_page = int(per_page)
        if per_page < 50 or per_page > KEEPA_FINDER_MAX_RESULTS:
            raise ValueError("perPage は 50〜10000 にしてください（Keepa API の仕様）")
        sel["perPage"] = per_page
    sort = sel.get("sort")
    if sort is not None and (not isinstance(sort, list) or len(sort) > 3):
        raise ValueError("sort は最大3件にしてください（Keepa API の仕様）")
    effective_per_page = per_page or 50
    if page_no > 0 and page_no * effective_per_page > KEEPA_FINDER_MAX_RESULTS:
        raise ValueError("page × perPage は 10000 以下にしてください")

    needed = 10 + math.ceil(effective_per_page / 100)
    encoded = json.dumps(sel)
    post_body = sel if len(encoded) > 1400 else None
    # POST のときは selection を URLに載せない
    params = {"key": _get_api_key(), "domain": domain, "selection": encoded} \
        if post_body is None else {"key": _get_api_key(), "domain": domain}
    budget = _token_budget(needed)
    body = _api_request("sellerquery", params, tokens_needed=needed, wait_budget=budget,
                        post_body=post_body)
    return {
        "seller_ids": body.get("sellerIdList") or [],
        "total_results": body.get("totalResults"),
        "tokens_left": body.get("tokensLeft", 0),
        "refill_rate": body.get("refillRate", 0),
        "tokens_consumed": body.get("tokensConsumed"),
    }


def most_rated_sellers(*, domain: int = DEFAULT_DOMAIN) -> dict:
    """Most Rated Sellers（`/topseller`）。評価数が多い出品者の一覧（毎日更新）。

    https://keepa.com/api-docs/most-rated-sellers.html

    - 消費トークン: 50（固定）
    - 評価数の多い順に最大100,000件

    返り値: `{"seller_ids": [...], "count": int, "tokens_left": int}`
    """
    budget = _token_budget(50)
    body = _api_request("topseller", {"key": _get_api_key(), "domain": domain},
                        tokens_needed=50, wait_budget=budget)
    seller_ids = body.get("sellerIdList") or []
    return {
        "seller_ids": seller_ids,
        "count": len(seller_ids),
        "tokens_left": body.get("tokensLeft", 0),
        "tokens_consumed": body.get("tokensConsumed"),
    }


def _parse_graph_types(types) -> str | None:
    """`--types`（例: "16,17:8888dd"）を検証して API の形式にする。"""
    if not types:
        return None
    parts = [p for p in re.split(r"[,\s]+", str(types).strip()) if p]
    if not parts:
        return None
    parsed: list[tuple[int, str | None]] = []
    for part in parts:
        index_text, _, color = part.partition(":")
        index_text = index_text.lstrip("#")
        color = color.lstrip("#")
        if not index_text.isdigit():
            raise ValueError(f"types の指定が不正です: {part!r}（例: 16,17:8888dd）")
        if color and not re.fullmatch(r"[0-9a-fA-F]{6}", color):
            raise ValueError(f"色は6桁の16進数で指定してください: {part!r}")
        parsed.append((int(index_text), color.lower() or None))

    indexes = {index for index, _ in parsed}
    unknown = indexes - GRAPH_PRICE_TYPES - GRAPH_COUNT_TYPES
    if unknown:
        raise ValueError(f"グラフに描けない csv type です: {sorted(unknown)}")
    if indexes & GRAPH_PRICE_TYPES and indexes & GRAPH_COUNT_TYPES:
        raise ValueError(
            "価格グラフ（0〜33）と件数・評価グラフ（11〜35）の系列は同じ画像に混ぜられません"
        )
    return ",".join(f"{index}:{color}" if color else str(index) for index, color in parsed)


def _graph_size(value, *, default: int, minimum: int) -> int:
    """width / height は最小値未満を最小値に引き上げる（Keepa API の仕様）。"""
    if value is None:
        return default
    return max(minimum, min(1800, int(value)))


def graph_image(asin: str, output, *, domain: int = DEFAULT_DOMAIN, types=None,
                subranks=None, monthlysold: bool = False, c_ranks: str | None = None,
                c_monthlysold: str | None = None, range_=None, yzoom=None,
                width=None, height=None, title=None, legend=None, lw=None,
                c_background: str | None = None, c_font: str | None = None) -> dict:
    """Graph Image API（`/graphimage`）。価格推移グラフを PNG で保存する。

    https://keepa.com/api-docs/graph-image.html

    - 消費トークン: 1 / 画像（同じリクエストは90分キャッシュされ、その間は0）
    - この API だけは PNG を返し、トークン残量（tokensLeft）は含まれない
    - `types` は csv type をカンマ区切り（例: `16,17` / `11:8888dd,12`）。
      `subranks` / `monthlysold` とは併用不可
    - URL に API キーが入るため、画像を直接埋め込まず必ずこの CLI 経由で取得する

    返り値: `{"asin": str, "path": str, "bytes": int}`
    """
    asin_text = (asin or "").strip().upper()
    if not asin_text:
        raise ValueError("ASIN を指定してください")
    types_param = _parse_graph_types(types)
    if types_param and (subranks is not None or monthlysold):
        raise ValueError("types と subranks/monthlysold は同時に指定できません（Keepa API の仕様）")
    if subranks is not None and int(subranks) not in (0, 1):
        raise ValueError("subranks は 0 または 1 で指定してください")
    if lw is not None and not 0.5 <= float(lw) <= 3.0:
        raise ValueError("lw（線の太さ）は 0.5〜3.0 で指定してください（Keepa API の仕様）")

    params = {"key": _get_api_key(), "domain": domain, "asin": asin_text}
    if types_param:
        params["types"] = types_param
    if subranks is not None:
        params["subranks"] = int(subranks)
    if monthlysold:
        params["monthlysold"] = 1
    if c_ranks:
        params["cRanks"] = c_ranks.lstrip("#")
    if c_monthlysold:
        params["cMonthlysold"] = c_monthlysold.lstrip("#")
    if range_ is not None:
        if int(range_) < 1:
            raise ValueError("range は1日以上で指定してください")
        params["range"] = int(range_)
    if yzoom is not None:
        params["yzoom"] = 1 if yzoom else 0
    if width is not None:
        params["width"] = _graph_size(width, default=500, minimum=300)
    if height is not None:
        params["height"] = _graph_size(height, default=200, minimum=150)
    if title is not None:
        params["title"] = 1 if title else 0
    if legend is not None:
        params["legend"] = 1 if legend else 0
    if lw is not None:
        params["lw"] = float(lw)
    if c_background:
        params["cBackground"] = c_background.lstrip("#")
    if c_font:
        params["cFont"] = c_font.lstrip("#")

    budget = _token_budget(1)
    data = _api_request_bytes("graphimage", params, wait_budget=budget)
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return {"asin": asin_text, "path": str(path), "bytes": len(data)}


# --- Tracking API ----------------------------------------------------------

def _tracking_params(type_: str, *, list_name: str | None = None) -> dict:
    params = {"key": _get_api_key(), "type": type_}
    if list_name:
        if len(list_name) > TRACKING_LIST_NAME_MAX:
            raise ValueError(
                f"list 名は {TRACKING_LIST_NAME_MAX} 文字までです（Keepa API の仕様）"
            )
        params["list"] = list_name
    return params


def _normalize_tracking(tracking: dict, *, domain: int = DEFAULT_DOMAIN) -> dict:
    """Tracking Creation Object を検証し、省略された既定値を埋める。"""
    if not isinstance(tracking, dict):
        raise ValueError("tracking は JSON オブジェクトにしてください")
    item = dict(tracking)
    asin = str(item.get("asin") or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{10}", asin):
        raise ValueError(f"tracking の asin が不正です: {tracking.get('asin')!r}")
    item["asin"] = asin

    main_domain = domain if item.get("mainDomainId") is None else int(item["mainDomainId"])
    domain_info(main_domain)  # 不正な domain はここで ValueError
    item["mainDomainId"] = main_domain
    item.setdefault("desiredPricesInMainCurrency", True)
    item.setdefault("expireNotify", False)

    if item.get("metaData") is not None and len(str(item["metaData"])) > 500:
        raise ValueError("metaData は500文字までです（Keepa API の仕様）")

    if "ttl" in item:
        item["ttl"] = int(item["ttl"])
    if "updateInterval" in item:
        interval = int(item["updateInterval"])
        if not 1 <= interval <= 24:
            raise ValueError("updateInterval は 1〜24（時間）で指定してください（Keepa API の仕様）")
        item["updateInterval"] = interval
    if "individualNotificationInterval" in item:
        item["individualNotificationInterval"] = int(item["individualNotificationInterval"])

    notification_types = item.get("notificationType")
    if notification_types is None:
        # 既定は API（pull / webhook）だけ。Tracking API で使えるのはこのチャンネルのみ
        item["notificationType"] = list(TRACKING_API_CHANNEL)
    else:
        if (not isinstance(notification_types, list)
                or len(notification_types) != TRACKING_NOTIFICATION_CHANNELS):
            raise ValueError(
                "notificationType は7要素の真偽値配列にしてください（Keepa API の仕様。"
                "API 通知だけなら [false,false,false,false,false,true,false]）"
            )
        item["notificationType"] = [bool(v) for v in notification_types]

    for threshold in item.get("thresholdValues") or []:
        if not isinstance(threshold, dict):
            raise ValueError("thresholdValues の要素は JSON オブジェクトにしてください")
        missing = [key for key in ("thresholdValue", "domain", "csvType", "isDrop")
                   if key not in threshold]
        if missing:
            raise ValueError("thresholdValues に必要な項目がありません: " + ", ".join(missing))
    for notify_if in item.get("notifyIf") or []:
        if not isinstance(notify_if, dict):
            raise ValueError("notifyIf の要素は JSON オブジェクトにしてください")
        missing = [key for key in ("domain", "csvType", "notifyIfType") if key not in notify_if]
        if missing:
            raise ValueError("notifyIf に必要な項目がありません: " + ", ".join(missing))
        if notify_if["notifyIfType"] not in (0, 1):
            raise ValueError("notifyIf の notifyIfType は 0（在庫切れ）か 1（再入荷）です")
    return item


def _parse_tracking(tracking: dict) -> dict:
    return {
        "asin": tracking.get("asin"),
        "is_active": tracking.get("isActive"),
        "create_date": keepa_time_to_iso(tracking.get("createDate")),
        "ttl": tracking.get("ttl"),
        "expire_notify": tracking.get("expireNotify"),
        "main_domain_id": tracking.get("mainDomainId"),
        "update_interval": tracking.get("updateInterval"),
        "meta_data": tracking.get("metaData"),
        "tracking_list_name": tracking.get("trackingListName"),
        "threshold_values": tracking.get("thresholdValues") or [],
        "notify_if": tracking.get("notifyIf") or [],
        "notification_type": tracking.get("notificationType"),
        "individual_notification_interval": tracking.get("individualNotificationInterval"),
    }


def _parse_notification(notification: dict) -> dict:
    return {
        "asin": notification.get("asin"),
        "title": notification.get("title") or "",
        "domain_id": notification.get("domainId"),
        "notification_domain_id": notification.get("notificationDomainId"),
        "csv_type": notification.get("csvType"),
        "cause": notification.get("trackingNotificationCause"),
        "create_date": keepa_time_to_iso(notification.get("createDate")),
        "current_prices": notification.get("currentPrices") or [],
        "meta_data": notification.get("metaData"),
        "tracking_list_name": notification.get("trackingListName"),
    }


def tracking_add(trackings, *, list_name: str | None = None,
                 domain: int = DEFAULT_DOMAIN) -> dict:
    """Add Tracking（`/tracking?type=add`）。追跡を追加・上書きする（1件1トークン）。

    https://keepa.com/api-docs/tracking.html#add-tracking

    `trackings` は Tracking Creation Object（dict）か、そのリスト（1回3,000件まで）。
    既に同じ ASIN の追跡があれば上書きされ、停止中なら再開する。
    返り値: `{"trackings": [...], "count": int, "tokens_left": int}`
    """
    items = trackings if isinstance(trackings, list) else [trackings]
    if not items:
        raise ValueError("追加する tracking を指定してください")
    if len(items) > TRACKING_MAX_BATCH:
        raise ValueError(f"一度に追加できる tracking は {TRACKING_MAX_BATCH} 件までです")
    normalized = [_normalize_tracking(item, domain=domain) for item in items]
    budget = _token_budget(len(normalized))
    body = _api_request(
        "tracking", _tracking_params("add", list_name=list_name),
        tokens_needed=len(normalized), wait_budget=budget, post_body=normalized,
    )
    parsed = [_parse_tracking(t) for t in (body.get("trackings") or [])]
    # バッチの一部が失敗すると error に失敗 ASIN の一覧が入る（公式仕様）。
    error = body.get("error")
    return {
        "trackings": parsed,
        "count": len(parsed),
        "requested_count": len(normalized),
        "error": str(KeepaAPIError.from_body(body, endpoint="tracking")) if error else None,
        "tokens_left": body.get("tokensLeft", 0),
        "tokens_consumed": body.get("tokensConsumed"),
        "token_flow_reduction": body.get("tokenFlowReduction"),
    }


def tracking_remove(asin: str, *, list_name: str | None = None) -> dict:
    """Remove Tracking（`/tracking?type=remove`）。1件を削除する（0トークン）。"""
    asin_text = (asin or "").strip().upper()
    if not asin_text:
        raise ValueError("削除する ASIN を指定してください")
    params = _tracking_params("remove", list_name=list_name)
    params["asin"] = asin_text
    body = _api_request("tracking", params)
    return {"asin": asin_text, "tokens_left": body.get("tokensLeft", 0),
            "token_flow_reduction": body.get("tokenFlowReduction")}


def tracking_remove_all(*, list_name: str | None = None) -> dict:
    """Remove All Tracking（`/tracking?type=removeAll`）。全件（または named list）を削除。"""
    body = _api_request("tracking", _tracking_params("removeAll", list_name=list_name))
    return {"tokens_left": body.get("tokensLeft", 0),
            "token_flow_reduction": body.get("tokenFlowReduction")}


def tracking_get(asin: str, *, list_name: str | None = None) -> dict:
    """Get Tracking（`/tracking?type=get`）。1件の追跡内容を取得する（0トークン）。"""
    asin_text = (asin or "").strip().upper()
    if not asin_text:
        raise ValueError("取得する ASIN を指定してください")
    params = _tracking_params("get", list_name=list_name)
    params["asin"] = asin_text
    body = _api_request("tracking", params)
    return {"trackings": [_parse_tracking(t) for t in (body.get("trackings") or [])],
            "tokens_left": body.get("tokensLeft", 0)}


def tracking_list(*, asins_only: bool = False, page=None, per_page=None,
                  list_name: str | None = None) -> dict:
    """Get Tracking list（`/tracking?type=list`）。追跡リストを取得する（0トークン）。

    `asins_only=True` は ASIN だけの軽い応答（このとき page/perPage は無視される）。
    返り値: `{"asins": [...] | None, "trackings": [...] | None, "tokens_left": int}`
    """
    if not asins_only:
        if page is not None and int(page) < 0:
            raise ValueError("page は 0 以上にしてください")
        if per_page is not None:
            per_page = int(per_page)
            if per_page < 1 or per_page > 100000:
                raise ValueError("perPage は 1〜100000 にしてください（Keepa API の仕様）")

    params = _tracking_params("list", list_name=list_name)
    if asins_only:
        params["asins-only"] = 1
    else:
        if page is not None:
            params["page"] = int(page)
        if per_page is not None:
            params["perPage"] = per_page
    body = _api_request("tracking", params)
    if asins_only:
        asins = body.get("asinList") or []
        return {"asins": asins, "count": len(asins), "trackings": None,
                "tokens_left": body.get("tokensLeft", 0)}
    trackings = [_parse_tracking(t) for t in (body.get("trackings") or [])]
    return {"asins": None, "trackings": trackings, "count": len(trackings),
            "tokens_left": body.get("tokensLeft", 0)}


def tracking_notifications(*, since, revise: bool = False, all_: bool = False,
                           read_only: bool = False,
                           list_name: str | None = None) -> dict:
    """Get Notifications（`/tracking?type=notification`）。通知を取得する（0トークン）。

    `since` は必須で、ISO 8601 か Keepa Time minutes。取得した通知は既定で「既読」に
    なるため、消さずに確認したいときは `read_only=True` を付ける。
    通知は作成から24時間で削除される。
    """
    if since is None or (isinstance(since, str) and not since.strip()):
        raise ValueError("--since（この日時以降の通知）を指定してください")
    since_minutes = iso_to_keepa_time(since) if isinstance(since, str) else int(since)
    params = _tracking_params("notification", list_name=list_name)
    params["since"] = since_minutes
    params["revise"] = 1 if revise else 0
    if all_:
        params["all"] = 1
    if read_only:
        params["readOnly"] = 1
    body = _api_request("tracking", params)
    notifications = [_parse_notification(n) for n in (body.get("notifications") or [])]
    return {"notifications": notifications, "count": len(notifications),
            "since_keepa_minutes": since_minutes,
            "tokens_left": body.get("tokensLeft", 0)}


def tracking_list_names() -> dict:
    """Get Named Lists（`/tracking?type=listNames`）。named list の一覧（0トークン）。"""
    body = _api_request("tracking", _tracking_params("listNames"))
    names = body.get("trackingListNames") or []
    return {"names": names, "count": len(names), "tokens_left": body.get("tokensLeft", 0)}


def tracking_set_webhook(url: str) -> dict:
    """Set Webhook（`/tracking?type=webhook`）。通知の push 先 URL を設定（0トークン）。"""
    text = (url or "").strip()
    if not re.match(r"^https?://", text):
        raise ValueError(f"webhook URL は http(s):// で始まる URL を指定してください: {url!r}")
    params = _tracking_params("webhook")
    params["url"] = text
    body = _api_request("tracking", params)
    return {"url": text, "tokens_left": body.get("tokensLeft", 0)}
