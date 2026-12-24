"""
Unit tests for clients/opensearch.py: the query builder, the geo aggregation builder, the
paging decorators and the thin wrappers around opensearch-py. No cluster is needed; the
opensearch-py client is replaced with a mock and every request body is checked as built.
"""
import json
from unittest.mock import MagicMock, call

import opensearchpy
import pytest
from django.conf import settings as dj_settings

from clients.opensearch import (
    AggregationsBuilder,
    GeoBoundingBoxAggregation,
    IndexEnum,
    OpenSearchClient,
    QueryBuilder,
    QueryBuilderError,
    QueryTypeEnum,
    msearch_all_documents,
    search_all_documents,
)

PAGE = 10
# The client's `size` defaults are bound from settings at import time, before any override.
DEFAULT_SIZE = dj_settings.MAX_SEARCHING_SIZE
TOP_LEFT = {"lat": 40.73, "lon": -74.1}
BOTTOM_RIGHT = {"lat": 40.01, "lon": -71.12}


def _hits(total, start=0, count=None):
    """A search response holding `count` hits numbered from `start`, out of `total`."""
    count = min(total, PAGE) if count is None else count
    return {
        "hits": {"total": {"value": total}, "hits": [{"_id": str(start + i)} for i in range(count)]}
    }


@pytest.fixture
def page_size(settings):
    settings.MAX_SEARCHING_SIZE = PAGE
    return PAGE


@pytest.fixture
def os_client(settings, mocker):
    """An OpenSearchClient whose opensearch-py client is a mock, returned as (client, mock)."""
    settings.AWS_OPENSEARCH_HOST = "http://opensearch.test:9200"
    settings.MAX_SEARCHING_SIZE = PAGE
    backend = MagicMock()
    mocker.patch("clients.opensearch.opensearchpy.OpenSearch", return_value=backend)
    return OpenSearchClient(), backend


def _ndjson(body):
    return [json.loads(line) for line in body.strip().split("\n")]


class TestEnums:
    def test_index_enum_as_string_joins_values(self):
        assert IndexEnum.as_string() == (
            "basin-shape-index,wells_ontology,document_location,las_files"
        )

    def test_index_enum_as_string_with_custom_attribute_and_delimiter(self):
        assert IndexEnum.as_string(get="name", delimiter="|") == "BASINS|WELLS|DOCUMENTS|LAS_FILES"

    def test_query_type_choices_pair_names_with_values(self):
        choices = QueryTypeEnum.choices()
        assert len(choices) == len(QueryTypeEnum)
        assert ("QUERY_STRING", "query_string") in choices
        assert ("MATCH_ALL", "match_all") in choices


