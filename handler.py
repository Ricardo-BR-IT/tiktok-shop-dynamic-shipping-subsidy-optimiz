"""
handler.py
TikTok Shop Dynamic Shipping Subsidy Optimizer
"""

from __future__ import annotations

import json
import math
import hashlib
import hmac
import datetime
import decimal
import urllib.parse
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Tuple

# Optional http client for live API sync
try:
    import httpx  # type: ignore
except Exception:  # pragma: no cover
    httpx = None  # noqa: N801

# ----------------------------------------------------------------------
# Constants & Config
# ----------------------------------------------------------------------
MARKETPLACE_FEE_RATE = Decimal("0.05")   # 5% of order value
TAX_RATE = Decimal("0.10")               # 10% of order value
MAX_SUBSIDY_FACTOR = Decimal("1.0")      # subsidy cannot exceed shipping cost
CONVERSION_UPLIFT_COEF = Decimal("0.12")  # 12% uplift per full subsidy

# ----------------------------------------------------------------------
# Utility Functions
# ----------------------------------------------------------------------


def _utcnow_iso() -> str:
    """Current UTC timestamp in ISO‑8601 with trailing Z."""
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


def _to_decimal(value: Any) -> Decimal:
    """Safely coerce a value to Decimal, raising ValueError on failure."""
    try:
        if isinstance(value, Decimal):
            return value
        if isinstance(value, (int, float)):
            return Decimal(str(value))
        if isinstance(value, str):
            return Decimal(value.strip())
        raise ValueError
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"Invalid decimal value: {value!r}") from exc


def _mod11(number: str) -> int:
    """Mod‑11 checksum (CPF/CNPJ style)."""
    total = 0
    factor = 2
    for digit in reversed(number):
        total += int(digit) * factor
        factor = factor + 1 if factor < 9 else 2
    remainder = total % 11
    return 0 if remainder < 2 else 11 - remainder


def _crc16_ccitt(data: bytes) -> int:
    """CRC‑16‑CCITT (XModem) checksum."""
    crc = 0x0000
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = (crc << 1) ^ 0x1021 if (crc & 0x8000) else crc << 1
            crc &= 0xFFFF
    return crc


def _hmac_sha256(key: str, msg: str) -> str:
    """Hex HMAC‑SHA256."""
    return hmac.new(key.encode(), msg.encode(), hashlib.sha256).hexdigest()


# ----------------------------------------------------------------------
# Domain Calculations
# ----------------------------------------------------------------------


def _compute_margin(
    order_value: Decimal,
    shipping_cost: Decimal,
    subsidy: Decimal,
    fee_rate: Decimal = MARKETPLACE_FEE_RATE,
    tax_rate: Decimal = TAX_RATE,
) -> Decimal:
    """
    Net margin % after marketplace fee, tax and shipping subsidy.
    Positive subsidy *increases* margin (merchant pays it).
    """
    fee = (order_value * fee_rate).quantize(Decimal("0.01"))
    tax = (order_value * tax_rate).quantize(Decimal("0.01"))
    net = order_value - shipping_cost + subsidy - fee - tax
    if order_value == 0:
        return Decimal("0.00")
    return (net / order_value * Decimal("100")).quantize(Decimal("0.01"))


def _optimal_subsidy(
    order_value: Decimal,
    shipping_cost: Decimal,
    target_margin_pct: Decimal,
    fee_rate: Decimal = MARKETPLACE_FEE_RATE,
    tax_rate: Decimal = TAX_RATE,
) -> Decimal:
    """
    Compute the subsidy (can be negative) that yields the target margin.
    Caps positive subsidy at shipping_cost * MAX_SUBSIDY_FACTOR.
    """
    if order_value <= 0 or shipping_cost < 0:
        return Decimal("0.00")
    fee = (order_value * fee_rate).quantize(Decimal("0.01"))
    tax = (order_value * tax_rate).quantize(Decimal("0.01"))
    required_net = (target_margin_pct / Decimal("100") * order_value).quantize(Decimal("0.01"))
    base_net = order_value - shipping_cost - fee - tax
    subsidy = required_net - base_net
    max_subsidy = (shipping_cost * MAX_SUBSIDY_FACTOR).quantize(Decimal("0.01"))
    if subsidy > max_subsidy:
        subsidy = max_subsidy
    # Allow negative subsidy (i.e., extra charge) to meet low‑margin targets
    return subsidy.quantize(Decimal("0.01"))


