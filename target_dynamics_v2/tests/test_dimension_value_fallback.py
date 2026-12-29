"""Dimension values that exist in BC without a link to their dimension (empty dimensionId)."""

import json
from types import SimpleNamespace

import pytest
import requests

from target_dynamics_v2.client import DynamicsClient
from target_dynamics_v2.mappers.base_mappers import BaseMapper
from target_dynamics_v2.utils import InvalidDimensionValue

COMPANY_ID = "company-1"
BASE_URL = "https://bc.test/reportsFinance/beta/"


def make_response(body, status=200):
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(body).encode()
    return response


def make_client(responses):
    client = DynamicsClient.__new__(DynamicsClient)
    client.reports_finance_url = BASE_URL
    client.calls = []

    def _make_request(endpoint, method, data=None, params=None, headers=None, should_dump_json=True, base_url=None):
        client.calls.append((method, base_url + endpoint, params))
        response = responses[len(client.calls) - 1]
        if isinstance(response, Exception):
            raise response
        return response

    client._make_request = _make_request
    return client


def bc_value(code, name):
    return {"id": f"id-{code}", "dimensionCode": "OFFICE", "dimensionValueCode": code, "dimensionValueName": name}


def make_mapper(client, record, reference_data=None):
    reference_data = reference_data or {
        "companies": [{
            "id": COMPANY_ID,
            "name": "Company",
            "dimensions": [{
                "id": "dim-office",
                "code": "OFFICE",
                "displayName": "Office",
                "dimensionValues": [
                    {"id": "id-EAST", "code": "EAST", "displayName": "East Office", "dimensionId": "dim-office"},
                ],
            }],
        }]
    }
    sink = SimpleNamespace(name="Bills", dynamics_client=client, _target=SimpleNamespace(dimensions_mapping={}))
    return BaseMapper({"subsidiaryId": COMPANY_ID, **record}, sink, reference_data), reference_data


def office(code, name):
    return {"dimensions": [{"name": "Office", "valueNumber": code, "value": name}]}


def test_linked_value_makes_no_extra_request():
    client = make_client([])
    mapper, _ = make_mapper(client, office("EAST", "East Office"))
    assert mapper._map_dimension_set_lines() == {"dimensionSetLines": [{"id": "dim-office", "valueId": "id-EAST"}]}
    assert client.calls == []


def test_unlinked_value_is_found_by_dimension_code():
    client = make_client([make_response({"value": [bc_value("EAST", "East Office"), bc_value("WEST", "West Office")]})])
    mapper, _ = make_mapper(client, office("WEST", "West Office"))
    # the dimension id is taken from the dimension, never the empty one from the value
    assert mapper._map_dimension_set_lines() == {"dimensionSetLines": [{"id": "dim-office", "valueId": "id-WEST"}]}
    assert mapper._map_default_dimensions_dimensions() == {
        "defaultDimensions": [{"dimensionId": "dim-office", "dimensionValueId": "id-WEST"}]
    }
    assert client.calls == [
        ("GET", f"{BASE_URL}companies({COMPANY_ID})/dimensionValues", {"$filter": "dimensionCode eq 'OFFICE'"})
    ]


def test_missing_value_keeps_the_error_and_requests_once():
    client = make_client([make_response({"value": [bc_value("EAST", "East Office")]})])
    mapper, reference_data = make_mapper(client, office("GONE", "Gone"))
    with pytest.raises(InvalidDimensionValue, match="dimension OFFICE .* code=GONE"):
        mapper._map_dimension_set_lines()
    second_mapper, _ = make_mapper(client, office("GONE", "Gone"), reference_data)
    with pytest.raises(InvalidDimensionValue):
        second_mapper._map_dimension_set_lines()
    assert len(client.calls) == 1


def broken_responses():
    not_json = make_response({})
    not_json._content = b"<html>gateway</html>"
    return [
        make_response({"error": {"code": "NotFound", "message": "no such api"}}, status=404),
        make_response({"error": {"code": "Forbidden", "message": "no permission"}}, status=403),
        make_response({"value": [{"id": "1", "unexpected": "shape"}]}),
        not_json,
        requests.exceptions.ConnectionError("network"),
    ]


@pytest.mark.parametrize("response", broken_responses())
def test_failed_fallback_request_keeps_the_original_error(response):
    client = make_client([response])
    mapper, _ = make_mapper(client, office("WEST", "West Office"))
    with pytest.raises(InvalidDimensionValue, match="code=WEST"):
        mapper._map_dimension_set_lines()


def test_all_pages_are_read():
    next_link = f"{BASE_URL}next?$skiptoken=1"
    client = make_client([
        make_response({"value": [bc_value("EAST", "East Office")], "@odata.nextLink": next_link}),
        make_response({"value": [bc_value("WEST", "West Office")]}),
    ])
    values = client.get_dimension_values_by_code(COMPANY_ID, {"id": "dim-office", "code": "OFFICE"})
    assert [value["code"] for value in values] == ["EAST", "WEST"]
    assert client.calls[1] == ("GET", next_link, None)


def test_quote_in_dimension_code_is_escaped():
    client = make_client([make_response({"value": []})])
    client.get_dimension_values_by_code(COMPANY_ID, {"id": "dim", "code": "CLIENT'S"})
    assert client.calls[0][2] == {"$filter": "dimensionCode eq 'CLIENT''S'"}