class TestQueryBuilder:
    @pytest.mark.parametrize(
        "query_type, parameters, expected",
        [
            (QueryTypeEnum.MATCH_ALL, {}, {"match_all": {}}),
            (
                QueryTypeEnum.QUERY_STRING,
                {"query": "*well*", "fields": ["name"]},
                {"query_string": {"query": "*well*", "fields": ["name"]}},
            ),
            (
                QueryTypeEnum.QUERY_STRING,
                {"query": "well"},
                {"query_string": {"query": "well", "fields": []}},
            ),
            (
                QueryTypeEnum.SIMPLE_QUERY_STRING,
                {"query": "well", "fields": ["a", "b"]},
                {"simple_query_string": {"query": "well", "fields": ["a", "b"]}},
            ),
            (
                QueryTypeEnum.SIMPLE_QUERY_STRING,
                {"query": "well"},
                {"simple_query_string": {"query": "well", "fields": []}},
            ),
            (
                QueryTypeEnum.MULTI_MATCH,
                {"query": "well", "fields": ["a", "b"]},
                {"multi_match": {"query": "well", "fields": ["a", "b"]}},
            ),
            (QueryTypeEnum.TERM, {"field": "owner", "value": "u1"}, {"term": {"owner": "u1"}}),
            (
                QueryTypeEnum.TERMS,
                {"field": "owner", "value": ["u1", "u2"]},
                {"terms": {"owner": ["u1", "u2"]}},
            ),
            (QueryTypeEnum.IDS, {"values": ["1", "2"]}, {"ids": {"values": ["1", "2"]}}),
            (
                QueryTypeEnum.WILDCARD,
                {"field": "name", "value": "we*"},
                {"wildcard": {"name": {"value": "we*", "case_insensitive": True}}},
            ),
            (
                QueryTypeEnum.WILDCARD,
                {"field": "name", "value": "we*", "case_insensitive": False},
                {"wildcard": {"name": {"value": "we*", "case_insensitive": False}}},
            ),
        ],
    )
    def test_build_wraps_each_query_type_in_a_query_body(self, query_type, parameters, expected):
        assert QueryBuilder.build(query_type, parameters) == {"query": expected}

    def test_build_adds_paging_with_from_defaulting_to_zero(self):
        query = QueryBuilder.build(QueryTypeEnum.MATCH_ALL, {}, size=25)
        assert query == {"query": {"match_all": {}}, "from": 0, "size": 25}

    def test_build_adds_paging_source_and_passes_other_kwargs_through(self):
        query = QueryBuilder.build(
            QueryTypeEnum.MATCH_ALL,
            {},
            size=25,
            from_=50,
            _source=["name"],
            sort=[{"created_at": "desc"}],
        )
        assert query == {
            "query": {"match_all": {}},
            "from": 50,
            "size": 25,
            "_source": ["name"],
            "sort": [{"created_at": "desc"}],
        }

    def test_build_suggest_returns_the_suggest_body_unwrapped(self):
        query = QueryBuilder.build(
            QueryTypeEnum.SUGGEST, {"prefix": "wel", "field": "name.suggest", "size": 5}
        )
        assert query == {
            "_source": [],
            "suggest": {
                "autocomplete": {
                    "prefix": "wel",
                    "completion": {"field": "name.suggest", "size": 5},
                }
            },
        }

    def test_build_suggest_keeps_requested_source_fields(self):
        query = QueryBuilder.build(
            QueryTypeEnum.SUGGEST,
            {"prefix": "wel", "field": "name.suggest", "size": 5, "source": ["name"]},
        )
        assert query["_source"] == ["name"]

    def test_build_bool_builds_every_clause_recursively(self):
        query = QueryBuilder.build(
            QueryTypeEnum.BOOL,
            {
                "must": [{QueryTypeEnum.QUERY_STRING: {"query": "*well*", "fields": ["name"]}}],
                "must_not": [{QueryTypeEnum.TERM: {"field": "owner", "value": "u1"}}],
                "should": [
                    {QueryTypeEnum.IDS: {"values": ["1"]}},
                    {QueryTypeEnum.MATCH_ALL: {}},
                ],
            },
        )
        assert query == {
            "query": {
                "bool": {
                    "must": [{"query_string": {"query": "*well*", "fields": ["name"]}}],
                    "must_not": [{"term": {"owner": "u1"}}],
                    "should": [{"ids": {"values": ["1"]}}, {"match_all": {}}],
                }
            }
        }

    def test_build_bool_leaves_out_clauses_that_are_not_given(self):
        query = QueryBuilder.build(QueryTypeEnum.BOOL, {"must": [{QueryTypeEnum.MATCH_ALL: {}}]})
        assert query == {"query": {"bool": {"must": [{"match_all": {}}]}}}

    def test_build_bool_supports_nested_bool_clauses(self):
        inner = {QueryTypeEnum.BOOL: {"should": [{QueryTypeEnum.MATCH_ALL: {}}]}}
        query = QueryBuilder.build(QueryTypeEnum.BOOL, {"must": [inner]})
        assert query == {"query": {"bool": {"must": [{"bool": {"should": [{"match_all": {}}]}}]}}}

    @pytest.mark.parametrize(
        "query_type, parameters",
        [
            (QueryTypeEnum.TERM, {"field": "owner"}),
            (QueryTypeEnum.MATCH_ALL, {"unexpected": 1}),
            (QueryTypeEnum.IDS, {}),
        ],
    )
    def test_build_reports_bad_parameters_as_query_builder_error(self, query_type, parameters):
        with pytest.raises(QueryBuilderError) as exc_info:
            QueryBuilder.build(query_type, parameters)
        assert isinstance(exc_info.value.__cause__, TypeError)
        assert exc_info.value.args[0] == exc_info.value.__cause__.args[0]


