from handler import execute_action, handle_webhook
import pytest
from decimal import Decimal

@pytest.fixture
def default_payload():
    return {
        "sku_id": "SKU-123456",
        "region": "US",
        "base_shipping_cost": Decimal("7.25"),
        "current_subsidy": Decimal("3.0"),
        "average_order_value": Decimal("42.5"),
        "historical_conversion_rate": Decimal("0.045"),
        "target_margin_percent": Decimal("23"),
    }

def test_calculate_optimal_subsidy(default_payload):
    result = execute_action("calculate_optimal_subsidy", default_payload, {})
    assert result["action"] == "calculate_optimal_subsidy"
    assert result["sku_id"] == "SKU-123456"
    assert result["region"] == "US"
    assert isinstance(result["optimal_subsidy"], float)
    assert isinstance(result["computed_margin_percent"], float)
    assert result["computed_margin_percent"] > 0

def test_simulate_margin_impact():
    payload = {
        "sku_id": "SKU-123456",
        "region": "US",
        "base_shipping_cost": Decimal("5.00"),
        "current_subsidy": Decimal("2.00"),
        "average_order_value": Decimal("30.00"),
        "historical_conversion_rate": Decimal("0.05"),
    }
    result = execute_action("simulate_margin_impact", payload, {})
    assert result["action"] == "simulate_margin_impact"
    assert result["sku_id"] == "SKU-123456"
    assert result["region"] == "US"
    assert isinstance(result["margin_percent"], float)
    assert isinstance(result["projected_conversion_rate"], float)

def test_sync_subsidy_to_tiktok():
    payload = {
        "sku_id": "SKU-123456",
        "region": "US",
        "subsidy": Decimal("4.00"),
    }
    tenant_ctx = {
        "access_token": "valid_token",
        "api_secret": "valid_secret",
    }
    result = execute_action("sync_subsidy_to_tiktok", payload, tenant_ctx)
    assert result["action"] == "sync_subsidy_to_tiktok"
    assert result["sku_id"] == "SKU-123456"
    assert result["region"] == "US"
    assert isinstance(result["subsidy_sent"], float)

def test_handle_webhook():
    payload = {
        "sku_id": "SKU-123456",
        "region": "US",
        "base_shipping_cost": Decimal("7.25"),
        "average_order_value": Decimal("42.5"),
    }
    result = handle_webhook("order.created", payload, {})
    assert result["handled"] is True
    assert result["event_type"] == "order.created"

def test_boundary_conditions():
    payload = {
        "sku_id": "SKU-123456",
        "region": "US",
        "base_shipping_cost": Decimal("0.00"),
        "current_subsidy": Decimal("0.00"),
        "average_order_value": Decimal("0.00"),
        "historical_conversion_rate": Decimal("0.00"),
        "target_margin_percent": Decimal("0.00"),
    }
    result = execute_action("calculate_optimal_subsidy", payload, {})
    assert result["optimal_subsidy"] == 0.0
    assert result["computed_margin_percent"] == 0.0

def test_invalid_payload():
    with pytest.raises(ValueError) as excinfo:
        execute_action("calculate_optimal_subsidy", {}, {})
    assert "Missing payload fields" in str(excinfo.value)