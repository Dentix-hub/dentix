"""PR-4B: admin configuration schemas reject empty or blank names."""

import pytest
from pydantic import ValidationError

from backend.routers.insurance import InsuranceProviderCreate
from backend.routers.price_lists import PriceListCreate


@pytest.mark.parametrize("schema", [PriceListCreate, InsuranceProviderCreate])
@pytest.mark.parametrize("blank_name", ["", "   ", "\n\t"])
def test_blank_name_is_rejected(schema, blank_name):
    with pytest.raises(ValidationError) as exc_info:
        schema(name=blank_name)

    assert "name" in str(exc_info.value)


@pytest.mark.parametrize("schema", [PriceListCreate, InsuranceProviderCreate])
def test_name_is_stripped_and_accepted(schema):
    payload = schema(name="  Cash List  ")

    assert payload.name == "Cash List"