class TestGeoAggregations:
    @pytest.fixture(autouse=True)
    def bucket_settings(self, settings):
        settings.MAX_BUCKETS_AGGREGATION_SIZE = 30000
        settings.MAX_TERMS_AGGREGATION_CLUSTERS = 501

    def test_generate_aggregation_builds_a_bounded_geohash_grid(self):
        aggregation = GeoBoundingBoxAggregation().generate_aggregation(
            top_left=TOP_LEFT, bottom_right=BOTTOM_RIGHT, precision=5
        )
        assert aggregation == {
            "clusters": {
                "geohash_grid": {
                    "field": "asset_location.coordinates",
                    "precision": 5,
                    "bounds": {"top_left": TOP_LEFT, "bottom_right": BOTTOM_RIGHT},
                    "size": 30000,
                },
                "aggregations": {
                    "cluster_coordinates": {
                        "geo_centroid": {"field": "asset_location.coordinates"}
                    },
                    "document_ids": {"terms": {"size": 501, "field": "_id"}},
                },
            }
        }

    def test_generate_aggregation_copies_the_corners(self):
        top_left = dict(TOP_LEFT)
        aggregation = GeoBoundingBoxAggregation().generate_aggregation(
            top_left=top_left, bottom_right=BOTTOM_RIGHT, precision=3
        )
        top_left["lat"] = 0
        assert aggregation["clusters"]["geohash_grid"]["bounds"]["top_left"] == TOP_LEFT

    def test_generate_search_filter_builds_a_bounding_box_filter(self):
        assert GeoBoundingBoxAggregation.generate_search_filter(TOP_LEFT, BOTTOM_RIGHT) == {
            "filter": {
                "geo_bounding_box": {
                    "asset_location.coordinates": {
                        "top_left": TOP_LEFT,
                        "bottom_right": BOTTOM_RIGHT,
                    }
                }
            }
        }

    def test_aggregations_builder_uses_geo_bounding_box_for_its_key_fields(self):
        parameters = {"top_left": TOP_LEFT, "bottom_right": BOTTOM_RIGHT, "precision": 4}
        assert AggregationsBuilder().build(parameters) == {
            "aggregations": GeoBoundingBoxAggregation().generate_aggregation(**parameters)
        }

    @pytest.mark.parametrize("parameters", [{}, {"interval": "1d"}])
    def test_aggregations_builder_returns_nothing_for_unknown_parameters(self, parameters):
        assert AggregationsBuilder().build(parameters) == {}


class TestSearchAllDocuments:
    def test_single_page_is_returned_without_further_requests(self, page_size):
        search = MagicMock(return_value=(True, _hits(PAGE)))
        status, result = search_all_documents(search)("index")
        assert status is True
        assert len(result["hits"]["hits"]) == PAGE
        search.assert_called_once_with("index")

    def test_every_page_is_fetched_and_appended_in_order(self, page_size):
        total = 3 * PAGE
        search = MagicMock(
            side_effect=[
                (True, _hits(total, 0)),
                (True, _hits(total, PAGE)),
                (True, _hits(total, 2 * PAGE)),
            ]
        )
        status, result = search_all_documents(search)("index")
        assert status is True
        assert [hit["_id"] for hit in result["hits"]["hits"]] == [str(i) for i in range(total)]
        assert search.call_args_list == [
            call("index"),
            call("index", size=PAGE, from_=PAGE),
            call("index", size=PAGE, from_=2 * PAGE),
        ]

    def test_a_partial_last_page_is_fetched(self, page_size):
        # 25 hits at 10 per page is three requests; the last one holds hits 20 to 24.
        total = 2 * PAGE + 5
        search = MagicMock(
            side_effect=[
                (True, _hits(total, 0)),
                (True, _hits(total, PAGE)),
                (True, _hits(total, 2 * PAGE, 5)),
            ]
        )
        status, result = search_all_documents(search)("index")
        assert status is True
        assert [hit["_id"] for hit in result["hits"]["hits"]] == [str(i) for i in range(total)]
        assert search.call_args_list == [
            call("index"),
            call("index", size=PAGE, from_=PAGE),
            call("index", size=PAGE, from_=2 * PAGE),
        ]

    def test_a_failed_first_request_returns_its_error(self, page_size):
        error = {"error": {"type": "parsing_exception"}, "status": 400}
        search = MagicMock(return_value=(False, error))
        assert search_all_documents(search)("index") == (False, error)
        search.assert_called_once_with("index")

    def test_a_failed_first_request_with_explicit_size_returns_its_error(self, page_size):
        search = MagicMock(return_value=(False, "bad parameters"))
        assert search_all_documents(search)("index", size=5) == (False, "bad parameters")

    def test_explicit_size_disables_paging(self, page_size):
        search = MagicMock(return_value=(True, _hits(3 * PAGE)))
        status, result = search_all_documents(search)("index", size=5)
        assert status is True
        search.assert_called_once_with("index", size=5)

    def test_a_failed_page_returns_that_error(self, page_size):
        error = {"error": "search_phase_execution_exception"}
        search = MagicMock(side_effect=[(True, _hits(3 * PAGE)), (False, error)])
        assert search_all_documents(search)("index") == (False, error)
        assert search.call_count == 2