def _simulate_conversion(
    base_rate: Decimal,
    subsidy: Decimal,
    shipping_cost: Decimal,
) -> Decimal:
    """
    Linear uplift model: conversion rises with the fraction of subsidy over shipping.
    """
    if shipping_cost <= 0:
        return base_rate.quantize(Decimal("0.0001"))
    factor = (subsidy / shipping_cost).quantize(Decimal("0.0001"))
    uplift = base_rate * (Decimal("1") + factor * CONVERSION_UPLIFT_COEF)
    return uplift.quantize(Decimal("0.0001"))


def _prepare_api_headers(access_token: str, secret: str, payload: dict) -> dict:
    """Build TikTok API auth headers using HMAC‑SHA256."""
    timestamp = _utcnow_iso()
    body = json.dumps(payload, separators=(",", ":"))
    signature = _hmac_sha256(secret, timestamp + body)
    return {
        "Authorization": f"Bearer {access_token}",
        "X-Timestamp": timestamp,
        "X-Signature": signature,
        "Content-Type": "application/json",
    }


def _sync_to_tiktok(
    sku_id: str,
    region: str,
    subsidy: Decimal,
    tenant_ctx: dict,
) -> Tuple[bool, str]:
    """Push subsidy change to TikTok Shop API; safe offline when token missing."""
    token = tenant_ctx.get("access_token")
    secret = tenant_ctx.get("api_secret", "")
    if not token or not httpx:
        return False, "Missing access token or httpx library."

    api_base = tenant_ctx.get("api_base", "https://open-api.tiktokglobalshop.com/")
    endpoint = urllib.parse.urljoin(
        api_base,
        f"v1/subsidy/{urllib.parse.quote(str(sku_id))}/{urllib.parse.quote(str(region))}",
    )
    payload = {"subsidy": str(subsidy)}
    headers = _prepare_api_headers(token, secret, payload)

    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.patch(endpoint, json=payload, headers=headers)
        if resp.status_code == 200:
            return True, "Subsidy synced successfully."
        return False, f"API error {resp.status_code}: {resp.text}"
    except Exception as exc:  # pragma: no cover
        return False, f"Exception during API call: {exc}"


# ----------------------------------------------------------------------
# Core Action Dispatcher
# ----------------------------------------------------------------------