class TestMsearchAllDocuments:
    @staticmethod
    def _responses(*totals, start=0):
        return {
            "responses": [_hits(total, start, max(0, min(PAGE, total - start))) for total in totals]
        }

    def test_single_page_responses_are_returned_without_further_requests(self, page_size):
        msearch = MagicMock(return_value=(True, self._responses(PAGE, 3)))
        status, result = msearch_all_documents(msearch)(["a", "b"])
        assert status is True
        assert [len(r["hits"]["hits"]) for r in result["responses"]] == [PAGE, 3]
        msearch.assert_called_once_with(["a", "b"])

    def test_pages_follow_the_largest_response_and_extend_each_one(self, page_size):
        totals = (25, 12)
        msearch = MagicMock(
            side_effect=[
                (True, self._responses(*totals, start=0)),
                (True, self._responses(*totals, start=PAGE)),
                (True, self._responses(*totals, start=2 * PAGE)),
            ]
        )
        status, result = msearch_all_documents(msearch)(["a", "b"])
        assert status is True
        first, second = result["responses"]
        assert [hit["_id"] for hit in first["hits"]["hits"]] == [str(i) for i in range(25)]
        assert [hit["_id"] for hit in second["hits"]["hits"]] == [str(i) for i in range(12)]
        assert msearch.call_args_list == [
            call(["a", "b"]),
            call(["a", "b"], size=PAGE, from_=PAGE),
            call(["a", "b"], size=PAGE, from_=2 * PAGE),
        ]

    def test_an_exact_multiple_of_the_page_size_needs_no_empty_request(self, page_size):
        total = 3 * PAGE
        msearch = MagicMock(
            side_effect=[(True, self._responses(total, start=s)) for s in (0, PAGE, 2 * PAGE)]
        )
        status, result = msearch_all_documents(msearch)(["a"])
        assert status is True
        assert len(result["responses"][0]["hits"]["hits"]) == total
        assert msearch.call_count == 3

    def test_a_failed_first_request_returns_its_error(self, page_size):
        msearch = MagicMock(return_value=(False, "bad parameters"))
        assert msearch_all_documents(msearch)(["a"]) == (False, "bad parameters")
        msearch.assert_called_once_with(["a"])

    def test_an_error_entry_in_the_first_response_is_returned(self, page_size):
        entry = {"error": {"type": "index_not_found_exception"}, "status": 404}
        responses = self._responses(25)
        responses["responses"].append(entry)
        msearch = MagicMock(return_value=(True, responses))
        assert msearch_all_documents(msearch)(["a", "missing"]) == (False, entry)
        msearch.assert_called_once_with(["a", "missing"])

    def test_an_error_entry_on_a_later_page_is_returned(self, page_size):
        entry = {"error": {"type": "too_many_buckets_exception"}, "status": 400}
        msearch = MagicMock(
            side_effect=[(True, self._responses(25)), (True, {"responses": [entry]})]
        )
        assert msearch_all_documents(msearch)(["a"]) == (False, entry)
        assert msearch.call_count == 2

    def test_explicit_size_disables_paging(self, page_size):
        msearch = MagicMock(return_value=(True, self._responses(25)))
        msearch_all_documents(msearch)(["a"], size=5)
        msearch.assert_called_once_with(["a"], size=5)

    def test_a_failed_page_returns_that_error(self, page_size):
        error = {"error": "too_many_buckets_exception"}
        msearch = MagicMock(side_effect=[(True, self._responses(25)), (False, error)])
        assert msearch_all_documents(msearch)(["a"]) == (False, error)
        assert msearch.call_count == 2


def _request_error(exc_class=opensearchpy.exceptions.RequestError):
    return exc_class(400, "bad_request", {"error": {"type": "bad_request"}})


ERROR_INFO = {"error": {"type": "bad_request"}}


class TestOpenSearchClientIndices:
    def test_create_index(self, os_client):
        client, backend = os_client
        backend.indices.create.return_value = {"acknowledged": True}
        assert client.create_index("idx", {"settings": {}}) == (True, {"acknowledged": True})
        backend.indices.create.assert_called_once_with("idx", body={"settings": {}})

    def test_create_index_defaults_to_an_empty_body_and_reports_errors(self, os_client):
        client, backend = os_client
        backend.indices.create.side_effect = _request_error()
        assert client.create_index("idx") == (False, ERROR_INFO)
        backend.indices.create.assert_called_once_with("idx", body={})

    def test_exists_index(self, os_client):
        client, backend = os_client
        backend.indices.exists.return_value = True
        assert client.exists_index("idx") is True

    def test_delete_index(self, os_client):
        client, backend = os_client
        backend.indices.delete.return_value = {"acknowledged": True}
        assert client.delete_index("idx") == (True, {"acknowledged": True})
        backend.indices.delete.side_effect = _request_error(opensearchpy.exceptions.NotFoundError)
        assert client.delete_index("idx") == (False, ERROR_INFO)

    def test_get_index_returns_only_that_index(self, os_client):
        client, backend = os_client
        backend.indices.get.return_value = {"idx": {"mappings": {}}}
        assert client.get_index("idx") == (True, {"mappings": {}})
        backend.indices.get.side_effect = _request_error(opensearchpy.exceptions.NotFoundError)
        assert client.get_index("idx") == (False, ERROR_INFO)

    @pytest.mark.parametrize(
        "method, backend_method, args, backend_kwargs",
        [
            ("clone_index", "clone", ("src", "dst"), {"index": "src", "target": "dst"}),
            (
                "update_settings",
                "put_settings",
                ("idx", {"a": 1}),
                {"body": {"a": 1}, "index": "idx"},
            ),
            (
                "update_mapping",
                "put_mapping",
                ("idx", {"b": 2}),
                {"body": {"b": 2}, "index": "idx"},
            ),
        ],
    )
    def test_acknowledged_index_operations(
        self, os_client, method, backend_method, args, backend_kwargs
    ):
        client, backend = os_client
        target = getattr(backend.indices, backend_method)
        target.return_value = {"acknowledged": True}
        assert getattr(client, method)(*args) == (True, {"acknowledged": True})
        target.assert_called_once_with(**backend_kwargs)

        target.side_effect = _request_error(opensearchpy.exceptions.TransportError)
        assert getattr(client, method)(*args) == (False, ERROR_INFO)

    def test_reindex(self, os_client):
        client, backend = os_client
        backend.reindex.return_value = {"total": 3}
        assert client.reindex("src", "dst") == (True, {"total": 3})
        backend.reindex.assert_called_once_with(
            body={"source": {"index": "src"}, "dest": {"index": "dst"}}
        )
        backend.reindex.side_effect = _request_error()
        assert client.reindex("src", "dst") == (False, ERROR_INFO)