def execute_action(action: str, payload: dict, tenant_ctx: dict) -> dict:
    """
    Dispatch supported actions and return a detailed result.
    Supported actions:
        - calculate_optimal_subsidy
        - simulate_margin_impact
        - sync_subsidy_to_tiktok
    """
    required_keys = {
        "calculate_optimal_subsidy": {
            "sku_id",
            "region",
            "base_shipping_cost",
            "average_order_value",
            "target_margin_percent",
        },
        "simulate_margin_impact": {
            "sku_id",
            "region",
            "base_shipping_cost",
            "current_subsidy",
            "average_order_value",
            "historical_conversion_rate",
        },
        "sync_subsidy_to_tiktok": {"sku_id", "region", "subsidy"},
    }

    if action not in required_keys:
        return {
            "action": action,
            "timestamp": _utcnow_iso(),
            "error": f"Unsupported action: {action}",
            "handled": False,
        }

    missing = required_keys[action] - payload.keys()
    if missing:
        raise ValueError(f"Missing payload fields for {action}: {missing}")

    # Helper to fetch Decimal values
    def d(key: str) -> Decimal:
        return _to_decimal(payload[key])

    result: dict = {"action": action, "timestamp": _utcnow_iso()}

    if action == "calculate_optimal_subsidy":
        order_val = d("average_order_value")
        ship_cost = d("base_shipping_cost")
        target_margin = d("target_margin_percent")
        optimal = _optimal_subsidy(order_val, ship_cost, target_margin)
        computed_margin = _compute_margin(order_val, ship_cost, optimal)
        result.update(
            {
                "sku_id": payload["sku_id"],
                "region": payload["region"],
                "optimal_subsidy": float(optimal),
                "target_margin_percent": float(target_margin),
                "computed_margin_percent": float(computed_margin),
                "notes": "Positive subsidy raises margin; negative reduces it.",
            }
        )
        return result

    if action == "simulate_margin_impact":
        order_val = d("average_order_value")
        ship_cost = d("base_shipping_cost")
        subsidy = d("current_subsidy")
        base_rate = d("historical_conversion_rate")
        margin = _compute_margin(order_val, ship_cost, subsidy)
        projected_rate = _simulate_conversion(base_rate, subsidy, ship_cost)
        result.update(
            {
                "sku_id": payload["sku_id"],
                "region": payload["region"],
                "current_subsidy": float(subsidy),
                "margin_percent": float(margin),
                "projected_conversion_rate": float(projected_rate),
                "base_conversion_rate": float(base_rate),
            }
        )
        return result

    if action == "sync_subsidy_to_tiktok":
        sku = payload["sku_id"]
        region = payload["region"]
        subsidy = d("subsidy")
        success, message = _sync_to_tiktok(sku, region, subsidy, tenant_ctx)
        result.update(
            {
                "sku_id": sku,
                "region": region,
                "subsidy_sent": float(subsidy),
                "api_success": success,
                "api_message": message,
            }
        )
        return result

    raise ValueError(f"Unhandled action path: {action}")


# ----------------------------------------------------------------------
# Webhook Handler
# ----------------------------------------------------------------------


def handle_webhook(event_type: str, payload: dict, tenant_ctx: dict) -> dict:
    """
    Process TikTok webhook events, invoke the appropriate action,
    and return a structured handling report.
    """
    mapping = {
        "order.created": "calculate_optimal_subsidy",
        "orders/paid": "simulate_margin_impact",
        "order.paid": "simulate_margin_impact",
        "invoice.payment_failed": "sync_subsidy_to_tiktok",
        "PAYMENT_OVERDUE": "sync_subsidy_to_tiktok",
    }

    action = mapping.get(event_type)
    response: dict = {
        "handled": bool(action),
        "event_type": event_type,
        "timestamp": _utcnow_iso(),
    }

    if not action:
        response["reason"] = "Event type not relevant."
        return response

    try:
        if action == "calculate_optimal_subsidy":
            action_payload = {
                "sku_id": payload["sku_id"],
                "region": payload["region"],
                "base_shipping_cost": payload.get(
                    "base_shipping_cost", payload.get("shipping_cost")
                ),
                "average_order_value": payload.get(
                    "average_order_value", payload.get("order_amount")
                ),
                "target_margin_percent": payload.get(
                    "target_margin_percent", Decimal("20")
                ),
            }
        elif action == "simulate_margin_impact":
            action_payload = {
                "sku_id": payload["sku_id"],
                "region": payload["region"],
                "base_shipping_cost": payload.get(
                    "base_shipping_cost", payload.get("shipping_cost")
                ),
                "current_subsidy": payload.get("current_subsidy", Decimal("0")),
                "average_order_value": payload.get(
                    "average_order_value", payload.get("order_amount")
                ),
                "historical_conversion_rate": payload.get(
                    "historical_conversion_rate",
                    payload.get("conversion_rate", Decimal("0.03")),
                ),
            }
        else:  # sync_subsidy_to_tiktok
            action_payload = {
                "sku_id": payload["sku_id"],
                "region": payload["region"],
                "subsidy": payload.get("subsidy", payload.get("new_subsidy", Decimal("0"))),
            }

        exec_result = execute_action(action, action_payload, tenant_ctx)
        response.update({"action": action, "result": exec_result})
    except Exception as exc:  # pragma: no cover
        response.update({"error": str(exc), "action": action})

    return response