class TestOpenSearchClientDocuments:
    def test_count_builds_the_query(self, os_client):
        client, backend = os_client
        backend.count.return_value = {"count": 7}
        params = {"field": "owner", "value": "u1"}
        assert client.count("idx", QueryTypeEnum.TERM, params) == (True, {"count": 7})
        backend.count.assert_called_once_with(
            index="idx", body={"query": {"term": {"owner": "u1"}}}
        )
        backend.count.side_effect = _request_error()
        assert client.count("idx", QueryTypeEnum.MATCH_ALL) == (False, ERROR_INFO)

    def test_update_by_query_with_parameters(self, os_client):
        client, backend = os_client
        backend.update_by_query.return_value = {"updated": 2}
        status, result = client.update_by_query(
            "idx", "ctx._source.a = 1", QueryTypeEnum.TERM, {"owner": "u1"}
        )
        assert (status, result) == (True, {"updated": 2})
        backend.update_by_query.assert_called_once_with(
            index="idx",
            body={
                "query": {"bool": {"filter": [{"term": {"owner": "u1"}}]}},
                "script": {"lang": "painless", "source": "ctx._source.a = 1"},
            },
        )

    def test_update_by_query_without_parameters_reports_errors(self, os_client):
        client, backend = os_client
        backend.update_by_query.side_effect = _request_error()
        assert client.update_by_query("idx", "x", QueryTypeEnum.MATCH_ALL) == (False, ERROR_INFO)
        body = backend.update_by_query.call_args.kwargs["body"]
        assert body["query"] == {"bool": {"filter": [{"match_all": {}}]}}

    def test_index_document_passes_extra_arguments(self, os_client):
        client, backend = os_client
        backend.index.return_value = {"result": "created"}
        assert client.index_document("idx", {"a": 1}, id="1") == (True, {"result": "created"})
        backend.index.assert_called_once_with(index="idx", body={"a": 1}, id="1")

    def test_get_documents_searches_by_ids(self, os_client):
        client, backend = os_client
        backend.search.return_value = _hits(2)
        assert client.get_documents("idx", ["1", "2"]) == (True, _hits(2))
        backend.search.assert_called_once_with(
            body={"query": {"ids": {"values": ["1", "2"]}}}, index="idx", size=DEFAULT_SIZE, from_=0
        )

    def test_get_documents_pages_through_every_hit(self, os_client):
        client, backend = os_client
        backend.search.side_effect = [_hits(2 * PAGE, 0), _hits(2 * PAGE, PAGE)]
        status, result = client.get_documents("idx", ["1"])
        assert status is True
        assert len(result["hits"]["hits"]) == 2 * PAGE
        assert backend.search.call_args.kwargs["from_"] == PAGE

    def test_get_documents_reports_request_errors(self, os_client):
        client, backend = os_client
        backend.search.side_effect = _request_error()
        assert client.get_documents("idx", ["1"]) == (False, ERROR_INFO)
        backend.search.assert_called_once()

    def test_bulk(self, os_client):
        client, backend = os_client
        backend.bulk.return_value = {"errors": False}
        assert client.bulk([{"index": {}}, {"a": 1}]) == (True, {"errors": False})
        backend.bulk.assert_called_once_with([{"index": {}}, {"a": 1}])


class TestOpenSearchClientSearch:
    def test_search_builds_the_query(self, os_client):
        client, backend = os_client
        backend.search.return_value = _hits(1)
        status, _ = client.search(
            index="idx", query_type=QueryTypeEnum.IDS, query_parameters={"values": ["1"]}
        )
        assert status is True
        backend.search.assert_called_once_with(
            body={"query": {"ids": {"values": ["1"]}}}, index="idx", size=DEFAULT_SIZE, from_=0
        )

    def test_search_reports_request_errors(self, os_client):
        client, backend = os_client
        backend.search.side_effect = _request_error()
        assert client.search(index="idx", query_type=QueryTypeEnum.MATCH_ALL) == (
            False,
            ERROR_INFO,
        )
        backend.search.assert_called_once()

    def test_search_reports_query_builder_errors_without_calling_the_cluster(self, os_client):
        client, backend = os_client
        status, error = client.search(
            index="idx", query_type=QueryTypeEnum.TERM, query_parameters={"unknown": 1}
        )
        assert status is False
        assert "unexpected keyword argument" in error
        backend.search.assert_not_called()

    def test_search_without_a_query_type_sends_no_body(self, os_client):
        client, backend = os_client
        backend.search.return_value = _hits(1)
        client.search(index="idx", size=3, from_=6)
        backend.search.assert_called_once_with(body=None, index="idx", size=3, from_=6)

    def test_multi_search_sends_one_header_and_body_per_index(self, os_client):
        client, backend = os_client
        backend.msearch.return_value = {"responses": [_hits(1), _hits(1)]}
        status, _ = client.multi_search(
            index=["a", "b"],
            query_type=[QueryTypeEnum.MATCH_ALL, QueryTypeEnum.QUERY_STRING],
            query_parameters=[
                {"kwargs": {"_source": ["name"]}},
                {"query": "*well*", "fields": ["name"]},
            ],
            highlight=[{"fields": {"name": {}}}, {"fields": {"title": {}}}],
        )
        assert status is True
        lines = _ndjson(backend.msearch.call_args.kwargs["body"])
        assert lines == [
            {"index": "a"},
            {
                "query": {"match_all": {}},
                "from": 0,
                "size": DEFAULT_SIZE,
                "_source": ["name"],
                "highlight": {"fields": {"name": {}}},
            },
            {"index": "b"},
            {
                "query": {"query_string": {"query": "*well*", "fields": ["name"]}},
                "from": 0,
                "size": DEFAULT_SIZE,
                "highlight": {"fields": {"title": {}}},
            },
        ]

    def test_multi_search_without_highlight(self, os_client):
        client, backend = os_client
        backend.msearch.return_value = {"responses": [_hits(1)]}
        client.multi_search(["a"], [QueryTypeEnum.MATCH_ALL], [{}], size=4, from_=8)
        lines = _ndjson(backend.msearch.call_args.kwargs["body"])
        assert lines == [{"index": "a"}, {"query": {"match_all": {}}, "from": 8, "size": 4}]


class TestOpenSearchClientGeo:
    @pytest.fixture(autouse=True)
    def bucket_settings(self, settings):
        settings.MAX_BUCKETS_AGGREGATION_SIZE = 30000
        settings.MAX_TERMS_AGGREGATION_CLUSTERS = 501

    def test_clusters_send_the_aggregation_for_every_index(self, os_client):
        client, backend = os_client
        backend.msearch.return_value = {"responses": []}
        assert client.get_geo_bounding_box_clusters(
            ["a", "b"], TOP_LEFT, BOTTOM_RIGHT, precision=4
        ) == (True, {"responses": []})
        aggregation = GeoBoundingBoxAggregation().generate_aggregation(
            top_left=TOP_LEFT, bottom_right=BOTTOM_RIGHT, precision=4
        )
        body = {"query": {"match_all": {}}, "aggregations": aggregation}
        lines = _ndjson(backend.msearch.call_args.kwargs["body"])
        assert lines == [{"index": "a"}, body, {"index": "b"}, body]

    def test_clusters_apply_the_given_query(self, os_client):
        client, backend = os_client
        client.get_geo_bounding_box_clusters(
            ["a"],
            TOP_LEFT,
            BOTTOM_RIGHT,
            precision=2,
            query_type=QueryTypeEnum.TERM,
            query_parameters={"field": "owner", "value": "u1"},
        )
        lines = _ndjson(backend.msearch.call_args.kwargs["body"])
        assert lines[1]["query"] == {"term": {"owner": "u1"}}

    def test_documents_in_bounding_box_scan_with_a_geo_filter(self, os_client, mocker):
        client, backend = os_client
        scan = mocker.patch("clients.opensearch.scan", return_value=iter([{"_id": "1"}]))
        status, documents = client.get_documents_in_bounding_box(["a"], TOP_LEFT, BOTTOM_RIGHT)
        assert status is True
        assert list(documents) == [{"_id": "1"}]
        scan.assert_called_once_with(
            backend,
            query={
                "query": {
                    "bool": {
                        "must": [{"match_all": {}}],
                        "filter": {
                            "geo_bounding_box": {
                                "asset_location.coordinates": {
                                    "top_left": TOP_LEFT,
                                    "bottom_right": BOTTOM_RIGHT,
                                }
                            }
                        },
                    }
                }
            },
            index=["a"],
        )

    def test_documents_in_bounding_box_report_errors(self, os_client, mocker):
        client, _ = os_client
        mocker.patch("clients.opensearch.scan", side_effect=_request_error())
        assert client.get_documents_in_bounding_box(["a"], TOP_LEFT, BOTTOM_RIGHT) == (
            False,
            ERROR_INFO,
        )


class TestOpenSearchClientProxy:
    @pytest.mark.parametrize(
        "method, http_method",
        [("get", "get"), ("create", "post"), ("update", "put"), ("delete", "delete")],
    )
    def test_proxy_methods_forward_to_the_cluster_and_warn(
        self, os_client, mocker, method, http_method
    ):
        client, _ = os_client
        response = MagicMock(status_code=201)
        response.json.return_value = {"ok": True}
        request = mocker.patch(f"clients.opensearch.requests.{http_method}", return_value=response)

        with pytest.warns(DeprecationWarning, match=f"{method} will be removed"):
            result = getattr(client, method)("idx/_doc/1", '{"a": 1}')

        request.assert_called_once_with(
            "http://opensearch.test:9200/idx/_doc/1",
            headers={"Content-Type": "application/json"},
            data='{"a": 1}',
        )
        assert result.status_code == 201
        assert result.data == {"data": {"ok": True}}


class TestOpenSearchClientConnection:
    @pytest.fixture
    def opensearch_cls(self, mocker):
        return mocker.patch("clients.opensearch.opensearchpy.OpenSearch")

    def test_https_host_uses_tls_and_verifies_certificates_by_default(
        self, settings, opensearch_cls
    ):
        settings.AWS_OPENSEARCH_HOST = "https://search-geo.us-east-1.es.amazonaws.com:443"
        OpenSearchClient()
        opensearch_cls.assert_called_once_with(
            hosts=["https://search-geo.us-east-1.es.amazonaws.com:443"],
            use_ssl=True,
            verify_certs=True,
        )

    def test_http_host_does_not_use_tls(self, settings, opensearch_cls):
        settings.AWS_OPENSEARCH_HOST = "http://geo_search_opensearch:9200"
        OpenSearchClient()
        assert opensearch_cls.call_args.kwargs["use_ssl"] is False

    def test_certificate_checks_can_be_turned_off(self, settings, opensearch_cls):
        settings.AWS_OPENSEARCH_HOST = "https://opensearch.internal:9200"
        settings.AWS_OPENSEARCH_VERIFY_CERTS = False
        OpenSearchClient()
        opensearch_cls.assert_called_once_with(
            hosts=["https://opensearch.internal:9200"],
            use_ssl=True,
            verify_certs=False,
            ssl_assert_hostname=False,
            ssl_show_warn=False,
        )

    def test_no_misspelled_tls_flag_is_passed(self, settings, opensearch_cls):
        settings.AWS_OPENSEARCH_HOST = "https://opensearch.internal:9200"
        OpenSearchClient()
        assert "use_ss" not in opensearch_cls.call_args.kwargs

    def test_verify_certs_defaults_to_true_in_settings(self):
        assert dj_settings.AWS_OPENSEARCH_VERIFY_CERTS is True


class TestOpenSearchClientNotImplemented:
    @pytest.mark.parametrize(
        "method, args",
        [
            ("close_index", ("idx",)),
            ("open_index", ("idx",)),
            ("get_document", ("idx", "1")),
            ("update_document", ("idx", "1", {})),
            ("delete_document", ("idx", "1")),
        ],
    )
    def test_unimplemented_methods_raise_not_implemented_error(self, os_client, method, args):
        client, backend = os_client
        with pytest.raises(NotImplementedError):
            getattr(client, method)(*args)
        assert not backend.method_calls


class TestQueryBuilderErrorHandling:
    def test_query_builder_error_is_an_exception(self):
        assert issubclass(QueryBuilderError, Exception)

    def test_query_builder_error_is_caught_by_except_exception(self):
        try:
            QueryBuilder.build(QueryTypeEnum.TERM, {"unknown": 1})
        except Exception as exc:
            caught = exc
        assert isinstance(caught, QueryBuilderError)

    def test_multi_search_reports_query_builder_errors_without_calling_the_cluster(self, os_client):
        client, backend = os_client
        status, error = client.multi_search(
            ["a", "b"],
            [QueryTypeEnum.MATCH_ALL, QueryTypeEnum.TERM],
            [{}, {"unknown": 1}],
        )
        assert status is False
        assert "unexpected keyword argument" in error
        backend.msearch.assert_not_called()


class TestOpenSearchClientPing:
    def test_ping_passes_the_timeout_and_reports_a_live_cluster(self, os_client):
        client, backend = os_client
        backend.ping.return_value = True
        assert client.ping(timeout=2) is True
        backend.ping.assert_called_once_with(request_timeout=2)

    def test_ping_reports_a_cluster_that_does_not_answer(self, os_client):
        client, backend = os_client
        backend.ping.return_value = False
        assert client.ping(timeout=2) is False

    @pytest.mark.parametrize(
        "error",
        [
            opensearchpy.exceptions.ConnectionTimeout("TIMEOUT", "timed out", None),
            opensearchpy.exceptions.ConnectionError("N/A", "refused", None),
            opensearchpy.exceptions.ImproperlyConfigured("bad host"),
        ],
    )
    def test_ping_never_raises_opensearch_errors(self, os_client, error):
        client, backend = os_client
        backend.ping.side_effect = error
        assert client.ping(timeout=2) is False
